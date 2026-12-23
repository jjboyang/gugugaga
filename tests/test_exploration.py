"""Exercise the local diary and a full outing over the app's real HTTP path."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
import random
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt, QUrl
from PySide6.QtGui import QHelpEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QToolTip

from pet.explore.exploration import (
    Activity, AgentConnection, BILIBILI_DOMAIN, DAILY_LIMIT_REACHED, DEEPSEEK_MODEL, DEEPSEEK_SEARCH_ENDPOINT,
    DIFY_ENDPOINT, Discovery, ExplorationDiary, ExplorationPicture, ExplorationQuotaWait,
    ExplorationSettings, ExplorationWebsite, OPENAI_ENDPOINT, choose_activity,
)
from pet.explore.exploration_agents import (
    DEEPSEEK_ASR_ENDPOINT, DEEPSEEK_CHAT_ENDPOINT, DEEPSEEK_FETCH_ENDPOINT, build_request, parse_result,
    parse_website_reaction, parse_website_search, website_links,
)
from pet.explore.exploration_controller import DAILY_INVITATION_LIMIT, ExplorationController, IDLE_BEFORE_EXPLORING
from pet.explore.exploration_growth import SHARE_HOLD_SECONDS
from pet.explore.exploration_panel import AgentConnectionDialog, AgentSettingsPanel, WebsiteSettingsPanel
from pet.explore.exploration_pictures import PictureCandidate, collect_pictures
from pet.explore.exploration_video import AudioSample, TimedText, VideoMaterial, _audio, _frames, _parse_captions, playback_url, video_page
from pet.motion.photo_share_motion import DURATION_SECONDS, REVEAL_SECONDS
from pet.motion.rig_animator import RigAnimator
from pet.window import PetWindow


WEB_RESULT = {
    "url": "https://example.org/seabirds",
    "title": "海边的一天",
    "evidence_kind": "article",
    "observation": "文章记录了海边的一次观鸟活动。",
    "reaction": "我想看看那只站在栏杆上的。",
    "next_topic": "海鸟怎样停在栏杆上",
}
VIDEO_RESULT = {
    "url": "https://example.org/coast/video",
    "title": "一段海岸影像",
    "evidence_kind": "metadata",
    "observation": "简介提到海鸟停在栏杆上。",
    "reaction": "这回先收藏一下。",
}
BILIBILI_URL = "https://www.bilibili.com/video/BV1TestFish/"
PICTURE_URL = "https://images.example.net/art.png"
PICTURE_REASON = "这张图里的海蓝色我想留着。"
LINKED_SITE = "birdnotes.example.org"
LINKED_PAGE = f"https://{LINKED_SITE}/shore"
BILIBILI_SEARCH_RESULT = {"results": [
    {"url": "https://www.bilibili.com.example.org/video/BV1FakeFish/", "title": "其他网站"},
    {"url": "https://www.bilibili.com/read/cv1", "title": "专栏文章"},
    {"url": BILIBILI_URL + "?spm_id_from=fixture", "title": "海边的小鸟", "snippet": "这是观鸟记录。"},
    {"url": BILIBILI_URL, "title": "重复结果"},
]}
BILIBILI_REACTION = {"choices": [{"message": {"content": json.dumps(
    {"choice": 1, "reaction": "鲸鲸，想看看是哪种小鸟。", "next_topic": "海边常见小鸟",
     "video_choice": 1, "site_choice": 1, "url": "https://www.example.org/ignored", "observation": "我看到了未证实的画面。",
     "picture_choice": 1, "picture_reason": PICTURE_REASON},
)}}]}
BILIBILI_PAGE = {"title": "海边的小鸟", "content": (
    f"视频简介推荐了[海边观鸟资料]({LINKED_PAGE}?from=video)。\n"
    "![截图](https://images.example.net/art.png)\n"
    "[另一个站内视频](https://www.bilibili.com/video/BV1MoreFish/)"
)}
LINKED_DOCUMENT = {"title": "岸边观鸟笔记", "content": "这里整理了岸边常见的小鸟。"}


def picture_bytes(format="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (320, 240), "#70a6dc").save(buffer, format=format)
    return buffer.getvalue()


class PictureCollectionTests(unittest.TestCase):
    def test_video_cover_comes_from_page_metadata_and_decodes(self):
        legacy_url = PICTURE_URL.replace("https:", "http:", 1)
        html = f'<meta property="og:image" content="{legacy_url}">'
        with patch("pet.explore.exploration_pictures._download", side_effect=[html.encode(), picture_bytes()]) as get:
            pictures = collect_pictures("", BILIBILI_URL, threading.Event())
        self.assertEqual([call.args[0] for call in get.call_args_list], [BILIBILI_URL, PICTURE_URL])
        picture, = pictures
        self.assertEqual((picture.url, picture.kind), (PICTURE_URL, "cover"))
        with Image.open(BytesIO(picture.jpeg)) as image:
            self.assertEqual(image.size, (320, 240))

    def test_article_uses_public_picture_links_and_skips_non_images(self):
        page = (
            "![不可用](https://127.0.0.1/image.png)\n"
            "![相对链接](/bird.png)\n"
            "![配图](https://images.example.net/art.png)"
        )
        with patch("pet.explore.exploration_pictures._download", side_effect=[b"<html>", picture_bytes()]) as get:
            pictures = collect_pictures(page, "https://example.org/articles/1", threading.Event())
        self.assertEqual([call.args[0] for call in get.call_args_list], ["https://example.org/bird.png", PICTURE_URL])
        self.assertEqual([p.url for p in pictures], [PICTURE_URL])


class VideoCollectionTests(unittest.TestCase):
    def test_local_network_failure_and_removal_have_distinct_outcomes(self):
        from pet.explore.exploration_video import _video_error, collect_video
        for line, expected, delay in (
                ("getaddrinfo failed: private-url", "网络", True),
                ("This video has been removed", "已删除", False),
                ("HTTP Error 403", "受限", True)):
            def failure(*args, issues, **kwargs):
                issues.append(_video_error(line.encode()))
                return None
            with patch("pet.explore.exploration_video._run", side_effect=failure), \
                    patch("pet.explore.exploration_video.importlib.util.find_spec", return_value=True):
                material = collect_video(video_page(BILIBILI_URL), threading.Event())
            self.assertEqual(material.access_failed, delay)
            self.assertIn(expected, material.status)
            self.assertNotIn("private-url", material.status)


    def test_bilibili_video_and_audio_send_a_browser_user_agent_before_the_input(self):
        video_url = "https://upos.example.bilivideo.com/video.m4s"
        audio_url = "https://upos.example.bilivideo.com/audio.m4s"
        cancelled, deadline = threading.Event(), time.monotonic() + 5
        with TemporaryDirectory() as tmp, patch("pet.explore.exploration_video._run", return_value=None) as run:
            _frames("ffmpeg", video_url, BILIBILI_URL, 0, 18, Path(tmp), cancelled, deadline)
            _audio("ffmpeg", audio_url, BILIBILI_URL, 0, 18, Path(tmp), cancelled, deadline)

        self.assertEqual(run.call_count, 2)
        for call, url in zip(run.call_args_list, (video_url, audio_url)):
            command = call.args[0]
            input_at = command.index("-i")
            self.assertIn("-user_agent", command[:input_at])
            user_agent_at = command.index("-user_agent")
            self.assertTrue(command[user_agent_at + 1].startswith("Mozilla/5.0 "))
            self.assertEqual(command[input_at + 1], url)

    def test_caption_times_and_playback_keep_the_original_part(self):
        source = video_page(BILIBILI_URL + "?p=3&spm_id_from=foo")
        self.assertEqual(source, ("BiliBili", BILIBILI_URL + "?p=3"))
        self.assertEqual(playback_url(source[1], 2520), BILIBILI_URL + "?p=3&t=2")
        self.assertEqual(playback_url("https://youtu.be/M7lc1UVf-VE", 2520),
                         "https://www.youtube.com/watch?v=M7lc1UVf-VE&t=2s")
        srt = ("1\r\n00:00:01,100 --> 00:00:03,350\r\n<i>一只白鹭</i>停在栏杆上。\r\n\r\n"
               "2\r\n00:01:00,000 --> 00:01:10,000\r\n远处的渔船。")
        self.assertEqual(_parse_captions(srt, [(0, 18)]),
                         [TimedText("subtitle", 1100, 3350, "一只白鹭停在栏杆上。")])

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is unavailable")
    def test_ffmpeg_decodes_real_video_and_audio_at_requested_times(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "fixture.mp4"
            subprocess.run([
                shutil.which("ffmpeg"), "-nostdin", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=12",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                "-t", "18", "-c:v", "mpeg4", "-c:a", "aac", "-threads", "1", str(source),
            ], check=True, timeout=15)
            cancelled, deadline = threading.Event(), time.monotonic() + 15
            args = (shutil.which("ffmpeg"), source, BILIBILI_URL, 2, 14, folder, cancelled, deadline)
            frames = _frames(*args, remote=False)
            self.assertEqual([frame.timestamp_ms for frame in frames], [3000, 9000, 15000])
            self.assertEqual(len({frame.jpeg for frame in frames}), 3)
            audio = _audio(*args, remote=False)
            self.assertEqual((audio.start_ms, audio.end_ms, audio.wav[:4]), (2000, 16000, b"RIFF"))


def openai_connection():
    return AgentConnection("ai", "网页 Agent", "openai", OPENAI_ENDPOINT, "gpt-5-mini", "web", True, True, True)


def deepseek_connection():
    return AgentConnection("ds", "B 站视频", "deepseek", DEEPSEEK_SEARCH_ENDPOINT,
                           DEEPSEEK_MODEL, "video", True, True, True)


class AgentProtocolTests(unittest.TestCase):
    def test_openai_request_and_cited_responses_shape(self):
        connection = openai_connection()
        body = build_request(connection, Activity("海鸥", "web", "海鸟"))
        self.assertEqual(body["tools"][0]["type"], "web_search")
        self.assertFalse(body["store"])
        output = {
            "status": "completed",
            "output": [
                {"type": "web_search_call", "status": "completed"},
                {"type": "message", "content": [{
                    "type": "output_text",
                    "text": "看到：岸边有记录。\n想法：想找海边的鸟。\n下次：无。\n证据：正文",
                    "annotations": [{"type": "url_citation", "url": WEB_RESULT["url"], "title": WEB_RESULT["title"]}],
                }]},
            ],
        }
        discovery = parse_result(connection, json.dumps(output))
        self.assertEqual(discovery.url, WEB_RESULT["url"])
        self.assertEqual(discovery.reaction, "想找海边的鸟。")
        self.assertEqual(discovery.next_topic, "")
        self.assertEqual(discovery.evidence_kind, "metadata")
        output["output"][0]["action"] = {"type": "open_page", "url": WEB_RESULT["url"]}
        self.assertEqual(parse_result(connection, json.dumps(output)).evidence_kind, "article")
        output["output"][1]["content"][0]["annotations"] = 99
        with self.assertRaisesRegex(ValueError, "没有返回"):
            parse_result(connection, json.dumps(output))

    def test_invalid_custom_result_is_rejected_and_metadata_survives(self):
        connection = replace(openai_connection(), provider="http", capability="video")
        for changes in ({"url": "file:///tmp/oops"}, {"url": "http://127.0.0.1"}, {"evidence_kind": "article"},
                        {"evidence_kind": []}, {"reaction": ""}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_result(connection, json.dumps(VIDEO_RESULT | changes))
        self.assertEqual(parse_result(connection, json.dumps(VIDEO_RESULT)).evidence_kind, "metadata")

    def test_dify_stream_uses_the_final_result_without_appending_deltas(self):
        connection = replace(openai_connection(), provider="dify", endpoint=DIFY_ENDPOINT, model="", capability="video")
        connection.validate()
        request = build_request(connection, Activity("海鸟视频", "video", "海鸟"))
        self.assertEqual(request["response_mode"], "streaming")
        self.assertIn("海鸟视频", request["query"])
        events = [{"event": "agent_message", "answer": "partial"},
                  {"event": "message", "answer": json.dumps(VIDEO_RESULT)},
                  {"event": "message_end"}]
        prefix = "".join("data: " + json.dumps(event) + "\r\n\r\n" for event in events[:-1])
        with self.assertRaisesRegex(ValueError, "没有返回完整"):
            parse_result(connection, prefix.encode())
        result = parse_result(connection, (prefix + "data: " + json.dumps(events[-1])).encode())
        self.assertEqual(result.url, VIDEO_RESULT["url"])

    def test_deepseek_requires_a_real_candidate_and_preserves_search_evidence(self):
        connection = deepseek_connection()
        connection.validate()
        with self.assertRaises(ValueError):
            replace(connection, endpoint=DIFY_ENDPOINT).validate()
        with self.assertRaises(ValueError):
            replace(connection, has_key=False).validate()
        activity = Activity("海鸟 OR site:example.org", "video", "海鸟")
        website = ExplorationWebsite(BILIBILI_DOMAIN)
        request = build_request(connection, activity, website=website)
        self.assertTrue(request["query"].endswith(" site:bilibili.com"))
        self.assertEqual(request["query"].count("site:"), 1)
        candidates = parse_website_search(json.dumps(BILIBILI_SEARCH_RESULT), website)
        self.assertEqual([entry["url"] for entry in candidates], [BILIBILI_URL])
        links = website_links(BILIBILI_PAGE["content"], [BILIBILI_DOMAIN])
        self.assertEqual([site["domain"] for site in links], [LINKED_SITE])
        discovery, learned = parse_website_reaction(json.dumps(BILIBILI_REACTION), candidates, links, activity)
        self.assertEqual(discovery.url, BILIBILI_URL)
        self.assertEqual(discovery.evidence_kind, "metadata")
        self.assertEqual(discovery.observation, "这是观鸟记录。")
        self.assertEqual(learned.domain, LINKED_SITE)
        self.assertEqual(learned.source_url, BILIBILI_URL)
        self.assertEqual(learned.link_url, LINKED_PAGE)
        _, no_link = parse_website_reaction(json.dumps(BILIBILI_REACTION), candidates, [], activity)
        self.assertIsNone(no_link)
        other = dict(candidates[0], url="https://www.bilibili.com/video/BV2TestFish/")
        other_choice = {"choices": [{"message": {"content": '{"choice":2,"site_choice":1,"reaction":"鲸鲸"}'}}]}
        discovery, wrong_page = parse_website_reaction(json.dumps(other_choice), candidates + [other], links, activity)
        self.assertEqual(discovery.url, other["url"])
        self.assertIsNone(wrong_page)
        fake_choice = {"choices": [{"message": {"content": '{"choice":99,"reaction":"鲸鲸"}'}}]}
        with self.assertRaisesRegex(ValueError, "没有选中"):
            parse_website_reaction(json.dumps(fake_choice), candidates, links, activity)


class AgentHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        received = raw if self.path == "/deepseek-asr" else json.loads(raw)
        self.server.received.append((self.path, received, self.headers.get("Authorization")))
        if self.path.startswith("/status/"):
            self.send_response(int(self.path.rsplit("/", 1)[1]))
            self.end_headers()
            return
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/video")
            self.end_headers()
            return
        if self.path == "/strict-agent" and "persona" in received:
            self.send_response(422)
            self.end_headers()
            return
        if self.path == "/vision-error":
            self.send_response(400)
            self.end_headers()
            return
        result = {
            "/answer": WEB_RESULT | {"observation": "观察员在退潮后看见它走到沙洲上。",
                                    "followup_answer": "退潮后，它去了沙洲。"},
            "/video": VIDEO_RESULT,
            "/deepseek-search": BILIBILI_SEARCH_RESULT,
            "/mixed-results": {"results": [
                {"url": f"https://www.bilibili.com/video/{bv}/", "title": bv, "snippet": "过期的简介。"}
                for bv in ("BV1AM411i7om", "BV1TestFish", "BV3Live", "BV4Other", "BV5Other")]},
            "/deleted": {"title": "视频去哪了呢？_哔哩哔哩_bilibili", "content": "视频内容已被UP主删除，视频无法观看。"},
            "/empty-page": {"content": ""},
            "/deepseek-empty": {"results": BILIBILI_SEARCH_RESULT["results"][:2]},
            "/deepseek-site-search": {"results": [
                {"url": "https://movie.ysjf.com/", "title": "观影信息发布平台"},
            ]},
            "/deepseek-bilibili-page": BILIBILI_PAGE,
            "/second-video": {"results": [{"url": BILIBILI_URL.replace("TestFish", "OtherFish"),
                                            "title": "第二段观察", "snippet": "另一段真实画面。"}]},
            "/motion-need": {"choices": [{"message": {"content": json.dumps({
                "choice": 1, "reaction": "我想把这个变化给你看。", "video_choice": 1,
                "share_need": {"purpose": "想让家人看看小鸟叼苔藓压实窝的样子",
                               "gap": "单张图看不出它叼回来和压实之间的先后变化",
                               "effect": "让动作按实际发生的顺序呈现", "anchor": 1},
            })}}]},
            "/deepseek-linked-page": LINKED_DOCUMENT,
            "/deepseek-chat": BILIBILI_REACTION,
            "/deepseek-asr": {"text": "它顺着潮水退去的方向往前走。", "duration_ms": 2800},
            "/deepseek-video-chat": {"choices": [{"message": {"content": json.dumps(
                {"choice": 1, "reaction": "鲸鲸，原来退潮后它会跟着水走。", "video_choice": 2,
                 "picture_choice": 1, "picture_reason": "我想记住它停在湿石头上的样子。"},
            )}}]},
        }.get(self.path, WEB_RESULT)
        body = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ExplorationPacingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.diary = ExplorationDiary(Path(folder.name) / "diary.sqlite3")
        self.addCleanup(self.diary.close)
        self.agent = AgentConnection("web", "Web", "http", "http://127.0.0.1/web", "model", "web",
                                     True, True, False)
        self.activity = Activity("海鸟", "web", "海鸟")
        self.morning = datetime(2026, 12, 8, 9)

    def reserve(self, moment, *, automatic=True, limit=30):
        return self.diary.reserve(self.agent, self.activity, moment.timestamp(),
                                  moment.date().isoformat(), limit, automatic=automatic)

    def finish_outings(self, moment, count, *, automatic=True, limit=30):
        for _ in range(count):
            self.diary.finish(self.reserve(moment, automatic=automatic, limit=limit))

    def test_repeated_afternoon_blocks_increase_tomorrows_reservation_once_up_to_ten(self):
        for offset, reservation in enumerate((0, 4, 6, 8, 10, 10)):
            with self.subTest(reservation=reservation):
                morning = self.morning + timedelta(days=offset)
                afternoon = morning.replace(hour=16)
                self.finish_outings(morning, 30 - reservation)
                if reservation:
                    with self.assertRaisesRegex(ExplorationQuotaWait, "12:00"):
                        self.reserve(morning)
                self.finish_outings(afternoon, reservation)
                for _ in range(2):
                    with self.assertRaisesRegex(ExplorationQuotaWait, DAILY_LIMIT_REACHED):
                        self.reserve(afternoon)
                self.assertEqual(self.diary.calls_on(morning.date().isoformat()), 30)

    def test_three_observed_underused_afternoons_reduce_the_reservation(self):
        self.finish_outings(self.morning, 30)
        with self.assertRaisesRegex(ExplorationQuotaWait, DAILY_LIMIT_REACHED):
            self.reserve(self.morning.replace(hour=14))

        # At least half the reserved rounds resets the low-use streak.
        for offset, afternoon_uses in ((1, 1), (2, 2), (3, 1), (5, 1), (6, 1)):
            morning = self.morning + timedelta(days=offset)
            self.finish_outings(morning, 26)
            with self.assertRaisesRegex(ExplorationQuotaWait, "12:00"):
                self.reserve(morning)
            self.finish_outings(morning.replace(hour=16), afternoon_uses)

        morning = self.morning + timedelta(days=7)
        self.finish_outings(morning, 28)
        with self.assertRaisesRegex(ExplorationQuotaWait, "留了 2 次"):
            self.reserve(morning)

    def test_lower_daily_limit_caps_the_reservation_and_manual_outings_use_the_shared_total(self):
        self.finish_outings(self.morning, 30)
        with self.assertRaisesRegex(ExplorationQuotaWait, DAILY_LIMIT_REACHED):
            self.reserve(self.morning.replace(hour=14))

        morning = self.morning + timedelta(days=1)
        self.finish_outings(morning, 2, limit=3)
        with self.assertRaisesRegex(ExplorationQuotaWait, "留了 1 次"):
            self.reserve(morning, limit=3)
        self.finish_outings(morning, 1, automatic=False, limit=3)
        with self.assertRaisesRegex(ValueError, DAILY_LIMIT_REACHED):
            self.reserve(morning, automatic=False, limit=3)


class ExplorationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        cls.server.received = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.server.received.clear()
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "diary.sqlite3"
        self.credentials = Mock()
        fixture = patch("pet.explore.exploration_pictures._download", return_value=b"")
        self.image_download = fixture.start()
        self.addCleanup(fixture.stop)
        video_fixture = patch("pet.explore.exploration_controller.collect_video", return_value=VideoMaterial())
        self.video_read = video_fixture.start()
        self.addCleanup(video_fixture.stop)
        self.make_pet()

    def make_pet(self):
        self.window = PetWindow()
        self.rig = Mock()
        self.controller = ExplorationController(
            self.window, self.rig, is_active=lambda: True,
            diary_path=self.path, credentials=self.credentials,
        )
        self.addCleanup(self.close_pet, self.controller, self.window)

    def close_pet(self, controller, window):
        if controller.closing:
            return
        controller.shutdown()
        if controller.panel:
            controller.panel.close()
        window.close()
        window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def connection(self, id, capability, *, background=True):
        endpoint = f"http://127.0.0.1:{self.server.server_port}/{id}"
        return AgentConnection(id, f"{id} Agent", "http", endpoint, f"{id}-research", capability, True, background, False)

    def finish_round(self):
        stop = time.monotonic() + 5
        while self.controller.outing is not None and time.monotonic() < stop:
            QTest.qWait(20)
        self.assertIsNone(self.controller.outing, "the exploration outing did not finish")

    def seed_personal_goal(self, agent):
        diary = self.controller.diary
        now = datetime.now()
        outing_id = diary.reserve(agent, Activity("找海鸟", agent.capability, "海鸟"),
                                  now.timestamp(), now.date().isoformat(), 20)
        diary.finish(outing_id, Discovery(
            WEB_RESULT["title"], WEB_RESULT["url"], "article", WEB_RESULT["observation"],
            WEB_RESULT["reaction"], WEB_RESULT["next_topic"],
        ))
        return diary.growth.next_goal()["id"]

    def test_personal_goal_uses_own_question_after_restart_and_shares_the_answer(self):
        agent = self.connection("answer", "web")
        self.assertEqual(self.controller.save_connection(agent, None, None), "")
        self.assertEqual(self.controller.save_settings(ExplorationSettings(True, 10)), "")
        goal_id = self.seed_personal_goal(agent)
        self.close_pet(self.controller, self.window)
        self.make_pet()
        self.controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
        self.controller._tick()
        self.finish_round()

        request = self.server.received[0][1]
        self.assertEqual(request["self_question"], WEB_RESULT["next_topic"])
        self.assertNotIn("user_question", request)
        goal, = self.controller.diary.growth.rows()
        self.assertEqual((goal["id"], goal["state"]), (goal_id, "done"))
        share = self.controller.diary.latest_unshared()
        self.window.show()
        self.controller._accept_invitation(share)
        self.assertEqual(share["goal_answer"], "退潮后，它去了沙洲。")
        self.assertIn("我接着去找了", self.window._speech_popup.reply.text)
        self.assertIn(share["goal_answer"], self.window._speech_popup.reply.text)

    def test_personal_project_grows_from_independent_sources_and_follows_up_after_restart(self):
        controller = self.controller
        diary = controller.diary
        agent = self.connection("web", "web")
        today = datetime.now()
        yesterday = today - timedelta(days=1)

        def note(date, discovery, activity=None):
            activity = activity or Activity("海鸟", "web", "海鸟")
            outing_id = diary.reserve(agent, activity, date.timestamp(), date.date().isoformat(), 10)
            diary.finish(outing_id, discovery, goal_id=activity.goal_id)
            return outing_id

        origin = Discovery(**WEB_RESULT, subject="海鸟", liked_detail="海风里会站稳")
        note(yesterday, origin)
        note(today, replace(origin, url=origin.url + "?utm_source=another", next_topic=""))
        note(today, replace(origin, url="https://example.com/preview", evidence_kind="metadata", next_topic=""))
        evidence = diary.db.execute("SELECT COUNT(*), COUNT(DISTINCT source) FROM exploration_project_evidence")
        self.assertEqual(tuple(evidence.fetchone()), (2, 1))
        note(today, replace(origin, url="https://example.net/nests", next_topic=""))
        self.assertIsNone(diary.db.execute("SELECT title FROM exploration_projects").fetchone())

        answer = replace(origin, url="https://example.org/field-note", subject="风中的鸟",
                         next_topic="海鸟怎么借海风？", followup_answer="它们会迎着风稳住身体。")
        answer_id = note(today, answer, diary.goal_activity(["web"]))
        self.assertEqual(diary.latest_unshared()["project_title"], "我的海鸟观察册")
        self.assertIsNone(diary.goal_activity(["web"]))
        self.close_pet(controller, self.window)
        self.make_pet()
        diary = self.controller.diary
        self.assertIsNone(diary.goal_activity(["web"]))
        note(today, replace(origin, url="https://example.com/other", next_topic="", subject="", liked_detail=""))
        activity = diary.goal_activity(["web"])
        self.assertEqual(activity.question, answer.next_topic)
        self.assertEqual(activity.previous_url, answer.url)

        self.window.show()
        entry = diary.latest_unshared()
        self.assertEqual(entry["id"], answer_id)
        self.controller._accept_invitation(entry)
        self.assertIn("「我的海鸟观察册」又多了一页。", self.window._speech_popup.reply.text)

    def test_reopening_an_old_source_does_not_count_as_a_new_project_day(self):
        diary = self.controller.diary
        agent = self.connection("web", "web")
        today = datetime.now()
        yesterday = today - timedelta(days=1)
        origin = Discovery(**WEB_RESULT, subject="海鸟", liked_detail="海风里会站稳")

        def note(date, discovery, activity=None):
            activity = activity or Activity("海鸟", "web", "海鸟")
            outing_id = diary.reserve(agent, activity, date.timestamp(), date.date().isoformat(), 10)
            diary.finish(outing_id, discovery, goal_id=activity.goal_id)

        note(yesterday, origin)
        note(yesterday, replace(origin, url="https://example.org/dunes", next_topic=""))
        note(yesterday, replace(origin, url="https://example.org/cliffs", next_topic="",
                                followup_answer="它会迎着风站稳。"), diary.goal_activity(["web"]))
        note(today, replace(origin, url="http://www.example.org/seabirds?utm_campaign=again", next_topic=""))
        self.assertEqual(diary.db.execute("SELECT COUNT(*) FROM exploration_projects").fetchone()[0], 0)
        note(today, replace(origin, url="https://example.org/marsh", next_topic=""))
        self.assertEqual(diary.db.execute("SELECT COUNT(*) FROM exploration_projects").fetchone()[0], 1)

    def test_explicit_share_feedback_keeps_the_note_and_changes_later_invitations(self):
        controller = self.controller
        diary = controller.diary
        now = datetime.now()
        day = now.date().isoformat()
        agent = self.connection("web", "web")
        activity = Activity("海鸟", "web", "海鸟")

        def note(date):
            outing_id = diary.reserve(agent, activity, date.timestamp(), date.date().isoformat(), 10)
            diary.finish(outing_id, Discovery(**WEB_RESULT))
            return outing_id

        yesterday = now - timedelta(days=1)
        original = note(yesterday)
        self.assertTrue(diary.growth.hold_discovery(original, yesterday))
        newest = note(now)
        diary.mark_shared(original)
        self.window.show()
        controller.invitation_day = day
        controller.next_invitation = 0
        now_mono = time.monotonic()
        controller.last_touch = now_mono - 60
        controller._maybe_invite(now_mono, day)
        prompt = controller.invitation
        self.assertEqual(prompt.defer_button.text(), "忙时先留着")
        with patch("pet.explore.exploration_controller.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            QTest.mouseClick(prompt.defer_button, Qt.LeftButton)
        self.assertEqual(diary.growth.sharing_feedback_days(), 2)
        self.assertIsNone(diary.latest_unshared(now=now.timestamp()))
        later = (now + timedelta(seconds=SHARE_HOLD_SECONDS + 1)).timestamp()
        self.assertEqual(diary.latest_unshared(now=later)["id"], newest)
        other = note(now)
        self.assertTrue(diary.mark_shared(other))
        self.assertEqual(diary.latest_unshared(now=later)["id"], newest)

        self.close_pet(controller, self.window)
        self.make_pet()
        controller = self.controller
        diary = controller.diary
        self.assertEqual(diary.growth.sharing_feedback_days(), 2)
        note(now)
        self.window.show()
        controller.invitation_day = day
        controller.next_invitation = 0
        controller.last_touch = now_mono - 60
        controller._maybe_invite(now_mono, day)
        self.assertIsNone(controller.invitation)
        self.assertNotEqual(controller.next_invitation, 0)
        controller.reset_sharing_behavior()
        self.assertEqual(diary.growth.sharing_feedback_days(), 0)
        self.assertEqual(diary.latest_unshared(now=later)["id"], newest)
        controller._maybe_invite(controller.next_invitation, day)
        self.assertIsNotNone(controller.invitation)
        controller._cancel_invitation()
        controller._accept_invitation(diary.latest_unshared(now=later))
        self.assertIn("你说先留着，我就收好啦。", self.window._speech_popup.reply.text)

    def test_alternatives_precede_install_request_and_only_confirmation_starts_package_manager(self):
        controller = self.controller
        agent = deepseek_connection()
        self.credentials.get.return_value = "deepseek-test-key"
        self.assertEqual(controller.save_connection(agent, None, "deepseek-test-key"), "")
        self.assertEqual(controller.save_settings(ExplorationSettings(daily_limit=10)), "")
        goal_id = self.seed_personal_goal(agent)
        self.video_read.return_value = VideoMaterial(needs_ffmpeg=True)
        paths = {
            DEEPSEEK_SEARCH_ENDPOINT: "/deepseek-search",
            DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
            DEEPSEEK_CHAT_ENDPOINT: "/deepseek-chat",
        }
        original_post = controller.network.post

        def post(request, body):
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{paths[request.url().toString()]}"))
            return original_post(request, body)

        command = ["/usr/local/bin/brew", "install", "ffmpeg"]
        with patch.object(controller.network, "post", side_effect=post), \
                patch("pet.explore.exploration_controller.shutil.which", return_value=None) as which, \
                patch("pet.explore.exploration_controller.ffmpeg_install_command", return_value=command), \
                patch("pet.explore.exploration_controller.subprocess.Popen") as launch:
            controller.start_exploring()
            self.finish_round()
            self.assertEqual(controller.diary.growth.rows()[0]["state"], "alternative")
            self.assertIsNone(controller.diary.growth.pending_install())
            self.assertTrue(controller.diary.growth.rows()[0]["video_url"])

            # Give her one outing of her own before the second attempt at the goal.
            controller.start_exploring()
            self.finish_round()
            controller.start_exploring()
            self.finish_round()
            self.assertEqual(controller.diary.growth.pending_install()["id"], goal_id)
            # The unusable video no longer teaches a new domain just from its snippet.
            self.assertEqual(self.server.received[-2][1]["url"], "https://www.bilibili.com/read/cv1")
            self.assertNotIn(LINKED_SITE, {site.domain for site in controller.diary.websites()
                                          if site.source_url == BILIBILI_URL})
            launch.assert_not_called()

            controller.last_touch -= 60
            controller.invitation_day = datetime.now().date().isoformat()
            controller.next_invitation = 0
            self.window.show()
            controller._maybe_invite(time.monotonic(), controller.invitation_day)
            self.assertIsNotNone(controller.invitation)
            self.assertIsNone(controller.diary.growth.pending_install())
            controller.open_capabilities(selected=("goal", goal_id))
            self.assertIn("需要 FFmpeg", controller.capability_panel.blocker.text())
            controller.capability_panel.close()
            controller._cancel_invitation()
            controller.open_panel()
            controller.panel.growth_button.click()
            panel = controller.growth_panel
            self.assertEqual(panel.primary.text(), "允许安装 FFmpeg")
            launch.assert_not_called()
            panel.primary.click()
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0], command)
            self.assertEqual(controller.diary.growth.rows()[0]["install_choice"], "approved")

            which.return_value = "/usr/local/bin/ffmpeg"
            launch.return_value.poll.return_value = 0
            controller._check_ffmpeg_install()
            goal = controller.diary.growth.rows()[0]
            self.assertEqual(goal["state"], "open")
            self.video_read.return_value = VideoMaterial(captions=[TimedText("subtitle", 0, 2000, "海鸟。")])
            controller.start_exploring()
            self.finish_round()
            self.assertEqual(self.server.received[-2][1]["url"], BILIBILI_URL)
            launch.assert_called_once()

    def test_declining_install_keeps_the_decision_after_restart(self):
        from pet.explore.exploration import ExplorationDiary

        agent = self.connection("video", "video")
        goal_id = self.seed_personal_goal(agent)
        diary = self.controller.diary
        with diary.db:
            diary.db.execute("""
                UPDATE exploration_goals SET state='waiting', video_url=? WHERE id=?
            """, (BILIBILI_URL, goal_id))
        with patch("pet.explore.exploration_controller.shutil.which", return_value=None):
            self.controller.open_growth()
            self.controller.growth_panel.alternative.click()
        reopened = ExplorationDiary(self.path)
        try:
            goal, = reopened.growth.rows()
            self.assertEqual((goal["state"], goal["install_choice"]), ("alternative", "skipped"))
            self.assertIsNone(reopened.growth.pending_install())
            activity = reopened.goal_activity(["video", "web"])
            self.assertEqual((activity.capability, activity.avoid_url), ("web", BILIBILI_URL))
        finally:
            reopened.close()

    def test_public_audio_is_discarded_before_request_without_opt_in(self):
        controller = self.controller
        controller.outing = SimpleNamespace(audio=[AudioSample(0, 1000, b"RIFFsample")])
        try:
            with patch.object(controller, "_post") as post, patch.object(controller, "_post_website_reaction") as react:
                controller._transcribe_next()
                self.assertFalse(controller.outing.audio)
                post.assert_not_called()
                react.assert_called_once_with()
        finally:
            controller.outing = None

    def test_transcription_timeout_records_stage_and_preserves_subtitles_without_reading_closed_reply(self):
        from PySide6.QtNetwork import QHostAddress, QTcpServer
        from pet.diagnostics import diagnostics

        # Hold the transcription connection open. All other stages have real local HTTP responses.
        silent = QTcpServer()
        self.assertTrue(silent.listen(QHostAddress.LocalHost))
        self.addCleanup(silent.close)
        diagnostics.start(self.path.parent / "logs")
        self.addCleanup(diagnostics.stop)
        controller = self.controller
        secret = "private-test-key"
        self.credentials.get.return_value = secret
        self.assertEqual(controller.save_connection(deepseek_connection(), None, secret), "")
        self.assertEqual(controller.save_settings(ExplorationSettings(transcribe_public_video=True)), "")
        self.video_read.return_value = VideoMaterial(
            captions=[TimedText("subtitle", 0, 2300, "海鸟的私密字幕")],
            audio=[AudioSample(0, 1000, b"RIFFprivate")],
        )
        send = controller.network.post
        paths = {DEEPSEEK_SEARCH_ENDPOINT: "/deepseek-search", DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
                 DEEPSEEK_CHAT_ENDPOINT: "/deepseek-chat"}

        def fixture(request, body):
            endpoint = request.url().toString()
            if endpoint == DEEPSEEK_ASR_ENDPOINT:
                request.setUrl(QUrl(f"http://127.0.0.1:{silent.serverPort()}/private"))
            else:
                request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{paths[endpoint]}"))
            return send(request, body)

        with patch.object(controller.network, "post", side_effect=fixture), \
                patch("pet.explore.exploration_controller.ASR_TIMEOUT_MS", 80):
            controller.start_exploring()
            self.finish_round()
        self.assertEqual(controller.diary.recent()[0]["evidence_kind"], "subtitle")
        target = self.path.parent / "export.log"
        diagnostics.export(target)
        rows = [json.loads(line) for line in target.read_text("utf-8").splitlines()]
        ends = [row for row in rows if row["event"] == "network.end"]
        self.assertEqual([row["stage"] for row in ends], ["search", "fetch", "transcribe", "reaction"])
        self.assertEqual(len({row["outing"] for row in ends}), 1)
        self.assertEqual(ends[2]["error"], "OperationCanceledError")
        self.assertFalse(ends[2]["readable"])
        self.assertEqual(ends[-1]["http"], 200)
        self.assertTrue(any(row.get("cause") == "timeout" for row in rows))
        self.assertNotIn("qt.network_read_closed", str(rows))
        self.assertEqual({r["domain"] for r in ends}, {BILIBILI_DOMAIN})
        for private in (secret, "海鸟的私密字幕", "RIFFprivate", "127.0.0.1", "BV1TestFish", "https://", "Bearer"):
            self.assertNotIn(private, str(rows))

    def test_music_topic_and_daughter_persona_reach_agent_with_legacy_fallback(self):
        self.controller.save_connection(self.connection("strict-agent", "web"), None, "")
        self.controller.music_topics = lambda _today: [("合唱", 1)]
        # Select music, then the only song.
        self.controller.rng.choices = Mock(side_effect=[["music"], ["合唱"]])
        self.controller.start_exploring()
        self.finish_round()
        first, fallback = [body for _, body, _ in self.server.received]
        self.assertIn("用户的女儿", first["persona"])
        self.assertIn("调皮捣蛋", first["persona"])
        self.assertIn("合唱", first["topic"])
        self.assertEqual(fallback["topic"], first["topic"])
        self.assertEqual(set(fallback), {"agent", "capability", "topic", "previous", "locale"})
        self.assertEqual(len(self.controller.diary.recent()), 1)

    def test_personal_taste_needs_evidence_and_independent_sources_across_days(self):
        diary = self.controller.diary
        agent = self.connection("web", "web")
        today = datetime.now()
        note = replace(Discovery(**WEB_RESULT), liked_detail="倒影里的灯光", next_topic="")
        for days, url, kind in ((4, BILIBILI_URL, "transcript"), (3, BILIBILI_URL + "?t=14", "transcript"),
                                (2, WEB_RESULT["url"], "article"), (1, LINKED_PAGE, "metadata")):
            moment = today - timedelta(days=days)
            outing_id = diary.reserve(agent, Activity("老街", "web", "老街"), moment.timestamp(),
                                      moment.date().isoformat(), 4)
            diary.finish(outing_id, replace(note, url=url, evidence_kind=kind))
        self.assertEqual(diary.personal_tastes(today.date()), [("倒影里的灯光", 2)])
        self.assertEqual(diary.personal_tastes((today - timedelta(days=4)).date()), [])
        self.assertEqual(diary.personal_tastes((today + timedelta(days=61)).date()), [])
        seeds = {"tastes": diary.personal_tastes(today.date()), "music": [("合唱", 1)], "videos": [("早市", 2)]}
        activities = [choose_activity([], ["video", "web"], random.Random(seed), **seeds) for seed in range(100)]
        self.assertTrue({"早市", "合唱", "倒影里的灯光"} < {a.interest for a in activities})
        self.assertTrue(all(a.capability == "video" for a in activities if a.interest == "早市"))

    def test_video_reading_across_different_entries_combines_by_subject(self):
        diary = self.controller.diary
        now = datetime.now()
        agent = self.connection("video", "video")
        for index, title in enumerate(("雨天逛早市", "老街早餐摊")):
            outing = diary.reserve(agent, Activity(title, "video", title), now.timestamp(), now.date().isoformat(), 4)
            result = VIDEO_RESULT | {"evidence_kind": "transcript", "title": title, "url": f"https://example.org/video/{index}", "subject": "早市小吃"}
            diary.finish(outing, parse_result(agent, json.dumps(result)), video_agent=True)
            diary.record_video_read(outing, now, 45)
        self.assertEqual(diary.watched_topics(now.date()), [("早市小吃", 4)])
        self.assertEqual(diary.personal_tastes(now.date()), [])

    def test_only_foreground_video_reading_changes_viewer_topics(self):
        diary = self.controller.diary
        now = datetime.now()
        agent = self.connection("video", "video")
        day = now.date().isoformat()
        for result in (replace(Discovery(**VIDEO_RESULT), evidence_kind="transcript"), Discovery(**WEB_RESULT)):
            outing = diary.reserve(agent, Activity("测试", "video", "测试"), now.timestamp(), day, 4)
            diary.finish(outing, result, video_agent=result.evidence_kind == "transcript")
        self.controller.open_panel()
        self.app.processEvents()
        panel = self.controller.panel
        self.assertIsNone(panel._read_since)  # The first note is an article.
        panel.history.setCurrentRow(1)
        self.assertIsNotNone(panel._read_since)
        since = panel._read_since
        self.controller._refresh()
        self.assertEqual(panel._read_since, since)
        panel.history.setCurrentRow(0)
        self.assertEqual(diary.watched_topics(now.date()), [])  # Just passing through.
        panel.history.setCurrentRow(1)
        panel._read_since -= 500
        panel.hide()
        self.assertIsNone(panel._read_since)
        self.assertEqual(diary.watched_topics(now.date()), [(VIDEO_RESULT["title"], 3)])
        self.assertEqual(diary.personal_tastes(now.date()), [])
        entry_id = diary.recent()[1]["id"]
        later = now.replace(hour=12, minute=0)
        diary.db.execute("UPDATE video_diary_reads SET last_read = ?", (later.timestamp(),))
        diary.record_video_read(entry_id, later + timedelta(seconds=50), 9)
        diary.record_video_read(entry_id, later + timedelta(minutes=20), 9)
        row = diary.db.execute("SELECT visits, seconds FROM video_diary_reads").fetchone()
        self.assertEqual(tuple(row), (2, 108))

    def test_reading_an_older_note_keeps_its_scroll_and_source_on_refresh(self):
        diary = self.controller.diary
        agent = self.connection("web", "web")
        now = datetime.now()
        for offset in (2, 1):
            item = diary.reserve(agent, Activity("海鸟", "web", "海鸟"), now.timestamp() - offset,
                                 now.date().isoformat(), 3)
            note = Discovery(**WEB_RESULT)
            if offset == 2:
                note = replace(note, title="第一次的探索", observation=note.observation * 25)
            else:
                note = replace(note, title="刚带回来的发现", url="https://example.org/recent")
            diary.finish(item, note)
        self.window.exploration_requested.emit()
        panel = self.controller.panel
        panel.resize(620, 420)
        panel.history.setCurrentRow(1)
        self.app.processEvents()
        scroll = panel.detail.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 0)
        scroll.setValue(scroll.maximum())
        self.controller._refresh()
        self.assertEqual(panel.detail.title.text(), "第一次的探索")
        self.assertGreater(scroll.value(), 0)
        self.assertTrue(panel.source.isVisible())
        with patch("pet.explore.exploration_panel.QDesktopServices.openUrl") as open_url:
            panel.source.click()
        self.assertEqual(open_url.call_args.args[0].toString(), WEB_RESULT["url"])

    def test_history_shows_more_entries_when_the_window_grows(self):
        diary = self.controller.diary
        agent = self.connection("web", "web")
        now = datetime.now()
        for index in range(12):
            entry = diary.reserve(agent, Activity("海鸟", "web", "海鸟"), now.timestamp() + index,
                                  now.date().isoformat(), 12)
            diary.finish(entry, replace(Discovery(**WEB_RESULT), title=f"探索记录 {index + 1}"))
        self.controller.open_panel()
        panel = self.controller.panel
        history = panel.history

        panel.resize(736, 420)
        self.app.processEvents()
        small_height = history.viewport().height()
        panel.resize(736, 680)
        self.app.processEvents()
        self.assertGreater(history.viewport().height(), small_height)
        sixth_row = history.visualItemRect(history.item(5))
        self.assertTrue(history.viewport().rect().contains(sixth_row))

        history.setCurrentRow(11)
        self.app.processEvents()
        self.assertTrue(history.viewport().rect().contains(history.visualItemRect(history.item(11))))
        self.assertEqual(panel.detail.title.text(), "探索记录 1")

    def test_history_title_tooltip_uses_its_own_background(self):
        diary = self.controller.diary
        now = datetime.now()
        entry = diary.reserve(self.connection("web", "web"), Activity("海鸟", "web", "海鸟"),
                              now.timestamp(), now.date().isoformat(), 3)
        title = "这是一条在探索记录列表里显示不全的长视频标题"
        diary.finish(entry, replace(Discovery(**WEB_RESULT), title=title))
        self.controller.open_panel()
        self.app.processEvents()

        history = self.controller.panel.history
        point = history.visualItemRect(history.item(0)).center()
        viewport = history.viewport()
        event = QHelpEvent(QEvent.ToolTip, point, viewport.mapToGlobal(point))
        expected_background = QToolTip.palette().color(QPalette.Inactive, QPalette.ToolTipBase)
        self.app.sendEvent(viewport, event)
        tooltip = next((widget for widget in self.app.topLevelWidgets()
                        if widget.windowType() == Qt.ToolTip and widget.isVisible()), None)
        self.assertIsNotNone(tooltip)
        self.addCleanup(tooltip.hide)
        self.assertEqual(QToolTip.text(), title)
        self.assertEqual(tooltip.palette().color(QPalette.Inactive, QPalette.ToolTipBase), expected_background)

    def test_open_exploration_panel_resets_daily_quota_at_local_midnight(self):
        controller = self.controller
        self.assertEqual(controller.save_connection(self.connection("web", "web"), None, None), "")
        self.assertEqual(controller.save_settings(ExplorationSettings(False, 1)), "")
        with patch("pet.explore.exploration_controller.datetime", wraps=datetime) as clock:
            yesterday = datetime(2026, 11, 21, 23, 59, 58)
            today = yesterday + timedelta(seconds=2)
            clock.now.return_value = yesterday
            controller.open_panel()
            panel = controller.panel
            panel.explore.click()
            self.finish_round()
            self.assertEqual(panel.quota.text(), "今日探索 1/1 轮")
            next_outing = controller.next_outing
            panel.explore.click()
            self.assertIn("次数用完", panel.status.text())
            self.assertEqual(len(self.server.received), 1)
            self.assertEqual(controller.next_outing, next_outing)

            clock.now.return_value = today
            controller._tick()
            self.assertEqual(panel.quota.text(), "今日探索 0/1 轮")
            self.assertEqual(panel.progress.value(), 0)
            self.assertFalse(panel.status.isVisible())
            self.assertEqual(panel.history.count(), 1)

            panel.explore.click()
            self.finish_round()
            self.assertEqual(panel.quota.text(), "今日探索 1/1 轮")
            self.assertEqual(len(self.server.received), 2)
            self.assertEqual(controller.diary.calls_on(yesterday.date().isoformat()), 1)
            self.assertEqual(controller.diary.calls_on(today.date().isoformat()), 1)
            self.assertEqual(panel.history.count(), 2)

    def test_automatic_exploration_learns_from_a_missed_afternoon_and_releases_in_batches(self):
        controller = self.controller
        agent = self.connection("web", "web")
        activity = Activity("海鸟", "web", "海鸟")
        day_one = datetime(2026, 12, 8, 11)
        day_two = day_one + timedelta(days=1)
        self.assertEqual(controller.save_connection(agent, None, None), "")
        self.assertEqual(controller.save_settings(ExplorationSettings(True, 30, False)), "")

        def seed(moment, count):
            diary = self.controller.diary
            for _ in range(count):
                diary.finish(diary.reserve(agent, activity, moment.timestamp(), moment.date().isoformat(), 30))

        seed(day_one, 30)
        controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
        with patch("pet.explore.exploration_controller.datetime", wraps=datetime) as clock:
            clock.now.return_value = day_one
            controller._tick()
            noon = day_one.replace(hour=12)
            self.assertEqual(controller._automatic_quota_wait[0], noon)

            clock.now.return_value = day_one.replace(hour=14)
            controller.next_outing = 0
            self.rig.can_show_exploration.return_value = False
            controller._tick()
            self.assertIsNone(controller._automatic_quota_wait)
            self.rig.can_show_exploration.return_value = True
            controller._tick()
            self.assertEqual(controller._automatic_quota_wait[0], day_two.replace(hour=0))
            self.assertEqual(self.server.received, [])

            self.close_pet(controller, self.window)
            self.make_pet()
            controller = self.controller
            seed(day_two, 26)
            clock.now.return_value = day_two
            controller.open_panel()
            controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
            controller._tick()
            self.assertIn("留了 4 次，12:00", controller.panel.status.text())
            self.assertEqual(self.server.received, [])

            clock.now.return_value = day_two.replace(hour=12)
            controller.next_outing = 0
            controller._tick()
            self.finish_round()
            self.assertEqual(controller.panel.quota.text(), "今日探索 27/30 轮")

            seed(day_two.replace(hour=12, minute=30), 1)
            clock.now.return_value = day_two.replace(hour=14)
            controller.next_outing = 0
            controller._tick()
            self.assertIn("留了 2 次，15:00", controller.panel.status.text())
            self.assertEqual(len(self.server.received), 1)

            clock.now.return_value = day_two.replace(hour=15)
            controller.next_outing = 0
            controller._tick()
            self.finish_round()
            self.assertEqual(controller.panel.quota.text(), "今日探索 29/30 轮")
            self.assertEqual(len(self.server.received), 2)

    def test_desktop_menu_omits_hook_configuration_for_both_characters(self):
        for character in ("dafeiyu", "penguin"):
            with self.subTest(character=character):
                self.window.set_character(character)
                self.window.contextMenuEvent(None)
                popup = self.app.activePopupWidget()
                try:
                    names = [item.text() for item in popup.findChildren(QPushButton)]
                    self.assertIn("设置", names)
                    self.assertFalse(any("hook" in name.lower() for name in names))
                finally:
                    popup.close()
                    self.app.processEvents()

    def test_idle_outing_follows_a_saved_thread_on_another_agent_after_restart(self):
        web = self.connection("web", "web")
        video = self.connection("video", "video", background=False)
        self.assertEqual(self.controller.save_connection(web, None, None), "")
        self.assertEqual(self.controller.save_connection(video, None, None), "")
        self.assertEqual(self.controller.save_settings(ExplorationSettings(True, 2)), "")

        self.controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
        self.controller._tick()
        self.assertIsNotNone(self.controller.reply)
        self.finish_round()
        self.assertEqual(self.server.received[0][0], "/web")
        self.assertEqual(self.server.received[0][1]["previous"], {})
        self.rig.set_exploring.assert_any_call(True)
        self.rig.set_exploring.assert_called_with(False)
        self.assertEqual(self.controller.diary.recent()[0]["next_topic"], WEB_RESULT["next_topic"])
        self.close_pet(self.controller, self.window)

        self.make_pet()
        self.assertEqual(len(self.controller.diary.connections()), 2)
        self.assertEqual(self.controller.save_connection(replace(web, enabled=False), web, None), "")
        self.window.exploration_requested.emit()
        self.assertEqual(self.controller.panel.history.count(), 1)
        self.controller.panel.explore.click()
        self.finish_round()
        path, request, authorization = self.server.received[1]
        self.assertEqual(path, "/video")
        self.assertIsNone(authorization)
        self.assertEqual(request["topic"], WEB_RESULT["next_topic"])
        self.assertEqual(request["previous"]["url"], WEB_RESULT["url"])
        self.assertEqual(self.controller.panel.history.count(), 1)
        self.assertIn("只找到了标题或简介", self.controller.status)
        self.controller.start_exploring()
        self.assertIsNone(self.controller.reply)
        self.assertIn("次数用完", self.controller.status)
        self.assertEqual(len(self.server.received), 2)

    def test_ignored_invitation_retries_later_and_a_click_shares_the_note(self):
        controller = self.controller
        diary = controller.diary
        date = datetime.now()
        day = date.date().isoformat()
        activity = Activity("海鸟", "web", "海鸟")
        agent = self.connection("web", "web")
        outing_id = diary.reserve(agent, activity, date.timestamp(), day, 3)
        diary.finish(outing_id, Discovery(**WEB_RESULT))
        self.window.show()
        now = time.monotonic()
        controller._maybe_invite(now, day)
        self.assertIsNone(controller.invitation)
        self.assertGreater(controller.next_invitation, now)

        self.rig.can_show_exploration.return_value = False
        controller._maybe_invite(controller.next_invitation, day)
        self.assertIsNone(controller.invitation)
        self.rig.can_show_exploration.return_value = True
        choice = Mock(side_effect=("knock", "wave"))
        with patch.object(controller.rng, "choice", choice):
            controller._maybe_invite(controller.next_invitation, day)
            prompt = controller.invitation
            self.assertEqual(prompt.reply.text, "在吗？")
            self.rig.start_exploration_gesture.assert_called_with("knock", prompt)
            prompt.fade_out()
            self.assertFalse(prompt.accept_answer())
            QTest.qWait(250)
            self.assertIsNone(controller.invitation)
            self.assertEqual(diary.growth.sharing_feedback_days(), 0)
            self.assertEqual(diary.latest_unshared()["id"], outing_id)
            QTest.mouseClick(self.window, Qt.LeftButton, pos=self.window.rect().center())
            self.assertIsNone(self.window._speech_popup)

            controller._maybe_invite(controller.next_invitation - 1, day)
            self.assertIsNone(controller.invitation)
            controller._maybe_invite(controller.next_invitation, day)
            self.rig.start_exploration_gesture.assert_called_with("wave", controller.invitation)
            QTest.mouseClick(self.window, Qt.LeftButton, pos=self.window.rect().center())

        self.assertIsNone(controller.invitation)
        self.assertIsNone(diary.latest_unshared())
        share = self.window._speech_popup
        self.assertEqual(share.reply.text, WEB_RESULT["reaction"] + "\n" + WEB_RESULT["observation"])
        self.assertEqual(share.answer_button.text(), "我还想知道…")
        self.assertTrue(share.isVisible())
        self.assertIsNone(controller.panel)

    def test_question_from_bubble_survives_restart_and_answer_has_sharing_priority(self):
        controller, diary = self.controller, self.controller.diary
        now = datetime.now()
        day = now.date().isoformat()
        agent = self.connection("answer", "web")
        controller.save_connection(agent, None, "")
        source = diary.reserve(agent, Activity("海鸟", "web", "海鸟"), now.timestamp(), day, 3)
        diary.finish(source, Discovery(**WEB_RESULT))
        self.window.show()
        controller._accept_invitation(diary.latest_unshared())
        bubble = self.window._speech_popup
        QTest.mouseClick(bubble.answer_button, Qt.LeftButton)
        self.assertFalse(bubble._hold_timer.isActive())
        question = "退潮后它去了哪里？"
        bubble.question_edit.setText(question)
        QTest.keyClick(bubble.question_edit, Qt.Key_Return)
        self.assertEqual(diary.pending_question()["question"], question)
        self.close_pet(controller, self.window)
        self.make_pet()
        controller, diary = self.controller, self.controller.diary
        controller.start_exploring()
        self.finish_round()
        request = self.server.received[-1][1]
        self.assertEqual(request["previous"]["url"], WEB_RESULT["url"])
        self.assertEqual(request["user_question"], question)
        self.assertIsNone(diary.pending_question())
        ordinary = diary.reserve(agent, Activity("小吃", "web", "小吃"), now.timestamp(), day, 3)
        diary.finish(ordinary, Discovery(**WEB_RESULT))
        reply = diary.latest_unshared()
        self.assertEqual(reply["answer"], "退潮后，它去了沙洲。")
        self.window.show()
        controller._accept_invitation(reply)
        self.assertIn(question, self.window._speech_popup.reply.text)
        self.assertIn(reply["answer"], self.window._speech_popup.reply.text)
        self.assertIsNone(controller.panel)
        self.assertEqual(diary.latest_unshared()["id"], ordinary)

    def test_unanswered_attempt_leaves_room_to_roam_and_replacement_ignores_stale_reply(self):
        diary = self.controller.diary
        agent = self.connection("web", "web")
        now = datetime.now()
        normal = Activity("海鸟", "web", "海鸟")
        def reserve(activity):
            return diary.reserve(agent, activity, now.timestamp(), now.date().isoformat(), 10)
        source = reserve(normal)
        diary.finish(source, Discovery(**WEB_RESULT))
        diary.mark_shared(source)
        diary.remember_question(source, "它去哪了？")
        task = diary.question_activity(["web"])
        attempt = reserve(task)
        diary.finish(attempt, Discovery(**VIDEO_RESULT, followup_answer="只看简介猜的"), question_id=task.question_id)
        self.assertIsNone(diary.question_activity(["web"]))
        self.assertIsNone(diary.latest_unshared())
        ordinary = reserve(normal)
        diary.finish(ordinary, Discovery(**WEB_RESULT))
        retry = diary.question_activity(["web"])
        attempt = reserve(retry)
        diary.remember_question(source, "冬天也来吗？", retry.question_id)
        diary.finish(attempt, Discovery(**WEB_RESULT, followup_answer="旧问题的答案"), question_id=retry.question_id)
        self.assertEqual(diary.latest_unshared()["id"], ordinary)
        self.assertEqual(diary.pending_question()["question"], "冬天也来吗？")

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is unavailable")
    def test_discovers_method_from_an_outing_then_reuses_it_on_a_different_video(self):
        from pet.explore import exploration_methods, exploration_video

        executable = shutil.which("ffmpeg")
        videos = []
        for n, generator in enumerate(("testsrc2", "testsrc")):
            video = Path(self.folder.name) / f"{n}.mp4"
            subprocess.run([executable, "-loglevel", "error", "-f", "lavfi", "-i",
                            f"{generator}=size=320x180:rate=16", "-t", "4", "-c:v", "mpeg4",
                            "-threads", "1", str(video)], check=True, timeout=15)
            videos.append(video)
        original_input = exploration_video._input
        key = "fixture-deepseek-key"
        self.credentials.get.return_value = key
        self.controller.save_connection(deepseek_connection(), None, key)
        self.assertEqual(self.controller.diary.methods.learned(), [])
        images = []
        for n, video in enumerate(videos):
            if n:
                self.close_pet(self.controller, self.window)
                self.make_pet()
            controller = self.controller
            diary = controller.diary
            self.video_read.return_value = VideoMaterial(
                captions=[TimedText("subtitle", 1500, 2500, "它开始往前移动。")],
                stream=("https://upos.example.bilivideo.com/video.m4s", 4.0))
            paths = {DEEPSEEK_CHAT_ENDPOINT: "/motion-need", DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
                     DEEPSEEK_SEARCH_ENDPOINT: "/second-video" if n else "/deepseek-search"}
            send = controller.network.post

            def post(request, body):
                request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{paths[request.url().toString()]}"))
                return send(request, body)

            def local_input(ffmpeg, url, page, start, *, remote):
                self.assertTrue(remote)
                self.assertAlmostEqual(start, 0.25)
                return original_input(ffmpeg, video, page, start, remote=False)

            with patch.object(controller.network, "post", side_effect=post), \
                    patch.object(exploration_video, "_input", side_effect=local_input), \
                    patch.object(exploration_methods, "plan", wraps=exploration_methods.plan) as planner:
                controller.start_exploring()
                self.finish_round()
                deadline = time.monotonic() + 7
                while controller.practice_job and time.monotonic() < deadline:
                    time.sleep(0.025)
                    self.app.processEvents()
                    controller._check_practice()
                self.assertIsNone(controller.practice_job)
                if n:
                    self.assertTrue(any(len(call.args) > 1 and call.args[1] == ["sample_frames", "loop_frames"]
                                        for call in planner.call_args_list))
            row, = diary.methods.learned()
            self.assertEqual(row["uses"], n + 1)
            note = diary.latest_unshared()
            self.assertIn("OtherFish" if n else "TestFish", note["url"])
            artifact = diary.methods.artifact(note["id"])
            images.append(artifact["artifact"])
            with Image.open(BytesIO(images[-1])) as image:
                self.assertEqual(image.format, "GIF")
                self.assertGreater(image.n_frames, 1)
            controller.open_panel()
            self.assertEqual(controller.panel.detail.picture_heading.text(), "我做的动图")
            controller.open_capabilities()
            self.assertIn(f"成功 {n + 1} 次", controller.capability_panel.learned_methods.text())
            controller.capability_panel.close()
            controller.panel.close()
            self.window.show()
            self.rig.social.show_exploration_photo.return_value = False
            controller._accept_invitation(note)
            bubble = self.window._speech_popup
            self.assertIsNotNone(bubble.movie)
            QTest.qWait(300)
            self.assertGreater(bubble.movie.currentFrameNumber(), 0)
        self.assertNotEqual(*images)

    def test_missing_practice_tool_waits_for_approval_then_retries_the_original_moment(self):
        from pet.explore.exploration_methods import ShareNeed

        controller = self.controller
        diary = controller.diary
        agent = deepseek_connection()
        self.assertEqual(controller.save_connection(agent, None, "deepseek-test-key"), "")
        activity = Activity("想看看水里的变化", "video", "水鸟")
        need = ShareNeed("想对照水位", "单看一张记不准", "comparison", 2100)
        now = datetime.now()
        entry_id = diary.reserve(agent, activity, now.timestamp(), now.date().isoformat(), 3)
        diary.finish(entry_id, replace(Discovery(**VIDEO_RESULT), url=BILIBILI_URL, evidence_kind="subtitle", share_need=need),
                     method_agent=agent.id, method_domain=BILIBILI_DOMAIN)
        command = ["/usr/local/bin/brew", "install", "ffmpeg"]
        frames = [Image.new("RGB", (256, 144), color) for color in ("blue", "green")]
        with patch("pet.explore.exploration_controller.shutil.which", return_value=None) as which, \
                patch("pet.explore.exploration_controller.ffmpeg_install_command", return_value=command), \
                patch("pet.explore.exploration_controller.subprocess.Popen") as launch, \
                patch("pet.explore.exploration_video.read_motion_frames", return_value=frames) as read:
            controller._check_practice()
            controller.open_capabilities()
            self.assertTrue(controller.capability_panel.action.isVisible())
            self.assertEqual(diary.methods.waiting()["outing_id"], entry_id)
            self.assertFalse(diary.methods.learned())
            launch.assert_not_called()
            read.assert_not_called()
            controller.capability_panel.action.click()
            self.assertEqual(launch.call_args.args[0], command)
            which.return_value = "/usr/local/bin/ffmpeg"
            launch.return_value.poll.return_value = 0
            controller._check_ffmpeg_install()
            controller._check_practice()
            deadline = time.monotonic() + 3
            while controller.practice_job and time.monotonic() < deadline:
                time.sleep(0.02)
                controller._check_practice()
            self.assertEqual(read.call_args.args[0], (BILIBILI_URL, 2100, None))
            self.assertEqual(diary.methods.learned()[0]["uses"], 1)
            with Image.open(BytesIO(diary.methods.artifact(entry_id)["artifact"])) as image:
                self.assertEqual(image.size, (512, 144))
            launch.assert_called_once()

    def test_recognized_detail_gets_eager_gesture_and_new_photo_can_be_playful(self):
        controller, diary = self.controller, self.controller.diary
        agent = self.connection("web", "web")
        today = datetime.now()
        photo = ExplorationPicture(PICTURE_URL, "figure", PICTURE_REASON, picture_bytes("JPEG"))
        note = replace(Discovery(**WEB_RESULT), picture=photo, liked_detail="湿羽毛")
        for days_ago, url, style in ((3, WEB_RESULT["url"], "peek"), (0, LINKED_PAGE, "eager")):
            day = today - timedelta(days=days_ago)
            outing = diary.reserve(agent, Activity("海鸟", "web", "海鸟"), day.timestamp(), day.date().isoformat(), 3)
            diary.finish(outing, replace(note, url=url))
            with patch.object(controller.rng, "random", return_value=0.1):
                controller._accept_invitation(diary.latest_unshared())
            self.assertEqual(self.rig.social.show_exploration_photo.call_args.args[2], style)

    def test_invitation_reveals_the_saved_photo_after_looking_through_prints(self):
        controller = self.controller
        assets = Path(__file__).resolve().parents[1] / "pet" / "characters" / "dafeiyu" / "rig"
        rig = RigAnimator(SimpleNamespace(current_phase="idle", notify_user_activity=lambda: None),
                          self.window, assets, parent=self.window)
        controller.rig = rig
        controller.rng.random = lambda: 0.8  # Standard rummage timing for the interruption check.
        self.window.show()
        rig.set_enabled(True)
        rig.timer.stop()
        diary = controller.diary
        now = datetime.now()
        day = now.date().isoformat()
        outing_id = diary.reserve(self.connection("web", "web"), Activity("海鸟", "web", "海鸟"),
                                  now.timestamp(), day, 3)
        picture = ExplorationPicture(PICTURE_URL, "article", PICTURE_REASON, picture_bytes("JPEG"))
        diary.finish(outing_id, replace(Discovery(**WEB_RESULT), picture=picture))
        controller._maybe_invite(time.monotonic(), day)

        controller._maybe_invite(controller.next_invitation, day)
        QTest.mouseClick(controller.invitation.answer_button, Qt.LeftButton)
        rig._paint(0.45)
        self.assertEqual(rig.social.kind, "exploration_photo")
        self.assertIsNone(self.window._speech_popup)
        rig.cancel_interaction()
        rig._paint(REVEAL_SECONDS)
        self.assertIsNone(self.window._speech_popup)
        self.assertEqual(diary.latest_unshared()["id"], outing_id)

        controller._maybe_invite(controller.next_invitation, day)
        QTest.mouseClick(controller.invitation.answer_button, Qt.LeftButton)
        rig._paint(REVEAL_SECONDS - 0.12)
        self.assertEqual(rig.social.kind, "exploration_photo")
        self.assertIsNone(self.window._speech_popup)
        rig._paint(0.14)
        share = self.window._speech_popup
        self.assertTrue(share.isVisible())
        self.assertEqual(share.reply.text, PICTURE_REASON)
        self.assertEqual(share.image.size().toTuple(), (320, 240))
        self.assertEqual(share.answer_button.text(), "我还想知道…")
        self.assertIsNone(controller.panel)
        self.assertIsNone(diary.latest_unshared())
        rig._paint(DURATION_SECONDS - REVEAL_SECONDS)
        self.assertEqual(rig.social.kind, "")
        self.assertIs(self.window._speech_popup, share)

    def test_automatic_and_manual_outings_render_the_tablet_and_release_it(self):
        controller = self.controller
        assets = Path(__file__).resolve().parents[1] / "pet" / "characters" / "dafeiyu" / "rig"
        rig = RigAnimator(SimpleNamespace(current_phase="idle"), self.window, assets, parent=self.window)
        sound_effect = Mock()
        controller.rig = rig
        self.window.show()
        rig.set_enabled(True)
        rig.timer.stop()
        self.assertEqual(controller.save_connection(self.connection("web", "web"), None, None), "")
        self.assertEqual(controller.save_settings(ExplorationSettings(True, 2)), "")

        with patch.dict("sys.modules", {"PySide6.QtMultimedia": SimpleNamespace(QSoundEffect=sound_effect)}), \
                patch.object(rig.pomodoro_renderer, "apply_pose", wraps=rig.pomodoro_renderer.apply_pose) as pose:
            controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
            rig.set_work_mode(True)
            rig.set_work_action("typing")
            controller._tick()
            self.assertIsNone(controller.outing)
            rig.set_work_action()
            controller._tick()
            self.assertTrue(controller.outing.automatic)
            rig._paint(0.05)
            self.assertEqual(pose.call_args.args[1], "browsing")
            self.finish_round()
            rig._paint(0.05)
            self.assertEqual(pose.call_args.args[1], "browsing", "a fast reply leaves time to see the tablet")
            rig.set_work_mode(False)

            controller.open_panel()
            controller.panel.explore.click()
            self.assertFalse(controller.outing.automatic)
            rig._paint(0.05)
            self.assertEqual(pose.call_args.args[1], "browsing")
            rig._exploration_elapsed = 4.43
            rig._paint(0.05)
            self.assertEqual(pose.call_args.args[1], "browsing")
            self.finish_round()
            pose.reset_mock()
            rig._paint(0.05)
            pose.assert_not_called()
            sound_effect.assert_not_called()

    def test_invitation_limit_survives_restart_and_resets_on_a_new_local_day(self):
        day = "2026-11-23"
        for _ in range(DAILY_INVITATION_LIMIT):
            self.assertTrue(self.controller.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT))
        self.assertEqual(self.controller.save_settings(ExplorationSettings(invite_to_share=False)), "")
        self.close_pet(self.controller, self.window)
        self.make_pet()
        diary = self.controller.diary
        self.assertFalse(diary.settings().invite_to_share)
        self.assertFalse(diary.reserve_invitation(day, DAILY_INVITATION_LIMIT))
        self.assertTrue(diary.reserve_invitation("2026-11-24", DAILY_INVITATION_LIMIT))

    def test_authentication_is_stored_only_in_credentials(self):
        secret = "example-test-secret"
        conn = openai_connection()
        self.assertEqual(self.controller.save_connection(conn, None, secret), "")
        self.credentials.set.assert_called_once_with(conn.id, secret)
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        self.controller.open_panel()
        settings = AgentSettingsPanel(self.controller, self.controller.panel)
        self.assertEqual(settings.agents.count(), 1)
        edit = AgentConnectionDialog(self.controller, conn, settings)
        self.assertEqual(edit.key.text(), "")
        self.assertIn("钥匙串", edit.key.placeholderText())

    def test_daily_limit_fits_the_editor_and_saves_from_agent_settings(self):
        self.assertIn("1 到 30", self.controller.save_settings(ExplorationSettings(daily_limit=31)))
        self.assertEqual(self.controller.save_settings(ExplorationSettings(daily_limit=30)), "")
        settings = AgentSettingsPanel(self.controller, self.window)
        font = settings.limit.font()
        font.setPixelSize(24)
        settings.limit.setFont(font)
        settings.show()
        self.addCleanup(settings.close)
        self.app.processEvents()

        editor = settings.limit.lineEdit()
        metrics = editor.fontMetrics()
        self.assertEqual(editor.text(), f"{settings.limit.locale().toString(30)} 轮")
        self.assertGreater(editor.width(), metrics.horizontalAdvance(editor.text()))
        self.assertGreaterEqual(editor.height(), metrics.height())
        buttons = {item.accessibleName(): item for item in settings.findChildren(QPushButton)}
        self.assertFalse(buttons["增加每日探索上限"].isEnabled())
        buttons["减少每日探索上限"].click()
        self.assertEqual(settings.limit.value(), 29)
        self.assertTrue(buttons["增加每日探索上限"].isEnabled())

        settings.limit.selectAll()
        QTest.keyClicks(settings.limit, "1")
        save = next(item for item in settings.findChildren(QPushButton) if item.text() == "保存探索设置")
        save.click()
        self.assertEqual(self.controller.diary.settings().daily_limit, 1)
        reopened = AgentSettingsPanel(self.controller, self.window)
        self.addCleanup(reopened.close)
        minus = next(item for item in reopened.findChildren(QPushButton)
                     if item.accessibleName() == "减少每日探索上限")
        self.assertFalse(minus.isEnabled())

    def test_previous_maximum_upgrades_once_and_keeps_todays_usage(self):
        controller = self.controller
        diary = controller.diary
        old_settings = ExplorationSettings(automatic=True, daily_limit=20, invite_to_share=False)
        diary.save_settings(old_settings)
        diary.db.execute("PRAGMA user_version = 0")

        now = datetime.now()
        day = now.date().isoformat()
        agent = self.connection("web", "web")
        activity = Activity("海鸟", "web", "海鸟")
        for _ in range(20):
            diary.finish(diary.reserve(agent, activity, now.timestamp(), day, old_settings.daily_limit))

        self.close_pet(controller, self.window)
        self.make_pet()
        diary = self.controller.diary
        settings = diary.settings()
        self.assertEqual(settings, replace(old_settings, daily_limit=30))
        self.assertEqual(diary.calls_on(day), 20)
        for _ in range(10):
            diary.finish(diary.reserve(agent, activity, now.timestamp(), day, settings.daily_limit))
        self.assertEqual(diary.calls_on(day), 30)
        with self.assertRaisesRegex(ValueError, DAILY_LIMIT_REACHED):
            diary.reserve(agent, activity, now.timestamp(), day, settings.daily_limit)

        diary.save_settings(old_settings)
        self.close_pet(self.controller, self.window)
        self.make_pet()
        self.assertEqual(self.controller.diary.settings(), old_settings)

    def test_old_short_link_is_migrated_without_forgetting_removed_youtube(self):
        canonical = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        short = "https://youtu.be/M7lc1UVf-VE?si=private&t=20"
        diary = self.controller.diary
        with diary.db:
            diary.db.execute("INSERT INTO exploration_websites(domain, kind, link_url) VALUES (?, ?, ?)",
                             ("youtu.be", "learned", short))
        self.close_pet(self.controller, self.window)
        self.make_pet()
        diary = self.controller.diary
        self.assertEqual([w.domain for w in diary.websites()], [BILIBILI_DOMAIN, "youtube.com"])
        self.assertEqual(diary.websites()[-1].link_url, canonical)
        diary.remove_website("youtube.com")
        self.assertEqual(website_links(short, diary.known_website_domains()), [])
        diary.add_website(short)
        self.assertEqual(diary.websites()[-1].link_url, canonical)
        self.assertEqual(website_links(short, [BILIBILI_DOMAIN])[0]["url"], canonical)
        results = parse_website_search(json.dumps({"results": [
            {"url": short, "title": "短链"}, {"url": canonical, "title": "同一条"},
            {"url": "https://youtu.be.invalid/M7lc1UVf-VE", "title": "无效"},
        ]}), ExplorationWebsite("youtube.com"))
        self.assertEqual([row["url"] for row in results], [canonical])

    def test_legacy_summaries_stay_visible_but_never_shared_or_used_as_tastes(self):
        c = self.controller
        diary = c.diary
        now = datetime.now()
        def reserve():
            return diary.reserve(deepseek_connection(), Activity("鸟", "video", "鸟"),
                                 now.timestamp(), now.date().isoformat(), 10)
        entry = reserve()
        diary.finish(entry, replace(Discovery(**VIDEO_RESULT), url=BILIBILI_URL, liked_detail="旧简介"))
        self.assertEqual(diary.recent(), [])
        self.assertIsNone(diary.db.execute("SELECT * FROM exploration_impressions").fetchone())
        with diary.db:
            diary.db.execute("""UPDATE outings SET state='done', title='历史记录', url=?, evidence_kind='metadata',
                             reaction='想听', observation='旧简介' WHERE id=?""", (BILIBILI_URL, entry))
        c.open_panel()
        self.assertEqual(c.panel.history.count(), 1)
        self.assertIn("未核实", c.panel.detail.observation_heading.text())
        self.assertEqual(c.panel.source.text(), "打开原链接")
        self.assertIsNone(diary.latest_unshared())

    def test_site_failure_deprioritizes_then_pauses_without_reserving_an_outing(self):
        self.enable_browser()
        c = self.controller
        diary = c.diary
        now = time.time()
        diary.add_website("example.org")
        diary.record_site_access(BILIBILI_DOMAIN, False, now)
        self.assertEqual([s.domain for s in diary.available_websites(now + 10)], ["example.org"])
        self.assertEqual(len(diary.available_websites(now + 1801)), 2)
        diary.remove_website("example.org")
        with patch("pet.explore.browser_visit.BrowserVisit.start"):
            c.start_exploring()
            c.visit.completed.emit({"url": BILIBILI_URL, "issue": "restricted"})
        self.assertIn("登录或验证", c.status)
        self.assertIn("60 分钟", c.status)
        self.close_pet(c, self.window)
        self.make_pet()
        c = self.controller
        self.credentials.get.return_value = "test-key"
        c.start_exploring()
        self.assertIsNone(c.outing)
        self.assertIn("不扣本轮", c.status)
        self.assertEqual(c.diary.calls_on(datetime.now().date().isoformat()), 1)
        self.assertIsInstance(c._automatic_quota_wait[0], datetime)
        with patch("pet.explore.exploration_controller.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromtimestamp(now + 1800)
            c._tick()
            self.assertIsNotNone(c._automatic_quota_wait)
            clock.now.return_value = datetime.fromtimestamp(now + 3700)
            c._tick()
            self.assertIsNone(c._automatic_quota_wait)
        self.assertEqual(c.diary.available_websites(now + 3700)[0].domain, BILIBILI_DOMAIN)
        c.diary.record_site_access(BILIBILI_DOMAIN, True, now + 3700)
        self.assertEqual(c.diary.site_delays(now), {})

    def test_deleted_then_cover_only_then_subtitle_share_one_quota_and_no_stale_material(self):
        self.enable_browser()
        c = self.controller
        self.image_download.side_effect = lambda url, **kw: picture_bytes() if url == PICTURE_URL else b""
        self.video_read.side_effect = [VideoMaterial(), VideoMaterial(
            captions=[TimedText("subtitle", 0, 3000, "小鸟在水里。")])]
        post = c.network.post
        deleted = "https://www.bilibili.com/video/BV1AM411i7om/"
        def fixture(request, body):
            endpoint = request.url().toString()
            if endpoint == DEEPSEEK_SEARCH_ENDPOINT:
                path = "/mixed-results"
            elif endpoint == DEEPSEEK_FETCH_ENDPOINT:
                path = "/deepseek-bilibili-page" if json.loads(bytes(body))["url"] == BILIBILI_URL else "/empty-page"
            else:
                path = "/deepseek-chat"
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{path}"))
            return post(request, body)

        with patch("pet.explore.browser_visit.BrowserVisit.start"), patch.object(c.network, "post", side_effect=fixture):
            c.start_exploring()
            c.visit.completed.emit({"issue": "missing", "url": deleted})
            self.finish_round()
        self.assertEqual([r[0] for r in self.server.received], [
            "/mixed-results", "/deepseek-bilibili-page", "/empty-page", "/deepseek-chat"])
        self.assertEqual(c.diary.calls_on(datetime.now().date().isoformat()), 1)
        entry, = c.diary.recent()
        self.assertIn("BV3Live", entry["url"])
        self.assertEqual(entry["observation"], "小鸟在水里。")
        self.assertFalse(entry["has_picture"])
        self.assertNotIn(LINKED_SITE, c.diary.known_website_domains())
        self.assertEqual(c.diary.site_delays(time.time()), {})

    def start_recovery(self, searches, fetches, *, automatic=False):
        """Real QNetworkReply objects, including a silent HTTP server for the Qt timeout path."""
        from PySide6.QtNetwork import QHostAddress, QTcpServer
        from pet.diagnostics import diagnostics

        silent = QTcpServer()
        self.assertTrue(silent.listen(QHostAddress.LocalHost))
        self.addCleanup(silent.close)
        diagnostics.start(self.path.parent / "logs")
        self.addCleanup(diagnostics.stop)
        self.credentials.get.return_value = "private-recovery-key"
        c = self.controller
        self.assertEqual(c.save_connection(deepseek_connection(), None, "private-recovery-key"), "")
        self.before = c.diary.calls_on(datetime.now().date().isoformat())
        self.assertEqual(c.save_settings(ExplorationSettings(automatic, self.before + 1, False)), "")
        self.video_read.return_value = VideoMaterial(captions=[TimedText("subtitle", 0, 2300, "水里的海鸟")])
        self.urls, self.queries = [], []
        send = c.network.post
        searches, fetches = iter(searches), iter(fetches)

        def local(request, body):
            endpoint = request.url().toString()
            if endpoint == DEEPSEEK_SEARCH_ENDPOINT:
                self.queries.append(json.loads(body)["query"])
                path = next(searches, "/status/500")
            elif endpoint == DEEPSEEK_FETCH_ENDPOINT:
                self.urls.append(json.loads(body)["url"])
                path = next(fetches, "/status/500")
            else:
                path = "/deepseek-chat"
            port = silent.serverPort() if path == "/silent" else self.server.server_port
            request.setUrl(QUrl(f"http://127.0.0.1:{port}{path}"))
            return send(request, body)

        self.enterContext(patch.object(c.network, "post", side_effect=local))
        self.enterContext(patch("pet.explore.exploration_controller.FETCH_TIMEOUT_MS", 250))
        c.start_exploring(automatic=automatic)

    def finish_recovery(self):
        from pet.diagnostics import diagnostics

        self.finish_round()
        destination = self.path.parent / "recovery.log"
        diagnostics.export(destination)
        rows = [json.loads(line) for line in destination.read_text("utf-8").splitlines()]
        self.assertEqual(self.controller.diary.calls_on(datetime.now().date().isoformat()), self.before + 1)
        self.assertEqual(len({r["outing"] for r in rows if "outing" in r}), 1)
        self.assertEqual(sum(r["event"] == "exploration.end" for r in rows), 1)
        for term in ("private-recovery-key", "https://", "BV1TestFish", "水里的海鸟", "qt.network_read_closed"):
            self.assertNotIn(term, str(rows))
        return rows

    def seed_video(self, url, stamp=None):
        diary = self.controller.diary
        when = stamp or datetime.now() - timedelta(minutes=30)
        oid = diary.reserve(deepseek_connection(), Activity("小鸟", "web", "小鸟"),
                            when.timestamp(), when.date().isoformat(), 30)
        diary.finish(oid, Discovery("沙洲上的鸟", url, "video_frame", "小鸟站在水边。", "有意思。"))

    def test_automatic_search_skips_video_across_rounds_restart_and_tracking_links(self):
        self.seed_video("https://bilibili.com/video/BV1AM411i7om?p=1&spm_id_from=old#time")
        self.close_pet(self.controller, self.window)
        self.make_pet()
        self.start_recovery(["/mixed-results"], ["/deepseek-bilibili-page"], automatic=True)
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL])
        self.assertEqual([r["skipped_recent"] for r in rows if r["event"] == "exploration.candidates"], [1])
        self.assertNotIn("BV1AM411i7om", str(rows))
        self.assertEqual(len(self.controller.diary.recent()), 2)

    def test_only_recent_videos_refresh_once_without_fetching_or_reinforcing_memory(self):
        self.seed_video(BILIBILI_URL)
        self.start_recovery(["/deepseek-search"] * 2, [], automatic=True)
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [])
        self.assertEqual(len(set(self.queries)), 2)
        self.assertEqual(len(self.controller.diary.recent()), 1)
        self.assertEqual(len(self.controller.diary.archive.search("", kind="outing")), 1)
        self.assertEqual(self.controller.diary.site_delays(time.time()), {})
        self.assertEqual([r["cause"] for r in rows if r["event"] == "exploration.retry"], ["recent_video"])

    def test_seen_video_does_not_block_a_fresh_result_or_use_another_round(self):
        self.seed_video(BILIBILI_URL)
        self.start_recovery(["/deepseek-search", "/second-video"], ["/deepseek-bilibili-page"], automatic=True)
        self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL.replace("TestFish", "OtherFish")])

    def test_manual_exploration_can_revisit_an_existing_video(self):
        self.seed_video(BILIBILI_URL)
        self.start_recovery(["/deepseek-search"], ["/deepseek-bilibili-page"])
        self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL])

    def test_video_history_crosses_midnight_keeps_parts_distinct_and_expires(self):
        now = datetime(2026, 12, 23, 9)
        self.seed_video(BILIBILI_URL + "?p=2&t=12", now - timedelta(hours=23))
        self.seed_video(BILIBILI_URL, now - timedelta(hours=24))
        self.seed_video("https://youtu.be/abcdefghijk?t=9", now - timedelta(hours=10))
        self.assertEqual(self.controller.diary.recent_videos(now.timestamp()),
                         {BILIBILI_URL + "?p=2", "https://www.youtube.com/watch?v=abcdefghijk"})

    def test_browser_returns_recent_video_falls_back_before_media_analysis(self):
        self.seed_video(BILIBILI_URL)
        self.enable_browser()
        c = self.controller
        c.save_settings(ExplorationSettings(True, 30, False, browser=True))
        with patch("pet.explore.browser_visit.BrowserVisit.start"), patch.object(c, "_post") as post:
            c.start_exploring(automatic=True)
            self.assertEqual(c.visit.recent_videos, {BILIBILI_URL})
            c.visit.completed.emit({"url": BILIBILI_URL, "played": True, "title": "海边"})
            self.assertEqual(post.call_args.kwargs["stage"], "search")
            self.video_read.assert_not_called()
            c._finish_outing("test")

    def test_recovery_404_refresh_preserves_quota_and_only_records_new_video(self):
        self.start_recovery(["/deepseek-search", "/second-video"], ["/status/404", "/deepseek-bilibili-page"],
                            automatic=True)
        rows = self.finish_recovery()
        other = BILIBILI_URL.replace("TestFish", "OtherFish")
        self.assertEqual(self.urls, [BILIBILI_URL, other])
        self.assertEqual(len(set(self.queries)), 2)
        self.assertTrue(all(q.endswith("site:bilibili.com") for q in self.queries))
        self.assertEqual([r["url"] for r in self.controller.diary.recent()], [other])
        self.assertEqual(self.controller.diary.site_delays(time.time()), {})
        self.assertEqual([r["count"] for r in rows if r["event"] == "exploration.candidates"], [1, 1])
        retry, = [r for r in rows if r["event"] == "exploration.retry"]
        self.assertEqual((retry["action"], retry["cause"], retry["domain"]), ("search_again", "http_404", BILIBILI_DOMAIN))

    def test_recovery_same_page_once_then_success(self):
        self.start_recovery(["/deepseek-search"], ["/silent", "/deepseek-bilibili-page"])
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL] * 2)
        self.assertEqual(len(self.queries), 1)
        self.assertEqual([r["action"] for r in rows if r["event"] == "exploration.retry"], ["same_page"])
        self.assertTrue(self.controller.diary.recent())
        self.assertEqual(self.controller.diary.site_delays(time.time()), {})

    def test_recovery_two_timeouts_then_next_candidate_without_new_search(self):
        self.start_recovery(["/mixed-results"], ["/silent", "/silent", "/deepseek-bilibili-page"])
        rows = self.finish_recovery()
        self.assertEqual(len(self.queries), 1)
        self.assertEqual(self.urls, [self.urls[0], self.urls[0], BILIBILI_URL])
        self.assertNotEqual(self.urls[0], BILIBILI_URL)
        self.assertEqual([r["action"] for r in rows if r["event"] == "exploration.retry"],
                         ["same_page", "next_candidate"])
        self.assertEqual(self.controller.diary.recent()[0]["url"], BILIBILI_URL)

    def test_recovery_duplicate_results_switch_to_live_site_only(self):
        diary = self.controller.diary
        diary.add_website("removed.org")
        diary.add_website("blocked.org")
        diary.record_site_access("blocked.org", False, time.time())
        diary.add_website("ysjf.com")
        self.start_recovery(["/deepseek-search", "/deepseek-search", "/deepseek-site-search"],
                            ["/status/410", "/deepseek-linked-page"])
        self.controller.remove_website("removed.org")
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL, "https://movie.ysjf.com/"])
        self.assertTrue(self.queries[-1].endswith("site:ysjf.com"))
        self.assertEqual([r["domain"] for r in rows if r["event"] == "exploration.end"], ["ysjf.com"])
        self.assertEqual([r["action"] for r in rows if r["event"] == "exploration.retry"],
                         ["search_again", "switch_site"])
        self.assertEqual(diary.recent()[0]["url"], self.urls[-1])
        self.assertEqual(set(diary.site_delays(time.time())), {"blocked.org"})
        self.assertGreater(next(s.last_visited for s in diary.websites() if s.domain == "ysjf.com"), 0)

    def test_recovery_no_new_results_stops_and_does_not_reopen_deleted_url(self):
        self.start_recovery(["/deepseek-search", "/deepseek-search"], ["/status/404"])
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL])
        self.assertEqual(len(self.queries), 2)
        self.assertFalse(self.controller.diary.recent())
        self.assertEqual(rows[-1]["cause"], "no_alternate_site")
        self.assertIn("404", self.controller.status)

    def test_recovery_user_stop_while_waiting_does_not_retry(self):
        self.start_recovery(["/deepseek-search"], ["/silent"])
        for _ in range(100):
            if self.urls:
                break
            QTest.qWait(10)
        self.controller.stop_exploring()
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL])
        self.assertFalse(any(r["event"] == "exploration.retry" for r in rows))
        self.assertEqual(rows[-1]["cause"], "user_stop")

    def test_recovery_rate_limit_does_not_retry_or_change_site(self):
        self.controller.diary.add_website("ysjf.com")
        self.start_recovery(["/mixed-results"], ["/status/429"])
        rows = self.finish_recovery()
        self.assertEqual((len(self.urls), len(self.queries)), (1, 1))
        self.assertFalse(any(r["event"] == "exploration.retry" for r in rows))
        self.assertEqual(rows[-1]["cause"], "http_429")
        self.assertIn("限流", self.controller.status)

    def test_recovery_switches_only_once_and_cools_down_the_timed_out_site_once(self):
        diary = self.controller.diary
        diary.add_website("ysjf.com")
        diary.add_website("third.org")
        self.start_recovery(["/deepseek-search"] * 2 + ["/deepseek-site-search"] * 2,
                            ["/status/504", "/status/408", "/status/404"])
        rows = self.finish_recovery()
        self.assertEqual(self.urls, [BILIBILI_URL] * 2 + ["https://movie.ysjf.com/"])
        self.assertEqual(len(self.queries), 4)
        self.assertEqual(rows[-1]["cause"], "site_limit")
        self.assertFalse(diary.recent())
        self.assertEqual({name: value[0] for name, value in diary.site_delays(time.time()).items()},
                         {BILIBILI_DOMAIN: 1})
        self.assertEqual(next(s.last_visited for s in diary.websites() if s.domain == "third.org"), 0)

    def test_recovery_404_prefers_remaining_results_before_a_fresh_search(self):
        self.start_recovery(["/mixed-results"], ["/status/404", "/deepseek-bilibili-page"])
        rows = self.finish_recovery()
        self.assertEqual(len(self.queries), 1)
        self.assertEqual(len(self.urls), 2)
        self.assertEqual(self.urls[1], BILIBILI_URL)
        retry, = [r for r in rows if r["event"] == "exploration.retry"]
        self.assertEqual(retry["action"], "next_candidate")
        self.assertEqual(self.controller.diary.recent()[0]["url"], BILIBILI_URL)

    def test_recovery_original_time_budget_covers_retry(self):
        self.start_recovery(["/mixed-results"], ["/status/404"])
        self.controller.outing.retry_until = time.monotonic() - 1
        rows = self.finish_recovery()
        self.assertEqual((len(self.urls), len(self.queries)), (1, 1))
        self.assertEqual(rows[-1]["cause"], "retry_deadline")

    def test_three_deleted_results_stop_without_reaction_or_site_penalty(self):
        c = self.controller
        self.credentials.get.return_value = "test-key"
        c.save_connection(deepseek_connection(), None, "test-key")
        post = c.network.post
        def fixture(request, body):
            path = "/mixed-results" if request.url().toString() == DEEPSEEK_SEARCH_ENDPOINT else "/deleted"
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{path}"))
            return post(request, body)
        with patch.object(c.network, "post", side_effect=fixture):
            c.start_exploring()
            self.finish_round()
        self.assertEqual([r[0] for r in self.server.received], ["/mixed-results"] + ["/deleted"] * 3)
        self.assertIn("已删除", c.status)
        self.assertEqual(c.diary.calls_on(datetime.now().date().isoformat()), 1)
        self.assertFalse(c.diary.recent())
        self.video_read.assert_not_called()
        self.assertEqual(c.diary.site_delays(time.time()), {})

    def enable_browser(self):
        self.credentials.get.return_value = "test-key"
        self.assertEqual(self.controller.save_connection(deepseek_connection(), None, "test-key"), "")
        self.controller.open_panel()
        dialog = AgentSettingsPanel(self.controller, self.controller.panel)
        self.assertFalse(dialog.browser.isChecked())
        dialog.browser.setChecked(True)
        dialog._save()
        self.assertTrue(self.controller.diary.settings().browser)

    def test_stop_and_revoke_browser_ignore_late_completion(self):
        self.enable_browser()
        c = self.controller
        with patch("pet.explore.browser_visit.BrowserVisit.start") as start, patch.object(c, "_post") as post:
            c.panel.explore.click()
            self.assertTrue(c.panel.stop.isVisible())
            old = c.visit
            self.assertTrue(start.call_args.args[2])
            self.assertNotIn("test-key", repr(start.call_args))
            c.panel.stop.click()
            self.assertTrue(old.done)
            self.assertIsNone(c.outing)
            c.start_exploring()
            current = c.visit
            old.completed.emit({})
            self.assertIs(c.visit, current)
            c.save_settings(ExplorationSettings())
            self.assertTrue(current.done)
            self.assertIsNone(c.outing)
            self.assertFalse(c.diary.recent())
            post.assert_not_called()

    def test_browser_playback_is_not_visual_evidence_and_fallback_counts_once(self):
        self.enable_browser()
        c = self.controller
        send = c.network.post
        paths = {DEEPSEEK_SEARCH_ENDPOINT: "/deepseek-search", DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
                 DEEPSEEK_CHAT_ENDPOINT: "/deepseek-chat"}

        def fixture(request, body):
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{paths[request.url().toString()]}"))
            return send(request, body)

        with patch("pet.explore.browser_visit.BrowserVisit.start") as start, \
                patch.object(c.network, "post", side_effect=fixture):
            c.start_exploring()
            c.visit.completed.emit({"url": BILIBILI_URL, "title": "沙洲上的鸟", "played": True})
            self.finish_round()
            self.assertEqual(c.diary.recent(), [])
            self.assertIn("只找到了标题或简介", c.status)
            self.assertEqual([r[0] for r in self.server.received], ["/deepseek-search"])
            self.video_read.return_value = VideoMaterial(captions=[TimedText("subtitle", 0, 2000, "沙洲上的鸟。")])
            self.server.received.clear()
            c.start_exploring()
            c.visit.completed.emit({"url": "https://www.bilibili.com.example.org/video/BV1/",
                                    "title": "站外跳转", "played": True})
            self.finish_round()
            self.assertEqual([r[0] for r in self.server.received],
                             ["/deepseek-search", "/deepseek-bilibili-page", "/deepseek-chat"])
            self.assertEqual(start.call_count, 2)
            self.assertEqual(c.diary.calls_on(datetime.now().date().isoformat()), 2)
            self.assertIn("原来的方式", c.status)
            self.assertEqual(c.diary.recent()[0]["evidence_kind"], "subtitle")

    def test_browser_article_reaches_reaction_and_learned_sites_keep_remote_fetch(self):
        self.enable_browser()
        c = self.controller
        c.remove_website(BILIBILI_DOMAIN)
        c.diary.add_website("ysjf.com")
        with patch("pet.explore.browser_visit.BrowserVisit.start") as start, patch.object(c, "_post") as post:
            c.start_exploring()
            outing = c.outing
            outing.stage = "search"
            c.buffer.extend(json.dumps({"results": [{"title": "看海", "url": "https://movie.ysjf.com/sea"}]}).encode())
            self.assertTrue(c._continue_website(outing, ""))
            start.assert_called_once_with("ysjf.com", "https://movie.ysjf.com/sea", "")
            text = "这里有一只停在栏杆上的海鸟。" * 5
            c.visit.completed.emit({"url": outing.page_url, "title": "看海", "text": text})
            self.assertEqual(outing.results[0]["excerpt"], text)
            self.assertEqual(post.call_args.args[0], DEEPSEEK_CHAT_ENDPOINT)
            c._finish_outing("", Discovery(**WEB_RESULT),
                             ExplorationWebsite(LINKED_SITE, "learned", LINKED_PAGE, BILIBILI_URL))
            c.start_exploring()
            self.assertEqual(c.outing.website.kind, "learned")
            self.assertFalse(c.outing.use_browser)
            c._finish_outing("test")

    def test_deepseek_rotates_presets_and_revisits_a_learned_website_after_restart(self):
        self.video_read.return_value = VideoMaterial(captions=[TimedText("subtitle", 0, 2000, "岸边有小鸟。")])
        secret = "deepseek-test-key"
        self.image_download.side_effect = lambda url, **_kw: picture_bytes() if url == PICTURE_URL else b""
        self.credentials.get.return_value = secret
        self.controller.open_panel()
        settings = AgentSettingsPanel(self.controller, self.controller.panel)
        dialog = AgentConnectionDialog(self.controller, None, settings)
        dialog.provider.setCurrentIndex(dialog.provider.findData("deepseek"))
        dialog.key.setText(secret)
        dialog.background.setChecked(True)
        self.assertEqual(dialog.endpoint.text(), DEEPSEEK_SEARCH_ENDPOINT)
        self.assertEqual(dialog.model.text(), DEEPSEEK_MODEL)
        self.assertEqual(dialog.capability.currentData(), "video")
        self.assertFalse(dialog.capability.isEnabled())
        dialog._save()
        connection, = self.controller.diary.connections()
        self.assertEqual(connection.provider, "deepseek")
        self.credentials.set.assert_called_once_with(connection.id, secret)
        self.assertEqual(self.controller.save_settings(ExplorationSettings(True, 4)), "")

        websites = WebsiteSettingsPanel(self.controller, self.controller.panel)
        websites.address.setText("https://www.example.net/videos")
        websites._add()
        self.assertEqual([site.domain for site in self.controller.diary.websites()], [BILIBILI_DOMAIN, "example.net"])
        self.assertEqual(self.controller.diary.websites()[-1].link_url, "https://www.example.net/videos")
        websites.close()

        send = self.controller.network.post
        fixture_paths = {
            DEEPSEEK_SEARCH_ENDPOINT: "/deepseek-search",
            DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
            DEEPSEEK_CHAT_ENDPOINT: "/deepseek-chat",
        }
        full_round = [DEEPSEEK_SEARCH_ENDPOINT, DEEPSEEK_FETCH_ENDPOINT, DEEPSEEK_CHAT_ENDPOINT]
        endpoints = []

        def fixture_post(request, body):
            endpoint = request.url().toString()
            endpoints.append(endpoint)
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{fixture_paths[endpoint]}"))
            return send(request, body)

        with patch.object(self.controller.network, "post", side_effect=fixture_post):
            self.controller.panel.explore.click()
            self.assertEqual(self.controller.panel.empty_text.text(), "新发现会记在这里。")
            self.assertFalse(self.controller.panel.explore.isEnabled())
            self.finish_round()
            self.assertEqual(endpoints, full_round)
            self.assertEqual(self.controller.panel.history.count(), 1)
            entry, = self.controller.diary.recent()
            self.assertEqual(entry["url"], BILIBILI_URL)
            self.assertEqual(entry["reaction"], "鲸鲸，想看看是哪种小鸟。")
            self.assertEqual(len(self.server.received), 3)
            self.assertTrue(all(record[2] == f"Bearer {secret}" for record in self.server.received))
            search_body = self.server.received[0][1]
            self.assertEqual(self.server.received[1][1]["url"], BILIBILI_URL)
            chat_body = self.server.received[2][1]
            self.assertTrue(search_body["query"].endswith("site:bilibili.com"))
            self.assertEqual(chat_body["model"], DEEPSEEK_MODEL)
            parts = chat_body["messages"][1]["content"]
            self.assertTrue(parts[-1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            self.assertNotIn(secret, json.dumps(chat_body))
            self.assertEqual(self.controller.panel.quota.text(), "今日探索 1/4 轮")
            self.assertIn(f"记住了 {LINKED_SITE}", self.controller.status)
            remembered = self.controller.diary.websites()[-1]
            self.assertEqual((remembered.kind, remembered.source_url, remembered.link_url),
                             ("learned", BILIBILI_URL, LINKED_PAGE))
            self.assertTrue(entry["has_picture"])
            picture = self.controller.diary.picture(entry["id"])
            self.assertEqual((picture.url, picture.reason), (PICTURE_URL, PICTURE_REASON))
            self.assertFalse(self.controller.panel.detail.picture_view.image.isNull())

        self.close_pet(self.controller, self.window)
        self.make_pet()
        self.image_download.reset_mock()
        self.controller.open_panel()
        self.assertFalse(self.controller.panel.detail.picture_view.image.isNull())
        self.assertEqual(self.controller.panel.detail.picture_reason.text(), PICTURE_REASON)
        self.image_download.assert_not_called()
        send = self.controller.network.post
        fixture_paths[DEEPSEEK_SEARCH_ENDPOINT] = "/deepseek-empty"
        fixture_paths[DEEPSEEK_FETCH_ENDPOINT] = "/deepseek-linked-page"
        with patch.object(self.controller.network, "post", side_effect=fixture_post):
            self.controller.last_touch -= IDLE_BEFORE_EXPLORING + 1
            self.controller._tick()
            self.finish_round()
            self.assertEqual(endpoints[3:], full_round)
            self.assertTrue(self.server.received[3][1]["query"].endswith(f"site:{LINKED_SITE}"))
            self.assertEqual(self.server.received[4][1]["url"], LINKED_PAGE)
            self.assertEqual(self.controller.diary.recent()[0]["url"], LINKED_PAGE)
            self.assertEqual(self.controller.diary.recent()[0]["evidence_kind"], "article")
            self.assertFalse(self.controller.diary.recent()[0]["has_picture"])

            self.controller.remove_website(LINKED_SITE)
            self.assertNotIn(LINKED_SITE, {site.domain for site in self.controller.diary.websites()})
            self.assertIn(LINKED_SITE, self.controller.diary.known_website_domains())
            self.controller.start_exploring()
            self.finish_round()
            self.assertEqual(endpoints[6:], full_round)
            self.assertTrue(self.server.received[6][1]["query"].endswith("site:example.net"))
            url = "https://www.example.net/videos"
            self.assertEqual(self.server.received[7][1]["url"], url)
            self.assertEqual(self.controller.diary.recent()[0]["url"], url)
            self.assertIsNone(self.controller.outing)

    def test_bare_domain_retry_without_topic_and_then_falls_back_to_homepage(self):
        secret = "deepseek-test-key"
        self.credentials.get.return_value = secret
        self.assertEqual(self.controller.save_connection(deepseek_connection(), None, secret), "")
        self.controller.remove_website(BILIBILI_DOMAIN)
        self.controller.diary.add_website("ysjf.com")
        site, = self.controller.diary.websites()
        self.assertEqual(site.link_url, "")
        send = self.controller.network.post
        site_search_result = "/deepseek-site-search"

        def fixture_post(request, body):
            endpoint = request.url().toString()
            if endpoint == DEEPSEEK_SEARCH_ENDPOINT:
                query = json.loads(bytes(body))["query"]
                path = site_search_result if query == "site:ysjf.com" else "/deepseek-empty"
            elif endpoint == DEEPSEEK_FETCH_ENDPOINT:
                path = "/deepseek-linked-page"
            else:
                self.assertEqual(endpoint, DEEPSEEK_CHAT_ENDPOINT)
                path = "/deepseek-chat"
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{path}"))
            return send(request, body)

        with patch.object(self.controller.network, "post", side_effect=fixture_post):
            for site_search_result, url in (
                ("/deepseek-site-search", "https://movie.ysjf.com/"),
                ("/deepseek-empty", "https://ysjf.com/"),
            ):
                self.server.received.clear()
                self.controller.start_exploring()
                self.finish_round()
                self.assertEqual([record[0] for record in self.server.received], [
                    "/deepseek-empty", site_search_result, "/deepseek-linked-page", "/deepseek-chat",
                ])
                topic_query = self.server.received[0][1]["query"]
                self.assertTrue(topic_query.endswith(" site:ysjf.com"))
                self.assertEqual(self.server.received[1][1]["query"], "site:ysjf.com")
                self.assertEqual(self.server.received[2][1]["url"], url)
                self.assertEqual(self.controller.diary.recent()[0]["url"], url)

    def test_vision_rejection_retries_as_text_without_losing_the_note(self):
        self.video_read.return_value = VideoMaterial(captions=[TimedText("subtitle", 0, 2000, "岸边有小鸟。")])
        secret = "deepseek-test-key"
        self.credentials.get.return_value = secret
        self.image_download.side_effect = lambda url, **_kw: picture_bytes() if url == PICTURE_URL else b""
        self.assertEqual(self.controller.save_connection(deepseek_connection(), None, secret), "")
        send = self.controller.network.post

        def fixture_post(request, body):
            endpoint = request.url().toString()
            if endpoint == DEEPSEEK_SEARCH_ENDPOINT:
                path = "/deepseek-search"
            elif endpoint == DEEPSEEK_FETCH_ENDPOINT:
                path = "/deepseek-bilibili-page"
            else:
                content = json.loads(bytes(body))["messages"][1]["content"]
                path = "/vision-error" if isinstance(content, list) else "/deepseek-chat"
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{path}"))
            return send(request, body)

        with patch.object(self.controller.network, "post", side_effect=fixture_post):
            self.controller.start_exploring()
            self.finish_round()
        self.assertEqual([record[0] for record in self.server.received][-2:], ["/vision-error", "/deepseek-chat"])
        note, = self.controller.diary.recent()
        self.assertEqual(note["url"], BILIBILI_URL)
        self.assertFalse(note["has_picture"])

    def test_video_evidence_and_frame_play_from_distinct_timestamps_after_restart(self):
        secret = "deepseek-test-key"
        self.credentials.get.return_value = secret
        self.assertEqual(self.controller.save_connection(deepseek_connection(), None, secret), "")
        self.assertEqual(self.controller.save_settings(ExplorationSettings(transcribe_public_video=True)), "")
        self.video_read.return_value = VideoMaterial(
            frames=[PictureCandidate(BILIBILI_URL, "frame", "", picture_bytes("JPEG"), 15300)],
            captions=[TimedText("subtitle", 11200, 13000, "潮水退得很快。")],
            audio=[AudioSample(11000, 13800, b"RIFFsample")],
        )
        fixture_paths = {
            DEEPSEEK_SEARCH_ENDPOINT: "/deepseek-search",
            DEEPSEEK_FETCH_ENDPOINT: "/deepseek-bilibili-page",
            DEEPSEEK_ASR_ENDPOINT: "/deepseek-asr",
            DEEPSEEK_CHAT_ENDPOINT: "/deepseek-video-chat",
        }
        send = self.controller.network.post

        def fixture_post(request, body):
            path = fixture_paths[request.url().toString()]
            if path == "/deepseek-asr":
                self.assertTrue(bytes(request.rawHeader("Content-Type")).startswith(b"multipart/form-data; boundary="))
            request.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}{path}"))
            return send(request, body)

        with patch.object(self.controller.network, "post", side_effect=fixture_post):
            self.controller.start_exploring()
            self.finish_round()
        self.assertEqual([record[0] for record in self.server.received], list(fixture_paths.values()))
        self.assertIn(b'name="file"; filename="speech.wav"', self.server.received[2][1])
        self.assertIn(b"RIFFsample", self.server.received[2][1])
        self.assertEqual(self.server.received[2][2], f"Bearer {secret}")
        parts = self.server.received[3][1]["messages"][1]["content"]
        evidence = json.loads(parts[0]["text"])["results"][0]["video_evidence"]
        self.assertEqual([item["kind"] for item in evidence], ["subtitle", "audio_transcript", "video_frame"])
        self.assertIn("画面依据 3 · 00:15", parts[1]["text"])
        note, = self.controller.diary.recent()
        self.assertEqual((note["evidence_kind"], note["observation"]),
                         ("audio_transcript", "它顺着潮水退去的方向往前走。"))
        self.assertEqual((note["video_start_ms"], note["video_end_ms"], note["picture_ms"]), (11000, 13800, 15300))

        self.close_pet(self.controller, self.window)
        self.make_pet()
        self.controller.open_panel()
        panel = self.controller.panel
        self.assertEqual(panel.source.text(), "从 00:11 播放")
        self.assertIn("视频画面 00:15", panel.detail.picture_heading.text())
        with patch("pet.explore.exploration_panel.QDesktopServices.openUrl") as open_url:
            panel.source.click()
            panel.detail.frame_source.click()
        self.assertEqual([call.args[0].toString() for call in open_url.call_args_list],
                         [BILIBILI_URL + "?t=11", BILIBILI_URL + "?t=15"])

    def test_custom_agent_redirect_is_not_followed(self):
        connection = self.connection("redirect", "web")
        self.assertEqual(self.controller.save_connection(connection, None, None), "")
        self.controller.start_exploring()
        self.finish_round()
        self.assertIn("307", self.controller.status)
        self.assertEqual(len(self.server.received), 1)
        self.assertFalse(self.controller.diary.recent())
