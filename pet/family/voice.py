"""Local voice pack and the on-demand, single-process speech queue."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import tempfile
import wave
import zipfile
from collections import deque
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "voice"
PACK_SHA256 = "0f4be2941733ac8ca930bb6af436e3f84736b641e89dbc7dc18f97bc72855810"
ARRIVAL = "当当当当，鲸鲸来也～"
PRESETS = {
    ARRIVAL: "arrival", "你先忙，我在旁边陪你一会儿。": "company", "嗨，我在呢！": "hi",
    "晚安，做个好梦呀。": "night", "我发现了一个好玩的，快来看！": "fun",
    "嘿嘿，我也想你啦！": "miss", "我有个小发现，想讲给你听！": "found", "今天也辛苦啦，抱抱！": "hug",
}
TEXT_ONLY = re.compile(r"(?:别(?!忘)|不要|不用|先不|不想听|不必|不方便听|不发).{0,8}语音|只(?:用|发|回|要)文字|用文字|打字回")
MANDARIN = re.compile(r"[\u3400-\u9fff\d ，。？！…、：；～~,.?!「」“”‘’—]+")
MAX_AUDIO = 32000 * 2 * 24 + 128
VOICE_INTERVAL = 180


def duration(data):
    """Accept only short PCM WAVs that can be replayed without a network source."""
    if not data or len(data) > MAX_AUDIO:
        return 0
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            count = source.getnframes()
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 32000):
                return 0
            if not 12800 <= count <= 768000:
                return 0
            pcm = source.readframes(count)
            if len(pcm) != count * 2 or not any(pcm):
                return 0
            return round(count / 32)
    except (EOFError, ValueError, wave.Error):
        return 0


def preset(text):
    words = re.findall(r"[\u3400-\u9fff]", text)
    return next((name for phrase, name in PRESETS.items()
                 if re.findall(r"[\u3400-\u9fff]", phrase) == words), None)


class VoiceMessages(QObject):
    completed = Signal(object, str, bytes)
    changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.home = Path(os.getenv("DESKTOP_PET_VOICE_DIR") or Path.home() / ".desktop-pet" / "voice").resolve()
        self.python = self.home / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.pack = self.home / "JingjingVoice.zip"
        self.enabled = not (self.home / "disabled").exists()
        self.installed = self.pack.is_file() and (self.home / "reference.wav").is_file()
        self.cooldown = 0
        self.queue = deque()
        self.worker = None
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._expired)

    @property
    def dynamic(self):
        return self.python.is_file() and (self.home / "v2.ready").is_file()

    @property
    def available(self):
        return self.enabled and self.installed

    def import_pack(self, path):
        with Path(path).open("rb") as file:
            data = file.read(2 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != PACK_SHA256:
            raise ValueError("请选原版 JingjingVoice.zip 音色包，无需解压。")
        with zipfile.ZipFile(io.BytesIO(data)) as source:
            reference = source.read("reference.wav")
        self.home.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.home) as folder:
            for dest, content in ((self.pack, data), (self.home / "reference.wav", reference)):
                temp = Path(folder) / dest.name
                temp.write_bytes(content)
                temp.replace(dest)
        self.installed = True
        self.changed.emit()

    def set_enabled(self, enabled):
        marker = self.home / "disabled"
        if enabled:
            marker.unlink(missing_ok=True)
        else:
            self.home.mkdir(parents=True, exist_ok=True)
            marker.touch()
            self.stop()
        self.enabled = enabled
        self.changed.emit()

    def can_offer(self, activity, latest=""):
        return (self.available and activity not in ("work", "focus") and not TEXT_ONLY.search(latest)
                and monotonic() >= self.cooldown and not self.queue)

    def options(self, requested=False):
        options = {"requested": requested}
        if self.dynamic:
            options["max_chars"] = 64
        else:
            options["presets"] = list(PRESETS)
        return options

    def note_sent(self):
        self.cooldown = monotonic() + VOICE_INTERVAL

    def clip(self, name):
        try:
            with zipfile.ZipFile(self.pack) as source, source.open(name + ".wav") as clip:
                data = clip.read(MAX_AUDIO + 1)
            return data if duration(data) else b""
        except (OSError, KeyError, zipfile.BadZipFile, EOFError, RuntimeError):
            return b""

    def send(self, ticket, text):
        if (not self.available or not 1 <= len(text) <= 64 or not MANDARIN.fullmatch(text)
                or not re.search(r"[\u3400-\u9fff]", text)):
            return False
        name = preset(text) if not re.search(r"\d", text) else None
        if name and (data := self.clip(name)):
            self.note_sent()
            self.completed.emit(ticket, text, data)
            return True
        if not self.dynamic or len(self.queue) >= 4 or any(key == ticket for key, _ in self.queue):
            return False
        self.queue.append((ticket, text))
        if len(self.queue) == 1:
            self._start()
        return True

    def _start(self):
        self.timer.start(120_000)
        if self.worker is None:
            proc = self.worker = QProcess(self)
            proc.setStandardErrorFile(QProcess.nullDevice())
            proc.setWorkingDirectory(str(self.home))
            proc.readyReadStandardOutput.connect(self._read)
            proc.errorOccurred.connect(self._failed)
            proc.finished.connect(self._failed)
            proc.start(str(self.python), ["-I", "-X", "utf8", "-u", str(SCRIPTS / "worker.py"), str(self.home)])
        if self.worker is not None:
            self.worker.write((self.queue[0][1] + "\n").encode())

    def _read(self):
        if not self.queue or self.sender() is not self.worker:
            return
        if self.worker.bytesAvailable() > 2_100_000:
            self._expired()
            return
        if not self.worker.canReadLine():
            return
        try:
            data = base64.b64decode(bytes(self.worker.readLine()).strip(), validate=True)
        except ValueError:
            data = b""
        key, text = self.queue.popleft()
        if self.queue:
            self._start()
        else:
            self.timer.start(90_000)
        if duration(data):
            self.note_sent()
            self.completed.emit(key, text, data)
        else:
            self.completed.emit(key, text, b"")

    def _failed(self, *_):
        if self.sender() is self.worker:
            self._expired()

    def _expired(self):
        pending = tuple(self.queue)
        self.stop()
        for key, text in pending:
            self.completed.emit(key, text, b"")

    def stop(self):
        self.timer.stop()
        self.queue.clear()
        proc, self.worker = self.worker, None
        if proc is not None:
            if proc.state() != QProcess.NotRunning:
                proc.kill()
                proc.waitForFinished(1000)
            proc.deleteLater()
