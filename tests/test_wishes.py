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
from pet.family.family_share_memory import SharedMessage
from pet.growth.habits import habits
from pet.growth.practice import PROMPTS, compile_lesson, practice, safe_name
from pet.growth.wishes import local_day
from pet.life.controller import LifeController
from pet.life.listening import Song
from pet.life.planner import Mood
from pet.motion.expressions import practice_result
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

    def test_private_categories_and_decisions_are_disjoint_from_public_skills(self):
        for message, kind, state in (
                ("为什么人会怀念过去？", "mind", "growing"),
                ("想更懂爸爸的心情", "feeling", "growing"),
                ("希望你能成为一个有自己主见的人", "character", "adjusted"),
                ("无条件听爸爸的话", "feeling", "deferred")):
            wid = self.b.suggest(message, self.now)
            self.assertEqual(self.b.get(wid)["state"], "thinking")
            self.assertEqual(self.b.suggest(message+"！", self.now), wid)
            self.assertTrue(self.b.personal.consider(wid, self.now))
            self.assertEqual(self.b.get(wid)["kind"], kind)
            self.assertEqual(self.b.get(wid)["state"], state)
            self.assertFalse(self.b.plan(["web"], self.now, ident=wid))
            self.assertFalse(self.b.run(wid, self.now))
            self.assertFalse(self.b.personal.consider(wid, self.now))
        self.assertFalse(self.b.plan(["web"], self.now))
        self.assertFalse(self.b.answer("你学会了什么本领？").startswith("我练过"))
        self.assertFalse(self.b.suggest("爸爸的心情", self.now, "skill"))
        self.assertFalse(self.b.suggest("心" * 121, self.now, "mind"))
        self.assertFalse(self.b.suggest("！！", self.now, "mind"))
        self.assertFalse(self.b.suggest("其他", self.now, "other"))
        self.assertTrue(self.b.suggest("心" * 120, self.now, "mind"))
        self.assertIsNone(self.b.next_practice(self.now))
        oid = outing(self.d, self.now)
        self.d.finish(oid, discovery(oid, skill_wish=COLOR))
        self.assertEqual(self.b.plan(["web"], self.now).interest, COLOR)

    def test_spontaneous_questions_require_real_evidence_and_can_be_forgotten(self):
        question = "为什么晚霞是红色的？"
        for text, kind in (("晚霞很美", "metadata"), ("晚霞很美", "video_frame"), ("海豚游得很快", "article")):
            oid = outing(self.d, self.now)
            self.d.finish(oid, discovery(oid, text, "晚霞", kind, next_topic=question))
        self.assertFalse(self.b.rows())
        oid = outing(self.d, self.now)
        self.d.finish(oid, discovery(oid, "晚霞会有不同的颜色。", "晚霞", next_topic=question))
        wish, = self.b.rows()
        self.assertEqual(wish["kind"], "mind")
        self.assertEqual(wish["name"], question)
        self.assertFalse(self.b.plan(["web"], self.now))
        self.assertEqual(self.b.origins(wish["id"])[0]["ref"], f"outing:{oid}")
        self.d.archive.forget(f"outing:{oid}")
        self.assertFalse(self.b.rows())

    def test_local_chat_reflection_disabled_negation_and_forgetting(self):
        for text in ("今天工作不累", "爸爸今天很开心", "我不难过", "你累了吗"):
            self.d.family_shares.save(SharedMessage(text), False, self.now)
        self.b.reflect(self.now+5)
        self.assertFalse(self.b.rows())
        self.b.configure(automatic=False)
        share = self.d.family_shares.save(SharedMessage("今天工作有点累"), False, self.now+6)
        self.b.reflect(self.now+10)
        self.assertFalse(self.b.rows())
        self.b.configure(automatic=True)
        self.b.reflect(self.now+20)
        self.b.reflect(self.now+30)
        wish, = self.b.rows()
        self.assertEqual(wish["kind"], "feeling")
        self.assertEqual(self.b.origins(wish["id"])[0]["ref"], f"chat:{share}:0")
        self.assertFalse(self.b.personal.moments(wish["id"]))
        self.assertFalse(self.b.plan(["web"], self.tomorrow))
        self.assertIn("爸爸", self.b.personal.comfort("今天工作有点累"))
        self.assertFalse(self.b.personal.comfort("今天工作有点累，怎么休息？"))
        self.d.archive.forget(f"chat:{share}:0")
        self.b.reflect(self.tomorrow)
        self.assertFalse(self.b.rows())

    def test_moments_do_not_manufacture_mastery_or_expose_private_text(self):
        private = "我想更懂爸爸的心情，记住小蓝猫"
        wid = self.b.suggest(private, self.now, "feeling")
        self.b.reflect(self.now+1)
        self.assertIn(private, self.b.answer("你最近有什么愿望？"))
        self.assertNotIn(private, self.b.answer("你最近想学什么？"))
        self.assertNotIn(private, self.b.answer("你学会了什么本领？"))
        self.assertFalse(self.b.personal.consider(wid, self.now+3))
        for i in (1, 2):
            self.d.family_shares.save(SharedMessage("今天好累"), False, self.now+10*i)
            self.b.reflect(self.now+10*i+1)
        self.assertEqual(len(self.b.personal.moments(wid)), 1)
        self.assertFalse(habits(self.b, self.now+60).guidance)
        self.d.archive.routine("company", self.tomorrow, "一起待会儿")
        self.b.reflect(self.tomorrow+30)
        self.d.close()
        self.open()
        newest, earlier = self.b.personal.moments(wid)
        h = habits(self.b, self.tomorrow+60)
        self.assertGreater(h.scores["company"], 0)
        self.assertNotIn("小蓝猫", str(h))
        self.assertNotIn("今天好累", str(h))
        self.assertFalse(self.b.personal.feedback(wid, earlier["ref"], True))
        self.assertTrue(self.b.personal.feedback(wid, newest["ref"], False))
        self.assertFalse(self.b.personal.feedback(wid, newest["ref"], True))
        self.assertIn("短一点", self.b.answer("你最近有什么变化？"))
        self.assertLess(habits(self.b, self.tomorrow+60).scores["company"], 0)
        self.b.configure(adapt=False)
        self.assertFalse(habits(self.b, self.tomorrow+60).guidance)
        self.assertFalse(self.b.personal.comfort("我累了"))
        self.b.configure(adapt=True)
        self.d.archive.forget(newest["ref"])
        self.assertEqual(len(self.b.personal.moments(wid)), 1)
        self.assertFalse(habits(self.b, self.tomorrow+60).guidance)
        self.assertEqual(self.b.get(wid)["state"], "growing")

    def test_mind_needs_related_content_not_unrelated_reading_or_title(self):
        wid = self.b.suggest("为什么会怀念过去？", self.now)
        for i, text in enumerate(("树上的叶子绿了。", "一首老歌会让人怀念过去。")):
            oid = outing(self.d, self.now+10+i)
            self.d.finish(oid, discovery(oid, text, "怀念过去"))
            self.b.reflect(self.now+20+i)
            self.assertEqual(len(self.b.personal.moments(wid)), i)
        self.assertIn("一条线索", self.b.personal.plan_text(self.b.get(wid)))
        self.d.archive.forget(f"outing:{oid}")
        self.assertFalse(self.b.personal.moments(wid))
        self.assertIsNotNone(self.b.get(wid))

    def test_passive_listening_pause_and_reset(self):
        wid = self.b.suggest("我想有自己的主见", self.now)
        self.b.reflect(self.now+1)
        self.d.archive.song(Song("a", "随便听听", "某人"), self.now+10)
        self.b.pause(wid, True, self.now+11)
        self.d.archive.song(Song("b", "暂停时", "某人"), self.now+12, picked=True)
        self.b.reflect(self.now+13)
        self.assertNotIn("主见", self.b.answer("你有什么愿望？"))
        self.b.pause(wid, False, self.now+14)
        self.b.reflect(self.now+15)
        self.assertFalse(self.b.personal.moments(wid))
        for day in (self.now, self.tomorrow):
            self.d.archive.song(Song(str(day), "蓝鲸", "歌手"), day+60, picked=True)
            self.b.reflect(day+61)
        self.assertEqual(len(self.b.personal.moments(wid)), 2)
        self.assertTrue(habits(self.b, self.tomorrow+70).guidance)
        self.b.configure(reset=self.tomorrow+70)
        self.assertFalse(habits(self.b, self.tomorrow+80).guidance)
        self.assertNotIn("暂停时", self.b.answer("你有什么变化？"))

    def test_automatic_character_from_own_choices_and_confirmed_shared_listening(self):
        for i in range(3):
            day = self.now + i * 86400
            self.d.archive.song(Song(str(i), "我的歌", "歌手"), day, picked=True)
            self.d.archive.song(Song("x", "一起听的歌", "歌手"), day, together=True)
            self.b.reflect(day+1)
        personal = {r["kind"]: r for r in self.b.rows() if r["kind"] != "skill"}
        self.assertEqual(set(personal), {"feeling", "character"})
        self.assertEqual(len(self.b.origins(personal["feeling"]["id"])), 2)
        self.assertEqual(len(self.b.origins(personal["character"]["id"])), 3)
        self.assertEqual(self.b.plan(["web"], day+5).interest, "节奏型")

    def test_courage_tracks_a_real_retry_and_not_a_tutorial_or_network_failure(self):
        wid = self.b.suggest("变得更勇敢", self.now)
        skill, _ = ready(self.d, self.now+20)
        trial = self.b.run(skill, self.now+30)
        self.assertTrue(self.b.evaluate(trial, False))
        _, second = ready(self.d, self.now+40)
        self.b.reflect(self.now+50)
        self.assertFalse(self.b.personal.moments(wid))
        retry = self.b.run(skill, self.now+60)
        self.b.reflect(self.now+70)
        moment, = self.b.personal.moments(wid)
        self.assertEqual(moment["trial"], retry)
        self.assertIn("再试一次", self.b.answer("你最近有什么变化？"))
        self.d.archive.forget(f"outing:{second}")
        self.assertFalse(self.b.personal.moments(wid))

    def test_migration_preserves_legacy_skills_and_stops_personal_search(self):
        wid, _ = ready(self.d, self.now)
        trial = self.b.run(wid, self.now)
        old = self.b.suggest("变得更勇敢", self.now, "skill")
        self.b.pause(old, True)
        with self.d.db:
            self.d.db.execute("DROP TABLE wish_moments")
            self.d.db.execute("ALTER TABLE wishes DROP COLUMN kind")
        self.d.close()
        self.open()
        self.assertEqual(self.b.get(wid)["kind"], "skill")
        self.assertEqual(self.b.trials(wid)[0]["id"], trial)
        self.assertEqual(self.b.get(old)["kind"], "character")
        self.assertTrue(self.b.get(old)["paused"])
        self.b.pause(old, False)
        self.assertFalse(self.b.plan(["web"], self.tomorrow, ident=old))
        self.assertTrue(self.b.next_practice(self.tomorrow))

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

    def test_practice_reaction_distinguishes_first_pass_and_mastery(self):
        rig = MagicMock()
        ready(self.d, self.now)
        trial = self.b.next_practice(self.now)
        practice_result(rig, self.b, trial)
        rig.expressions.react.assert_called_once_with('aha', None)
        practice_result(rig, self.b, self.b.next_practice(self.tomorrow))
        rig.expressions.react.assert_called_with('mastered', None)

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

    def test_personal_panel_automatic_choice_feedback_pause_and_reword(self):
        self.e.open_wishes()
        ui = self.e.wish_panel
        now = time.time()
        with patch.object(self.e, "start_exploring") as search:
            ui.name.setPlainText("我想更懂爸爸的心情。")
            self.assertIn("仅本机", ui.hint.text())
            ui.suggest.click()
            wid = ui.selected()
            self.assertEqual(self.b.get(wid)["kind"], "feeling")
            self.assertEqual(ui.action.text(), "想一想")
            ui.action.click()
            self.assertEqual(ui.action.text(), "回想一下")
            self.e.diary.archive.routine("company", now+1, "陪伴")
            with patch("pet.growth.panel.time.time", return_value=now+5):
                ui.action.click()
                ui.another.click()
            self.assertEqual(self.b.personal.moments(wid)[0]["feedback"], "change")
            ui.pause.click()
            self.assertTrue(ui.action.isHidden())
            ui.pause.click()
            ui.name.setPlainText("希望你无条件听话")
            ui.suggest.click()
            ui.action.click()
            self.assertEqual(ui.action.text(), "换个说法")
            ui.action.click()
            self.assertEqual(ui.name.toPlainText(), "希望你无条件听话")
            ui.category.setCurrentIndex(ui.category.findData("mind"))
            ui.name.setPlainText("人会怀念过去吗？")
            ui.suggest.click()
            self.assertEqual(self.b.get(ui.selected())["kind"], "mind")
            self.assertEqual(ui.category.currentData(), "auto")
            ui.name.setPlainText(COLOR)
            self.assertIn("公开技能", ui.hint.text())
            ui.suggest.click()
            self.assertEqual(self.b.get(ui.selected())["kind"], "skill")
            self.assertEqual(ui.action.text(), "找一次教程")
            search.assert_not_called()

    def test_private_wish_reply_is_not_sent_on_followup_and_comfort_works_offline(self):
        chat = self.e.family_share
        now = time.time()
        name = "我想更懂爸爸的心情，藏着一个蓝色茶杯"
        self.b.suggest(name, now-3*86400)
        for day in (now-2*86400, now-86400):
            self.e.diary.archive.routine("company", day, "陪伴")
        self.b.reflect(now)
        chat.open()
        with patch.object(chat.chat, "respond") as post:
            chat.send("你最近有什么愿望？", False)
            self.assertIn(name, chat.panel.reply.text())
            post.assert_not_called()
            with patch.object(chat, "chat_agent", return_value=AGENT), patch.object(chat, "read_key", return_value="test"):
                chat.send("聊聊下雨天吧", False)
                context = post.call_args.args[2]
                self.assertTrue(context["growth_habits"])
                self.assertNotIn("蓝色茶杯", str(context))
                self.assertNotIn("你最近有什么愿望", str(context))
                post.call_args.args[4]("好呀", False, None, None)
        chat.panel._start_topic()
        chat.send("今天工作好累", False)
        self.assertIn("爸爸", chat.panel.reply.text())

    def test_coming_back_after_failed_exercise_can_inspire_courage(self):
        now = time.time()
        wid, first = ready(self.e.diary, now-240)
        trial = self.b.run(wid, now-200)
        self.assertTrue(self.b.evaluate(trial, False))
        self.b.reflect(now-180)
        self.assertEqual(len(self.b.rows()), 1)
        ready(self.e.diary, now-120)
        self.b.run(wid, now-100)
        self.b.reflect(now)
        personal, = (r for r in self.b.rows() if r["kind"] == "character")
        self.assertEqual(len(self.b.origins(personal["id"])), 2)
        self.e.diary.archive.forget(f"outing:{first}")
        self.assertFalse(self.b.get(personal["id"]))
        self.assertIsNotNone(self.b.get(wid))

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
