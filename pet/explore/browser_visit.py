"""A single, cancellable visit. The desktop process never imports Qt WebEngine."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from pet.explore.exploration import read_url, website_domain, within_website


def allowed_page(url, domain):
    parts = read_url(url)
    if not parts or parts.scheme != "https" or parts.port not in (None, 443):
        return False
    host = website_domain(url)
    return bool(host and within_website(host, domain))


def video_fingerprint(source):
    """Match a canonical video locally without passing past links to Chromium."""
    return sha256(source.encode("utf-8")).hexdigest()


def page_issue(title, text):
    """Recognize explicit error pages, not arbitrary mentions in long articles."""
    heading = " ".join(title.casefold().split())
    intro = " ".join(text[:800].casefold().split())
    if ("视频去哪了呢" in heading or "视频内容已被up主删除" in intro
            or "视频已被删除" in intro or "this video has been removed" in intro
            or heading.startswith(("404 not found", "410 gone", "页面不存在"))):
        return "missing"
    if (any(word in heading for word in ("安全验证", "登录", "captcha", "access denied", "just a moment"))
            or any(word in intro for word in ("请完成安全验证", "登录后才能观看", "sign in to confirm you’re not a bot"))):
        return "restricted"
    return ""


class BrowserVisit(QObject):
    completed = Signal(dict)
    progress = Signal(str)

    def __init__(self, parent, *, recent_videos=()):
        super().__init__(parent)
        self.recent_videos = recent_videos
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self.process.readAllStandardError)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self._timeout)
        self.result = {}
        self.done = False
        self.visible = False

    def start(self, domain, url, keywords=""):
        self.deadline.start(23000)
        self.process.start(sys.executable, ["-m", "pet.explore.browser_worker"])
        # No credentials, previous notes or browser profiles are passed to the child.
        recent = [video_fingerprint(link) for link in self.recent_videos if allowed_page(link, domain)]
        self.process.write(json.dumps([domain, url, keywords, self.visible, recent]).encode("ascii"))
        self.process.closeWriteChannel()

    def _read(self):
        while not self.done and self.process.canReadLine():
            try:
                data = json.loads(bytes(self.process.readLine()))
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict):
                if data.get("step") in ("reading", "playing"):
                    self.progress.emit(data["step"])
                elif "url" in data:
                    self.result = data

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self._finished()

    def _finished(self, code=1, status=None):
        if not self.done:
            self._read()
            self.done = True
            self.deadline.stop()
            self.completed.emit(self.result if code == 0 and status == QProcess.NormalExit else {})
        self.deleteLater()

    def _timeout(self):
        self.stop()
        self.completed.emit({})

    def stop(self):
        self.done = True
        self.deadline.stop()
        self.process.kill()
