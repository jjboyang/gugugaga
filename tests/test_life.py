"""Offline life, consent, desktop and real decoded PCM tests."""
from datetime import datetime
from pathlib import Path
from random import Random
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from PySide6.QtMultimedia import QAudio

from pet.diagnostics import diagnostics
from pet.explore.exploration import ExplorationSettings
from pet.explore.exploration_controller import ExplorationController
from pet.explore.exploration_video import MusicUnavailable
from pet.family.qq_music import search_songs
from pet.life import desktop
from pet.life.controller import LifeController
from pet.life.listening import Listen, Song, listen, pick_query
from pet.life.planner import Journal, Mood
from pet.music.music_history import MusicMemory, Observation
from pet.music.music_sources import PlayingTrack
from pet.window import PetWindow
from test_melody import phrase_sample, wave_data


SONG = Song("ABc123", "唱给你", "小鱼")
TRACK = PlayingTrack(SONG.title, SONG.artist, "QQMusic.exe")
OTHER = PlayingTrack("我正在听的歌", "小鱼", "QQMusic.exe")


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.j = Journal(self.db, 0)

    def test_needs_choose_distinct_actions_without_obligation(self):
        allowed = ["music", "explore", "company", "share"]
        for mood, action in [(Mood(energy=5), "rest"), (Mood(curiosity=100), "explore"),
                             (Mood(0, 100, 60, 0, 0, 0), "music"), (Mood(0, 0, 80, 0, 100, 0), "company"),
                             (Mood(sharing=100, attachment=90), "share"),
                             (Mood(0, 0, 90, 0, 0, 100), "quiet")]:
            self.assertEqual(mood.decide(allowed, "", Random(5)), action)
        self.assertNotIn(Mood().decide([], "", Random(0)), allowed)

    def test_restart_and_clock_changes(self):
        self.j.settings.mode = "free"
        self.j.mood.feedback("explore")
        self.j.due = 4321
        self.j.save("保存")
        again = Journal(self.db, 60)
        self.assertEqual(again.settings.mode, "free")
        self.assertEqual(again.due, 4321)
        self.assertLess(again.mood.curiosity, Mood().curiosity)
        self.assertGreater(again.mood.sharing, Mood().sharing)
        again.advance(86400)
        again.advance(-1)
        self.assertTrue(all(0 <= v <= 100 for v in vars(again.mood).values()))

    def test_budget_is_reserved_before_work_and_survives_restart(self):
        self.assertFalse(self.j.reserve_music("day", 0))
        self.j.settings.music = True
        for i in range(6):
            self.assertTrue(self.j.reserve_music("day", i * 1800))
            self.assertFalse(self.j.reserve_music("day", i * 1800 + 1))
        new = Journal(self.db, 12000)
        self.assertFalse(new.reserve_music("day", 12000))
        self.assertTrue(new.reserve_music("tomorrow", 12000))

    def test_user_replay_does_not_manufacture_a_preference(self):
        self.j.heard(SONG, "唱得快", "紧凑", True)
        self.j.heard(SONG, "只有播放确认", "", False)
        row, = self.j.songs()
        self.assertEqual((row["picked"], row["shared"], row["listens"], row["note"]), (1, 0, 2, "唱得快"))
        self.assertEqual(pick_query([row], [], Random(1)), SONG)

    def test_local_timeline_is_bounded(self):
        for i in range(50):
            self.j.save(str(i))
        self.assertEqual([r[1] for r in self.j.log()], list(map(str, reversed(range(10, 50)))))


class MusicTests(unittest.TestCase):
    def test_filter_catalog_data(self):
        good = {"title": SONG.title, "singer": [{"name": SONG.artist}], "mid": SONG.mid}
        items = [good, good, dict(good, mid="12345"), dict(good, title="a\nb"), 3, dict(good, mid="../foo")]
        with patch("pet.family.qq_music._catalog", return_value={"body": {"song": {"list": items}}}):
            self.assertEqual(search_songs("小鱼", Event()), [(SONG.mid, SONG.title, SONG.artist)])

    def test_actual_samples_and_silent_audio(self):
        with patch("pet.life.listening.read_music_sample", return_value=phrase_sample()) as sample:
            result = listen(SONG, set(), set(), Event())
            self.assertTrue(result.shape)
            self.assertIn("先扬起来", result.note)
            self.assertIn("舍不得", result.note)
            sample.return_value.wav = wave_data(np.zeros(64000))
            with self.assertRaises(MusicUnavailable):
                listen(SONG, set(), set(), Event())

    def test_retry_and_skip(self):
        songs = [(m, m, SONG.artist) for m in ("First1", "Next22", "Last33", "Extra4")]
        with patch("pet.life.listening.search_songs", return_value=songs), patch(
                "pet.life.listening.read_music_sample", side_effect=[MusicUnavailable("无音频"), phrase_sample()]) as get:
            result = listen("一首歌", set(), set(), Event(), exclude="First1")
            self.assertEqual(result.song.mid, "Last33")
            self.assertEqual(get.call_count, 2)

    def test_no_audio_no_history_candidate_unless_client_allowed(self):
        with patch("pet.life.listening.read_music_sample", side_effect=MusicUnavailable("无法播放")):
            with self.assertRaises(MusicUnavailable):
                listen(SONG, set(), set(), Event())
            self.assertFalse(listen(SONG, set(), set(), Event(), client=True).wav)


class DesktopTests(unittest.TestCase):
    def test_unknown_idle_and_rapid_takeover(self):
        with patch.object(desktop, "idle_seconds", side_effect=[None, 299, 300, .2]):
            self.assertEqual([desktop.away() for _ in range(4)], [False, False, True, False])

    def test_no_control_when_busy_unknown_or_not_away(self):
        with patch.object(desktop, "control") as control, patch.object(
                desktop, "sessions", side_effect=[None, [OTHER], [TRACK]]), patch.object(desktop, "away", return_value=False):
            for free in (False, False, False, True):
                self.assertTrue(desktop.operate(SONG, Event(), free, Mock(), Event()))
            control.assert_not_called()

    def test_must_match_song_artist_and_app(self):
        self.assertTrue(desktop.matches(SONG, TRACK))
        for track in (OTHER, PlayingTrack(SONG.title, "别人", TRACK.player),
                      PlayingTrack(SONG.title, SONG.artist, "browser")):
            self.assertFalse(desktop.matches(SONG, track))
            with patch.object(desktop, "sessions", return_value=[track]), patch.object(desktop, "control") as control:
                self.assertFalse(desktop.pause_owned(SONG))
                control.assert_not_called()

    def test_open_search_retry_confirm(self):
        sent = Event()
        cancel = Mock()
        cancel.is_set.return_value = cancel.wait.return_value = False
        with patch.object(desktop, "sessions", side_effect=[[], [], [], [], [], [TRACK]]), patch.object(
                desktop, "control", side_effect=["absent", "ready", "sent", "waiting", "sent"]) as control, patch.object(
                desktop, "launch", return_value=True) as launch:
            self.assertEqual(desktop.operate(SONG, cancel, False, Mock(), sent), "")
            launch.assert_called_once()
            self.assertTrue(sent.is_set())
            self.assertEqual([x.args[0] for x in control.call_args_list], ["probe", "probe", "search", "play", "play"])

    def test_song_started_by_user_during_search(self):
        cancel = Mock()
        cancel.is_set.return_value = cancel.wait.return_value = False
        sent = Event()
        with patch.object(desktop, "sessions", side_effect=[[], [], [OTHER]]), patch.object(
                desktop, "control", side_effect=["ready", "sent"]) as control:
            self.assertTrue(desktop.operate(SONG, cancel, False, Mock(), sent))
            self.assertEqual(control.call_count, 2)
            self.assertFalse(sent.is_set())


class LifeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.window = PetWindow()
        self.music = MusicMemory(self.window, path=root / "m.db")
        self.e = ExplorationController(self.window, MagicMock(), is_active=lambda: True, diary_path=root / "d.db")
        self.e.timer.stop()
        self.busy = False
        self.c = self.window.life = LifeController(self.window, self.e, self.music, lambda: self.busy)
        self.j = self.c.journal
        self.addCleanup(self.close)

    def close(self):
        self.c.shutdown()
        self.e.shutdown()
        self.music.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def drain(self):
        until = time.monotonic() + 2
        while self.c.busy and time.monotonic() < until:
            time.sleep(.005)
            self.c.poll()
        self.assertFalse(self.c.busy)

    def test_menu_and_permissions(self):
        self.window.contextMenuEvent(None)
        menu = self.app.activePopupWidget()
        next(b for b in menu.findChildren(QPushButton) if b.text() == "鲸鲸的日常").click()
        panel = self.c.panel
        self.assertTrue(panel.isVisible())
        self.assertFalse(self.c.settings.sound or self.c.settings.client or self.c.settings.music)
        panel.select(2)
        panel.mode.setCurrentIndex(2)
        panel.toggles["sound"].click()
        self.assertTrue(self.c.settings.sound)
        self.assertEqual(self.c.settings.mode, "together")
        self.window.character_switch_requested.emit()
        self.assertFalse(panel.isVisible())

    def test_real_background_thread_and_evidence(self):
        with patch("pet.life.listening.read_music_sample", return_value=phrase_sample()), patch.object(
                desktop, "operate") as operate:
            self.c.start(SONG)
            self.drain()
            self.assertEqual(len(self.j.songs()), 1)
            self.assertEqual(self.j.songs()[0]["shared"], 0)
            self.assertEqual(len(self.music.history.days()), 0)
            operate.assert_not_called()

    def test_cancelled_late_reply_is_ignored(self):
        token = self.c.job = Event()
        self.c.stop()
        self.c.inbox.put((token, "listen", Listen(SONG, "late", "", b"x")))
        self.c.poll()
        self.assertTrue(token.is_set())
        self.assertFalse(self.j.songs())

    def test_idle_handoff_stops_the_work(self):
        self.c.settings.mode = "free"
        self.c.foreground = True
        self.c.deadline = time.monotonic() + 5
        cancel = self.c.job = Event()
        with patch.object(desktop, "away", return_value=False):
            self.c.poll()
        self.assertTrue(cancel.is_set())
        self.assertFalse(self.c.busy)

    def test_browser_visibility(self):
        self.assertFalse(self.c.browsing(False))
        self.c.settings.mode = "together"
        self.assertFalse(self.c.browsing(True))
        self.assertTrue(self.c.browsing(False))
        self.c.explored(None, "取消")
        self.c.settings.mode = "free"
        with patch.object(desktop, "away", side_effect=[False, True]):
            self.assertFalse(self.c.browsing(True))
            self.assertTrue(self.c.browsing(True))
        self.busy = True
        self.assertFalse(self.c.browsing(False))

    def test_stopping_already_playing_user_track_never_pauses_it(self):
        self.c.settings.mode = "together"
        self.c.settings.client = self.c.settings.sound = True
        with patch.object(desktop, "sessions", return_value=[TRACK]), patch.object(desktop, "pause_owned") as pause, patch(
                "pet.life.listening.read_music_sample", side_effect=MusicUnavailable("无")):
            self.c.start(SONG, together=True)
            self.drain()
            self.assertFalse(self.j.songs())
            pause.assert_not_called()

    def test_shared_memory_needs_duration_and_explicit_choice(self):
        self.c.current = Listen(SONG, "听到", "", b"demo")
        self.j.heard(SONG, "听到", "", True)
        audio = self.c.audio = Mock()
        audio.state.return_value = QAudio.ActiveState
        audio.processedUSecs.return_value = 2_999_999
        self.c.together = True
        self.c.check_sample()
        self.assertFalse(self.j.songs()[0]["shared"])
        audio.processedUSecs.return_value = 3_000_000
        self.c.together = False
        self.c.check_sample()
        self.assertFalse(self.j.songs()[0]["shared"])
        self.c.together = True
        self.c.check_sample()
        self.c.check_sample()
        self.assertEqual(self.j.songs()[0]["shared"], 1)

    def test_native_confirmation_and_history_separation(self):
        token = self.c.job = Event()
        self.c.owned, self.c.together, self.c.picked = SONG, True, False
        self.c.sent.set()
        self.c.current = Listen(SONG, "", "", b"")
        self.c.deadline = time.monotonic() + 50
        for t in (0, 10):
            self.music._record(Observation(TRACK, datetime.now(), t))
        self.assertFalse(self.music.history.days())
        self.assertFalse(self.j.songs())
        self.c.inbox.put((token, "heard", None))
        self.c.poll()
        self.assertEqual(self.j.songs()[0]["shared"], 1)
        self.assertTrue(self.c.busy)
        self.c.inbox.put((token, "client", ""))
        self.c.poll()
        self.assertFalse(self.c.busy)

    def test_foreground_panels_guard_interaction_but_background_and_minimized_allow_planning(self):
        local = datetime(2026, 12, 23, 10)
        self.e.last_touch = self.j.due = 0
        self.e.diary.save_settings(ExplorationSettings(True, 30, False))
        other = QWidget()
        self.addCleanup(other.close)
        other.show()
        self.e.open_panel()
        with patch.object(self.e, "_available_agents", return_value=[Mock()]), \
                patch.object(self.e, "start_exploring") as explore, patch.object(diagnostics, "record") as log:
            for panel_name, panel in (("exploration", self.e.panel), ("life", None)):
                if panel is None:
                    self.c.open_panel()
                    panel = self.c.panel
                panel.activateWindow()
                self.app.processEvents()
                self.assertEqual(self.e.active_panel(), panel_name)
                for _ in range(60):
                    self.c.plan(1000, local)
                log.assert_called_once_with("exploration.wait", cause="active_panel", panel=panel_name)
                explore.assert_not_called()
                if panel_name == "exploration":
                    other.activateWindow()
                else:
                    panel.showMinimized()
                self.app.processEvents()
                self.assertTrue(panel.isVisible())
                self.assertIsNone(self.e.active_panel())
                self.j.mood = Mood(100, 90, 100, 0, 0, 0)
                self.c.plan(1001, local)
                explore.assert_called_once_with(automatic=True)
                self.assertEqual(log.call_args.kwargs["action"], "explore")
                self.assertIn("next_decision", log.call_args.kwargs)
                self.j.due = self.e.next_outing = 0
                explore.reset_mock()
                log.reset_mock()
                panel.close()

    def test_wait_and_decision_reasons_are_bounded_and_distinguish_low_energy_and_night(self):
        local = datetime(2026, 12, 23, 10)
        self.e.last_touch, self.j.due = 900, 0
        self.j.updated = local.timestamp()
        self.j.mood.energy = 10
        with patch.object(diagnostics, "record") as log:
            self.busy = True
            self.c.plan(900, local)
            self.assertEqual(log.call_args.kwargs["cause"], "work_or_focus")
            self.busy = False
            for now in range(901, 1000):
                self.c.plan(now, local)
            self.assertEqual(log.call_count, 2)
            self.assertEqual(log.call_args.kwargs["cause"], "recent_interaction")
            self.assertIn("until", log.call_args.kwargs)
            self.c.plan(1500, local)
            decision = log.call_args.kwargs
            self.assertEqual((decision["action"], decision["low_energy"]), ("rest", True))
            self.assertEqual(decision["eligibility"], "automatic_disabled")
            self.c.plan(1501, local)
            self.assertEqual(log.call_args.kwargs["cause"], "next_decision")
            self.c.plan(50000, local.replace(hour=23))
            self.assertEqual(log.call_args.kwargs["eligibility"], "night")

    def test_planning_honors_work_night_quota_and_opt_in(self):
        self.e.last_touch = 0
        self.j.due = 0
        self.j.settings.music = True
        with patch.object(self.c, "start") as start, patch.object(self.e, "start_exploring") as explore:
            self.busy = True
            self.c.plan(900, datetime(2026, 12, 18, 10))
            self.assertEqual(self.j.due, 0)
            self.busy = False
            self.c.plan(900, datetime(2026, 12, 18, 1))
            start.assert_not_called()
            self.j.mood = Mood(0, 100, 85, 0, 0, 0)
            self.c.plan(1000, datetime(2026, 12, 18, 9))
            start.assert_called_once_with(automatic=True)
            self.assertEqual(self.j.attempts, 1)
            self.c.plan(1200, datetime(2026, 12, 18, 9, 1))
            start.assert_called_once()
            explore.assert_not_called()

    def test_daily_invitation_limit_and_no_audio_on_dismissal(self):
        self.c.settings.sound = self.c.settings.music = True
        self.c.settings.mode = "together"
        self.j.heard(SONG, "轻快", "紧凑", True)
        day = "2026-12-18"
        with patch.object(self.c, "start") as start:
            self.assertTrue(self.c.offer_song(day))
            self.e._cancel_invitation()
            self.assertFalse(self.c.offer_song(day))
            start.assert_not_called()
            for _ in range(2):
                self.assertTrue(self.e.diary.reserve_invitation(day, 3))
            self.j.heard(Song("Second1", "另一首", "小鱼"), "起伏", "", True)
            self.assertFalse(self.c.offer_song(day))

    def test_browser_cancel_finishes_without_request_fallback(self):
        visit = self.e.visit = Mock()
        self.e.outing = Mock()
        with patch.object(self.e, "_finish_outing") as finish, patch.object(self.e, "_fetch_page") as fetch:
            self.e._browser_result(visit, {"url": "", "cancelled": True})
            finish.assert_called_once_with("已关闭浏览窗口。")
            fetch.assert_not_called()
        self.e.outing = None

    def test_disable_or_switch_character_prevents_a_new_round(self):
        self.e.last_touch = self.j.due = 0
        with patch.object(self.j.mood, "decide") as decide:
            self.c.settings.enabled = False
            self.c.plan(1500, datetime(2026, 12, 18, 10))
            self.c.settings.enabled = True
            self.e.is_active = lambda: False
            self.c.plan(1500, datetime(2026, 12, 18, 10))
            decide.assert_not_called()

    def test_skill_in_progress_cannot_be_overlapped_by_manual_outing(self):
        self.c.job = Event()
        self.e.start_exploring()
        self.assertIsNone(self.e.outing)
        self.assertIn("听歌", self.e.status)

    def test_only_one_thread_can_resume_after_cancel(self):
        gate = Event()
        self.c.start = Mock()
        self.c.run_job("listen", lambda *_: gate.wait(1), 5)
        self.c.stop()
        gate.set()
        self.c.run_job("failed", lambda *_: "第二个结果", 5)
        self.drain()
        self.assertEqual(self.c.status, "第二个结果")
        self.assertFalse(self.j.songs())
