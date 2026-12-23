"""Check browser isolation and exercise Chromium with offline test documents."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from pet.explore.browser_visit import allowed_page, video_fingerprint


WEBENGINE = importlib.util.find_spec("PySide6.QtWebEngineCore") is not None
ROOT = Path(__file__).resolve().parents[1]


class BrowserTests(unittest.TestCase):
    def test_navigation_stays_on_the_selected_https_site(self):
        self.assertTrue(allowed_page("https://news.example.org/post", "example.org"))
        for url in ("https://example.org.evil.com/", "https://elsewhere.org", "https://user@example.org/",
                    "https://example.org:8443", "file:///tmp/a", "http://example.org", "javascript:alert(0)",
                    "https://127.0.0.1/", "https://example.org\\@evil.org/"):
            self.assertFalse(allowed_page(url, "example.org"), url)

    @unittest.skipUnless(WEBENGINE, "Qt WebEngine is not installed")
    def test_reject_private_dns_and_block_external_requests(self):
        from PySide6.QtCore import QUrl
        from pet.explore.browser_worker import PublicRequests, QWebEngineUrlRequestInfo, public_host

        with patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", ("192.168.1.2", 443))]):
            self.assertFalse(public_host("private.example.org"))
        guard = PublicRequests("example.org", None)
        with patch("pet.explore.browser_worker.public_host", return_value=True):
            for url, method, blocked in (("https://example.org/path", b"GET", False),
                                         ("https://example.org/path", b"POST", True),
                                         ("https://other.example.com/", b"GET", True)):
                info = Mock()
                info.resourceType.return_value = QWebEngineUrlRequestInfo.ResourceTypeMainFrame
                info.requestUrl.return_value = QUrl(url)
                info.requestMethod.return_value = method
                guard.interceptRequest(info)
                self.assertEqual(info.block.called, blocked)

    def render(self, mode):
        process = subprocess.run([sys.executable, __file__, mode], text=True, capture_output=True,
                                 cwd=ROOT, timeout=20, env={**os.environ, "PYTHONPATH": str(ROOT),
                                                           "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line) for line in process.stdout.splitlines() if line.startswith("{")]

    @unittest.skipUnless(WEBENGINE, "Qt WebEngine is not installed")
    def test_visible_window_close_cancels_without_fallback(self):
        self.assertEqual(self.render("visible"), [{"url": "", "cancelled": True}])

    @unittest.skipUnless(WEBENGINE, "Qt WebEngine is not installed")
    def test_deleted_bilibili_page_is_not_a_video_or_article(self):
        result, = self.render("deleted")
        self.assertEqual(result, {"url": "https://www.bilibili.com/video/BV1AM411i7om/", "issue": "missing"})

    @unittest.skipUnless(WEBENGINE, "Qt WebEngine is not installed")
    def test_render_dynamic_article(self):
        result, = self.render("article")
        self.assertIn("after scrolling", result["text"])
        self.assertEqual(result["title"], "Harbor")

    @unittest.skipUnless(WEBENGINE and shutil.which("ffmpeg"), "Requires Qt WebEngine and FFmpeg")
    def test_play_muted_video_and_extract_a_real_frame(self):
        read, play, result = self.render("movie")
        self.assertEqual([read["step"], play["step"]], ["reading", "playing"])
        self.assertTrue(result["played"])
        self.assertGreaterEqual(result["position"], 2000)
        self.assertTrue(base64.b64decode(result["frame"]).startswith(b"\xff\xd8"))


def render_fixture(mode):
    from PySide6.QtCore import QTimer, QUrl
    from pet.explore.browser_worker import QApplication, QWebEngineProfile, Reader

    class FixtureReader(Reader):
        def load(self, url):
            assert url.toString() == "https://www.bilibili.com/video/BV1Test/"
            clip = subprocess.check_output([
                "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=6",
                "-vcodec", "libvpx", "-f", "webm", "pipe:1",
            ])
            self.setHtml('<title>Bird</title><video src="data:video/webm;base64,'
                         + base64.b64encode(clip).decode() + '"></video>', url)

    app = QApplication([])
    profile = QWebEngineProfile(app)
    movie = mode == "movie"
    page = FixtureReader(profile, "example.org" if mode == "article" else "bilibili.com", movie,
                         visible=mode == "visible", recent=[video_fingerprint("https://www.bilibili.com/video/BV1Seen/")])
    assert profile.isOffTheRecord() and page.isAudioMuted()
    if mode == "visible":
        QTimer.singleShot(100, page.viewport.close)
    elif mode == "deleted":
        page.setHtml("<title>视频去哪了呢？_哔哩哔哩_bilibili</title><main>视频内容已被UP主删除，视频无法观看，敬请谅解。</main>",
                     QUrl("https://www.bilibili.com/video/BV1AM411i7om/"))
    elif movie:
        page.setHtml('<a href="https://evil.org/video/BV123">skip</a>'
                     '<a href="https://www.bilibili.com/video/BV1Seen/?spm_id_from=test">seen</a>'
                     '<a href="https://www.bilibili.com/video/BV1Test/">Bird</a>',
                     QUrl("https://search.bilibili.com/video?keyword=bird"))
    else:
        page.setHtml("""<title>Harbor</title><article style="height:4000px"></article>
            <script>window.onscroll=()=>document.querySelector("article").textContent=
            "The gull on the beach only became visible after scrolling.";</script>""",
                     QUrl("https://example.org/harbor"))
    QTimer.singleShot(12000, app.quit)
    app.exec()


if __name__ == "__main__":
    render_fixture(sys.argv[1])
