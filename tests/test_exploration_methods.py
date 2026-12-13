"""Capability learning must be grounded, reproducible and confined to the available tools."""
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from contextlib import closing
from unittest.mock import patch

from PIL import Image

from pet.explore.exploration import Activity, AgentConnection, DEEPSEEK_MODEL, DEEPSEEK_SEARCH_ENDPOINT, Discovery, ExplorationDiary, ExplorationSettings
from pet.explore.exploration_agents import parse_website_reaction
from pet.explore.exploration_methods import ShareNeed, plan, practice
from pet.explore.exploration_video import TimedText


VIDEO = "https://www.bilibili.com/video/BV1Need/"
NEED = ShareNeed("想让你看尾巴怎么摆", "一张图看不出方向", "motion", 1000)
AGENT = AgentConnection("agent", "网站", "deepseek", DEEPSEEK_SEARCH_ENDPOINT, DEEPSEEK_MODEL, "video", True, True, True)


class ExplorationMethodTests(unittest.TestCase):
    def test_unobserved_or_wrong_source_cannot_request_work(self):
        article = {"title": "鱼尾", "url": "https://example.org/fish", "evidence_kind": "metadata",
                   "observation": "鱼尾介绍", "excerpt": "鱼靠尾巴摆动前进。"}
        clip = {**article, "url": VIDEO, "excerpt": ""}
        need = {"purpose": NEED.purpose, "gap": NEED.gap, "effect": NEED.effect, "anchor": 1}
        def react(result, candidates, evidence=()):
            message = {"reaction": "鲸鲸，想看它！", "choice": 1, **result}
            raw = json.dumps({"choices": [{"message": {"content": json.dumps(message)}}]})
            return parse_website_reaction(raw, candidates, [], Activity("鱼", "video", "鱼"), (), evidence)[0]
        evidence = [TimedText("subtitle", 1000, 1400, "它摆动了尾巴。")]
        self.assertEqual(react({"share_need": need}, [clip], evidence).share_need, NEED)
        for fields in ({"choice": 2, "share_need": need}, {}, {"share_need": {**need, "anchor": True}},
                       {"share_need": {**need, "anchor": 2}}, {"share_need": {**need, "gap": ""}}):
            self.assertIsNone(react(fields, [clip, clip], evidence).share_need)
        self.assertIsNone(react({"share_need": need}, [clip]).share_need)
        text_need = {**need, "effect": "辨认叫声"}
        article_result = react({"share_need": text_need, "passage": article["excerpt"]}, [article])
        self.assertEqual(article_result.share_need.effect, "辨认叫声")
        self.assertIsNone(article_result.share_need.anchor_ms)
        self.assertIsNone(react({"share_need": text_need, "passage": "没读到的内容"}, [article]).share_need)

    def test_trials_cannot_learn_from_still_frames_or_cancelled_work(self):
        still = Image.new("RGB", (256, 144), "green")
        self.assertFalse(plan("frames"))
        self.assertFalse(plan("随便安装一个工具"))
        self.assertFalse(plan("motion", source="passage"))
        with patch("pet.explore.exploration_video.read_motion_frames", return_value=[still] * 20) as read:
            self.assertIsNone(practice(plan("motion"), (), Event()))
            cancelled = Event()
            cancelled.set()
            self.assertIsNone(practice(plan("motion"), (), cancelled))
            read.assert_called_once()

    def test_background_permissions_and_declined_install_survive_reopening(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "diary.sqlite"
            diary = ExplorationDiary(path)
            diary.save_connection(AGENT)
            now = datetime.now()
            i = diary.reserve(AGENT, Activity("鱼", "video", "鱼"), now.timestamp(), now.date().isoformat(), 3)
            discovery = Discovery("鱼", VIDEO, "subtitle", "它摆动了尾巴。", "想看看！", share_need=NEED)
            diary.finish(i, discovery, method_agent=AGENT.id, method_domain="bilibili.com", automatic=True)
            self.assertIsNone(diary.methods.claim(now.timestamp(), True))
            diary.save_settings(ExplorationSettings(automatic=True))
            diary.save_connection(replace(AGENT, background=False))
            self.assertIsNone(diary.methods.claim(now.timestamp(), True))
            diary.save_connection(AGENT)
            self.assertIsNone(diary.methods.claim(now.timestamp(), False))
            self.assertEqual(diary.methods.waiting()["outing_id"], i)
            diary.methods.pause_waiting(i, now.timestamp())
            diary.close()
            reopened = ExplorationDiary(path)
            self.addCleanup(reopened.close)
            self.assertIsNone(reopened.methods.claim(now.timestamp() + 60, True))
            self.assertIsNone(reopened.methods.waiting())
            self.assertEqual(reopened.latest_unshared()["id"], i)

    def test_reopening_recovers_old_motion_need_only_when_video_evidence_exists(self):
        purpose = "想让家人看看小鸟叼苔藓压实窝的样子"
        gap = "单张图看不出它叼回来和压实之间的先后变化"
        old_effect = "让动作按实际发生的顺序呈现"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "diary.sqlite"
            now = datetime.now()
            with closing(ExplorationDiary(path)) as diary:
                diary.save_connection(AGENT)
                for anchor in (1200, None):
                    outing = diary.reserve(AGENT, Activity("小鸟", "video", "小鸟"),
                                           now.timestamp(), now.date().isoformat(), 3)
                    video = anchor is not None
                    discovery = Discovery("小鸟", VIDEO if video else "https://example.org/birds",
                                          "subtitle" if video else "article", gap, purpose,
                                          share_need=ShareNeed(purpose, gap, old_effect, anchor))
                    diary.finish(outing, discovery, method_agent=AGENT.id, method_domain="bilibili.com")
                # Reproduce how the previous version stored the two discoveries.
                with diary.db:
                    diary.db.execute("UPDATE exploration_trials SET effect=?, state='unsupported'", (old_effect,))

            with closing(ExplorationDiary(path)) as diary:
                missing_video, ready = diary.methods.recent_needs()
                self.assertIsNone(missing_video["anchor_ms"])
                self.assertEqual((missing_video["state"], missing_video["effect"]), ("unsupported", "motion"))
                self.assertEqual((ready["state"], ready["effect"], ready["anchor_ms"]), ("ready", "motion", 1200))
                trial, steps, _ = diary.methods.claim(now.timestamp(), True)
                self.assertEqual(trial["url"], VIDEO)
                self.assertEqual(steps, ("sample_frames", "loop_frames"))
                self.assertIsNone(diary.methods.claim(now.timestamp(), True))
                self.assertFalse(diary.methods.learned())

    def test_retry_cannot_promote_a_stale_trial_or_use_a_removed_site(self):
        with TemporaryDirectory() as folder:
            diary = ExplorationDiary(Path(folder) / "diary.sqlite")
            self.addCleanup(diary.close)
            diary.save_connection(AGENT)
            now = datetime.now()
            def add(need):
                i = diary.reserve(AGENT, Activity("鱼", "video", "鱼"), now.timestamp(), now.date().isoformat(), 5)
                discovery = Discovery("鱼", VIDEO, "subtitle", "它摆动了尾巴。", "想看看！", share_need=need)
                diary.finish(i, discovery, method_agent=AGENT.id, method_domain="bilibili.com")
                return i
            add(replace(NEED, effect="认出鱼的叫声"))
            self.assertEqual(diary.methods.recent_needs()[0]["state"], "unsupported")
            i = add(NEED)
            old = diary.methods.claim(1000, True)
            self.assertIsNone(diary.methods.claim(1001, True))
            current = diary.methods.claim(1100, True)
            diary.methods.finish(*old, b"stale")
            self.assertIsNone(diary.methods.artifact(i))
            diary.methods.finish(*current, None)
            self.assertEqual(diary.methods.recent_needs()[0]["state"], "failed")
            self.assertFalse(diary.methods.learned())
            self.assertEqual(diary.latest_unshared()["id"], i)
            add(NEED)
            diary.remove_website("bilibili.com")
            self.assertIsNone(diary.methods.claim(1200, True))
