"""Phase six. All fixtures, chats and playback are local and synthetic."""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch
import os
import sqlite3
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox
from pet.explore.exploration import AgentConnection, Activity, Discovery, ExplorationDiary
from pet.explore.exploration_controller import ExplorationController
from pet.family.family_recall import recall_query
from pet.family.family_share_memory import SharedMessage
from pet.life.controller import LifeController
from pet.life.learning import Question, StudyBook
from pet.life.listening import Song
from pet.life.planner import Journal
from pet.memory.recall import describe, strength
from pet.music.music_history import MusicMemory
from pet.window import PetWindow

SONG = Song("abcdef", "Butter-Fly", "测试歌手")
PAST = "我小时候很喜欢看《数码宝贝》"
OBS = "字幕提到《Butter-Fly》是《数码宝贝》的主题曲。"


class RecallTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.open()
        self.now = time.time()

    def open(self):
        self.d = ExplorationDiary(self.path)
        self.f = self.d.family_shares
        self.m = self.d.archive
        self.book = StudyBook(self.d.db, self.m)
        self.m.prepare()

    def tearDown(self):
        self.d.close()

    def chat(self, text, days=10, enabled=True):
        return self.f.save(SharedMessage(text, topic=text), enabled, self.now - days * 86400)

    def outing(self, detail=OBS, title="动画音乐访谈", days=90, evidence="subtitle"):
        moment = datetime.now() - timedelta(days=days)
        agent = AgentConnection("web", "Web", "http", "http://127.0.0.1/test", "model", "web", True, True, False)
        ident = self.d.reserve(agent, Activity(title, "web", title), moment.timestamp(),
                               moment.date().isoformat(), 30)
        self.d.finish(ident, Discovery(title, f"https://example.org/item/{ident}", evidence, detail, "有趣。"),
                      video_agent=True)
        return f"outing:{ident}"

    def ask(self, text):
        return self.m.answer(text, "", recall_query(text))

    def test_old_work_found_but_not_in_recent_or_metadata(self):
        self.outing()
        self.outing("标题写着月光石", "月光石", evidence="metadata")
        self.assertFalse(self.m.search("月光石"))
        self.assertTrue(self.d.chat_experience("你看过数码宝贝的视频吗？")["episodes"])
        self.assertFalse(self.d.chat_experience("你最近看过数码宝贝的视频吗？")["episodes"])
        self.assertIn("字幕", self.ask("还记得你看过的数码宝贝吗？"))

    def test_concepts_find_different_words_but_never_establish_a_relationship(self):
        self.chat("爸爸想去海边看夕阳。")
        self.assertIn("夕阳", self.ask("还记得我说过的沙滩落日吗？"))
        ref = self.m.song(Song("another", "沙滩落日", "某人"), self.now, picked=True)
        self.assertFalse(self.m.connection(ref))
        self.assertFalse(self.ask("之前说过北极熊"))

    def test_learned_aliases_are_retrieval_hints_only(self):
        self.outing("这部片子里有海浪和落日。", title="海岛日记")
        self.assertFalse(self.m.search("小岛故事", kind="outing"))
        share = self.chat("《海岛日记》也叫《小岛故事》", enabled=False)
        self.assertEqual(self.m.search("小岛故事", kind="outing")[0]["title"], "海岛日记")
        self.assertFalse(self.f.topics())
        self.m.forget(f"chat:{share}:0")
        self.assertFalse(self.m.search("小岛故事", kind="outing"))

    def test_first_joint_song_and_private_preferences(self):
        self.m.song(SONG, self.now - 2000, together=True)
        self.m.song(Song("abc999", "新歌", "鲸鲸"), self.now, together=True)
        self.assertIn("Butter-Fly", self.ask("我们第一次一起听的是什么歌？"))
        share = self.chat("我喜欢听摇滚", enabled=False)
        self.m.pin(f"chat:{share}:0", True)
        for i in range(26):
            self.chat(f"第{i}朵浪花")
        self.assertNotIn("摇滚", str(self.f.topics()))
        self.f.set_use(share, True)
        self.assertIn("摇滚", [r[0] for r in self.f.topics()])
        self.f.append_turn(share, "我现在不喜欢听摇滚了")
        self.assertNotIn("摇滚", [r[0] for r in self.f.topics()])

    def test_sources_consent_and_revalidation(self):
        share = self.chat(PAST, days=120)
        ref = self.m.song(SONG, self.now, picked=True)
        self.assertFalse(self.m.connection(ref))
        self.outing("我不确定《Butter-Fly》是《数码宝贝》的主题曲。")
        self.assertFalse(self.m.connection(ref))
        self.outing()
        ticket = self.m.invitation(date.today().isoformat(), self.now)
        self.assertEqual(ticket[0], ref)
        answer = self.m.accept(ticket)
        self.assertIn("数码宝贝", answer)
        self.assertIn("Butter-Fly", answer)
        self.assertNotIn("一起听", answer)
        self.f.set_use(share, False)
        self.assertFalse(self.m.accept(ticket))
        self.f.set_use(share, True)
        self.m.enable(False)
        self.assertFalse(self.m.accept(ticket))
        self.m.enable(True)
        self.chat("我现在不喜欢《数码宝贝》了", days=0)
        self.assertFalse(self.m.accept(ticket))

    def test_pref_changes_retain_the_past_and_stop_old_suggestions(self):
        self.chat("我喜欢听摇滚", days=180)
        self.chat("我现在不喜欢听摇滚了")
        self.chat("我现在喜欢听轻音乐", days=1)
        self.assertIn("不喜欢", self.ask("我现在还喜欢摇滚吗？"))
        self.assertIn("后来", self.ask("我以前喜欢摇滚吗？"))
        self.assertIn("轻音乐", self.ask("我现在喜欢什么？"))
        self.assertFalse(any("摇滚" in w[0] for w in self.f.topics()))
        self.assertFalse(self.ask("我喜欢《小鱼》吗？"))

    def test_unknown_names_do_not_hit_similar_known_works(self):
        self.m.song(SONG, self.now, together=True)
        self.assertIn("Butter-Fly", self.ask("我们一起听过什么歌？"))
        self.assertFalse(self.ask("还记得我们一起听过《北极熊》吗？"))
        self.assertFalse(self.ask("还记得我们一起听过北极熊吗？"))
        self.assertFalse(self.ask("昨天我们一起听过什么歌？"))

    def test_actual_event_distinct_from_preview_and_same_title(self):
        self.m.song(SONG, self.now, picked=True)
        self.assertFalse(self.ask("我们一起听过什么歌？"))
        self.m.song(SONG, self.now, together=True)
        other = self.m.song(Song("xyz", SONG.title, "另一个人"), self.now+60, picked=True)
        self.assertIsNone(self.m.connection(other))
        replay = self.m.song(SONG, self.now+120, picked=True)
        self.assertIn("一起", self.m.connection(replay)[2])

    def test_time_and_reinforcement(self):
        ref = self.outing(days=180)
        row = self.m.get(ref)
        self.assertGreater(strength(row, row["stamp"]), strength(row, self.now))
        self.m.reinforce(ref, self.now)
        self.m.reinforce(ref, self.now+5)
        self.assertEqual(self.m.get(ref)["recalled"], 1)
        self.assertGreater(strength(self.m.get(ref), self.now), strength(row, self.now))
        self.m.pin(ref, True)
        self.assertEqual(self.m.important()[0]["ref"], ref)

    def test_original_and_reused_learning_correction_is_atomic(self):
        q = Question("小さな魚が泳いでいる", "日语", 12000, route="catalog")
        ids = [self.book.create("song", mid, title, date.today().isoformat(), automatic=True, question=q)
               for mid, title in [(SONG.mid, SONG.title), ("another", "小鱼")]]
        self.assertFalse(self.m.search("小鱼"))
        self.book.complete(ids[0], "paired", "鲸鱼游过来了")
        self.book.resolve(self.book.get(ids[1]))
        self.assertEqual(len(self.m.search("鲸鱼")), 2)
        self.book.complete(ids[0], "taught", "小鱼在游泳")
        self.assertFalse(self.m.search("鲸鱼"))
        self.assertIn("小鱼在游泳", self.ask("你学过什么日语？"))
        self.m.song(SONG, self.now, together=True)
        self.assertLess(self.m.study_priority(self.book.get(ids[0])), self.m.study_priority(self.book.get(ids[1])))

    def test_forgetting_survives_restart_and_both_backfills(self):
        first = self.chat("我喜欢看《小企鹅日记》")
        second = self.outing()
        self.m.forget(f"chat:{first}:0")
        self.m.forget(second)
        with self.d.db:
            self.d.db.execute("DELETE FROM memory_cursor")
            self.d.db.execute("UPDATE family_recall_progress SET done_through=0, legacy_last=10")
        self.d.close()
        self.open()
        while not self.m.step(1):
            pass
        self.f.recall.backfill()
        self.assertFalse(self.f.recall.search(recall_query("还记得小企鹅日记吗"), 0))
        self.assertFalse(self.d.chat_experience("你看过数码宝贝的视频吗？")["episodes"])
        self.assertFalse(self.m.search("小企鹅"))
        self.assertFalse(self.f.candidates())
        self.assertEqual(len(self.d.recent()), 1)

    def test_existing_db_migration_uses_bounded_pages_and_keeps_unknown_date(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        j = Journal(conn, self.now)
        j.heard(SONG, "选歌", "", True)
        j.shared(SONG.mid)
        for i in range(3):
            self.chat(f"第{i}个晚上吹海风。")
        with self.d.db:
            self.d.db.execute("DELETE FROM memory_cursor")
            self.d.db.execute("DELETE FROM memories")
            self.d.db.execute("DELETE FROM memory_vectors")
        self.m.prepare(conn)
        self.assertFalse(self.m.step(1))
        self.assertEqual(len(self.m.search("")), 1)
        self.d.close()
        self.open()
        self.m.prepare(conn)
        while not self.m.step(1):
            pass
        self.assertEqual(len(self.m.search("")), 5)
        self.assertIn("日期没记下来", describe(self.m.search("", kind="together")[0]))
        self.assertFalse(self.ask("今天我们一起听过什么歌？"))

    def test_only_meaningful_daily_events_survive_the_short_status_feed(self):
        self.m.routine("failed", self.now, "错误")
        self.m.routine("company", self.now, "在旁边陪你")
        self.m.routine("company", self.now, "在旁边陪你")
        self.assertEqual(len(self.m.search("", kind="daily")), 1)


class MemoryIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.w = PetWindow()
        self.music = MusicMemory(self.w, path=root / "music.sqlite3")
        self.e = ExplorationController(self.w, MagicMock(), is_active=lambda: True, diary_path=root / "diary.sqlite3")
        self.c = LifeController(self.w, self.e, self.music, lambda: False)
        self.w.life = self.c
        self.addCleanup(self.w.close)
        self.addCleanup(self.music.shutdown)
        self.addCleanup(self.e.shutdown)
        self.addCleanup(self.c.shutdown)

    def test_active_share_permission_revoked_between_invite_and_click(self):
        archive = self.c.archive
        share = self.e.diary.family_shares.save(SharedMessage("我喜欢《Butter-Fly》"), True, time.time()-1000)
        archive.song(SONG, time.time()-10, picked=True)
        day = date.today().isoformat()
        with patch.object(self.w, "ask_to_share_exploration", return_value=MagicMock()) as ask, \
                patch.object(self.w, "share_exploration_note") as show:
            self.assertTrue(self.e._invite_memory(day))
            self.assertFalse(self.e._invite_memory(day))
            self.e.diary.family_shares.set_use(share, False)
            ask.call_args.args[0]()
            show.assert_not_called()
        self.assertTrue(self.e.diary.reserve_invitation(day, 3))
        self.assertTrue(self.e.diary.reserve_invitation(day, 3))
        self.assertFalse(self.e.diary.reserve_invitation(day, 3))

    def test_same_day_video_notes_share_a_card_but_can_be_read_pinned_and_forgotten_separately(self):
        diary = self.e.diary
        agent = AgentConnection("web", "Web", "http", "http://127.0.0.1/test", "model", "web", True, True, False)
        start = datetime.now().replace(hour=10, minute=0, second=0)
        url = "https://www.bilibili.com/video/BV1TestFish/"
        for offset, link, kind in [(-1440, url, "subtitle"), (-2, url + "?p=2", "subtitle"),
                                   (-1, url.replace("Test", "Other"), "subtitle"),
                                   (0, url, "audio_transcript"), (1, url + "?t=60", "video_frame"),
                                   (2, url + "?spm_id_from=test", "audio_transcript")]:
            when = start + timedelta(minutes=offset)
            oid = diary.reserve(agent, Activity("看海", "web", "海鸟"), when.timestamp(),
                                when.date().isoformat(), 30)
            diary.finish(oid, Discovery("同一个标题", link, kind, f"第 {offset} 次看海。", "有意思。"))
        self.c.open_panel()
        self.c.panel.select(3)
        ui = self.c.panel.memories
        ui.filter.setCurrentIndex(ui.filter.findData("outing"))
        self.assertEqual(ui.list.count(), 4)
        self.assertEqual(len(ui._refs()), 3)
        self.assertIn("第 2 次", ui.detail.text())
        self.assertIn("10:02  ·  音频转写", ui.detail.text())
        ui.next_note.click()
        self.assertIn("第 1 次", ui.detail.text())
        self.assertIn("10:01  ·  画面", ui.detail.text())
        selected = ui.selected()["ref"]
        ui.pin.click()
        self.assertEqual(ui.selected()["ref"], selected)
        self.assertTrue(ui.selected()["pinned"])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            ui.remove.click()
        self.assertEqual(len(ui._refs()), 2)
        self.assertIsNone(diary.archive.get(selected))
        self.assertEqual(len(diary.recent()), 6)
        ui.next_note.click()
        self.assertIn("第 0 次", ui.detail.text())

    def test_offline_chat_and_controls(self):
        self.c.archive.song(SONG, time.time(), together=True)
        self.e.family_share.open()
        chat = self.e.family_share
        chat.panel._start_topic()
        chat.send("我们一起听过什么歌？", False)
        self.assertIn("Butter-Fly", chat.panel.reply.text())
        self.c.open_panel()
        self.c.panel.select(3)
        ui = self.c.panel.memories
        ui.query.setText("Butter-Fly")
        ui.refresh()
        self.assertEqual(ui.list.count(), 1)
        ui.pin.click()
        self.assertTrue(ui.selected()["pinned"])
        ui.enabled.click()
        self.assertFalse(self.c.archive.enabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            ui.remove.click()
        self.assertEqual(ui.list.count(), 0)

    def test_local_answer_not_in_next_model_request_or_clues(self):
        chat = self.e.family_share
        chat.open()
        chat.panel._start_topic()
        self.c.archive.song(SONG, time.time(), together=True)
        chat.send("我们一起听过什么歌？", True)
        self.assertFalse(chat.memory.topics())
        self.assertIn(SONG.title, chat.panel.reply.text())
        with patch.object(chat, "chat_agent", return_value=MagicMock()), patch.object(
                chat, "read_key", return_value="placeholder"), patch.object(chat.chat, "respond") as respond:
            chat.send("今天想吃米饭", False)
            context = respond.call_args.args[2]
            self.assertEqual(context["latest_message"], "今天想吃米饭")
            self.assertNotIn(SONG.title, str(context))
            self.assertNotIn("一起听", str(context))
            chat.replying = None

    def test_chat_forget_shows_selection_without_recording_a_new_clue(self):
        chat = self.e.family_share
        chat.open()
        chat.panel._start_topic()
        self.c.archive.song(SONG, time.time(), together=True)
        chat.send("请忘记《Butter-Fly》", True)
        self.assertEqual(self.c.panel.stack.currentIndex(), 3)
        self.assertEqual(self.c.panel.memories.list.count(), 1)
        self.assertFalse(chat.memory.topics())

    def test_personal_history_is_queried_locally_with_live_consent(self):
        from pet.music.music_sources import PlayingTrack
        history = self.music.history
        history.set_enabled(True)
        history.add_listen(PlayingTrack("只在用户歌单", "歌手", "spotify"),
                           date.today().isoformat(), 180, time.time())
        archive = self.c.archive
        self.assertIn("只在用户歌单", archive.answer("我今天听了什么歌？", ""))
        self.assertFalse(archive.answer("我们今天一起听了什么歌？", ""))
        self.assertFalse(archive.search("只在用户歌单"))
        history.set_enabled(False)
        self.assertNotIn("只在用户歌单", archive.answer("我今天听了什么歌？", ""))

    def test_statement_about_remembering_is_not_a_recall_question(self):
        chat = self.e.diary.family_shares
        chat.save(SharedMessage("我小时候看过《数码宝贝》，记得夕阳落到海边的时候。"), False, time.time())
        self.assertIn("数码宝贝", self.c.archive.search("沙滩落日")[0]["detail"])
