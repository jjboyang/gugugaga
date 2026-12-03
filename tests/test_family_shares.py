"""Exercise explicit shares, timestamped media, and reuse in exploration."""
from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from pet.exploration import Activity, AgentConnection, Discovery, choose_activity
from pet.exploration_controller import ExplorationController
from pet.exploration_video import TimedText, VideoMaterial, _windows
from pet.family_share_memory import ShareReading
from pet.family_shares import parse_shared_message, public_landing, read_shared_media, read_track
from pet.window import PetWindow


class FamilyShareMediaTests(unittest.TestCase):
    def test_pasted_video_link_keeps_part_and_uses_the_note_timestamp(self):
        share = parse_shared_message("我喜欢 1:23 的镜头\nhttps://m.bilibili.com/video/BV1TestFish/?p=2&t=30")
        self.assertEqual((share.kind, share.url, share.start_ms),
                         ("video", "https://www.bilibili.com/video/BV1TestFish/?p=2", 83_000))
        self.assertEqual(share.topic, "")
        redirected = parse_shared_message("https://youtu.be/yXrYMkGzvh0?t=2m10s")
        self.assertEqual(redirected.start_ms, 130_000)
        self.assertEqual(_windows(220, share.start_ms), [(74, 18)])
        self.assertEqual(_windows(40, share.start_ms), [])

    def test_short_link_cannot_send_the_reader_outside_supported_sites(self):
        with patch("pet.family_shares._PublicHTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            response.getheader.return_value = "https://127.0.0.1/video"
            self.assertEqual(public_landing("https://b23.tv/share", "video", Event()), ("", b""))
        connection.assert_called_once_with("b23.tv", 443, timeout=3)

    def test_video_reader_replies_with_a_cue_at_the_requested_time(self):
        url = "https://www.bilibili.com/video/BV1TestFish/?p=2"
        short = parse_shared_message("https://b23.tv/share 1:23 的海鸥")
        cancelled = Event()
        material = VideoMaterial(title="海边的一天", captions=[
            TimedText("subtitle", 73_000, 84_000, "海鸥一直迎着风。"),
            TimedText("subtitle", 84_100, 85_100, "回来吃饭啦。"),
        ])
        with patch("pet.family_shares.public_landing", return_value=(url, b"")), \
                patch("pet.family_shares.collect_video", return_value=material) as collect:
            result = read_shared_media(vars(short), cancelled)
        collect.assert_called_once_with(("BiliBili", url), cancelled, timestamp_ms=83_000, include_audio=False)
        self.assertEqual((result.title, result.evidence_ms), ("海边的一天", 73_000))
        self.assertIn("海鸥一直迎着风", result.reply)

    def test_music_reads_copied_track_names_and_public_recording_metadata(self):
        original = parse_shared_message("分享陈奕迅的单曲《十年》 https://c.y.qq.com/share 我喜欢1:30")
        self.assertEqual((original.title, original.artist, original.start_ms), ("十年", "陈奕迅", 90_000))
        result = read_track(vars(original), "", b"")
        self.assertIn("1:30", result.reply)
        url = "https://y.qq.com/n/ryqq/songDetail/sample"
        html = b'<script type="application/ld+json">{"@type":"MusicRecording","name":"At the coast","byArtist":{"name":"A singer"}}</script>'
        result = read_track(vars(parse_shared_message(url)), url, html)
        self.assertEqual((result.title, result.artist), ("At the coast", "A singer"))
        with self.assertRaisesRegex(ValueError, "作品链接"):
            parse_shared_message("https://a.y.qq.com.attacker.test/share")


class FamilyShareAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "diary.sqlite3"
        self.make_pet()

    def make_pet(self):
        self.window = window = PetWindow()
        self.exploration = controller = ExplorationController(window, Mock(), is_active=lambda: True, diary_path=self.path)
        self.addCleanup(self.close_pet, controller, window)
        window.show()

    def close_pet(self, controller, window):
        if not controller.closing:
            controller.shutdown()
            window.close()
            window.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def send(self, text):
        panel = self.exploration.family_share.panel
        panel.input.setPlainText(text)
        send = next(control for control in panel.findChildren(QPushButton) if control.text() == "发给她")
        QTest.mouseClick(send, Qt.LeftButton)
        return panel

    def test_menu_shares_a_preference_and_keeps_it_separate_from_her_own_interest(self):
        self.window.set_character("dafeiyu")
        point = self.window.rect().center()
        self.window.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, point, self.window.mapToGlobal(point)))
        entry = next(control for control in self.window.findChildren(QPushButton) if control.text() == "跟她聊聊")
        QTest.mouseClick(entry, Qt.LeftButton)
        panel = self.send("我喜欢海边黄昏")
        self.assertIn("记下来", panel.reply.text())
        self.assertEqual(panel.input.toPlainText(), "")

        self.close_pet(self.exploration, self.window)
        self.make_pet()
        diary = self.exploration.diary
        topics = diary.family_shares.topics()
        self.assertEqual(topics, [("海边黄昏", "text", 4)])
        rng = Mock()
        rng.choices.side_effect = [["share"], ["海边黄昏"]]
        rng.choice.side_effect = lambda values: values[0]
        self.assertEqual(choose_activity([], ["web"], rng, shares=topics).interest, "海边黄昏")

        agent = AgentConnection("one", "test", "http", "http://localhost", "test", "web", True, False, False)
        discovery = Discovery("黄昏时出门", "https://example.com/coast", "article",
                              "海边黄昏时光线变暖了。", "想留这张光影。", subject="海边黄昏")
        now = datetime.now()
        preview = diary.reserve(agent, Activity("简介", "web", "海边"), now.timestamp(), now.date().isoformat(), 10)
        diary.finish(preview, Discovery(discovery.title, discovery.url, "metadata", discovery.observation,
                                       discovery.reaction, subject=discovery.subject))
        self.assertFalse(diary.latest_unshared()["related_family_share"])
        outing = diary.reserve(agent, Activity("新发现", "web", "海边"), now.timestamp(), now.date().isoformat(), 10)
        diary.finish(outing, discovery)
        self.assertFalse(diary.personal_tastes(now.date()))
        self.exploration._accept_invitation(diary.latest_unshared())
        self.assertIn("想起你之前分享", self.window._speech_popup.reply.text)
        self.window.family_share_requested.emit()
        QTest.mouseClick(self.exploration.family_share.panel.keep, Qt.LeftButton)
        self.assertEqual(diary.family_shares.topics(), [])

    def test_music_link_is_kept_while_its_details_are_read_in_the_background(self):
        self.window.family_share_requested.emit()
        url = "https://c.y.qq.com/share"
        controller = self.exploration.family_share
        with patch("pet.family_share_panel.read_shared_media",
                   return_value=ShareReading("收到啦！", "十年", "陈奕迅")) as read:
            panel = self.send(url)
            self.assertEqual(controller.memory.get(panel.selected_id)["url"], url)
            for _ in range(20):
                if controller.job is None:
                    break
                QTest.qWait(30)
        self.assertIsNone(controller.job)
        read.assert_called_once()
        row = controller.memory.get(panel.selected_id)
        self.assertEqual((row["title"], row["artist"], panel.reply.text()), ("十年", "陈奕迅", "收到啦！"))
        self.assertEqual(controller.memory.topics(), [("十年 陈奕迅", "music", 4)])
