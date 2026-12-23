"""Isolated, off-the-record Chromium process for a single public page."""
from __future__ import annotations

import base64
from functools import lru_cache
from ipaddress import ip_address
import json
import socket
import sys
from urllib.parse import urlencode

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInfo,
    QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from pet.explore.browser_visit import allowed_page, page_issue, video_fingerprint
from pet.explore.exploration import BILIBILI_DOMAIN, video_page
from pet.explore.exploration_pictures import _memory_jpeg


@lru_cache(maxsize=128)
def public_host(host):
    try:
        ips = [ip_address(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except (ValueError, OSError):
        return False
    return bool(ips) and all(ip.is_global and not ip.is_multicast and not ip.is_reserved for ip in ips)


class PublicRequests(QWebEngineUrlRequestInterceptor):
    def __init__(self, domain, parent):
        super().__init__(parent)
        self.domain = domain

    def interceptRequest(self, info):
        url = info.requestUrl()
        main = info.resourceType() == QWebEngineUrlRequestInfo.ResourceTypeMainFrame
        if not main and url.scheme() in ("data", "blob"):
            return
        domains = [self.domain]
        if not main and self.domain == BILIBILI_DOMAIN:
            domains.extend(("hdslb.com", "bilivideo.com", "bilivideo.cn", "biliimg.com"))
        if not (bytes(info.requestMethod()) in (b"GET", b"HEAD")
                and any(allowed_page(url.toString(QUrl.FullyEncoded), domain) for domain in domains)
                and public_host(url.host())):
            info.block(True)


def send(**fields):
    print(json.dumps(fields, ensure_ascii=True), flush=True)


# Run in an isolated JavaScript world. The page never supplies executable code to the pet.
SEARCH = """JSON.stringify(Array.from(document.querySelectorAll('a[href*="/video/"]')).slice(0,80)
    .map(a=>[a.href.slice(0,2048),(a.title || a.innerText || a.querySelector('img')?.alt || '').trim().slice(0,150)]))"""
READ = r"""(watch => {
    const article = document.querySelector('article,[role=article],main,[role=main]');
    const paras = Array.from(document.querySelectorAll('p')).slice(0,100).map(p=>p.innerText).join(' ');
    const text = (article?.innerText || paras).replace(/\s+/g,' ').trim().slice(0,12000);
    const video = watch ? document.querySelector('video') : null;
    if (video) {
        video.muted = true;
        if (video.paused && !video.ended) video.play().catch(()=>{});
    }
    return JSON.stringify({title:document.title.slice(0,150), text,
        intro:(document.body?.innerText || '').slice(0,800),
        time:video && !video.paused && video.readyState >= 2 ? video.currentTime : null,
        image:(article?.querySelector('img')?.currentSrc ||
            document.querySelector('meta[property="og:image"]')?.content || '').slice(0,2048)});
})"""
FRAME = """(() => {
    const video = document.querySelector('video');
    if (!video || video.readyState < 2 || !video.videoWidth) return '';
    video.pause();
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, 768/Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.round(scale*video.videoWidth);
    canvas.height = Math.round(scale*video.videoHeight);
    try {
        canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
        return canvas.toDataURL('image/jpeg', 0.82);
    } catch { return ''; }  // Respect cross-origin restrictions.
})()"""


class VisitWindow(QWebEngineView):
    def closeEvent(self, event):
        self.page().cancel_from_window()
        event.accept()


class Reader(QWebEnginePage):
    def __init__(self, profile, domain, searching, visible=False, recent=()):
        super().__init__(profile)
        self.domain = domain
        self.searching = searching
        self.recent = frozenset(recent)
        self.attempt = 0
        self.started = None
        self.finished = False
        self.setAudioMuted(True)
        # Give Chromium a laid-out viewport for scrolling and lazy-loaded content.
        self.viewport = VisitWindow() if visible else QWebEngineView()
        self.viewport.setAttribute(Qt.WA_DontShowOnScreen, not visible)
        if visible:
            self.viewport.setWindowTitle("鲸鲸在逛逛 · 关闭窗口可停止")
            self.viewport.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.viewport.setFocusPolicy(Qt.NoFocus)
            self.viewport.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
        self.viewport.setAttribute(Qt.WA_ShowWithoutActivating)
        self.viewport.resize(*((940, 600) if visible else (1280, 800)))
        self.viewport.setPage(self)
        # Chromium pages must die before their off-the-record profile, including on window close.
        app = QApplication.instance()
        app.aboutToQuit.connect(self.viewport.deleteLater)
        app.aboutToQuit.connect(self.deleteLater)
        self.viewport.show()
        for option in ("JavascriptCanOpenWindows", "JavascriptCanAccessClipboard",
                       "LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls",
                       "FullScreenSupportEnabled", "ScreenCaptureEnabled", "PluginsEnabled",
                       "PlaybackRequiresUserGesture", "DnsPrefetchEnabled", "NavigateOnDropEnabled"):
            attr = getattr(QWebEngineSettings.WebAttribute, option, None)
            if attr is not None:
                self.settings().setAttribute(attr, False)
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.WebRTCPublicInterfacesOnly, True)
        self.loadFinished.connect(self.loaded)
        if hasattr(self, "permissionRequested"):
            self.permissionRequested.connect(lambda permission: permission.deny())
        else:
            self.featurePermissionRequested.connect(
                lambda origin, feature: self.setFeaturePermission(origin, feature, self.PermissionDeniedByUser)
            )
        self.renderProcessTerminated.connect(lambda *_: self.finish())

    def cancel_from_window(self):
        if not self.finished:
            send(url="", cancelled=True)
            self.finish()

    def chooseFiles(self, *_args):
        return []

    def createWindow(self, _type):
        return None

    def javaScriptAlert(self, *args):
        pass

    def javaScriptConfirm(self, *args):
        return False

    def javaScriptPrompt(self, *args):
        return False, ""

    def javaScriptConsoleMessage(self, *args):
        pass

    def loaded(self, ok):
        if not ok or not allowed_page(self.url().toString(QUrl.FullyEncoded), self.domain):
            self.finish()
            return
        self.page_url = self.url().toString(QUrl.FullyEncoded)
        video = video_page(self.page_url)
        if video and video_fingerprint(video[1]) in self.recent:
            self.finish()
            return
        self.attempt = 0
        self.started = None
        QTimer.singleShot(550, self.inspect_page)

    def inspect_page(self):
        if self.finished or self.url().toString(QUrl.FullyEncoded) != self.page_url:
            return
        self.attempt += 1
        if self.searching:
            self.runJavaScript(SEARCH, 1, self.choose)
        else:
            watch = "true" if video_page(self.page_url) else "false"
            self.runJavaScript(f"{READ}({watch})", 1, self.observe)

    def choose(self, raw):
        if self.finished or self.url().toString(QUrl.FullyEncoded) != self.page_url:
            return
        for url, title in json.loads(raw or "[]"):
            source = video_page(url)
            if (title and source and source[0] == "BiliBili"
                    and video_fingerprint(source[1]) not in self.recent):
                self.searching = False
                send(step="reading")
                self.load(QUrl(source[1]))
                return
        if self.attempt < 5:
            QTimer.singleShot(500, self.inspect_page)
        else:
            self.finish()

    def observe(self, raw):
        if self.finished or not raw or self.url().toString(QUrl.FullyEncoded) != self.page_url:
            return
        info = json.loads(raw)
        movie = bool(video_page(self.page_url))
        issue = page_issue(info["title"], info["intro"])
        if issue:
            send(url=self.page_url, issue=issue)
            self.finish()
            return
        if self.attempt == 1:
            if not movie:
                self.runJavaScript("window.scrollBy(0,Math.max(500,innerHeight*0.8))", 1)
            else:
                send(step="playing")
        if info["time"] is not None and self.started is None:
            self.started = info["time"]
        elapsed = (info["time"] or 0) - (self.started or 0)
        if self.attempt < 2 or (movie and elapsed < 2 and self.attempt < 10) or (
                not movie and len(info["text"]) < 40 and self.attempt < 5):
            QTimer.singleShot(500, self.inspect_page)
            return
        if movie and elapsed >= 2:
            self.runJavaScript(FRAME, 1, lambda data: self.record_video(info, data))
            return
        if not movie and len(info["text"]) >= 40:
            send(url=self.page_url, title=info["title"], text=info["text"], image=info["image"])
        self.finish()

    def record_video(self, info, data):
        if self.finished or self.url().toString(QUrl.FullyEncoded) != self.page_url:
            return
        jpeg = b""
        if data and data.startswith("data:image/jpeg;base64,"):
            jpeg = _memory_jpeg(base64.b64decode(data.partition(",")[2]))
        send(url=self.page_url, title=info["title"], played=True,
             frame=base64.b64encode(jpeg).decode("ascii"), position=round(info["time"] * 1000))
        self.finish()

    def finish(self):
        self.finished = True
        QApplication.quit()


def main():
    domain, url, keywords, *options = json.load(sys.stdin)
    if keywords and domain == BILIBILI_DOMAIN:
        url = "https://search.bilibili.com/video?" + urlencode({"keyword": keywords})
    if not allowed_page(url, domain):
        return 1
    app = QApplication([])
    profile = QWebEngineProfile(app)
    guard = PublicRequests(domain, profile)
    profile.setUrlRequestInterceptor(guard)
    profile.downloadRequested.connect(lambda item: item.cancel())
    reader = Reader(profile, domain, bool(keywords), visible=bool(options and options[0]),
                    recent=options[1] if len(options) > 1 else ())
    QTimer.singleShot(20000, reader.finish)
    reader.load(QUrl(url))
    result = app.exec()
    del reader
    return result


if __name__ == "__main__":
    sys.exit(main())
