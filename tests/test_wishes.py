"""Wishes, small local exercises, cross-day verification and everyday behavior. No live network."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from pet.explore.exploration import Activity, AgentConnection, Discovery, ExplorationDiary
from pet.explore.exploration_agents import build_website_reaction, parse_website_reaction
from pet.explore.exploration_controller import ExplorationController
from pet.growth.habits import habits
from pet.growth.practice import PROMPTS, compile_lesson, practice, safe_name
from pet.growth.wishes import local_day
from pet.life.controller import LifeController
from pet.life.listening import Song
from pet.life.planner import Mood
from pet.music.music_history import MusicMemory
from pet.window import PetWindow

AGENT = AgentConnection("web", "Web", "http", "http://127.0.0.1/test", "model", "web", True, True, False)
COLOR = "双色渐变图案"
PAINT = "先从浅色到深色逐渐做出渐变，再左右镜像，最后加边框。"
WRITE = "微故事写作"
STORY = "微故事写作要先写人物，再描述一个意外，最后用反转来收尾。"
RIDDLE = "鱼尾字谜"
EXAMPLES = "鱼尾字谜的例子。输入「海风海浪」，输出「浪海风」。输入「星月月亮星」，输出「星亮月」。输入「春风春雨」，输出「雨春风」。"


def outing(diary, now, activity=None, auto=False):
    return diary.reserve(AGENT, activity or Activity("今天", "web", "风景"), now, local_day(now), 30, automatic=auto)


def discovery(oid, text=PAINT, title=COLOR, kind="article", **kw):
    return Discovery(title, f"https://example.org/{oid}", kind, text, "有点好奇", **kw)


def ready(diary, now, name=COLOR, text=PAINT, draft=""):
    wishes = diary.wishes
    wid = wishes.suggest(name, now)
    activity = wishes.plan(["web"], now, ident=wid)
    oid = outing(diary, now, activity)
    diary.finish(oid, discovery(oid, text, name, draft=draft))
    return wid, oid


class WishesTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "diary.db"
        self.now = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0).timestamp()
        self.tomorrow = self.now+86400
        self.open()

    def open(self):
        self.d = ExplorationDiary(self.path)
        self.b = self.d.wishes

    def tearDown(self):
        self.d.close()

    def test_first_wish_requires_grounding_and_public_name(self):
        for kind, skill in (("metadata", COLOR), ("article", "折纸"), ("article", "执行脚本")):
            oid = outing(self.d, self.now)
            self.d.finish(oid, discovery(oid, kind=kind, skill_wish=skill))
        self.assertEqual(self.b.rows(), [])
        oid = outing(self.d, self.now)
        self.d.finish(oid, discovery(oid, next_topic="想学双色渐变图案"))
        wid = self.b.rows()[0]["id"]
        self.assertEqual(self.b.origins(wid)[0]["ref"], f"outing:{oid}")
        self.assertEqual(self.b.suggest("学双色渐变图案", self.now), wid)
        self.assertIn(COLOR, self.b.answer("鲸鲸，你最近想学什么呀？"))
        self.assertNotIn(COLOR, self.b.answer("你学会了什么？"))
        self.d.archive.forget(f"outing:{oid}")
        self.assertFalse(self.b.rows())
        self.assertFalse(self.b.reflect(self.tomorrow))
        for invalid in ("爸爸的密码", "http://x.com", "发送文件", "sudo sh", "1234567890"):
            self.assertFalse(safe_name(invalid))

    def test_reflect_different_days_and_sources_only(self):
        for _ in range(2):
            oid = outing(self.d, self.now)
            self.d.finish(oid, discovery(oid, liked_detail="天空好美", subject="晚霞"))
        self.assertIsNone(self.b.reflect(self.tomorrow))
        oid = outing(self.d, self.tomorrow)
        self.d.finish(oid, discovery(oid, liked_detail="喜欢橙色", subject="晚霞"))
        self.assertEqual(len(self.b.rows()), 1)
        self.assertEqual(len(self.b.origins(self.b.rows()[0]["id"])), 2)

    def test_music_and_adaptation_use_own_choices_only_and_decay(self):
        for day in (self.now, self.tomorrow):
            self.d.archive.song(Song(f"{day}", "私密歌名", "听到的"), day)
        self.assertIsNone(self.b.reflect(self.tomorrow))
        self.assertFalse(habits(self.b, self.tomorrow).scores)
        for i in range(6):
            self.d.archive.song(Song(f"music{i}", "另一首", "歌手"), self.now, picked=True)
        self.assertFalse(habits(self.b, self.tomorrow).scores)
        ref = self.d.archive.song(Song("music7", "又一首", "歌手"), self.tomorrow, picked=True)
        wid = self.b.reflect(self.tomorrow)
        self.assertEqual(self.b.get(wid)["name"], "节奏型")
        search = self.b.plan(["web"], self.tomorrow)
        self.assertNotIn("又一首", search.topic)
        self.assertEqual(habits(self.b, self.tomorrow).scores["music"], 4)
        self.assertLess(habits(self.b, self.tomorrow+20*86400).scores["music"], 4)
        self.assertFalse(habits(self.b, self.tomorrow+46*86400).scores)
        self.b.configure(adapt=False)
        self.assertFalse(habits(self.b, self.tomorrow).scores)
        self.b.configure(reset=self.tomorrow, adapt=True)
        self.assertFalse(habits(self.b, self.tomorrow).scores)
        self.d.archive.forget(ref)
        self.assertFalse(self.b.rows())

    def test_action_weights_cannot_grant_an_activity_or_bypass_rest(self):
        m = Mood(curiosity=50, boredom=16, energy=68, satisfaction=41)
        rnd = MagicMock()
        rnd.uniform.return_value = 0
        self.assertEqual(m.decide(["music", "explore"], "", rnd), "explore")
        self.assertEqual(m.decide(["music", "explore"], "", rnd, {"music": 8}), "music")
        self.assertEqual(m.decide(["explore"], "", rnd, {"music": 800}), "explore")
        m.energy = 20
        self.assertEqual(m.decide(["music"], "", rnd, {"music": 8}), "rest")

    def test_automatic_budget_includes_failed_requests_and_leaves_room(self):
        for name in ("折纸", "剪纸", COLOR):
            self.b.suggest(name, self.now)
        for _ in range(2):
            activity = self.b.plan(["web"], self.now)
            self.assertTrue(activity)
            oid = outing(self.d, self.now, activity, auto=True)
            self.d.finish(oid)
            self.assertIsNone(self.b.plan(["web"], self.now))
            self.d.finish(outing(self.d, self.now))
        self.assertEqual(self.d.calls_on(local_day(self.now)), 4)
        self.assertIsNone(self.b.plan(["web"], self.now))
        self.assertIsNotNone(self.b.plan(["web"], self.tomorrow))

    def test_pause_and_revoke_before_result_prevent_late_write(self):
        wid = self.b.suggest(COLOR, self.now)
        activity = self.b.plan(["web"], self.now)
        oid = outing(self.d, self.now, activity, auto=True)
        self.b.pause(wid, True)
        self.b.pause(wid, False)
        self.d.finish(oid, discovery(oid))
        self.assertEqual(self.b.get(wid)["state"], "seeking")
        with self.assertRaises(ValueError):
            outing(self.d, self.now, activity)
        self.assertEqual(self.d.calls_on(local_day(self.now)), 1)
        self.d.finish(outing(self.d, self.now))
        oid = outing(self.d, self.now, self.b.plan(["web"], self.now), auto=True)
        self.b.configure(automatic=False)
        self.d.finish(oid, discovery(oid))
        self.assertIsNone(self.b.get(wid)["lesson"])
        self.assertFalse(self.b.plan(["web"], self.tomorrow))
        self.assertTrue(self.b.plan(["web"], self.tomorrow, ident=wid))

    def test_unavailable_tool_or_weak_source_never_counts_as_mastery(self):
        wid = self.b.suggest("折纸", self.now)
        attempts = []
        for kind in ("metadata", "video_frame", "article"):
            act = self.b.plan(["web"], self.now, ident=wid)
            attempts.append(act.topic)
            oid = outing(self.d, self.now, act)
            self.d.finish(oid, discovery(oid, "先沿着折线对半折纸，最后对齐两角。", "折纸", kind))
            self.assertFalse(self.b.run(wid, self.now))
        self.assertEqual(len(set(attempts)), 3)
        self.assertEqual(self.b.get(wid)["state"], "blocked")
        self.assertIsNone(self.b.plan(["web"], self.tomorrow, ident=wid))
        self.b.retry(wid)
        self.assertTrue(self.b.plan(["web"], self.tomorrow, ident=wid))

    def test_cross_day_png_persists_and_forgetting_invalidates(self):
        wid, oid = ready(self.d, self.now)
        self.assertEqual(self.b.get(wid)["state"], "ready")
        self.assertTrue(self.b.next_practice(self.now))
        self.assertFalse(self.b.run(wid, self.now+3600))
        self.assertEqual(self.b.get(wid)["state"], "revisit")
        self.d.close()
        self.open()
        self.assertTrue(self.b.next_practice(self.tomorrow))
        first, second = self.b.trials(wid)
        self.assertTrue(first["picture"].startswith(b"\x89PNG"))
        self.assertNotEqual(first["picture"], second["picture"])
        self.assertNotEqual(first["exercise"], second["exercise"])
        self.assertEqual(self.b.get(wid)["state"], "mastered")
        self.assertFalse(self.b.next_practice(self.tomorrow))
        self.assertIn(COLOR, self.b.answer("你学会了什么本领？"))
        self.assertTrue(habits(self.b, self.tomorrow).scores["explore"])
        self.d.archive.forget(f"outing:{oid}")
        self.assertFalse(self.b.trials(wid))
        self.assertEqual(self.b.get(wid)["state"], "seeking")
        self.assertFalse(habits(self.b, self.tomorrow).scores)

    def test_feedback_cannot_approve_two_on_same_day_or_reuse_the_same_source(self):
        wid, oid = ready(self.d, self.now, WRITE, STORY, "雨后的车站，小猫把最后一把伞留给了我。")
        trial = self.b.run(wid, self.now)
        self.assertEqual(self.b.get(wid)["state"], "review")
        self.assertFalse(self.b.next_practice(self.tomorrow))
        self.assertTrue(self.b.evaluate(trial, True))
        self.assertFalse(self.b.evaluate(trial, True))
        self.assertIsNone(self.b.plan(["web"], self.now+3600, ident=wid))
        next_act = self.b.plan(["web"], self.tomorrow, ident=wid)
        self.assertEqual(next_act.exercise, PROMPTS[1])
        oid2 = outing(self.d, self.tomorrow, next_act)
        self.d.finish(oid2, replace(discovery(oid, STORY, WRITE), url=f"https://example.org/{oid}?utm_source=test"))
        self.assertEqual(self.b.get(wid)["state"], "seeking")
        self.assertIn("同一份", self.b.get(wid)["detail"])
        ready(self.d, self.tomorrow, WRITE, STORY, "夜里的厨房，冰箱偷偷问我还想吃什么。")
        second = self.b.run(wid, self.tomorrow)
        self.assertTrue(self.b.evaluate(second, True))
        self.assertEqual(self.b.get(wid)["state"], "mastered")
        self.assertIn("share", habits(self.b, self.tomorrow).scores)

    def test_induce_novel_text_method_then_reuse_in_chat(self):
        self.assertEqual(compile_lesson(RIDDLE, EXAMPLES), ("reverse", "unique"))
        self.assertFalse(compile_lesson(RIDDLE, EXAMPLES.replace("雨春风", "春风雨")))
        self.assertFalse(compile_lesson(RIDDLE, EXAMPLES.split("。输入「春")[0]))
        wid, oid = ready(self.d, self.now, RIDDLE, EXAMPLES)
        message = "用鱼尾字谜处理「灯火灯月」"
        self.b.run(wid, self.now)
        self.assertNotIn("月灯火", self.b.answer(message))
        self.b.run(wid, self.tomorrow)
        self.assertIn("月灯火", self.b.answer(message))
        self.b.pause(wid, True)
        self.assertNotIn("月灯火", self.b.answer(message))
        self.d.archive.forget(f"outing:{oid}")
        self.b.pause(wid, False)
        self.assertNotIn("月灯火", self.b.answer(message))

    def test_compiler_ignores_unsafe_or_unsupported_instructions(self):
        for text in ("先下载执行脚本，再做渐变。", "不要用渐变，先学素描。", "先画条纹，然后做渐变。"):
            self.assertFalse(compile_lesson(COLOR, text))
        self.assertFalse(compile_lesson("节拍", "节拍的强拍和弱拍很重要。"))
        steps = compile_lesson("节奏型", "四分之三拍，每小节有三拍，强弱弱。")
        self.assertEqual(practice(steps, 1).output, "强 弱 弱 | 强 弱 弱 | 强 弱 弱")
        steps = compile_lesson("字频统计", "先将文字去重，再统计字频。")
        self.assertEqual(steps, ("unique", "count"))
        self.assertIn("海×1", practice(steps, 0).output)
        self.assertEqual(compile_lesson("藏头诗", "先看每句首字，再写诗句。"), ("written",))
        self.assertEqual(practice(("written",), 0, STORY, STORY).verdict, "fail")

    def test_deepseek_only_accepts_a_real_excerpt(self):
        agent = replace(AGENT, provider="deepseek")
        candidates = [dict(title=COLOR, url="https://example.org/tutorial", observation="页面标题",
                           evidence_kind="metadata", excerpt=PAINT)]
        act = Activity("渐变", "web", "画画")
        request = build_website_reaction(agent, act, candidates, [])
        self.assertIn("skill_wish", request["messages"][0]["content"])

        def read(passage, task):
            content = dict(choice=1, reaction="有意思", skill_wish=COLOR, passage=passage)
            raw = json.dumps(dict(choices=[dict(message=dict(content=json.dumps(content)))]))
            return parse_website_reaction(raw, candidates, [], task)[0]

        self.d.finish(outing(self.d, self.now), read("并不存在的教程段落", act))
        self.assertFalse(self.b.rows())
        self.d.finish(outing(self.d, self.now), read(PAINT, act))
        task = self.b.plan(["web"], self.now)
        self.assertEqual(task.interest, COLOR)
        self.d.finish(outing(self.d, self.now, task), read(PAINT, task))
        self.assertTrue(self.b.next_practice(self.now))


class GrowthIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.w = PetWindow()
        self.music = MusicMemory(self.w, path=root / "music.sqlite3")
        self.e = ExplorationController(self.w, MagicMock(), is_active=lambda: True, diary_path=root / "diary.db")
        self.life = LifeController(self.w, self.e, self.music, lambda: False)
        self.w.life = self.life
        self.b = self.e.diary.wishes
        self.addCleanup(self.w.close)
        self.addCleanup(self.music.shutdown)
        self.addCleanup(self.e.shutdown)
        self.addCleanup(self.life.shutdown)

    def test_panel_and_feedback(self):
        self.life.open_panel()
        self.life.panel.wishes.click()
        ui = self.e.wish_panel
        self.assertTrue(ui.isVisible())
        ui.name.setText(COLOR)
        ui.suggest.click()
        wid = ui.selected()
        self.assertTrue(wid)
        ui.action.click()
        self.assertIn("连接", ui.notice.text())
        ready(self.e.diary, time.time())
        ui.refresh()
        ui.action.click()
        self.app.processEvents()
        self.assertFalse(ui.picture.pixmap().isNull())
        self.assertIn("镜像", ui.method.text())
        self.assertFalse(ui.action.isEnabled())
        ui.redo.click()
        self.assertEqual(self.b.get(wid)["state"], "seeking")
        ui.pause.click()
        self.assertTrue(self.b.get(wid)["paused"])
        ui.automatic.click()
        self.assertFalse(self.b.automatic)
        ui.adapt.click()
        self.assertFalse(self.b.options()["adapt"])
        self.assertFalse(ui.reset.isEnabled())

    def test_local_chat_and_reuse_do_not_request_an_agent(self):
        wid, _ = ready(self.e.diary, time.time()-86400, RIDDLE, EXAMPLES)
        self.b.run(wid, time.time()-86400)
        self.b.run(wid, time.time())
        chat = self.e.family_share
        chat.open()
        with patch.object(chat, "_request_reply") as cloud:
            for text, answer in (("你学会了什么本领？", RIDDLE), ("用鱼尾字谜处理「风雨风雪」", "雪风雨")):
                chat.panel._start_topic()
                chat.send(text, False)
                self.assertIn(answer, chat.panel.reply.text())
            cloud.assert_not_called()

    def test_idle_practice_and_invitation_obey_permissions(self):
        local = datetime.now().replace(hour=11)
        wid, _ = ready(self.e.diary, local.timestamp()-86400)
        self.e.last_touch = 0
        self.e._grow(local.replace(hour=23), 1000)
        self.life.occupied = lambda: True
        self.e._grow(local, 1100)
        self.assertFalse(self.b.trials(wid))
        self.life.occupied = lambda: False
        self.e._grow(local, 1200)
        self.assertEqual(len(self.b.trials(wid)), 1)
        self.e._grow(local+timedelta(days=1), 90000)
        self.assertEqual(self.b.get(wid)["state"], "mastered")
        with patch.object(self.w, "ask_to_share_exploration") as ask, \
                patch.object(self.w, "share_exploration_note") as share:
            self.assertTrue(self.e._invite_practice(local.date().isoformat()))
            self.b.pause(wid, True)
            ask.call_args.args[0]()
            share.assert_not_called()

    def test_automatic_quota_does_not_block_explicit_practice(self):
        now = time.time()
        for name in (COLOR, "画渐变", "晚霞渐变", "渐变配色"):
            wid, _ = ready(self.e.diary, now, name, PAINT)
        for _ in range(3):
            self.assertTrue(self.b.next_practice(now))
        self.assertFalse(self.b.next_practice(now))
        self.assertTrue(self.b.run(wid, now))


    def test_background_search_uses_existing_connector_and_shared_allowance(self):
        diary = self.e.diary
        wid = self.b.suggest(COLOR, time.time())
        diary.save_connection(AGENT)
        with patch.object(self.e, "_post") as post, patch.object(self.e, "_wish_time", return_value=True):
            self.e.start_exploring(automatic=True)
            post.assert_not_called()
            diary.save_settings(replace(diary.settings(), automatic=True, daily_limit=30))
            self.e.start_exploring(automatic=True)
            post.assert_called_once()
            self.assertIn(COLOR, post.call_args.args[1]["topic"])
            self.assertNotIn("familiar_details", post.call_args.args[1])
            self.assertEqual(self.e.outing.activity.wish_id, wid)
            self.e._finish_outing("", discovery(self.e.outing.id))
            self.assertEqual(self.b.get(wid)["state"], "ready")
            self.assertEqual(diary.calls_on(local_day(time.time())), 1)

    def test_withdrawn_source_does_not_reappear_or_replenish_quota(self):
        diary = self.e.diary
        now = time.time()
        origin = outing(diary, now)
        diary.finish(origin, discovery(origin, skill_wish=COLOR))
        wid = self.b.rows()[0]["id"]
        task = self.b.plan(["web"], now)
        oid = outing(diary, now, task, auto=True)
        diary.archive.forget(f"outing:{origin}")
        diary.finish(oid, discovery(oid, skill_wish=COLOR))
        self.assertFalse(self.b.get(wid))
        self.assertFalse(diary.archive.get(f"outing:{oid}"))
        self.assertEqual(diary.calls_on(local_day(now)), 2)
        self.assertEqual(diary.db.execute("SELECT COUNT(*) FROM wish_searches WHERE automatic").fetchone()[0], 1)

    def test_defer_prompts_can_be_reset_separately(self):
        diary = self.e.diary
        now = datetime.now()
        for i in (1, 2):
            day = now-timedelta(days=i)
            oid = outing(diary, day.timestamp())
            diary.finish(oid, discovery(oid))
            diary.growth.hold_discovery(oid, day)
        self.assertGreater(habits(self.b).quiet, 0)
        diary.growth.reset_sharing(now)
        self.assertEqual(habits(self.b).quiet, 0)
