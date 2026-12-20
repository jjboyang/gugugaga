"""Run one bounded capability trial at a time using the exploration tools."""
from dataclasses import dataclass
from queue import Empty, SimpleQueue
import shutil
from threading import Event, Thread
from time import monotonic, time

from PySide6.QtCore import QObject, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from pet.diagnostics import diagnostics
from pet.explore.exploration_agents import DEEPSEEK_ASR_ENDPOINT, build_audio_request, read_audio_transcript
from pet.explore.exploration_methods import practice
from pet.explore.exploration_video import VIDEO_TIMEOUT, collect_video, timestamp_text, video_page
from pet.family.family_capabilities import TRANSCRIBE


@dataclass
class Trial:
    task: object
    steps: tuple
    deadline: float
    cancelled: Event
    results: SimpleQueue
    reply: QNetworkReply | None = None
    secret: str = ""
    sample: object = None


class ChatCapabilityRunner(QObject):
    def __init__(self, controller, tasks):
        super().__init__(controller)
        self.controller = controller
        self.tasks = tasks
        self.methods = controller.diary.methods
        self.network = QNetworkAccessManager(self)
        self.active = None

    def tick(self):
        if self.active:
            self._poll()
            return
        now = time()
        for task in self.tasks.pending(now):
            state = self._blocked(task)
            if state:
                if state != task["state"] and self.tasks.transition(task, state):
                    self.controller.refresh_chat_capabilities()
                continue
            if self.tasks.transition(task, "running", lease=now + VIDEO_TIMEOUT + 40):
                running = self.tasks.get(task["id"])
                steps = self.methods.steps_for(task["effect"])
                self._start(running, steps)
                self.controller.refresh_chat_capabilities()
                break

    def _blocked(self, task):
        if task["effect"] == TRANSCRIBE:
            if not self.controller.diary.growth.transcription_allowed():
                return "permission"
            if not self._transcription_key():
                return "connection"
        elif not self.controller._family_chat_agent():
            return "connection"
        if not shutil.which("ffmpeg"):
            return "install"
        return ""

    def _transcription_key(self):
        agent = next((agent for agent in self.controller._available_agents() if agent.provider == "deepseek"), None)
        return self.controller._read_key(agent) if agent else None

    def _start(self, task, steps):
        trial = Trial(task, steps, monotonic() + VIDEO_TIMEOUT, Event(), SimpleQueue())
        self.active = trial

        def worker():
            try:
                source, anchor = task["source"], task["anchor_ms"]
                if task["effect"] == TRANSCRIBE:
                    video = video_page(source)
                    result = collect_video(video, trial.cancelled, timestamp_ms=anchor) if video else None
                    value = result.audio[0] if result and result.audio else None
                else:
                    value = practice(steps, (source, anchor, None), trial.cancelled)
            except Exception:
                value = None
            if not trial.cancelled.is_set():
                trial.results.put(value)

        Thread(target=worker, name="dafeiyu-chat-capability", daemon=True).start()

    def _poll(self):
        trial = self.active
        if trial.task["effect"] == TRANSCRIBE:
            if not self.controller.diary.growth.transcription_allowed():
                self.stop("permission")
                self.controller.refresh_chat_capabilities()
                return
        if monotonic() >= trial.deadline:
            self._finish()
            return
        if trial.reply is not None:
            return
        try:
            value = trial.results.get_nowait()
        except Empty:
            return
        if trial.task["effect"] == TRANSCRIBE and value is not None:
            self._request_audio(trial, value)
        else:
            self._finish(artifact=value)

    def _request_audio(self, trial, sample):
        secret = self._transcription_key()
        if not secret:
            self.stop("connection")
            self.controller.refresh_chat_capabilities()
            return
        content_type, body = build_audio_request(sample)
        request = QNetworkRequest(QUrl(DEEPSEEK_ASR_ENDPOINT))
        request.setRawHeader(b"Content-Type", content_type.encode("ascii"))
        request.setRawHeader(b"Authorization", ("Bearer " + secret).encode("ascii"))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        reply = self.network.post(request, body)
        diagnostics.watch_reply(reply, "trial_audio", timeout_ms=24_000)
        trial.reply, trial.secret, trial.sample = reply, secret, sample
        trial.deadline = monotonic() + 24
        reply.setReadBufferSize(65_537)
        reply.readyRead.connect(lambda: reply.abort() if reply.bytesAvailable() > 65_536 else None)
        reply.finished.connect(lambda: self._audio_finished(trial))

    def _audio_finished(self, trial):
        reply = trial.reply
        try:
            if self.active is not trial:
                return
            if not self.controller.diary.growth.transcription_allowed():
                trial.reply = None
                self.stop("permission")
                self.controller.refresh_chat_capabilities()
                return
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            result = ""
            if (status is not None and 200 <= status < 300 and reply.error() == QNetworkReply.NoError
                    and reply.bytesAvailable() <= 65_536 and self._transcription_key() == trial.secret):
                try:
                    transcript = read_audio_transcript(bytes(reply.readAll()), trial.sample)
                    if transcript and trial.secret not in transcript.text:
                        start = timestamp_text(transcript.start_ms)
                        end = timestamp_text(transcript.end_ms)
                        result = f"音频转写 {start}–{end}\n{transcript.text}"
                except ValueError:
                    pass
            trial.reply = None
            self._finish(result=result)
        finally:
            reply.deleteLater()

    def _finish(self, *, result="", artifact=None):
        trial = self.active
        self._detach()
        self.tasks.finish(trial.task, self.methods, trial.steps, result=result, artifact=artifact)
        self.controller.refresh_chat_capabilities()

    def _detach(self):
        trial, self.active = self.active, None
        trial.cancelled.set()
        if trial.reply is not None:
            trial.reply.abort()

    def stop(self, state="queued"):
        if self.active is not None:
            task = self.active.task
            self._detach()
            self.tasks.transition(task, state)
