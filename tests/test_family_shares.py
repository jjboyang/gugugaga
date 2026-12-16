"""Exercise explicit shares, timestamped media, and reuse in exploration."""
from dataclasses import replace
from datetime import date, datetime, timedelta
import gc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import sleep
from types import SimpleNamespace
import unittest
import wave
import zipfile
import hashlib
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt, QUrl
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from PIL import Image

from pet.explore.exploration import (
    Activity, AgentConnection, DEEPSEEK_MODEL, DEEPSEEK_SEARCH_ENDPOINT, Discovery, ExplorationDiary,
    BILIBILI_DOMAIN, OPENAI_ENDPOINT, choose_activity,
)
from pet.explore.exploration_agents import DEEPSEEK_ASR_ENDPOINT
from pet.explore.exploration_controller import ExplorationController
from pet.explore.exploration_methods import ShareNeed
from pet.explore import exploration_video
from pet.explore.exploration_video import AudioSample, TimedText, VideoMaterial, _windows
from pet.family.family_capabilities import explicit_task
from pet.family.family_recall import recall_query, related_query
from pet.family.family_share_memory import ShareReading, SharedMessage
from pet.family.family_shares import (
    media_request, music_page, parse_shared_message, public_landing, read_shared_media, read_track,
)
from pet.family.shared_audio import describe_audio
from pet.family.voice import ARRIVAL, duration
from pet.focus.pomodoro import PomodoroTimer
from pet.window import PetWindow
from test_melody import phrase_sample, synthetic_voice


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
        with patch("pet.family.family_shares._PublicHTTPSConnection") as connection:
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
        with patch("pet.family.family_shares.public_landing", return_value=(url, b"")), \
                patch("pet.family.family_shares.collect_video", return_value=material) as collect:
            result = read_shared_media(vars(short), cancelled)
        collect.assert_called_once_with(("BiliBili", url), cancelled, timestamp_ms=83_000, include_audio=True)
        self.assertEqual((result.title, result.evidence_ms), ("海边的一天", 73_000))
        self.assertIn("海鸥一直迎着风", result.reply)

    def test_music_reader_samples_the_public_track_and_describes_its_real_audio(self):
        track = "https://y.qq.com/n/ryqq/songDetail/001Sample"
        landing = "https://c.y.qq.com/share"
        row = vars(parse_shared_message("分享鲸鲸的歌曲《海边》 " + landing))
        cancelled = Event()
        pcm = b"\x00\x21" * 1600 + b"\x00\x00" * 6400
        output = io.BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(pcm * 20)
        sample = AudioSample(0, 10_000, output.getvalue())
        self.assertIn("120 拍", describe_audio(sample))
        html = f'<meta property="og:url" content="{track}?from=share">'.encode()
        with patch("pet.family.family_shares.public_landing", return_value=(landing, html)), \
                patch("pet.family.family_shares.read_music_sample", return_value=sample) as read:
            result = read_shared_media(row, cancelled)
        read.assert_called_once_with(track, cancelled, None)
        self.assertEqual((result.url, result.title, result.audio_end_ms), (track, "海边", 10_000))
        self.assertIn("120 拍", result.audio_summary)
        self.assertIsNone(result.speech_sample)

    def test_v2_numeric_redirect_resolves_a_mid_before_sampling_the_song(self):
        short = "https://c6.y.qq.com/base/fcgi-bin/u?__=example"
        landing = ("https://y.qq.com/n/ryqq_v2/songDetail/217143030?ADTAG=h5_play_song"
                   "&songtype=0&redirecttag=mn.redirect.custom&mnst=1.77#wechat_redirect")
        row = vars(parse_shared_message("你再听下这首 00:32\n" + short))
        redirect = Mock(status=302)
        redirect.getheader.return_value = landing
        html = Mock(status=200)
        html.getheader.return_value = "text/html"
        html.read.return_value = "<title>傘 - きのこ帝国 (蘑菇帝国) - QQ音乐</title>".encode()
        catalog = Mock(status=200)
        catalog.read.return_value = json.dumps({"req_0": {"code": 0, "data": {
            "track_info": {"id": 217143030, "mid": "001Sample"}}}}).encode()
        stop = Event()
        with patch("pet.family.family_shares._PublicHTTPSConnection") as public, \
                patch("pet.family.qq_music._PublicHTTPSConnection") as api, \
                patch("pet.family.family_shares.read_music_sample", return_value=phrase_sample()) as read:
            public.return_value.getresponse.side_effect = [redirect, html]
            api.return_value.getresponse.return_value = catalog
            result = read_shared_media(row, stop)
        api.assert_called_once_with("u.y.qq.com", 443, timeout=4)
        sent = json.loads(api.return_value.request.call_args.kwargs["body"])
        self.assertEqual(sent["req_0"]["param"]["song_id"], 217143030)
        self.assertNotIn("你再听", str(sent))
        self.assertEqual((result.title, result.artist), ("傘", "きのこ帝国 (蘑菇帝国)"))
        read.assert_called_once_with("https://y.qq.com/n/ryqq/songDetail/001Sample", stop, 32000)
        self.assertTrue(result.audio_summary)
        self.assertTrue(result.melody)

    def test_song_identifier_survives_a_failed_landing_and_is_not_taken_from_an_album(self):
        stop = Event()
        original = "https://c6.y.qq.com/base/fcgi-bin/u?__=example"
        redirect = Mock(status=302)
        redirect.getheader.return_value = "http://i.y.qq.com/v8/playsong.html?songid=217143030"
        with patch("pet.family.family_shares._PublicHTTPSConnection") as connection, \
                patch("pet.family.qq_music._catalog", return_value={"track_info": {
                    "id": "217143030", "mid": "001Sample"}}), \
                patch("pet.family.family_shares.read_music_sample", return_value=None) as read:
            connection.return_value.getresponse.side_effect = [redirect, TimeoutError()]
            result = read_shared_media(vars(parse_shared_message(original)), stop)
        self.assertEqual(result.url, "https://y.qq.com/n/ryqq/songDetail/001Sample")
        read.assert_called_once_with(result.url, stop, None)
        self.assertFalse(music_page("https://i.y.qq.com/album.html?id=217143030", b""))
        self.assertFalse(music_page("https://i.y.qq.com:999/share?songmid=001Sample", b""))
        for url in ("https://y.qq.com/n/ryqq_v2/songDetail/001Sample",
                    "https://y.qq.com/n/yqq/song/001Sample.html",
                    "https://i.y.qq.com/n2/m/share/details/song.html?mid=001Sample"):
            self.assertEqual(music_page(url, b""), result.url)
        self.assertEqual(music_page(original, b'<link rel="canonical" href="/n/ryqq_v2/songDetail/001Sample">'),
                         result.url)

    def test_song_lookup_never_substitutes_another_recording(self):
        song = {"id": 217143030, "mid": "001Sample", "title": "傘", "singer": [{"name": "きのこ帝国"}]}
        other = dict(song, id=123456, mid="002Sample")
        original = "https://c6.y.qq.com/base/fcgi-bin/u?__=example"
        row = vars(parse_shared_message("你再听下这首 分享きのこ帝国 (蘑菇帝国)的单曲《傘》 " + original))

        def results(*items):
            return {"body": {"song": {"list": list(items)}}}

        with patch("pet.family.family_shares.public_landing", return_value=("", b"")), \
                patch("pet.family.qq_music._catalog") as lookup, \
                patch("pet.family.family_shares.read_music_sample", return_value=None) as read:
            lookup.return_value = results(dict(other, singer=[{"name": "另一个歌手"}]), song)
            result = read_shared_media(row, Event())
            self.assertEqual(result.url, "https://y.qq.com/n/ryqq/songDetail/001Sample")
            self.assertEqual(lookup.call_args.args[2]["query"], "傘 きのこ帝国")
            lookup.return_value = results(other, song)
            self.assertEqual(read_shared_media(row, Event()).url, original)
            lookup.return_value = results(dict(song, title="傘 (Live)"))
            self.assertEqual(read_shared_media(row, Event()).url, original)
            stop = Event()
            stop.set()
            read_shared_media(row, stop)
            self.assertEqual(lookup.call_count, 3)
            read.assert_called_once()
        with patch("pet.family.family_shares.public_landing", return_value=(
                "https://y.qq.com/n/ryqq_v2/songDetail/217143030", b"")), \
                patch("pet.family.qq_music._catalog", side_effect=[{"track_info": other}, results(other)]), \
                patch("pet.family.family_shares.read_music_sample") as read:
            failed = read_shared_media(row, Event())
            self.assertEqual(failed.url, original)
            self.assertIn("没听到", failed.reply)
            read.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is unavailable")
    def test_mobile_m4a_without_codec_uses_a_second_stream_and_decodes_real_audio(self):
        url = "https://c.y.qq.com/base/fcgi-bin/u?__=share"
        landing = "https://i.y.qq.com/n2/m/share/details/song.html?songmid=001Sample"
        stream = "https://dl.stream.qqmusic.qq.com/"
        fmt = {"ext": "m4a", "protocol": "https", "vcodec": "none"}
        formats = [dict(fmt, url="https://unrelated.test/audio.m4a"),
                   dict(fmt, url=stream + "private", has_drm=True),
                   dict(fmt, url=stream + "silent", acodec="none"),
                   dict(fmt, url=stream + "one"), dict(fmt, url=stream + "one"), dict(fmt, url=stream + "two")]
        self.assertFalse(music_page("https://y.qq.com.example.org/?songmid=001Sample", b""))
        with TemporaryDirectory() as folder:
            source = Path(folder) / "fixture.m4a"
            subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-loglevel", "error",
                            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "3",
                            "-c:a", "aac", str(source)], check=True, timeout=15)
            original = exploration_video._input
            attempted = []

            def local_input(ffmpeg, address, page, start, *, remote):
                attempted.append(address)
                path = source if address.endswith("two") else source.with_name("missing.m4a")
                return original(ffmpeg, path, page, start, remote=False)

            with patch("pet.family.family_shares.public_landing", return_value=(landing, b"")), \
                    patch.object(exploration_video, "_metadata", return_value={"duration": 3, "formats": formats}), \
                    patch.object(exploration_video, "_input", side_effect=local_input), \
                    patch.object(exploration_video.importlib.util, "find_spec", return_value=True):
                reading = read_shared_media(vars(parse_shared_message(url)), Event())
        self.assertEqual(attempted, [stream + "one", stream + "two"])
        self.assertEqual(reading.url, "https://y.qq.com/n/ryqq/songDetail/001Sample")
        self.assertIn("音量", reading.audio_summary)
        self.assertGreater(reading.audio_end_ms, 2800)

    def test_media_intent_does_not_replay_or_sing_for_an_unrelated_message(self):
        for message in ("先别听了", "听我说", "听听你的想法", "我想听你唱歌", "你去听了吗", "我喜欢听这首"):
            self.assertFalse(media_request("music", message), message)
        for message in ("你会唱歌吗", "我来唱一段", "不用唱了", "这首歌是谁唱的"):
            self.assertFalse(explicit_task(message), message)
        self.assertEqual(media_request("video", "你再看看 00:19 这里"), "video")
        self.assertEqual(media_request("music", "鲸鲸，接着听听看"), "audio")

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


class FamilyRecallTests(unittest.TestCase):
    def test_related_recall_requires_a_clear_subject_without_treating_old_questions_as_facts(self):
        with TemporaryDirectory() as folder:
            diary = ExplorationDiary(Path(folder) / "diary.sqlite3")
            self.addCleanup(diary.close)
            shares = diary.family_shares
            shares.save(SharedMessage("你会玩斗地主吗？"), False, 100)
            shares.save(SharedMessage("附近的海鸥馆换了招牌"), False, 101)
            shares.save(SharedMessage("海鸥站在栏杆上，另一个私密话题不相干"), False, 102)
            shares.save(SharedMessage("今天吃饭了"), False, 103)
            self.assertIsNone(related_query("今天吃饭了吗"))
            for message in ("你会玩斗地主吗", "今天想去海鸥湾"):
                self.assertFalse(shares.recall.search(related_query(message), 0, related=True), message)
            query = related_query("今天又看到海鸥了")
            self.assertFalse(shares.recall.search(query, 0, related=True))  # Different old topics tie.
            shares.save(SharedMessage("白鹭飞到栏杆上，另一个私密话题不相干"), False, 104)
            hits = shares.recall.search(related_query("今天又看到白鹭了"), 0, related=True)
            self.assertEqual([item["user_message"] for item in hits], ["白鹭飞到栏杆上"])

    def test_recall_accepts_statements_short_words_dates_and_titles(self):
        today = date(2026, 12, 3)
        for message in ("记得海鸥吗", "之前说过我喜欢海鸥", "上回发过海鸥视频", "之前发给你的海鸥视频",
                        "你记得吗，之前那个海鸥视频", "我跟你提过海鸥", "12月1号发的海鸥", "海鸥视频你还有印象么"):
            with self.subTest(message=message):
                self.assertIn("海鸥", recall_query(message, today=today).phrases)
        query = recall_query("你帮我回忆一下，上周发的音乐", today=today)
        self.assertEqual((query.kind, query.days), ("music", (date(2026, 11, 23), date(2026, 11, 30))))
        self.assertEqual(recall_query("记得那首《有没有》吗").phrases, ("有没有",))
        for message in ("记得明天提醒我开会", "记得明天开会", "我最近爱听《记得》", "我今天又去看海了"):
            self.assertIsNone(recall_query(message), message)

    def test_upgrade_indexes_legacy_shares_beyond_the_display_limit_and_resumes(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "diary.sqlite3"
            diary = ExplorationDiary(path)
            old = diary.family_shares.save(SharedMessage("带去散步的歌", kind="music", title="十年"), False, 1)
            diary.family_shares.append_turn(old, "那天海鸥还在栏杆上站着")
            for i in range(105):
                diary.family_shares.save(SharedMessage(f"路上的见闻{i}"), False, i + 2)
            diary.close()
            with sqlite3.connect(path) as legacy:
                legacy.executescript("""
                    DROP TABLE family_recall_terms;
                    DROP TABLE family_recall_progress;
                    ALTER TABLE family_chat_turns DROP COLUMN created;
                """)

            diary = ExplorationDiary(path)
            memory = diary.family_shares
            self.assertNotIn(old, [row["id"] for row in memory.recent()])
            self.assertFalse(memory.recall.backfill())
            diary.close()

            diary = ExplorationDiary(path)
            try:
                memory = diary.family_shares
                current = memory.save(SharedMessage("之前说过海鸥"), False, 200)
                self.assertTrue(memory.recall.backfill())
                hits = memory.recall.search(recall_query("之前说过海鸥"), current)
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["title"], "十年")
                self.assertIn("海鸥", hits[0]["user_message"])
                self.assertIn("thread_date", hits[0])
                self.assertFalse(memory.topics())
            finally:
                diary.close()

    def test_short_keyword_is_filtered_by_local_date_and_media_type(self):
        with TemporaryDirectory() as folder:
            diary = ExplorationDiary(Path(folder) / "diary.sqlite3")
            try:
                memory = diary.family_shares
                last_week = datetime(2026, 11, 27, 23, 30).timestamp()
                this_week = datetime(2026, 12, 2, 11).timestamp()
                video = memory.save(SharedMessage("很大的风", "video", note="很大的风", title="港口散步"), False, last_week)
                memory.save(SharedMessage("海鸥", "video", title="晚点拍的海鸥"), False, this_week)
                memory.save(SharedMessage("海鸥", "music", title="海鸥"), False, last_week)
                revision = memory.begin_read(video)["revision"]
                memory.finish_read(video, revision, ShareReading("海港见闻", evidence="海鸥迎着风。", jpeg=b"old frame"))
                query = recall_query("上周发过的海鸥视频", today=date(2026, 12, 3))
                hits = memory.recall.search(query, 0)
                self.assertEqual(hits, [{"kind": "video", "date": "2026-11-27", "title": "港口散步",
                                         "user_message": "很大的风", "subtitle": "海鸥迎着风。"}])
                older_topic = memory.save(SharedMessage("周末看鸟"), False, datetime(2026, 10, 1).timestamp())
                with patch("pet.family.family_share_memory.time", return_value=last_week):
                    memory.append_turn(older_topic, "上周拍到了一只白鹭")
                followup = memory.recall.search(recall_query("上周说过白鹭", today=date(2026, 12, 3)), 0)
                self.assertEqual(followup[0]["date"], "2026-11-27")
                for i in range(5):
                    memory.save(SharedMessage(f"第{i}支海鸥短片", "video", title=f"海鸥短片{i}"), False, last_week)
                self.assertEqual(len(memory.recall.search(query, 0)), 3)
                self.assertFalse(memory.recall.search(recall_query("之前发过北极熊"), 0))
            finally:
                diary.close()


class FamilyShareAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        # Reclaim the closed test windows on the GUI thread before later rendering tests.
        gc.collect()
        cls.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "diary.sqlite3"
        voice_dir = patch.dict(os.environ, DESKTOP_PET_VOICE_DIR=str(self.path.parent / "voice"))
        voice_dir.start()
        self.addCleanup(voice_dir.stop)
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

    def configure_model(self, scripted_replies, *, provider="deepseek"):
        """Drive the desktop network callbacks with a deterministic local service."""
        requests = []
        responses = iter(scripted_replies)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                status, reply = next(responses)
                if provider == "deepseek":
                    data = {"choices": [{"message": {"content": json.dumps(reply)}}]}
                else:
                    data = {"status": "completed", "output": [{"type": "message", "content": [
                        {"type": "output_text", "text": json.dumps(reply)},
                    ]}]}
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.exploration.credentials = Mock()
        self.exploration.credentials.get.return_value = "fixture-credentials"
        if provider == "deepseek":
            agent = AgentConnection("chat", "DeepSeek", "deepseek", DEEPSEEK_SEARCH_ENDPOINT,
                                    DEEPSEEK_MODEL, "video", True, False, True)
        else:
            agent = AgentConnection("chat", "OpenAI", "openai", OPENAI_ENDPOINT, "gpt-5-mini",
                                    "web", True, False, True)
        self.exploration.diary.save_connection(agent)
        manager = self.exploration.family_share.chat.network
        post = manager.post

        def send_locally(request, body):
            request.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/reply"))
            return post(request, body)

        redirect = patch.object(manager, "post", side_effect=send_locally)
        redirect.start()
        self.addCleanup(redirect.stop)
        return requests

    def wait_for_reply(self):
        controller = self.exploration.family_share
        for _ in range(150):
            if not (controller.job or controller.replying or controller.reply_queue or controller.pending):
                break
            # Release the GIL between event passes so the local audio reader can run.
            self.app.processEvents()
            sleep(0.02)
        self.assertFalse(controller.job or controller.replying or controller.reply_queue or controller.pending)

    def wait_for_trial(self):
        for _ in range(150):
            if not self.exploration.chat_trials.active:
                return
            self.exploration.chat_trials.tick()
            self.app.processEvents()
            sleep(0.02)
        self.fail("chat capability trial did not finish")

    def test_chat_motion_asks_before_installing_then_saves_the_verified_method(self):
        self.configure_model([])
        self.exploration.family_share.open()
        with patch("pet.family.family_share_panel.read_shared_media", return_value=ShareReading("读到啦")), \
                patch("shutil.which", return_value=None), \
                patch("pet.explore.exploration_controller.ffmpeg_install_command", return_value=["winget", "install"]), \
                patch("pet.explore.exploration_controller.subprocess.Popen") as launch:
            panel = self.send("把 00:12 做成动图 https://www.bilibili.com/video/BV1TestFish/")
            self.wait_for_reply()
            self.exploration.chat_trials.tick()
            task, = self.exploration.chat_capabilities.for_conversation(panel.selected_id)
            self.assertEqual((task["state"], task["anchor_ms"]), ("install", 12000))
            launch.assert_not_called()
            self.assertFalse(self.exploration.diary.growth.rows())
            self.exploration.act_on_chat_capability(task["id"])
            capabilities = self.exploration.capability_panel
            self.assertEqual(capabilities.title.text(), "做一张动图")
            QTest.mouseClick(capabilities.action, Qt.LeftButton)
            launch.assert_called_once()
            launch.return_value.poll.return_value = 0

        frames = [Image.new("RGB", (256, 144), color) for color in ("red", "blue") for _ in range(10)]
        with patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
                patch("pet.explore.exploration_video.read_motion_frames", return_value=frames) as read:
            self.exploration._check_ffmpeg_install()
            self.exploration.chat_trials.tick()
            self.wait_for_trial()
        read.assert_called_once()
        saved = self.exploration.chat_capabilities.get(task["id"])
        self.assertEqual(saved["state"], "done")
        self.assertTrue(saved["artifact"].startswith(b"GIF"))
        self.assertEqual(self.exploration.diary.methods.steps_for("motion"), ("sample_frames", "loop_frames"))
        self.assertEqual(self.exploration.diary.methods.learned()[0]["uses"], 1)
        self.assertTrue(panel.capability_cards[task["id"]][1].movie)

    def test_chat_transcription_resumes_after_scope_authorization(self):
        self.configure_model([])
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write('{"text":"海鸥在等风。"}'.encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        runner = self.exploration.chat_trials
        post = runner.network.post

        def redirect(request, body):
            self.assertEqual(request.url().toString(), DEEPSEEK_ASR_ENDPOINT)
            request.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/asr"))
            return post(request, body)

        media = VideoMaterial(audio=[AudioSample(2000, 20000, b"RIFFexample")])
        self.exploration.family_share.open()
        with patch("pet.family.family_share_panel.read_shared_media", return_value=ShareReading("读到啦")), \
                patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
                patch("pet.family.family_capability_runner.collect_video", return_value=media) as collect, \
                patch.object(runner.network, "post", side_effect=redirect):
            panel = self.send("帮我转写 00:11 这段 https://youtu.be/yXrYMkGzvh0")
            self.wait_for_reply()
            runner.tick()
            task, = self.exploration.chat_capabilities.for_conversation(panel.selected_id)
            self.assertEqual(task["state"], "permission")
            collect.assert_not_called()
            self.assertFalse(requests)
            settings = self.exploration.diary.settings()
            self.exploration.save_settings(replace(settings, transcribe_public_video=True))
            self.wait_for_trial()
            collect.assert_called_once()
        saved = self.exploration.chat_capabilities.get(task["id"])
        self.assertEqual(saved["state"], "done")
        self.assertIn("海鸥在等风。", saved["result_text"])
        audio, = requests
        self.assertIn(b"RIFFexample", audio)
        self.assertNotIn(b"youtu.be", audio)

    def test_chat_model_can_report_a_video_gap_but_not_convert_a_question_into_a_task(self):
        need = {"purpose": "弄清挥手的先后顺序", "gap": "一张画面看不出连续动作", "effect": "motion"}
        response = {"reply": "这一帧看不出来，我想看看动作是怎么连起来的。", "basis": "message",
                    "capability_need": need}
        self.configure_model([(200, response), (200, response)])
        self.exploration.family_share.open()
        panel = self.send("你会画画吗？")
        self.wait_for_reply()
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(panel.selected_id))
        with patch("pet.family.family_share_panel.read_shared_media", return_value=ShareReading("读到啦")):
            self.send("她是先挥手还是先往回走 https://youtu.be/yXrYMkGzvh0?t=11")
            self.wait_for_reply()
        task, = self.exploration.chat_capabilities.for_conversation(panel.selected_id)
        self.assertEqual((task["effect"], task["anchor_ms"], task["purpose"]), ("motion", 11000, need["purpose"]))
        self.send("帮我画一张图")
        self.wait_for_reply()
        _, drawing = self.exploration.chat_capabilities.for_conversation(panel.selected_id)
        self.assertEqual(drawing["state"], "unsupported")
        self.assertFalse(self.exploration.diary.methods.learned())
        self.assertFalse(self.exploration.diary.growth.rows())

    def test_chat_uses_the_subtitle_already_read_for_a_spoken_content_question(self):
        self.exploration.family_share.open()
        reading = ShareReading("读到啦", evidence="海鸥在等风。", evidence_ms=11000)
        with patch("pet.family.family_share_panel.read_shared_media", return_value=reading):
            panel = self.send("这段她说了什么 https://youtu.be/yXrYMkGzvh0?t=11")
            self.wait_for_reply()
        self.assertIn("字幕：「海鸥在等风。", panel.reply.text())
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(panel.selected_id))

    def install_voice_pack(self):
        raw = io.BytesIO()
        with wave.open(raw, "wb") as wav:
            wav.setparams((1, 2, 32000, 0, "NONE", ""))
            wav.writeframes(b"\x00\x03" * 32000)
        audio = raw.getvalue()
        pack = self.path.with_name("voice.zip")
        with zipfile.ZipFile(pack, "w") as files:
            for name in ("arrival", "reference", "hi", "night", "fun", "found", "miss"):
                files.writestr(name + ".wav", audio)
        with patch("pet.family.voice.PACK_SHA256", hashlib.sha256(pack.read_bytes()).hexdigest()):
            self.exploration.family_share.voice.import_pack(pack)
        return audio

    def test_voice_is_click_to_play_and_its_transcript_and_audio_survive_restart(self):
        chat = self.exploration.family_share
        chat.open()
        panel = self.send("给我发一条语音")
        share_id = panel.selected_id
        task, = chat.capabilities.for_conversation(share_id)
        self.assertEqual(task["state"], "unsupported")
        audio = self.install_voice_pack()
        with patch.object(chat.player, "toggle") as play:
            self.send("给我发条语音")
            self.app.processEvents()
            play.assert_not_called()
            key = share_id, 1
            reply = panel.turn_layout.itemAt(1).widget()
            self.assertTrue(reply.text.isHidden())
            self.assertEqual(reply.text.text(), ARRIVAL)
            reply.voice_bar.show_text.click()
            self.assertTrue(reply.text.isVisible())
            reply.voice_bar.play.click()
            play.assert_called_once_with(key, audio)
        self.assertEqual(chat.capabilities.get(task["id"])["state"], "done")
        self.close_pet(self.exploration, self.window)
        self.make_pet()
        chat = self.exploration.family_share
        chat.open()
        self.assertEqual(chat.memory.audio(key), audio)
        self.assertEqual(chat.memory.voice_lengths(share_id), {1: 1000})
        self.assertTrue(chat.panel.turn_layout.itemAt(1).widget().voice_bar.isVisible())

    def test_model_can_choose_voice_but_cannot_override_quiet_time_or_a_text_request(self):
        reply = {"reply": "嘿嘿，我也想你啦！", "basis": "message", "delivery": "voice"}
        requests = self.configure_model([(200, reply)] * 4)
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.open()
        panel = self.send("我想你了")
        self.wait_for_reply()
        key = panel.selected_id
        self.assertEqual(chat.memory.voice_lengths(key), {0: 1000})
        self.assertIsNotNone(panel.received.voice_bar)
        self.send("再说一次")
        self.wait_for_reply()
        chat.voice.cooldown = 0
        self.window.work_mode_active = True
        self.send("再说一次")
        self.wait_for_reply()
        self.window.work_mode_active = False
        self.send("只发文字就好")
        self.wait_for_reply()
        self.assertEqual(chat.memory.voice_lengths(key), {0: 1000})
        contexts = [json.loads(body["messages"][-1]["content"]) for body in requests]
        self.assertIn(reply["reply"], contexts[0]["voice"]["presets"])
        self.assertTrue(all("voice" not in context for context in contexts[1:]))
        self.assertNotIn("reference.wav", json.dumps(requests))

    def test_model_voice_choice_on_new_sentence_uses_validated_reply_and_keeps_text_on_failure(self):
        line = "我刚刚想到了一个好玩的事情。"
        reply = {"reply": line, "delivery": "voice", "basis": "message", "voice_text": "不要读这个字段"}
        self.configure_model([(200, reply)], provider="openai")
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.voice.python.parent.mkdir(parents=True)
        chat.voice.python.touch()
        (chat.voice.home / "v2.ready").touch()
        chat.open()
        with patch.object(chat.voice, "_start"):
            panel = self.send("今天怎么样？")
            self.wait_for_reply()
            key = panel.selected_id
            self.assertEqual(list(chat.voice.queue), [((key, 0), line)])
            self.assertFalse(panel.received.voice_bar.play.isEnabled())
            chat.voice._expired()
        self.assertFalse(chat.memory.voice_lengths(key))
        self.assertEqual(panel.reply.text(), line)
        self.assertTrue(panel.reply.isVisible())
        self.assertIn("先发文字", panel.error.text())

    def test_voice_pack_disabled_or_invalid_and_stale_generation(self):
        chat = self.exploration.family_share
        bad = self.path.with_name("wrong.zip")
        bad.write_bytes(b"not a voice pack")
        with self.assertRaises(ValueError):
            chat.voice.import_pack(bad)
        self.assertFalse(chat.voice.available)
        self.assertFalse(duration(b"RIFF"))
        audio = self.install_voice_pack()
        chat.open()
        chat.voice.set_enabled(False)
        panel = self.send("给我发条语音")
        self.app.processEvents()
        self.assertFalse(chat.memory.voice_lengths(panel.selected_id))
        chat.voice.set_enabled(True)
        self.send("用语音说「嗨，我在呢！」")
        self.assertEqual(chat.memory.voice_lengths(panel.selected_id), {1: 1000})
        chat._voice_ready((panel.selected_id, 0), "过期的回复", audio)
        self.assertEqual(chat.memory.voice_lengths(panel.selected_id), {1: 1000})
        self.assertFalse(chat.voice.send((1, 3), "https://example.org/"))
        self.assertFalse(chat.voice.send((1, 3), "哈" * 65))

    def test_discovery_voice_has_no_fake_user_turn_and_keeps_the_followup_button(self):
        chat = self.exploration.family_share
        audio = self.install_voice_pack()
        self.assertIsNone(chat.offer_discovery("普通发现", familiar=False, excited=False))
        play = chat.offer_discovery("海鸥站得好稳！", familiar=True, excited=False)
        row, = chat.memory.recent()
        self.assertEqual(row["text"], "")
        self.assertFalse(row["use_for_exploration"])
        chat.open()
        self.assertTrue(chat.panel.sent.isHidden())
        self.assertIn("海鸥", chat.panel.caption.text())
        with patch.object(chat.player, "toggle") as toggle:
            play()
            toggle.assert_called_once_with((row["id"], 0), audio)
        self.assertIsNone(chat.offer_discovery("还有一个！", familiar=True, excited=True))

    def test_reminder_registers_the_existing_voice_request_without_a_model(self):
        diary = self.exploration.diary
        shares = diary.family_shares
        share_id = shares.save(SharedMessage("试试：当当当当 鲸鲸来也"), False, 100)
        position = shares.append_turn(share_id, "以后你试试，发语音给我咯，想听听你的声音；当然还是先找一款合适自己的声音参考")
        shares.finish_turn(share_id, position, "等我有了自己的嗓子就给你发！")
        for line in ("好呀", "先聊聊别的", "我去吃饭啦", "又回来啦"):
            later = shares.append_turn(share_id, line)
            shares.finish_turn(share_id, later, "好呀。")

        self.exploration.family_share.open()
        panel = self.exploration.family_share.panel
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(share_id))
        self.send("好的，别忘了噢，我非常期待")
        task, = self.exploration.chat_capabilities.for_conversation(share_id)
        self.assertEqual((task["effect"], task["state"], task["position"]), ("voice_message", "unsupported", position))
        self.assertIn("参考音色", task["gap"])
        self.assertIn("能力清单", shares.turns(share_id)[-1]["reply"])
        self.assertIn("待解决", panel.capability_cards[task["id"]][0].text.text())
        self.send("别忘了哦")
        self.send("用你自己的声音给我发一条语音吧")
        self.assertEqual(len(self.exploration.chat_capabilities.for_conversation(share_id)), 1)
        self.assertFalse(diary.growth.rows())
        self.assertFalse(diary.methods.learned())

    def test_reminder_with_no_clear_user_request_does_not_create_a_task(self):
        need = {"purpose": "发语音", "gap": "缺少发语音工具", "effect": "voice_message"}
        reply = {"reply": "你指的是哪件事呀？", "basis": "message", "capability_need": need}
        self.configure_model([(200, reply), (200, reply)])
        shares = self.exploration.diary.family_shares
        previous = shares.save(SharedMessage("给我发一条语音"), False, 100)
        current = shares.save(SharedMessage("我喜欢你用文字接梗"), False, 200)
        shares.finish_turn(current, 0, "等我有了声音，就给你发语音！")
        self.exploration.family_share.open()
        self.send("好的，别忘了噢，我非常期待")
        self.wait_for_reply()
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(current))
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(previous))

        for text in ("以后你试试发语音给我", "帮我画一张图"):
            position = shares.append_turn(current, text)
            shares.finish_turn(current, position, "好呀。")
        self.send("别忘了")
        self.wait_for_reply()
        self.assertFalse(self.exploration.chat_capabilities.for_conversation(current))

    def test_opening_a_topic_recovers_an_already_answered_reminder(self):
        shares = self.exploration.diary.family_shares
        share_id = shares.save(SharedMessage("以后你试试，发语音给我咯，先找一款合适自己的声音参考"), False, 100)
        position = shares.append_turn(share_id, "好的，别忘了噢，我非常期待")
        shares.finish_turn(share_id, position, "忘不了忘不了！")
        tasks = self.exploration.chat_capabilities
        self.assertFalse(tasks.for_conversation(share_id))

        self.exploration.open_capabilities()
        self.exploration.family_share.open()
        self.app.processEvents()

        task, = tasks.for_conversation(share_id)
        self.assertEqual((task["position"], task["state"]), (0, "unsupported"))
        self.assertEqual(self.exploration.capability_panel.title.text(), "用自己的声音发语音")
        self.assertEqual(shares.turns(share_id)[0]["reply"], "忘不了忘不了！")
        self.exploration.family_share.show_message(share_id)
        self.assertEqual(len(tasks.for_conversation(share_id)), 1)

    def test_capability_menu_opens_a_separate_list_and_keeps_voice_help_on_the_original_task(self):
        self.window.set_character("dafeiyu")
        self.exploration.family_share.open()
        original = self.send("用你自己的声音给我发一条语音")
        share_id = original.selected_id
        tasks = self.exploration.chat_capabilities
        task, = tasks.for_conversation(share_id)
        need = {"purpose": "发语音", "gap": "没有合成工具", "effect": "tts"}
        requests = self.configure_model([(200, {"reply": "那就先试自然一点、带点调皮的音色。",
                                                 "basis": "message", "capability_need": need})])
        point = self.window.rect().center()
        self.window.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, point, self.window.mapToGlobal(point)))
        menu = next(control for control in self.window.findChildren(QPushButton) if control.text() == "能力清单")
        QTest.mouseClick(menu, Qt.LeftButton)
        panel = self.exploration.capability_panel
        self.assertTrue(panel.isVisible())
        self.assertIsNone(self.exploration.growth_panel)
        self.assertIn("参考音色", panel.blocker.text())
        panel.chat.click()
        self.assertEqual(original.selected_id, share_id)
        self.assertIn("正在协助", original.help_context.text())
        self.send("声音自然一点，带点调皮。用「鲸鲸来也」试音。")
        self.wait_for_reply()
        self.assertIn("带点调皮", panel.notes.text())
        context = json.loads(requests[0]["messages"][-1]["content"])
        self.assertEqual(context["capability_help"]["purpose"], task["purpose"])
        (after,) = tasks.for_conversation(share_id)
        self.assertEqual((after["id"], after["state"]), (task["id"], "unsupported"))

        self.close_pet(self.exploration, self.window)
        self.make_pet()
        self.exploration.open_capabilities()
        self.assertIn("鲸鲸来也", self.exploration.capability_panel.notes.text())
        self.exploration.capability_panel.chat.click()
        restored = self.exploration.family_share.panel
        self.assertEqual(restored.selected_id, share_id)
        restored.leave_help.click()
        restored.capability_cards[task["id"]][3].click()
        self.assertEqual(restored.help_item, ("chat", task["id"]))

    def test_capability_help_adds_a_video_source_and_time_to_the_same_task(self):
        self.exploration.family_share.open()
        panel = self.send("帮我做个动图")
        share_id = panel.selected_id
        tasks = self.exploration.chat_capabilities
        task, = tasks.for_conversation(share_id)
        self.exploration.open_capabilities()
        self.exploration.capability_panel.chat.click()
        self.send("时间是 00:12")
        self.assertEqual(tasks.get(task["id"])["state"], "source")
        self.send("https://youtu.be/yXrYMkGzvh0")
        saved, = tasks.for_conversation(share_id)
        self.assertEqual((saved["id"], saved["state"], saved["anchor_ms"]), (task["id"], "queued", 12000))
        self.assertEqual(panel.selected_id, share_id)
        self.assertEqual(len(self.exploration.diary.family_shares.recent()), 1)

    def test_exploration_capability_gets_one_help_topic_and_accepts_a_time(self):
        self.configure_model([])
        diary = self.exploration.diary
        agent, = diary.connections()
        now = datetime.now()
        activity = Activity("看看鱼怎么游", "video", "鱼")
        outing = diary.reserve(agent, activity, now.timestamp(), now.date().isoformat(), 3)
        note = Discovery("鱼", "https://www.bilibili.com/video/BV1TestFish/", "subtitle", "小鱼摆尾巴。",
                         "我想看清楚它怎么动。", share_need=ShareNeed("看看小鱼摆尾", "一张图看不清", "motion", None))
        diary.finish(outing, note, method_agent=agent.id, method_domain=BILIBILI_DOMAIN)
        self.exploration.open_capabilities()
        capabilities = self.exploration.capability_panel
        capabilities.chat.click()
        panel = self.exploration.family_share.panel
        share_id = panel.selected_id
        self.send("你可以从 00:12 开始看。")
        trial = diary.methods.get(outing)
        self.assertEqual((trial["anchor_ms"], trial["state"]), (12000, "ready"))
        self.assertIn("00:12", capabilities.notes.text())
        capabilities.chat.click()
        self.assertEqual(panel.selected_id, share_id)
        self.assertEqual(len(diary.family_shares.recent()), 1)

    def test_menu_shares_a_preference_and_keeps_it_separate_from_her_own_interest(self):
        self.window.set_character("dafeiyu")
        point = self.window.rect().center()
        self.window.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, point, self.window.mapToGlobal(point)))
        entry = next(control for control in self.window.findChildren(QPushButton) if control.text() == "跟她聊聊")
        QTest.mouseClick(entry, Qt.LeftButton)
        panel = self.send("我喜欢海边黄昏")
        self.assertIn("海边黄昏", panel.reply.text())
        self.assertNotIn("记下", panel.reply.text())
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
        self.assertIsNone(diary.family_shares.share_for_outing(preview))
        outing = diary.reserve(agent, Activity("新发现", "web", "海边"), now.timestamp(), now.date().isoformat(), 10)
        diary.finish(outing, discovery)
        self.assertFalse(diary.personal_tastes(now.date()))
        self.close_pet(self.exploration, self.window)
        self.make_pet()
        diary = self.exploration.diary
        self.exploration._accept_invitation(diary.latest_unshared())
        self.assertIn("你之前提过「海边黄昏」", self.window._speech_popup.reply.text)
        self.assertIn(discovery.observation, self.window._speech_popup.reply.text)

        next_outing = diary.reserve(agent, Activity("再逛逛", "web", "海边"), now.timestamp(), now.date().isoformat(), 10)
        diary.finish(next_outing, Discovery("夕阳下的海浪", "https://example.com/waves", "article",
                                           "夕阳照着浪尖。", "我喜欢亮闪闪的浪花。", subject="海边黄昏"))
        entry = diary.latest_unshared()
        self.window.family_share_requested.emit()
        QTest.mouseClick(self.exploration.family_share.panel.keep, Qt.LeftButton)
        self.assertEqual(diary.family_shares.topics(), [])
        self.exploration.family_share.panel.hide()
        self.exploration._accept_invitation(entry)
        self.assertNotIn("你之前提过", self.window._speech_popup.reply.text)
        self.assertIn("夕阳照着浪尖", self.window._speech_popup.reply.text)

    def test_local_chat_answers_the_capability_question_and_accepts_explicit_memory_requests(self):
        self.window.family_share_requested.emit()
        panel = self.send("你会玩斗地主吗")
        self.assertIn("规则我懂", panel.reply.text())
        self.assertIn("怎么出", panel.reply.text())
        self.send("记住，我爱吃白米饭")
        self.assertIn("记下", panel.displayed_turns[-1][1])

    def test_chat_keeps_the_pet_nickname_with_the_pet(self):
        requests = self.configure_model([
            (200, {"reply": "我现在想跟你聊一会儿！鲸鲸你呢，你想干嘛呀？", "basis": "message"}),
            (200, {"reply": "鲸鲸是我的昵称呀。你可以说‘你好’，也可以说「喂，鲸鲸你在吗？」。", "basis": "message"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.send("你现在最想做什么")
        self.wait_for_reply()
        self.assertEqual(panel.reply.text(), "我现在想跟你聊一会儿！你呢，你想干嘛呀？")
        self.send("鲸鲸是谁？")
        self.wait_for_reply()
        self.assertIn("鲸鲸是我的昵称", panel.displayed_turns[-1][1])
        self.assertIn("「喂，鲸鲸你在吗？」", panel.displayed_turns[-1][1])
        instructions = requests[0]["messages"][0]["content"]
        self.assertIn("「鲸鲸」是大肥鱼自己的昵称", instructions)
        self.assertIn("先说好，我就想尝一口", instructions)
        self.assertIn("我光读字幕还真说不准", instructions)

    def test_model_receipt_is_not_shown_as_an_answer_and_an_unanswered_opening_can_retry(self):
        requests = self.configure_model([
            (200, {"reply": "你说的「你会玩斗地主吗」呀，我记下来啦。", "basis": "message"}),
            (503, {}),
            (200, {"reply": "我想去呀！想先去看企鹅。", "basis": "message"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.send("你会玩斗地主吗")
        self.wait_for_reply()
        self.assertIn("规则我懂", panel.reply.text())

        panel._start_topic()
        self.send("你想去海洋馆吗")
        self.wait_for_reply()
        self.assertEqual(panel.reply.text(), "这句还没回上。")
        self.assertTrue(panel.retry_reply.isVisible())
        QTest.mouseClick(panel.retry_reply, Qt.LeftButton)
        self.wait_for_reply()
        self.assertEqual(panel.reply.text(), "我想去呀！想先去看企鹅。")
        self.assertFalse(panel.retry_reply.isVisible())
        self.assertEqual([json.loads(body["messages"][-1]["content"])["latest_message"] for body in requests],
                         ["你会玩斗地主吗", "你想去海洋馆吗", "你想去海洋馆吗"])

    def test_music_link_is_kept_while_its_details_are_read_in_the_background(self):
        self.window.family_share_requested.emit()
        url = "https://c.y.qq.com/share"
        controller = self.exploration.family_share
        with patch("pet.family.family_share_panel.read_shared_media",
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

    def test_music_link_alone_answers_the_question_before_the_link_after_audio_is_read(self):
        requests = self.configure_model([
            (200, {"reply": "好呀，把链接发给我。", "basis": "message"}),
            (200, {"reply": "这段节奏比较规律，我觉得挺适合散步时听。", "basis": "audio"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.send("帮我听一下这首 00:12 的节奏适不适合散步")
        self.wait_for_reply()
        reading = ShareReading("读到一小段。", "猫与过敏", "蘑菇帝国",
                               audio_summary="检测到约每分钟 110 拍的重复节奏。",
                               audio_start_ms=0, audio_end_ms=18_000)
        with patch("pet.family.family_share_panel.read_shared_media", return_value=reading):
            self.send("https://y.qq.com/n/ryqq/songDetail/001Sample")
            self.wait_for_reply()
        context = json.loads(requests[-1]["messages"][-1]["content"])
        self.assertEqual(context["messages_before_share"], ["帮我听一下这首 00:12 的节奏适不适合散步"])
        self.assertEqual(context["current_work"]["requested_time"], "00:12")
        self.assertEqual(context["current_work"]["audio"]["end"], "00:18")
        self.assertIn("散步", panel.reply.text())
        self.assertIn("110 拍", panel.caption.text())

    def test_music_followup_reads_again_and_answers_the_right_turn_without_another_prompt(self):
        requests = self.configure_model([
            (200, {"reply": "这几秒的节奏好稳，正好当散步的步子！", "basis": "audio"}),
        ])
        chat = self.exploration.family_share
        chat.open()
        failed = ShareReading("只读到了歌名，没有拿到公开音频。", "猫与过敏")
        heard = ShareReading("这一段节奏很稳。", "猫与过敏", audio_summary="约 110 拍。",
                             audio_start_ms=51000, audio_end_ms=69000)
        with patch("pet.family.family_share_panel.read_shared_media", side_effect=[failed, heard]) as read:
            panel = self.send("https://y.qq.com/n/ryqq/songDetail/001Sample")
            self.wait_for_reply()
            share_id = panel.selected_id
            self.assertEqual(panel.reply.text(), failed.reply)
            self.assertFalse(requests)
            self.send("鲸鲸再听一下 01:00 的节奏适合散步吗")
            self.assertIn("正在读取歌曲片段", panel.displayed_turns[-1][1])
            self.assertEqual(panel.reply.text(), failed.reply)
            panel._start_topic()
            self.wait_for_reply()
            self.assertIsNone(panel.selected_id)
            chat.open(share_id=share_id)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(read.call_args.args[0]["start_ms"], 60000)
        self.assertEqual(chat.memory.root_reply(share_id), failed.reply)
        self.assertIn("散步", panel.displayed_turns[-1][1])
        context = json.loads(requests[-1]["messages"][-1]["content"])
        self.assertEqual(context["current_work"]["audio"]["start"], "00:51")
        self.assertEqual(context["latest_message"], panel.displayed_turns[-1][0])
        self.assertEqual(context["requested_evidence"], "audio")
        self.assertFalse(chat.read_results or chat.read_tickets)

    def test_retry_old_numeric_song_resolves_then_reuses_the_same_recording(self):
        chat = self.exploration.family_share
        chat.open()
        page = "https://y.qq.com/n/ryqq_v2/songDetail/217143030"
        mid = "https://y.qq.com/n/ryqq/songDetail/001Sample"
        old = parse_shared_message("分享きのこ帝国 (蘑菇帝国)的单曲《傘》 " + page + " 你再听下这首")
        share_id = chat.memory.save(old, False, 1)
        chat.memory.finish_turn(share_id, 0, "这个链接没能定位到单曲，我没听到声音。")
        chat.open(share_id=share_id)
        panel = chat.panel
        self.assertTrue(panel.retry.isVisible())
        data = {"track_info": {"id": 217143030, "mid": "001Sample"}}
        with patch("pet.family.family_shares.public_landing", return_value=(page, b"")), \
                patch("pet.family.qq_music._catalog", return_value=data) as lookup, \
                patch("pet.family.family_shares.read_music_sample", return_value=phrase_sample()) as read:
            QTest.mouseClick(panel.retry, Qt.LeftButton)
            self.wait_for_reply()
            self.assertEqual(chat.memory.get(share_id)["url"], mid)
            self.assertFalse(panel.retry.isVisible())
            self.assertNotIn("没能定位", panel.reply.text())
            self.assertIn("旋律", panel.caption.text())
            self.send("接着听")
            self.wait_for_reply()
            self.assertEqual(read.call_args.kwargs["continue_ms"], 35480)
            self.assertEqual([call.args[0] for call in read.call_args_list], [mid, mid])
            lookup.assert_called_once()

    def test_continue_then_repeat_then_seek_and_stop_at_the_end(self):
        chat = self.exploration.family_share
        chat.open()
        page = "https://y.qq.com/n/ryqq/songDetail/001Sample"
        capture = io.BytesIO()
        with wave.open(capture, "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", ""))
            stream.writeframes(b"\x00\x25" * 16000)
        info = {"duration": 41, "formats": [{"url": "https://dl.stream.qqmusic.qq.com/sample",
                                            "protocol": "https", "ext": "m4a", "vcodec": "none"}]}
        windows = []

        def decode(ffmpeg, url, page, start, length, *args):
            windows.append((start, length))
            return AudioSample(round(start * 1000), round((start + length) * 1000), capture.getvalue())

        with patch("pet.family.family_shares.public_landing", return_value=(page, b"")), \
                patch.object(exploration_video, "_metadata", return_value=info), \
                patch.object(exploration_video, "_audio", side_effect=decode), \
                patch.object(exploration_video.shutil, "which", return_value="ffmpeg"), \
                patch.object(exploration_video.importlib.util, "find_spec", return_value=True):
            panel = self.send(page)
            self.wait_for_reply()
            for prompt in ("接着听", "再听一遍", "听下一段", "继续听"):
                self.send(prompt)
                self.wait_for_reply()
            self.assertIn("曲尾", panel.displayed_turns[-1][1])
            self.send("听听 00:10")
            self.wait_for_reply()
        self.assertEqual(windows, [(0, 18), (18, 18), (18, 18), (36, 5), (1, 18)])

    def test_video_followup_waits_for_the_new_clip_and_keeps_the_original_answer(self):
        chat = self.exploration.family_share
        chat.open()
        with patch("pet.family.family_share_panel.read_shared_media", side_effect=[
            ShareReading("开始时有海鸥。", evidence="海鸥", evidence_ms=2000),
            ShareReading("后面是海浪。", evidence="海浪", evidence_ms=48000),
        ]) as read:
            panel = self.send("https://youtu.be/yXrYMkGzvh0")
            self.wait_for_reply()
            self.send("再看看 00:48 这段")
            self.wait_for_reply()
            self.assertEqual(read.call_args.args[0]["start_ms"], 48000)
        self.assertEqual(panel.reply.text(), "开始时有海鸥。")
        self.assertEqual(panel.displayed_turns[-1][1], "后面是海浪。")

    def test_failed_reread_never_reuses_old_audio_or_promises_to_keep_listening(self):
        chat = self.exploration.family_share
        chat.open()
        first = ShareReading("第一段很轻。", audio_summary="音量很轻。", audio_start_ms=0, audio_end_ms=18000)
        with patch("pet.family.family_share_panel.read_shared_media",
                   side_effect=[first, ShareReading("这次没取到音频。")]) as read:
            panel = self.send("https://y.qq.com/n/ryqq/songDetail/001Sample")
            self.wait_for_reply()
            self.send("那再听听 01:23 呢")
            self.wait_for_reply()
            self.assertEqual(read.call_count, 2)
            self.assertEqual(panel.displayed_turns[-1][1], "这次没取到音频。")
            self.assertEqual(panel.reply.text(), first.reply)
            self.assertIsNone(chat.memory.get(panel.selected_id)["start_ms"])

    def test_concurrent_listening_requests_share_one_read_and_singing_is_not_speech(self):
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.open()
        failure = ShareReading("没找到可播放的公开音频。")
        with patch("pet.family.family_share_panel.read_shared_media", return_value=failure) as read, \
                patch.object(chat.voice, "send") as send:
            panel = self.send("https://y.qq.com/n/ryqq/songDetail/001Sample 你去听听")
            self.send("你听听看")
            self.wait_for_reply()
            self.assertEqual(panel.displayed_turns[-1][1], failure.reply)
            read.assert_called_once()
            self.send("鲸鲸 试着唱一段听听")
            self.send("用语音发给我唱的内容噢")
            self.wait_for_reply()
            self.assertIn("唱不出曲调", panel.displayed_turns[-1][1])
            task, = chat.capabilities.for_conversation(panel.selected_id)
            self.assertEqual((task["effect"], task["state"]), ("singing", "unsupported"))
            chat.capabilities.voice_sent()
            self.assertEqual(chat.capabilities.get(task["id"])["state"], "unsupported")
            send.assert_not_called()
            read.assert_called_once()

    def test_successful_read_replaces_a_model_promise_with_the_actual_findings(self):
        self.configure_model([(200, {"reply": "那这歌我接着去听啦。", "basis": "audio"})])
        chat = self.exploration.family_share
        chat.open()
        reading = ShareReading("这一小段音量很平稳。", audio_summary="音量平稳。", audio_start_ms=0, audio_end_ms=18000)
        with patch("pet.family.family_share_panel.read_shared_media", return_value=reading):
            panel = self.send("你去听听 https://y.qq.com/n/ryqq/songDetail/001Sample")
            self.wait_for_reply()
        self.assertEqual(panel.reply.text(), reading.reply)

    def test_musical_feeling_and_real_hum_follow_a_share_and_survive_restart(self):
        model = self.configure_model([
            (200, {"reply": "调子扬起来我还有点期待，收尾时倒舍不得了。", "basis": "audio", "delivery": "hum"}),
            (200, {"reply": "最后那一个音轻下来，又拖了好久。", "basis": "audio"}),
        ])
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.open()
        page = "https://y.qq.com/n/ryqq/songDetail/001Sample"
        with patch("pet.family.family_shares.public_landing", return_value=(page, b"")), \
                patch("pet.family.family_shares.read_music_sample", return_value=phrase_sample()) as reader, \
                patch.object(chat.voice, "clip", return_value=synthetic_voice()), \
                patch.object(chat.voice, "send") as tts:
            panel = self.send(page + " 你觉得这段旋律是什么感觉")
            self.wait_for_reply()
            share_id = panel.selected_id
            context = json.loads(model[0]["messages"][-1]["content"])
            phrase = context["current_work"]["audio"]["melody"]
            self.assertTrue(context["can_hum"])
            self.assertIn("先扬", phrase["observation"])
            self.assertIn("舍不得", phrase["impression"])
            self.assertNotIn("notes", phrase)
            self.assertNotIn("RIFF", str(context))
            self.assertIn("旋律", panel.caption.text())
            self.assertTrue(panel.reply.isVisible())
            self.assertIn("哼唱", panel.received.voice_bar.play.text())
            self.send("你为什么这么觉得？")
            self.wait_for_reply()
            self.assertIn("最后", panel.displayed_turns[-1][1])
            self.send("鲸鲸，给我哼一段听听")
            self.wait_for_reply()
            self.assertEqual(chat.memory.hum_positions(share_id), {0, 2})
            data = chat.memory.audio((share_id, 2))
            self.assertGreater(duration(data), 3000)
            reader.assert_called_once()
            tts.assert_not_called()
            chat.voice.set_enabled(False)
            self.send("再哼一遍")
            self.wait_for_reply()
            self.assertFalse(chat.memory.audio((share_id, 3)))
            self.assertIn("语音关着", panel.displayed_turns[-1][1])
        self.close_pet(self.exploration, self.window)
        self.make_pet()
        chat = self.exploration.family_share
        chat.open(share_id=share_id)
        self.assertEqual(chat.memory.audio((share_id, 2)), data)
        self.assertIn("先扬", chat.memory.get(share_id)["melody"])
        self.assertEqual(chat.memory.hum_positions(share_id), {0, 2})

    def test_unclear_melody_does_not_invent_a_feeling_or_read_out_a_fake_hum(self):
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.open()
        reading = ShareReading("只有声音的起伏。", "快乐的歌", audio_summary="音量平稳。",
                               audio_start_ms=0, audio_end_ms=18000)
        with patch("pet.family.family_share_panel.read_shared_media", return_value=reading), \
                patch.object(chat.voice, "send") as tts:
            panel = self.send("https://y.qq.com/n/ryqq/songDetail/001Sample 这首歌的旋律有什么情感")
            self.wait_for_reply()
            self.assertIn("没分辨清楚", panel.reply.text())
            self.send("哼两句")
            self.wait_for_reply()
            self.assertIn("没分清", panel.displayed_turns[-1][1])
            self.assertFalse(chat.memory.voice_lengths(panel.selected_id))
            tts.assert_not_called()

    def test_video_music_request_and_quiet_mode_keep_the_observation_without_voice(self):
        requests = self.configure_model([
            (200, {"reply": "这段往下落的时候我有点舍不得。", "basis": "audio", "delivery": "hum"}),
            (200, {"reply": "要不要我陪你一会儿？", "basis": "message"}),
        ])
        chat = self.exploration.family_share
        self.install_voice_pack()
        chat.open()
        self.window.work_mode_active = True
        material = VideoMaterial(audio=[phrase_sample()])
        with patch("pet.family.family_shares.collect_video", return_value=material) as collect:
            panel = self.send("这段配乐的旋律是什么感觉 https://youtu.be/yXrYMkGzvh0")
            self.wait_for_reply()
            self.send("我今天有点难过")
            self.wait_for_reply()
            collect.assert_called_once()
        contexts = [json.loads(body["messages"][-1]["content"]) for body in requests]
        self.assertIn("melody", contexts[0]["current_work"]["audio"])
        self.assertNotIn("can_hum", contexts[0])
        self.assertNotIn("requested_evidence", contexts[1])
        self.assertFalse(chat.memory.voice_lengths(panel.selected_id))
        self.assertIn("陪你", panel.displayed_turns[-1][1])

    def test_video_share_waits_for_authorized_transcription_before_replying(self):
        requests = self.configure_model([
            (200, {"reply": "先听到一句提醒，可以留意她接下来怎么解释。", "basis": "audio"}),
            (200, {"reply": "我读到一小段声音的分析。", "basis": "audio"}),
        ])
        posted = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                posted.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write('{"text":"别忘了带伞。"}'.encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        controller = self.exploration.family_share
        post = controller.transcription_network.post

        def redirect(request, body):
            self.assertEqual(request.url().toString(), DEEPSEEK_ASR_ENDPOINT)
            request.setUrl(QUrl(f"http://127.0.0.1:{server.server_port}/asr"))
            return post(request, body)

        reading = ShareReading("读到音频。", audio_summary="片段音量起伏比较明显。", audio_start_ms=0,
                               audio_end_ms=8000, speech_sample=AudioSample(0, 8000, b"RIFFtest"))
        controller.open()
        with patch("pet.family.family_share_panel.read_shared_media", return_value=reading), \
                patch.object(controller.transcription_network, "post", side_effect=redirect):
            settings = self.exploration.diary.settings()
            self.exploration.save_settings(replace(settings, transcribe_public_video=True))
            panel = self.send("看完说说你注意到什么 https://youtu.be/yXrYMkGzvh0")
            self.wait_for_reply()
            self.assertIn("带伞", panel.caption.text())
            context = json.loads(requests[0]["messages"][-1]["content"])
            self.assertEqual(context["current_work"]["audio"]["transcript"], "别忘了带伞。")
            self.assertIn(b"RIFFtest", posted[0])
            self.exploration.save_settings(settings)
            self.send("这个你去看看 https://youtu.be/yXrYMkGzvh0")
            self.wait_for_reply()
        self.assertEqual(len(posted), 1)
        context = json.loads(requests[1]["messages"][-1]["content"])
        self.assertNotIn("transcript", context["current_work"]["audio"])

    def test_followup_corrects_the_reply_and_a_new_work_starts_with_its_own_evidence(self):
        requests = self.configure_model([
            (200, {"reply": "海鸥迎着风站得真稳。", "basis": "subtitle"}),
            (200, {"reply": "哦，你更喜欢这段安静的感觉。", "basis": "message"}),
            (200, {"reply": "你说后面那段也有同样的安静呀。", "basis": "message"}),
            (200, {"reply": "我刚刚听到了副歌。", "basis": "metadata"}),
        ])
        self.window.family_share_requested.emit()
        controller = self.exploration.family_share
        with patch("pet.family.family_share_panel.read_shared_media", side_effect=[
            ShareReading("我读到了视频字幕。", "海鸥迎风", evidence="海鸥一直迎着风。", evidence_ms=81_000),
            ShareReading("曲目信息收好啦。", "海边的日子", "这位歌手"),
        ]):
            panel = self.send("我喜欢 1:23 https://www.bilibili.com/video/BV1TestFish/")
            first_id = panel.selected_id
            self.send("我其实更喜欢它很安静")
            self.send("后面那段也是")
            self.wait_for_reply()
            self.assertEqual(panel.selected_id, first_id)
            self.assertEqual(panel.reply.text(), "海鸥迎着风站得真稳。")
            self.assertIn("这段安静", panel.displayed_turns[0][1])
            self.send("这首也想给你 https://c.y.qq.com/share")
            second_id = panel.selected_id
            self.wait_for_reply()
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(panel.displayed_turns, ())
        self.assertEqual(panel.reply.text(), "曲目信息收好啦。")
        contexts = [json.loads(body["messages"][-1]["content"]) for body in requests]
        self.assertEqual(len(contexts), 4)
        self.assertEqual(contexts[0]["current_work"]["requested_time"], "01:23")
        self.assertEqual(contexts[1]["current_work"]["subtitle"]["text"], "海鸥一直迎着风。")
        self.assertEqual(contexts[1]["opening_reply"], "海鸥迎着风站得真稳。")
        self.assertEqual(contexts[2]["latest_message"], "后面那段也是")
        self.assertEqual(contexts[2]["recent_turns"], [
            {"user": "我其实更喜欢它很安静", "dafeiyu": "哦，你更喜欢这段安静的感觉。"},
        ])
        self.assertEqual(contexts[3]["current_work"], {"kind": "music", "title": "海边的日子", "artist": "这位歌手"})
        self.assertEqual(contexts[3]["recent_turns"], [])
        self.assertFalse(contexts[3]["opening_reply"])
        self.assertNotIn("bilibili.com", json.dumps(contexts))
        self.assertEqual(controller.memory.turns(first_id)[-1]["text"], "后面那段也是")

    def test_openai_can_retry_a_rejected_frame_without_claiming_to_see_it(self):
        requests = self.configure_model([
            (415, {}),
            (200, {"reply": "原来你喜欢它安静的感觉。", "basis": "message"}),
        ], provider="openai")
        self.window.family_share_requested.emit()
        with patch("pet.family.family_share_panel.read_shared_media",
                   return_value=ShareReading("留了几帧。", "海边", jpeg=b"test-frame", frame_ms=83_000,
                                             extra_frames=((85_000, b"next-frame"),))):
            panel = self.send("我喜欢这段安静的感觉 https://youtu.be/yXrYMkGzvh0?t=83")
            self.wait_for_reply()
        visual_input = requests[0]["input"][0]["content"]
        self.assertEqual(visual_input[1]["type"], "input_image")
        self.assertEqual(visual_input[2]["type"], "input_image")
        self.assertEqual(json.loads(visual_input[0]["text"])["current_work"]["frame_time"], "01:23")
        self.assertEqual(json.loads(visual_input[0]["text"])["current_work"]["frame_times"], ["01:23", "01:25"])
        text_input = json.loads(requests[1]["input"])
        self.assertNotIn("frame_attached", text_input["current_work"])
        self.assertNotIn("tools", requests[1])
        self.assertEqual(panel.reply.text(), "原来你喜欢它安静的感觉。")

    def test_a_past_statement_recalls_only_relevant_excerpt_and_keeps_normal_chat_scoped(self):
        memory = self.exploration.diary.family_shares
        share_id = memory.save(SharedMessage("港口散步", "video", "https://b23.tv/memory", "喜欢风大的时候", title="港口散步"),
                               False, datetime(2026, 5, 7).timestamp())
        memory.append_turn(share_id, "那天海鸥还在栏杆上站着")
        memory.save(SharedMessage("还记得海鸥和那只北极熊吗"), False, 100)
        memory.save(SharedMessage("另一个无关的私密话题"), False, 99)
        requests = self.configure_model([
            (200, {"reply": "港口散步那回，你说海鸥站在栏杆上。", "basis": "message"}),
            (200, {"reply": "今天要不要先吃点什么？", "basis": "message"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.exploration.family_share.panel
        panel._start_topic()
        self.send("之前说过我喜欢海鸥")
        self.wait_for_reply()
        self.assertIn("港口散步", panel.reply.text())
        panel._start_topic()
        self.send("今天想吃白米饭")
        self.wait_for_reply()
        first, second = [json.loads(body["messages"][-1]["content"]) for body in requests]
        self.assertEqual(len(first["past_memories"]), 1)
        self.assertEqual(first["past_memories"][0]["user_message"], "那天海鸥还在栏杆上站着")
        self.assertNotIn("b23.tv", json.dumps(first))
        self.assertNotIn("past_memories", second)

    def test_chat_passes_one_related_memory_and_its_current_capability_boundaries(self):
        memory = self.exploration.diary.family_shares
        old = memory.save(SharedMessage("港口散步", "video", "https://b23.tv/memory", "喜欢风大的时候",
                                        title="港口散步"), False, 100)
        memory.append_turn(old, "海鸥还在栏杆上站着，另一个私密话题不相干")
        requests = self.configure_model([
            (200, {"reply": "又遇到海鸥啦？上回你说有一只站在栏杆上。", "basis": "message"}),
            (200, {"reply": "我还进不了牌桌，发一手牌来我给你当军师。", "basis": "message"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.exploration.family_share.panel
        panel._start_topic()
        self.send("今天又看到海鸥了")
        self.wait_for_reply()
        self.assertIn("栏杆", panel.reply.text())
        self.send("你能进游戏替我打斗地主吗？")
        self.wait_for_reply()
        self.assertIn("进不了牌桌", panel.displayed_turns[-1][1])
        first, second = [json.loads(request["messages"][-1]["content"]) for request in requests]
        self.assertEqual(first["related_memory"]["user_message"], "海鸥还在栏杆上站着")
        self.assertEqual(first["related_memory"]["title"], "港口散步")
        self.assertNotIn("past_memories", first)
        self.assertNotIn("related_memory", second)
        self.assertNotIn("私密话题", json.dumps(first, ensure_ascii=False))
        self.assertNotIn("b23.tv", json.dumps(first))
        instructions = requests[1]["messages"][0]["content"]
        self.assertIn("能回复文字", instructions)
        self.assertIn("不能加入斗地主牌桌", instructions)

    def test_exploration_notes_shape_her_own_reply_and_recent_independent_tastes(self):
        diary = self.exploration.diary
        agent = AgentConnection("video", "DeepSeek", "deepseek", DEEPSEEK_SEARCH_ENDPOINT,
                                DEEPSEEK_MODEL, "video", True, False, True)
        now = datetime.now()

        def explore(days, video_id, title, detail, *, evidence="subtitle", video=True, query=""):
            moment = now - timedelta(days=days)
            url = f"https://www.bilibili.com/video/{video_id}/{query}" if video else "https://example.org/article"
            outing = diary.reserve(agent, Activity(title, "video" if video else "web", title),
                                   moment.timestamp(), moment.date().isoformat(), 10)
            diary.finish(outing, Discovery(title, url, evidence, "字幕里说海风带来潮湿的气息。",
                                           "想再找同类的片段。", liked_detail=detail, subject="海边短片"),
                         video_agent=video)

        for days, video_id in ((37, "BV1soft1"), (32, "BV1soft2"), (29, "BV1soft3")):
            explore(days, video_id, "黄昏的海岸", "海边的暖光")
        explore(4, "BV1storm1", "海边的雨", "雨点打在礁石上")
        explore(3, "BV1storm1", "海边的雨重看", "雨点打在礁石上", query="?t=18")
        explore(2, "BV1cover", "只读到标题", "封面上的流星", evidence="metadata")
        explore(2, "", "老街小店的文章", "老街上的灯", evidence="article", video=False)

        requests = self.configure_model([
            (200, {"reply": "有次读到那段海边短片的字幕，我挺喜欢雨点打在礁石上的感觉。", "basis": "experience"}),
            (200, {"reply": "我已经看完了整部片子，还听见了海风。", "basis": "experience"}),
            (200, {"reply": "我在呢！", "basis": "message"}),
        ])
        self.window.family_share_requested.emit()
        panel = self.send("你最近喜欢什么样的短片？")
        self.wait_for_reply()
        self.assertIn("雨点打在礁石上", panel.reply.text())

        explore(1, "BV1storm2", "雨打海滩", "雨点打在礁石上")
        self.send("你最近喜欢什么样的短片？")
        self.wait_for_reply()
        self.assertIn("有好几次", panel.displayed_turns[-1][1])
        self.assertNotIn("听见", panel.displayed_turns[-1][1])
        self.send("你好")
        self.wait_for_reply()

        first, second, third = [json.loads(request["messages"][-1]["content"]) for request in requests]
        notes = first["own_experience"]
        self.assertFalse(notes["preference"]["repeated_across_works_and_days"])
        self.assertTrue(second["own_experience"]["preference"]["repeated_across_works_and_days"])
        self.assertEqual(second["own_experience"]["previous_preference"], "海边的暖光")
        self.assertEqual([entry["title"] for entry in second["own_experience"]["episodes"]],
                         ["雨打海滩", "海边的雨重看"])
        self.assertEqual(notes["episodes"][0]["evidence_kind"], "subtitle")
        self.assertNotIn("own_experience", third)
        payload = json.dumps([first, second], ensure_ascii=False)
        for excluded in ("bilibili.com", "只读到标题", "老街小店的文章"):
            self.assertNotIn(excluded, payload)

    def test_own_experience_question_with_no_notes_gets_a_honest_offline_answer(self):
        self.window.family_share_requested.emit()
        panel = self.send("你最近有没有看到什么有趣的短片？")
        self.assertIn("没翻到", panel.reply.text())
        self.assertFalse(panel.retry_reply.isVisible())
        self.send("你之前看过海鸥的视频吗？")
        self.assertIn("没翻到", panel.displayed_turns[-1][1])
        self.send("你看这手牌怎么样？")
        self.assertEqual(panel.displayed_turns[-1][1], "这句还没回上。")

    def test_chat_uses_live_work_and_timer_modes_in_the_same_reply_request(self):
        requests = self.configure_model([(200, {"reply": "嗯，我在。", "basis": "message"})] * 4)
        self.window.family_share_requested.emit()
        panel = self.exploration.family_share.panel
        timer = PomodoroTimer()
        self.window.pomodoro = SimpleNamespace(model=timer)
        self.window.work_mode_active = True
        timer.start_focus()
        self.send("这手牌怎么出？")
        self.wait_for_reply()
        timer.pause()
        self.send("这手输了真憋屈。")
        self.wait_for_reply()
        timer.start_break()
        self.send("你来打一把？")
        self.wait_for_reply()
        timer.reset()
        self.window.work_mode_active = False
        self.send("我说的是癞子场。")
        self.wait_for_reply()
        payloads = [json.loads(request["messages"][-1]["content"]) for request in requests]
        self.assertEqual([body.get("desktop_activity") for body in payloads], ["focus", "work", "break", None])
        self.assertEqual(payloads[-1]["recent_turns"][-1]["user"], "你来打一把？")
        self.assertEqual(panel.displayed_turns[-1][0], "我说的是癞子场。")
        for body in payloads:
            self.assertNotIn("remaining_seconds", body)
            self.assertNotIn("operations", body)

    def test_opinion_keeps_same_work_notes_and_refuses_a_subtitle_only_camera_verdict(self):
        diary = self.exploration.diary
        agent = AgentConnection("video", "DeepSeek", "deepseek", DEEPSEEK_SEARCH_ENDPOINT,
                                DEEPSEEK_MODEL, "video", True, False, True)
        now = datetime.now()
        url = "https://www.bilibili.com/video/BV1FishSunset/"
        for source, kind, title in ((url, "subtitle", "雨天的海边"),
                                    ("https://www.bilibili.com/video/BV1FishElse/", "video_frame", "另一部海边短片")):
            outing = diary.reserve(agent, Activity(title, "video", title),
                                   now.timestamp(), now.date().isoformat(), 10)
            diary.finish(outing, Discovery(title, source, kind, "海边的风越来越大。", "挺安静的。"), video_agent=True)
        requests = self.configure_model([
            (200, {"reply": "我只读到字幕，但这段镜头很漂亮。", "basis": "message"}),
            (200, {"reply": "这段镜头很漂亮，剪辑也特别流畅。", "basis": "message"}),
            (200, {"reply": "字幕读起来挺安静的。镜头好不好看我还判断不了。", "basis": "subtitle"}),
        ])
        self.window.family_share_requested.emit()
        with patch("pet.family.family_share_panel.read_shared_media", return_value=ShareReading(
            "读到了字幕。", "雨天的海边", url=url, evidence="海边的风越来越大。",
        )):
            panel = self.send(f"你觉得这部短片好看吗？ {url}")
            self.wait_for_reply()
        self.assertIn("只读到字幕", panel.reply.text())
        self.assertNotIn("很漂亮", panel.reply.text())
        self.send("你觉得这部短片好看吗？")
        self.wait_for_reply()
        self.assertIn("只读到字幕", panel.displayed_turns[-1][1])
        self.send("那这段镜头怎么样？")
        self.wait_for_reply()
        self.assertIn("还判断不了", panel.displayed_turns[-1][1])
        notes = json.loads(requests[1]["messages"][-1]["content"])["own_experience"]
        self.assertTrue(notes["about_current_work"])
        self.assertEqual([(item["title"], item["same_work"]) for item in notes["episodes"]], [("雨天的海边", True)])
        followup = json.loads(requests[2]["messages"][-1]["content"])
        self.assertEqual(followup["own_experience"], notes)

    def test_recall_can_answer_locally_and_asks_for_a_clue_on_a_miss(self):
        memory = self.exploration.diary.family_shares
        memory.save(SharedMessage("雨天去拍海鸥，看它飞到屋檐下。"), False, datetime(2026, 6, 4).timestamp())
        self.window.family_share_requested.emit()
        panel = self.exploration.family_share.panel
        panel._start_topic()
        with patch.object(memory.recall, "backfill", side_effect=(False, True)) as backfill:
            self.send("还记得海鸥吗")
            self.wait_for_reply()
            self.assertEqual(backfill.call_count, 2)
        self.assertIn("屋檐下", panel.reply.text())
        self.send("之前说过章鱼")
        self.assertIn("没对上", panel.displayed_turns[-1][1])

    def test_chat_aligns_each_speaker_and_wraps_long_messages_at_minimum_width(self):
        self.window.family_share_requested.emit()
        panel = self.send("想去海洋馆")
        panel.resize(panel.minimumWidth(), 420)
        text = "W" * 380
        self.send(text)
        sent = panel.turn_layout.itemAt(0).widget()
        scroll = panel.scroll.verticalScrollBar()
        for _ in range(20):
            QTest.qWait(10)
            if scroll.maximum() > 0 and sent.text.verticalScrollBar().maximum() == 0:
                break
        viewer = panel.scroll.viewport()
        self.assertGreater(panel.message.mapTo(viewer, panel.message.rect().topLeft()).x(),
                           panel.reply.mapTo(viewer, panel.reply.rect().topLeft()).x())

        self.assertEqual(sent.text.text(), text)
        self.assertGreater(sent.text.height(), sent.text.fontMetrics().height())
        self.assertEqual(sent.text.horizontalScrollBar().maximum(), 0)
        self.assertEqual(sent.text.verticalScrollBar().maximum(), 0)
        self.assertGreater(scroll.maximum(), 0)
        self.assertEqual(scroll.value(), scroll.maximum())

    def test_old_shares_can_be_continued_after_restart_or_replaced_by_a_new_topic(self):
        self.window.family_share_requested.emit()
        panel = self.send("我喜欢海边黄昏")
        first_id = panel.selected_id
        self.send("因为光线很软")
        self.close_pet(self.exploration, self.window)
        self.make_pet()
        self.window.family_share_requested.emit()
        panel = self.exploration.family_share.panel
        self.assertEqual(panel.selected_id, first_id)
        self.assertEqual(panel.displayed_turns[0][0], "因为光线很软")
        new_topic = next(control for control in panel.findChildren(QPushButton) if control.text() == "新话题")
        QTest.mouseClick(new_topic, Qt.LeftButton)
        self.assertIsNone(panel.selected_id)
        self.send("我最近也爱听钢琴")
        self.assertNotEqual(panel.selected_id, first_id)
        self.assertEqual(panel.displayed_turns, ())
