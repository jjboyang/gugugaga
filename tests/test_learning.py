"""Exercise the learning loop offline with invented examples and public-source fixtures."""
import base64
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication

from pet.explore.exploration import AgentConnection, DEEPSEEK_MODEL, DEEPSEEK_SEARCH_ENDPOINT, ExplorationSettings
from pet.explore.exploration_controller import ExplorationController
from pet.explore.exploration_video import TimedText
from pet.life.controller import LifeController
from pet.life.learning import (
    Question, StudyBook, find_lyric, language, lines, parse_translation, read_lyric, subtitle_question,
)
from pet.life.listening import Song
from pet.music.music_history import MusicMemory
from pet.window import PetWindow


NOW = datetime(2026, 12, 18, 14)
DAY = NOW.date().isoformat()
SONG = Song("abc123", "小鱼的午后", "鲸鲸")
VIDEO = "https://www.bilibili.com/video/BVTest001/"
JP = "小さな魚が泳いでいる"
CN = "一条小鱼在游泳"
LINE = Question(JP, "日语", 12000, route="catalog")
KEY = "test-key-not-a-real-credential"


def encoded(content):
    return base64.b64encode(content.encode()).decode()


def answer(text=CN, certain=True):
    return json.dumps({"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"meaning": text, "certain": certain})}}]}).encode()


class EvidenceTests(unittest.TestCase):
    def test_language_is_detected_from_a_line_not_title_or_credits(self):
        for text, lang in [(JP, "日语"), ("이거 좋아요", "韩语"), ("My fish is here", "英语"),
                           ("作詞：ゆき", ""), ("小鱼游呀游", ""), ("Hello", "")]:
            self.assertEqual(language(text), lang)
        self.assertIsNone(subtitle_question([TimedText("transcript", 1, 2, JP)]))

    def test_pair_must_use_same_timestamp_and_song(self):
        with patch("pet.life.learning._catalog") as call:
            data = {"lyric": encoded(f"[00:00.0]作詞：ゆき\n[00:12.50]{JP}"),
                    "trans": encoded(f"[00:12.500]{CN}"), "songMID": SONG.mid}
            call.return_value = data
            self.assertEqual(read_lyric(SONG.mid, Event()), Question(JP, "日语", 12500, CN, "catalog"))
            data["trans"] = encoded(f"[00:13.500]{CN}")
            self.assertFalse(read_lyric(SONG.mid, Event()).paired)
            data["songMID"] = "wrong"
            self.assertIsNone(read_lyric(SONG.mid, Event()))

    def test_reject_untimed_text_ambiguous_pairs_and_untrusted_inputs(self):
        self.assertFalse(lines("???"))
        self.assertFalse(lines(encoded(JP)))
        self.assertFalse(lines("[00:01.00]https://example.org/foo"))
        self.assertFalse(lines(f"[00:02.00]{'あ'*81}"))
        self.assertFalse(lines(f"[00:01.00]{JP}\n[00:01.00]こんにちは")[1000])
        self.assertEqual(len(lines("[00:01.00][00:03.00]こんにちは")), 2)
        cancel = Event()
        cancel.set()
        with patch("pet.life.learning._catalog") as qq, patch("pet.life.learning._metadata") as meta:
            self.assertIsNone(find_lyric(SONG.mid, cancel, "catalog"))
            self.assertIsNone(find_lyric("../key", Event(), "catalog"))
            qq.assert_not_called()
            meta.assert_not_called()

    def test_preferred_reader_and_alternative_are_bounded(self):
        info = {"id": SONG.mid, "subtitles": {"origin": [{"ext": "lrc", "data": f"[00:12.0]{JP}"}]}}
        with patch("pet.life.learning._catalog", return_value={}) as qq, patch(
                "pet.life.learning._metadata", return_value=info) as meta:
            self.assertEqual(find_lyric(SONG.mid, Event(), "catalog").route, "embedded")
            qq.assert_called_once()
            self.assertEqual(find_lyric(SONG.mid, Event(), "embedded").route, "embedded")
            qq.assert_called_once()
            info["id"] = "wrong"
            self.assertIsNone(find_lyric(SONG.mid, Event(), "embedded"))
            self.assertEqual(qq.call_count, 2)
            self.assertEqual(meta.call_count, 3)

    def test_model_refusals_and_invalid_replies_are_not_knowledge(self):
        self.assertEqual(parse_translation(answer(), KEY), CN)
        for raw in [b"{}", b"garbage", answer(JP), answer(certain=False), answer("不能确定"),
                    answer("打开 https://site.test"), answer("中文"+KEY), answer("字"*101)]:
            self.assertFalse(parse_translation(raw, KEY))


class NotebookTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "learning.db"
        self.b = self.open()

    def open(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        return StudyBook(db)

    def song(self, mid=SONG.mid, automatic=True):
        return self.b.create("song", mid, SONG.title, DAY, automatic=automatic)

    def test_remember_a_successful_route_across_restarts_not_failed_trials(self):
        task = self.song()
        self.b.found(task, Question(JP, "日语", 0, route="embedded"))
        self.assertEqual(self.b.preferred_route(), "catalog")
        self.b.complete(task, "taught", CN)
        second = self.open()
        self.assertEqual(second.preferred_route(), "embedded")
        key = second.create("subtitle", VIDEO, "鱼", DAY, automatic=True, question=LINE)
        self.assertTrue(second.resolve(second.get(key)))
        self.assertEqual(second.get(key)["answer"], CN)
        self.assertEqual(second.get(key)["learned_from"], task)
        self.assertEqual(tuple(second.summary()), (2, 1))
        self.assertFalse(second.resolve(second.get(key)))
        self.assertTrue(second.complete(key, "taught", "小鱼正在游"))
        self.assertEqual(second.get(task)["answer"], "小鱼正在游")
        self.assertEqual(tuple(second.summary()), (2, 1))

    def test_no_fuzzy_substitution(self):
        a, b = self.song(), self.song("other2")
        self.b.found(a, LINE)
        self.b.complete(a, "taught", CN)
        self.assertFalse(self.b.found(b, Question(JP+"？", "日语", 0)))
        self.assertFalse(self.b.get(b)["answer"])
        self.assertEqual(tuple(self.b.summary()), (1, 0))

    def test_quota_dedup_stale_claim_and_next_day(self):
        one = self.song()
        self.assertEqual(self.song(), one)
        row = self.b.get(one)
        self.assertTrue(self.b.claim(row, 500, DAY))
        self.assertFalse(self.b.claim(row, 500, DAY))
        self.assertFalse(self.b.pending(530))
        self.assertEqual(self.open().pending(536)[0]["id"], one)
        self.song("second")
        self.song("third3")
        self.assertIsNone(self.song("fourth"))
        self.assertTrue(self.song("fourth", automatic=False))
        self.assertTrue(self.b.create("song", "fifth5", "歌", "2026-12-19", automatic=True))

    def test_daily_model_cap_counts_failures_and_survives_restart(self):
        task = self.song()
        self.b.found(task, LINE)
        for _ in range(3):
            self.assertTrue(self.b.claim(self.b.get(task), 100, DAY, model=True))
            self.b.change(task, "queued")
        again = self.open()
        self.assertFalse(again.claim(again.get(task), 100, DAY, model=True))
        self.assertEqual(again.get(task)["state"], "later")
        self.assertTrue(again.claim(again.get(task), 100, "2026-12-19", model=True))

    def test_only_repeated_personal_choices_change_later_queries(self):
        key = self.song()
        self.b.found(key, LINE)
        picks = [{"mid": SONG.mid, "picked": 2}]
        self.assertFalse(self.b.interests(picks))
        self.b.complete(key, "taught", CN)
        self.assertEqual(self.b.interests(picks), [("日语歌", 2)])
        for n in (0, 1):
            self.assertFalse(self.b.interests([{"mid": SONG.mid, "picked": n}]))


class StudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.window = PetWindow()
        self.music = MusicMemory(self.window, path=root/"music.db")
        self.e = ExplorationController(self.window, MagicMock(), is_active=lambda: True, diary_path=root/"diary.db")
        self.e.timer.stop()
        self.occupied = False
        self.life = self.window.life = LifeController(self.window, self.e, self.music, lambda: self.occupied)
        self.r = self.e.study
        self.b = self.r.book
        self.e.network = Mock()
        self.e.credentials = Mock()
        self.e.credentials.get.return_value = KEY
        self.addCleanup(self.close)

    def close(self):
        self.life.shutdown()
        self.e.shutdown()
        self.music.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def agent(self, background=True):
        self.e.diary.save_connection(AgentConnection("a1", "鲸", "deepseek", DEEPSEEK_SEARCH_ENDPOINT,
                                                   DEEPSEEK_MODEL, "video", True, background, True))

    def question(self, automatic=False, mid=SONG.mid):
        key = self.b.create("song", mid, SONG.title, DAY, automatic=automatic)
        self.b.found(key, LINE)
        return key

    def tick(self):
        self.r.check_at = 0
        self.r.tick(NOW)

    def prepare_model(self):
        self.agent()
        reply = self.e.network.post.return_value
        reply.isFinished.return_value = True
        reply.attribute.return_value = 200
        reply.error.return_value = QNetworkReply.NoError
        reply.bytesAvailable.return_value = len(answer())
        reply.readAll.return_value = answer()
        return reply

    def test_automatic_music_pick_to_lyric_to_local_answer(self):
        self.life.settings.music = True
        self.life.picked = True
        question = Question(JP, "日语", 13000, CN, "catalog")
        with patch("pet.life.study.find_lyric", return_value=question):
            self.life.record_song(SONG, "节奏平稳", "舒缓")
            self.tick()
            self.assertTrue(self.r.active)
            until = time.monotonic()+2
            while self.r.active and time.monotonic()<until:
                time.sleep(.005)
                self.tick()
        self.assertEqual(self.b.song(SONG.mid)["answer"], CN)
        self.e.network.post.assert_not_called()

    def test_no_permission_no_music_activity_no_assumed_interest(self):
        self.life.picked = True
        self.life.record_song(SONG, "节奏平稳", "舒缓")
        self.assertFalse(self.b.items())
        self.life.settings.music = True
        self.life.picked = False
        self.life.record_song(SONG, "节奏平稳", "舒缓")
        self.assertFalse(self.b.items())
        self.r.configure(automatic=False)
        self.life.picked = True
        self.life.record_song(SONG, "节奏平稳", "舒缓")
        self.assertFalse(self.b.items())

    def test_single_authorization_is_one_shot_and_only_contains_public_line(self):
        key = self.question()
        reply = self.prepare_model()
        self.tick()
        self.assertEqual(self.b.get(key)["state"], "permission")
        self.e.network.post.assert_not_called()
        self.r.action(key, True)
        self.tick()
        self.assertTrue(self.r.active)
        body = json.loads(self.e.network.post.call_args.args[1])
        self.assertEqual(json.loads(body["messages"][1]["content"]), {"language": "日语", "line": JP})
        self.assertNotIn(SONG.mid, str(body))
        self.tick()
        self.assertEqual(self.b.get(key)["answer"], CN)
        self.assertFalse(self.r.cloud)
        reply.deleteLater.assert_called_once()
        other = self.b.create("song", "other1", "另一首", DAY, automatic=False,
                              question=Question("おなかすいた", "日语", 100))
        self.tick()
        self.assertEqual(self.b.get(other)["state"], "permission")
        self.e.network.post.assert_called_once()

    def test_revocation_while_in_flight_and_expired_answers(self):
        key = self.question()
        reply = self.prepare_model()
        self.r.configure(cloud=True)
        self.tick()
        work = self.r.active
        self.r.configure(cloud=False)
        self.tick()
        reply.abort.assert_called_once()
        self.assertTrue(work.cancel.is_set())
        self.assertEqual(self.b.get(key)["state"], "permission")
        self.assertFalse(self.b.get(key)["answer"])
        self.assertEqual(tuple(self.b.summary()), (0, 0))

    def test_background_agent_permission_never_inherited_from_foreground(self):
        self.life.settings.music = True
        self.agent(background=False)
        self.r.configure(cloud=True)
        key = self.question(automatic=True)
        self.tick()
        self.assertEqual(self.b.get(key)["state"], "connection")
        self.e.network.post.assert_not_called()
        self.agent()
        self.tick()
        self.assertTrue(self.r.active)
        self.e.diary.remove_connection("a1")
        self.tick()
        self.assertEqual(self.b.get(key)["state"], "connection")
        self.assertFalse(self.b.get(key)["answer"])

    def test_stopping_switching_or_working_cannot_commit_late_results(self):
        self.prepare_model()
        self.r.configure(cloud=True)
        key = self.question()
        for cancel in ("stop", "switch", "work"):
            self.r.action(key, True)
            self.tick()
            work = self.r.active
            if cancel == "stop":
                self.window.activity_stop_requested.emit()
            elif cancel == "switch":
                self.window.character_switch_requested.emit()
            else:
                self.occupied = True
            self.tick()
            self.occupied = False
            self.assertTrue(work.cancel.is_set())
            self.assertEqual(self.b.get(key)["state"], "paused")
            self.assertFalse(self.b.get(key)["answer"])

    def test_help_without_network_and_correcting_from_chat(self):
        self.life.journal.heard(SONG, "节奏平稳", "舒缓", True)
        self.life.open_panel()
        self.life.panel.select(1)
        self.life.panel.study.click()
        key = self.b.song(SONG.mid)["id"]
        self.b.found(key, LINE)
        self.tick()
        panel = self.e.capability_panel
        self.assertIn("仅这句", panel.action.text())
        panel.chat.click()
        self.assertEqual(self.e.family_share.panel.help_item, ("study", key))
        for text in ("意思是小鱼在游", "应该是一条小鱼在游泳"):
            self.assertTrue(self.e.family_share.send(text, False))
            self.e.family_share._start_reply()
            self.app.processEvents()
        self.assertEqual(self.b.get(key)["answer"], CN)
        self.assertIn(CN, self.life.panel.note.text())
        self.assertEqual(tuple(self.b.summary()), (1, 0))
        self.e.network.post.assert_not_called()

    def test_one_shared_invitation_budget_and_dismissal(self):
        self.life.settings.music = True
        self.question(automatic=True)
        self.tick()
        self.assertTrue(self.r.invite(DAY, 3, 5000))
        self.e._cancel_invitation()
        self.assertFalse(self.r.invite(DAY, 3, 5000))
        self.assertFalse(self.r.cloud)
        self.assertTrue(self.e.diary.reserve_invitation(DAY, 3))
        self.assertTrue(self.e.diary.reserve_invitation(DAY, 3))
        self.assertFalse(self.e.diary.reserve_invitation(DAY, 3))

    def test_song_to_real_subtitle_path_requires_same_video_and_current_permission(self):
        key = self.question()
        self.r.help(key, "意思是"+CN)
        out = SimpleNamespace(automatic=True, page_url=VIDEO, timed_text=[TimedText("subtitle", 500, 1200, JP)])
        discovery = SimpleNamespace(url=VIDEO+"?p=2", title="鱼缸")
        self.r.from_video(out, discovery)
        self.assertEqual(len(self.b.items()), 1)
        discovery.url = VIDEO
        self.e.diary.save_settings(ExplorationSettings(automatic=True))
        self.r.from_video(out, discovery)
        self.tick()
        self.assertEqual(tuple(self.b.summary()), (2, 1))
        self.e.network.post.assert_not_called()

    def test_missing_decoder_requests_approval_and_needs_real_pcm_after_install(self):
        from pet.explore.exploration_video import DecoderMissing
        from test_melody import phrase_sample

        def drain():
            end = time.monotonic()+2
            while self.life.busy and time.monotonic()<end:
                self.life.poll()
                time.sleep(.005)
            self.assertFalse(self.life.busy)

        with patch("pet.life.listening.read_music_sample", side_effect=DecoderMissing("缺少 FFmpeg")), patch(
                "pet.explore.exploration_controller.shutil.which", return_value=None), patch(
                "pet.explore.exploration_controller.ffmpeg_install_command", return_value=["brew", "install", "ffmpeg"]), patch(
                "pet.explore.exploration_controller.subprocess.Popen") as launch:
            self.life.start(SONG)
            drain()
            self.assertFalse(self.life.journal.songs())
            self.assertEqual(self.e.decoder.get()["state"], "install")
            self.e.open_capabilities(selected=("decoder", 1))
            panel = self.e.capability_panel
            panel.skip.click()
            self.assertEqual(self.e.decoder.get()["state"], "paused")
            panel.action.click()
            launch.assert_not_called()
            panel.action.click()
            self.e.choose_decoder_action(True)
            launch.assert_called_once()
            launch.return_value.poll.return_value = 0
            self.e._check_ffmpeg_install()
            self.assertFalse(self.e.decoder.get()["successes"])
        self.assertEqual(self.e.decoder.card(True)[1], "validate")
        with patch("pet.life.listening.read_music_sample", return_value=phrase_sample()):
            self.life.start(SONG)
            drain()
        self.assertEqual(self.e.decoder.get()["successes"], 1)
        self.assertEqual(self.e.decoder.get()["state"], "done")

    def test_unavailable_music_is_not_an_install_request(self):
        from pet.explore.exploration_video import MusicUnavailable
        with patch("pet.life.listening.read_music_sample", side_effect=MusicUnavailable("未取得公开音频")):
            self.life.start(SONG)
            end = time.monotonic()+2
            while self.life.busy and time.monotonic()<end:
                self.life.poll()
                time.sleep(.005)
        self.assertFalse(self.e.decoder.get())
        self.assertFalse(self.b.items())

    def test_background_permission_and_cloud_permission_are_separate(self):
        self.life.settings.music = True
        self.e.diary.growth.set_transcription_allowed(True)
        self.prepare_model()
        key = self.question(automatic=True)
        self.tick()
        self.assertEqual(self.b.get(key)["state"], "permission")
        self.r.configure(automatic=False)
        self.r.configure(cloud=True)
        self.tick()
        self.e.network.post.assert_not_called()

    def test_failure_does_not_auto_retry_or_count_an_answer(self):
        reply = self.prepare_model()
        reply.readAll.return_value = answer(certain=False)
        key = self.question()
        self.r.configure(cloud=True)
        for _ in range(5):
            self.tick()
        self.e.network.post.assert_called_once()
        self.assertEqual(self.b.get(key)["state"], "failed")
        self.assertEqual(tuple(self.b.summary()), (0, 0))
        self.r.action(key, True)
        reply.readAll.return_value = answer()
        self.tick()
        self.tick()
        self.assertEqual(tuple(self.b.summary()), (1, 0))

    def test_when_consent_changes_in_database_inflight_answer_is_ignored(self):
        from pet.life.learning import TRANSLATION
        reply = self.prepare_model()
        self.r.configure(cloud=True)
        key = self.question()
        self.tick()
        with self.b.db:
            self.r.growth.set_allowed(TRANSLATION, False)
        self.tick()
        reply.abort.assert_called_once()
        self.assertFalse(self.b.get(key)["answer"])
        self.assertEqual(self.b.get(key)["state"], "permission")

    def test_interest_is_used_during_next_pick_without_user_history_or_sharing_an_artist(self):
        key = self.question()
        self.r.help(key, "意思是"+CN)
        for _ in range(2):
            self.life.journal.heard(SONG, "片段", "舒缓", True)
        with patch("pet.life.controller.pick_query", return_value="配乐") as pick, patch.object(self.life, "run_job"):
            self.life.start()
            self.assertEqual(pick.call_args.args[1], [("日语歌", 2)])
            self.r.configure(automatic=False)
            self.life.start()
            self.assertFalse(pick.call_args.args[1])
