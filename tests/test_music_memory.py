"""Exercise desktop music metadata, the listening diary, and exploration topics."""
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from pet.music.music_history import ListeningHistory, MusicMemory, Observation
from pet.music.music_sources import PlayingTrack, _linux_track, _mac_track, _windows_track, read_playback
from pet.window import PetWindow


class MusicSourcesTests(unittest.TestCase):
    def test_mpris_skips_paused_players_and_decodes_local_file_uris(self):
        rows = [
            ("Paused", "other", "跳过这首", "歌手", ""),
            ("Playing", "chromium.instance42", "网页视频", "频道作者", "https://example.com/video"),
            ("Playing", "spotify", "本地视频", "作者", "file:///movies/video.mp4"),
            ("Playing", "player", "  晚上的歌  ", "歌手", "file:///music/A%20B.flac"),
        ]
        with patch("pet.music.music_sources._command", return_value="\n".join("\x1f".join(row) for row in rows)):
            playing = _linux_track()
        self.assertEqual(playing, PlayingTrack("晚上的歌", "歌手", "player"))

    def test_mpris_reads_music_app_without_local_url(self):
        row = ("Playing", "spotify", "秋天", "歌手", "")
        with patch("pet.music.music_sources._command", return_value="\x1f".join(row)):
            playing = _linux_track()
        self.assertEqual(playing, PlayingTrack("秋天", "歌手", "spotify"))

    def test_mac_reads_playing_qq_music_even_when_finder_omits_homebrew_from_path(self):
        bundle = "com.tencent.QQMusicMac"
        playing = {"bundleIdentifier": bundle, "title": "海边", "artist": "歌手", "playing": True, "elapsedTime": 7.25}
        sessions = [playing | {"playing": False}, playing | {"isAdvertisement": True},
                    playing | {"bundleIdentifier": "com.apple.Safari"}, playing]
        binary = "/opt/homebrew/bin/media-control"
        with patch("pet.music.music_sources.sys", SimpleNamespace(platform="darwin")), \
                patch("pet.music.music_sources.shutil.which", side_effect=(None, binary)) as lookup, \
                patch("pet.music.music_sources._command", return_value=json.dumps(sessions)) as command:
            track = read_playback()
        self.assertEqual(track, PlayingTrack("海边", "歌手", bundle))
        self.assertEqual(lookup.call_count, 2)
        command.assert_called_once_with([binary, "get", f"--bundle-id={bundle}", "--no-artwork"])

    def test_mac_falls_back_to_apple_music_when_qq_music_is_unavailable(self):
        local = "\x1f".join(("本地歌曲", "作者"))
        binary = "/usr/local/bin/media-control"
        paused = '[{"bundleIdentifier":"com.tencent.QQMusicMac","title":"已暂停","playing":false}]'
        for available, responses in (
            (None, [local]),
            (binary, [paused, local]),
            (binary, ["bad json", local]),
            (binary, [subprocess.TimeoutExpired("media-control", 3), local]),
        ):
            with self.subTest(response=responses[0]), \
                    patch("pet.music.music_sources.shutil.which", return_value=available), \
                    patch("pet.music.music_sources._command", side_effect=responses):
                track = _mac_track()
            self.assertEqual(track, PlayingTrack("本地歌曲", "作者", "com.apple.Music"))

    def test_windows_filters_browser_playback_and_keeps_qq_music(self):
        def session(app, title, kind, *, artist="作者", album_artist="", media_kind=None, status=4):
            info = SimpleNamespace(playback_status=status, playback_type=kind)
            media = SimpleNamespace(title=title, artist=artist, album_artist=album_artist, playback_type=media_kind)
            return SimpleNamespace(source_app_user_model_id=app, get_playback_info=lambda: info,
                                   try_get_media_properties_async=AsyncMock(return_value=media))

        chrome = session("Chrome", "B站视频 · QQ音乐", 0)
        web_app = session("MSEdge._crx_qqmusic", "另一段网页视频", 1, media_kind=1)
        firefox = session("308046B0AF4A39CB", "像歌曲一样标记的视频", 1, artist="", media_kind=1)
        qq_browser = session("qmbrowser.exe", "客户端网页视频", 1)
        music_video = session("903DB504.QQWP_a99ra4d2cbcxa!QQMusicUWP", "音乐视频", 1, media_kind=2)
        paused = session("QQMusic", "暂停的歌", 1, status=5)
        ignored = [chrome, web_app, firefox, qq_browser, music_video, paused]
        manager = SimpleNamespace(get_current_session=lambda: chrome, get_sessions=Mock())
        api = {
            "winrt.windows.media": SimpleNamespace(MediaPlaybackType=SimpleNamespace(UNKNOWN=0, MUSIC=1)),
            "winrt.windows.media.control": SimpleNamespace(
                GlobalSystemMediaTransportControlsSessionManager=SimpleNamespace(
                    request_async=AsyncMock(return_value=manager)
                ),
                GlobalSystemMediaTransportControlsSessionPlaybackStatus=SimpleNamespace(PLAYING=4),
            ),
        }
        with patch.dict(sys.modules, api):
            manager.get_sessions.return_value = ignored
            self.assertIsNone(asyncio.run(_windows_track()))
            for app, kind in (
                (r"C:\Tencent\QQMusic\QQMusic.EXE", None),
                ("QQMusic", 0),
                ("QQ音乐", None),
                ("Tencent.QQMusic", 1),
                ("903DB504.QQWP_a99ra4d2cbcxa!QQMusicUWP", 1),
            ):
                with self.subTest(app=app):
                    music = session(app, "今天的歌", kind, artist=None, album_artist=None)
                    manager.get_sessions.return_value = [*ignored, music]
                    track = asyncio.run(_windows_track())
                    self.assertEqual(track, PlayingTrack("今天的歌", "", app))
        for rejected in (chrome, web_app, firefox, qq_browser, paused):
            rejected.try_get_media_properties_async.assert_not_called()


class MusicMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history.sqlite3"
        self.window = PetWindow()
        self.memory = MusicMemory(self.window, path=self.path)
        self.addCleanup(self.close)

    def close(self):
        self.memory.shutdown()
        if self.memory.panel is not None:
            self.memory.panel.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def enable(self):
        with patch.object(self.memory, "_tick"):
            self.memory.set_enabled(True)
            self.memory.timer.stop()

    def test_opt_in_is_persistent_and_accessible_from_dafeiyus_menu(self):
        self.assertFalse(self.memory.enabled)
        self.assertFalse(self.memory.timer.isActive())
        self.window.contextMenuEvent(None)
        menu = self.app.activePopupWidget()
        item = next(button for button in menu.findChildren(QPushButton) if button.text() == "听歌记忆")
        item.click()
        self.assertTrue(self.memory.panel.isVisible())
        self.assertFalse(self.memory.panel.toggle.isChecked())
        with patch.object(self.memory, "_tick"):
            self.memory.panel.toggle.click()
        self.assertTrue(self.memory.enabled)
        self.assertTrue(self.memory.history.enabled())
        self.memory.panel.toggle.click()
        self.assertFalse(self.memory.history.enabled())
        self.assertFalse(self.memory.timer.isActive())

    def test_exploration_uses_recent_listening_with_separate_track_name_setting(self):
        self.enable()
        today = datetime(2026, 11, 25).date()
        history = self.memory.history
        track = PlayingTrack("潮水 (Live)", "测试歌手", "player")
        for offset in (0, 2):
            history.add_listen(track, (today - timedelta(days=offset)).isoformat(), 180, offset)
        history.add_listen(PlayingTrack("跳过", "", "player"), today.isoformat(), 2, 0)
        history.add_listen(PlayingTrack("旧歌", "", "player"), (today - timedelta(days=9)).isoformat(), 180, 0)
        self.assertEqual(self.memory.exploration_topics(today), [("音乐现场", 4)])
        self.memory.open_panel()
        self.memory.panel.explore_music.click()
        self.assertEqual(self.memory.exploration_topics(today), [("潮水 (Live) 测试歌手", 4)])
        self.memory.set_enabled(False)
        self.assertEqual(self.memory.exploration_topics(today), [])

    def test_legacy_video_history_is_archived_outside_songs_and_exploration(self):
        self.enable()
        history = self.memory.history
        history.set_exploration_enabled(True)
        today = datetime(2026, 11, 26).date()
        yesterday = (today - timedelta(days=1)).isoformat()
        song = PlayingTrack("海边", "歌手", "player")
        unknown_artist = PlayingTrack("航拍记录", "", "browser")
        videos = (PlayingTrack("海上旅行_bilibili", "作者", "browser"),
                  PlayingTrack("【弹幕】海上旅行", "作者", "browser"), unknown_artist)
        melody = json.dumps(((60, 0.0, 0.5), (64, 0.5, 0.5), (67, 1.0, 0.5)))
        for track in (song, *videos):
            history.add_listen(track, yesterday, 180, 1)
        with history.connection:
            history.connection.execute("UPDATE music_tracks SET melody = ?", (melody,))
        history.connection.execute("PRAGMA user_version = 0")

        upgraded = ListeningHistory(self.path)
        self.addCleanup(upgraded.connection.close)
        self.assertEqual([row["title"] for row in upgraded.songs(yesterday)], [song.title])
        self.assertEqual(upgraded.exploration_topics(today), [("海边 歌手", 2)])
        archive = upgraded.connection.execute("SELECT track_key, melody FROM music_unverified_tracks")
        self.assertEqual(dict(archive), {track.key: melody for track in videos})
        retained = upgraded.connection.execute("SELECT track_key, melody FROM music_tracks")
        self.assertEqual(dict(retained), {song.key: melody})
        self.assertEqual(upgraded.connection.execute("SELECT COUNT(*) FROM music_unverified_days").fetchone()[0], 3)

        new_song = PlayingTrack(unknown_artist.title, "", "QQMusic.exe")
        upgraded.add_listen(new_song, today.isoformat(), 12, 2)
        reopened = ListeningHistory(self.path)
        self.addCleanup(reopened.connection.close)
        self.assertEqual([tuple(row) for row in reopened.songs(today.isoformat())], [(new_song.title, "")])
        self.assertEqual([row["title"] for row in reopened.songs(yesterday)], [song.title])

    def test_mac_listening_panel_hints_at_qq_music_setup_when_needed(self):
        with patch("pet.music.music_history.sys", SimpleNamespace(platform="darwin")), \
                patch("pet.music.music_history.mac_media_control_path", return_value=None) as lookup:
            self.memory.open_panel()
            self.assertFalse(self.memory.panel.qq_music_setup.isVisible())
            self.enable()
            self.assertTrue(self.memory.panel.qq_music_setup.isVisible())
            lookup.return_value = "/usr/local/bin/media-control"
            self.memory.panel.refresh()
            self.assertFalse(self.memory.panel.qq_music_setup.isVisible())

    def test_listen_gesture_requires_confirmation_and_skips_quick_changes(self):
        first = PlayingTrack("第一首", "歌手", "player")
        second = PlayingTrack("第二首", "歌手", "player")
        start = datetime(2026, 11, 24, 18, 30)
        gestures = []
        self.memory.listening.connect(lambda: gestures.append(self.memory.previous.track))
        for i, song in enumerate([first, second, second, second, None, first, first]):
            self.memory._record(Observation(song, start + timedelta(seconds=4*i), 4*i))
        self.assertEqual(gestures, [second, first])

    def test_day_rollover_deduplicates_plays_and_filters_a_quick_skip(self):
        track = PlayingTrack("晚上的歌", "歌手", "player")
        skip = PlayingTrack("一划而过", "歌手", "player")
        day_one = datetime(2026, 11, 24, 23, 59, 50)
        for offset, song in ((0, track), (4, track), (8, track), (12, track), (16, track),
                             (20, track), (24, skip), (28, None), (32, track), (36, track)):
            self.memory._record(Observation(song, day_one + timedelta(seconds=offset), offset))
        history = self.memory.history
        self.assertEqual(history.days(), ["2026-11-25", "2026-11-24"])
        for day in history.days():
            self.assertEqual([row["title"] for row in history.songs(day)], ["晚上的歌"])
        seconds = dict(history.connection.execute("SELECT day, seconds FROM music_days"))
        self.assertEqual(seconds, {"2026-11-24": 10, "2026-11-25": 14})

    def test_polling_records_the_song_and_listening_time(self):
        track = PlayingTrack("继续播放", "歌手", "music-player")
        start = datetime(2026, 11, 24, 18, 30)
        seconds = 0
        with patch("pet.music.music_history.time.monotonic", side_effect=lambda: seconds), \
                patch("pet.music.music_history.datetime", wraps=datetime) as wall, \
                patch("pet.music.music_history.Thread", side_effect=lambda **kw: SimpleNamespace(start=kw["target"])), \
                patch("pet.music.music_history.read_playback", return_value=track) as read:
            wall.now.side_effect = lambda: start + timedelta(seconds=seconds)
            self.memory._tick()
            read.assert_not_called()
            self.memory.set_enabled(True)
            self.memory.timer.stop()
            for seconds in (4, 8, 12, 13):
                self.memory._tick()
            self.assertEqual(read.call_count, 4)
        song, = self.memory.history.songs(start.date().isoformat())
        self.assertEqual(tuple(song), (track.title, track.artist))
        seconds, melody = self.memory.history.connection.execute("""
            SELECT d.seconds, t.melody FROM music_days d JOIN music_tracks t USING (track_key)
        """).fetchone()
        self.assertEqual(seconds, 12)
        self.assertIsNone(melody)
