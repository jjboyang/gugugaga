"""Schedule bounded background outings without blocking the pet window."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field, replace
from datetime import datetime
from html import escape
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import random
import shutil
import sqlite3
import subprocess
from threading import Event, Thread
import time

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QApplication

from pet.diagnostics import diagnostics
from pet.motion.expressions import discovery_expression, during, practice_result, scene
from pet.explore.browser_visit import BrowserVisit, allowed_page, page_issue
from pet.explore.exploration import (
    BILIBILI_DOMAIN, DAILY_LIMIT_REACHED, Activity, AgentConnection, ExplorationDiary,
    ExplorationQuotaWait, ExplorationWebsite, choose_activity, choose_website, exploration_source,
    project_source, read_url, website_domain, within_website,
)
from pet.explore.exploration_agents import (
    DEEPSEEK_ASR_ENDPOINT, DEEPSEEK_CHAT_ENDPOINT, DEEPSEEK_FETCH_ENDPOINT, build_audio_request,
    build_request, build_website_reaction, parse_result, parse_website_reaction, parse_website_search,
    read_audio_transcript, read_website_page, website_links,
)
from pet.explore.capability_panel import CapabilityPanel, capability_details
from pet.explore.exploration_growth import FFMPEG_HELP, SHARE_LEARN_DAYS, ffmpeg_install_command
from pet.explore.exploration_methods import practice
from pet.explore.exploration_panel import AgentSettingsPanel, ExplorationPanel, GrowthPanel, WebsiteSettingsPanel
from pet.explore.exploration_pictures import PICTURE_TIMEOUT, PictureCandidate, collect_pictures
from pet.explore.exploration_video import AudioSample, TimedText, VIDEO_TIMEOUT, VideoMaterial, collect_video, video_page
from pet.family.family_capabilities import ChatCapabilities
from pet.life.decoder import DecoderSkill
from pet.growth.habits import habits
from pet.life.study import StudyRunner, details as study_details
from pet.family.family_capability_runner import ChatCapabilityRunner
from pet.family.family_share_panel import FamilyShareController
from pet.family.family_shares import CLOCK, LINK, compact, parse_shared_message, start_time


IDLE_BEFORE_EXPLORING = 10 * 60
OUTING_INTERVAL = 15 * 60
INVITATION_INTERVAL = (15 * 60, 45 * 60)
INVITATION_QUIET_SECONDS = 30
LEARNED_SHARE_QUIET_SECONDS = 3 * 60
INVITATION_HOLD_MS = 8000
DAILY_INVITATION_LIMIT = 3
REQUEST_TIMEOUT_MS = 40_000
SITE_SEARCH_TIMEOUT_MS = 12_000
FETCH_TIMEOUT_MS = 8_000
ASR_TIMEOUT_MS = 24_000
MAX_CANDIDATES = 3  # Per site, at most one site change within the original deadline.
NO_EVIDENCE = "只找到了标题或简介，没读到可核实的内容。"
RECENT_VIDEO = "这些视频最近看过了，暂时没找到新内容。"
MISSING = "原内容已删除或页面不存在。"
RESTRICTED = "网站要求登录或验证，这次没有继续。"
MAX_RESPONSE_BYTES = 512 * 1024
DIARY_ERROR = "探索日记暂时读写不了。"
KEY_ERROR = "系统钥匙串不可用。请解锁钥匙串后再试。"
TRANSCRIPTION_DISABLED = "已关闭公开视频转写。"


@dataclass
class Outing:
    id: int
    agent: AgentConnection
    automatic: bool
    activity: Activity
    website: ExplorationWebsite | None = None
    stage: str = "agent"
    page_url: str = ""
    results: list = field(default_factory=list)
    remaining: list = field(default_factory=list)
    attempted: set[str] = field(default_factory=set)
    recent_videos: frozenset[str] = frozenset()
    site_misses: int = 0
    searched: bool = False
    refreshed: bool = False
    switched: bool = False
    fetch_retried: bool = False
    stop_cause: str = ""
    access_failed: bool = False
    retry_until: float = field(default_factory=lambda: time.monotonic() + 100)
    last_miss: str = ""
    links: list = field(default_factory=list)
    pictures: list[PictureCandidate] = field(default_factory=list)
    timed_text: list[TimedText] = field(default_factory=list)
    audio: list[AudioSample] = field(default_factory=list)
    video_status: str = ""
    stream: tuple[str, float] | None = None
    blocked_video: str = ""
    alternative_tried: bool = False
    use_browser: bool = False
    browser_status: str = ""
    browser_frame: PictureCandidate | None = None

    @property
    def domain(self):
        # Never log a candidate URL, the search query or the service endpoint.
        return website_domain(self.website.domain) if self.website else None

    def log(self, event, **fields):
        diagnostics.record(f"exploration.{event}", outing=self.id, domain=self.domain, **fields)


@dataclass
class PracticeJob:
    row: sqlite3.Row
    steps: tuple[str, ...]
    lease: float
    cancelled: Event
    result: SimpleQueue


class SystemCredentials:
    SERVICE = "gugugaga.dafeiyu.agents"
    NATIVE_BACKENDS = {
        "keyring.backends.macOS", "keyring.backends.Windows", "keyring.backends.SecretService",
        "keyring.backends.kwallet", "keyring.backends.libsecret",
    }

    @classmethod
    def _backend(cls):
        from keyring import get_keyring

        backend = get_keyring()
        choices = backend.backends if type(backend).__module__ == "keyring.backends.chainer" else [backend]
        for choice in choices:
            if type(choice).__module__ in cls.NATIVE_BACKENDS:
                return choice
        raise RuntimeError(KEY_ERROR)

    def get(self, connection_id):
        return self._backend().get_password(self.SERVICE, connection_id)

    def set(self, connection_id, secret):
        backend = self._backend()
        if secret:
            backend.set_password(self.SERVICE, connection_id, secret)
        elif backend.get_password(self.SERVICE, connection_id) is not None:
            backend.delete_password(self.SERVICE, connection_id)


class ExplorationController(QObject):
    def __init__(self, window, rig, *, is_active, diary_path=None, credentials=None, music_topics=None):
        super().__init__(window)
        self.window = window
        self.rig = rig
        self.is_active = is_active
        self.music_topics = music_topics
        self.life = None
        self.wish_panel = None
        self.next_wish_check = 0.0
        self.study = self.decoder = None
        self.credentials = credentials if credentials is not None else SystemCredentials()
        self.rng = random.Random()
        self.panel = None
        self.growth_panel = None
        self.capability_panel = None
        self.growth_status = ""
        self.ffmpeg_install = None
        self.settings_panel = None
        self._displayed_quota_day = None
        self.reply = None
        self.visit = None
        self.media_job = None
        self.practice_job = None
        self.next_practice_check = 0.0
        self.outing = None
        self.buffer = bytearray()
        self.request_key = ""
        self.request_error = ""
        self.status = ""
        self.last_touch = time.monotonic()
        self.next_outing = 0.0
        self._automatic_quota_wait = None
        self._last_wait = None
        self._repeat_wait_at = 0.0
        self.invitation = None
        self.invitation_day = None
        self.next_invitation = 0.0
        self.closing = False
        path = diary_path if diary_path is not None else Path(os.environ.get(
            "DESKTOP_PET_EXPLORATION_PATH", str(Path.home() / ".desktop-pet" / "exploration.sqlite3"),
        ))
        self.diary = None
        try:
            self.diary = ExplorationDiary(path)
            self.chat_capabilities = ChatCapabilities(self.diary.db)
            self.study = StudyRunner(self)
            self.diary.archive.prepare()
            self.decoder = DecoderSkill(self.diary.db)
        except (OSError, sqlite3.Error):
            if self.diary is not None:
                self.diary.close()
            self.diary = None
            self.chat_capabilities = None
            self.status = DIARY_ERROR
        self.chat_trials = ChatCapabilityRunner(self, self.chat_capabilities) if self.chat_capabilities else None
        self.family_share = FamilyShareController(
            window, self.diary.family_shares if self.diary else None, is_active,
            chat_agent=self._family_chat_agent, read_key=self._read_key, open_settings=self.open_settings,
            chat_experience=self.diary.chat_experience if self.diary else None,
            capabilities=self.chat_capabilities, refresh_capabilities=self.refresh_chat_capabilities,
            act_on_task=self.act_on_chat_capability, chat_about_task=self.chat_about_capability,
            help_details=self.capability_help_context,
            transcription_key=self._family_transcription_key,
            use_help=self.apply_capability_help,
        )

        self.family_share.wishes = self.diary.wishes if self.diary else None
        self.network = QNetworkAccessManager(self)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(lambda: self._abort_request("这次逛得有点久，下次再去。", timeout=True))
        self.outing_deadline = QTimer(self)
        self.outing_deadline.setSingleShot(True)
        self.outing_deadline.timeout.connect(lambda: self._cancel("这一轮用时太久，先停一下。", cause="outing_timeout"))
        self.media_timer = QTimer(self)
        self.media_timer.setInterval(70)
        self.media_timer.timeout.connect(self._check_media)
        window.exploration_requested.connect(self.open_panel)
        window.capabilities_requested.connect(self.open_capabilities)
        window.interaction_started.connect(self._touched)
        window.drag_started.connect(self._cancel_invitation)

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        if self.diary is not None:
            self.timer.start()

    def open_panel(self, *, entry_id=None):
        if not self.is_active():
            return
        self._cancel_invitation()
        if self.panel is None:
            self.panel = ExplorationPanel(self)
        self._refresh()
        if entry_id is not None:
            for index, entry in enumerate(self.panel.entries):
                if entry["id"] == entry_id:
                    self.panel.history.setCurrentRow(index)
                    break
        self.panel.show()
        diagnostics.window(self.panel)
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.begin_reading()

    def open_settings(self):
        if self.diary is None or self.settings_panel is not None:
            return
        try:
            self.settings_panel = AgentSettingsPanel(self, self.panel)
            self.settings_panel.exec()
        except sqlite3.Error:
            self.status = DIARY_ERROR
        finally:
            self.settings_panel = None
            self._refresh()

    def open_growth(self, *, goal_id=None):
        if not self.is_active() or self.diary is None or self.closing:
            return
        self._touched()
        self._cancel_invitation()
        if self.growth_panel is None:
            self.growth_panel = GrowthPanel(self, self.panel or self.window)
        self._refresh_growth(force=True)
        if goal_id is not None:
            self.growth_panel.select_goal(goal_id)
        self.growth_panel.show()
        self.growth_panel.raise_()
        self.growth_panel.activateWindow()

    def open_capabilities(self, *, selected=None):
        if not self.is_active() or self.diary is None or self.closing:
            return
        self._touched()
        self._cancel_invitation()
        if self.capability_panel is None:
            self.capability_panel = CapabilityPanel(self, self.window)
        self._refresh_capabilities(force=True, selected=selected)
        self.capability_panel.show()
        self.capability_panel.raise_()
        self.capability_panel.activateWindow()

    def _sync_ffmpeg(self):
        if self.ffmpeg_install is None and shutil.which("ffmpeg"):
            with self.diary.db:
                return self.diary.growth.ffmpeg_ready()
        return 0

    def _refresh_growth(self, *, force=False):
        if self.growth_panel is None or self.diary is None or (not force and not self.growth_panel.isVisible()):
            return
        try:
            self._sync_ffmpeg()
            self.growth_panel.refresh(
                self.diary.growth.rows(), self.growth_status,
                can_install=ffmpeg_install_command() is not None,
                installing=self.ffmpeg_install is not None or self._installation_running(time.time()),
                feedback_days=self.diary.growth.sharing_feedback_days(),
            )
        except sqlite3.Error:
            self.growth_panel.status.setText(DIARY_ERROR)
            self.growth_panel.status.show()

    def _refresh_capabilities(self, *, force=False, selected=None):
        panel = self.capability_panel
        if panel is None or self.diary is None or (not force and not panel.isVisible()):
            return
        try:
            rows = [((origin, row[key]), row["state"], capability_details(origin, row))
                    for origin, key, items in (("chat", "id", self.chat_capabilities.items()),
                                               ("exploration", "outing_id", self.diary.methods.items()))
                    for row in items]
            rows.extend((("goal", row["id"]), "waiting", capability_details("goal", self._goal_capability(row)))
                        for row in self.diary.growth.capability_items())
            if decoder := self.decoder.card(bool(shutil.which("ffmpeg"))):
                rows.append(decoder)
            studies = self.study.book.items()
            if selected and selected[0] == "study" and not any(r["id"] == selected[1] for r in studies):
                if row := self.study.book.get(selected[1]):
                    studies.insert(0, row)
            rows.extend((("study", row["id"]), row["state"], study_details(row)) for row in studies)
            rows.sort(key=lambda item: item[1] == "done")
            panel.refresh(
                rows, self.growth_status, ffmpeg=bool(shutil.which("ffmpeg")),
                can_install=ffmpeg_install_command() is not None,
                installing=self.ffmpeg_install is not None or self._installation_running(time.time()),
                transcription=self.diary.growth.transcription_allowed(), connected=bool(self._available_agents()),
                methods=self.diary.methods.learned(), selected=selected,
            )
        except sqlite3.Error:
            panel.status.setText(DIARY_ERROR)
            panel.status.show()

    def _capability_item(self, origin, task_id):
        if origin == "study":
            return self.study.book.get(task_id)
        if origin == "chat":
            return self.chat_capabilities.get(task_id)
        if origin == "goal":
            row = next((row for row in self.diary.growth.capability_items() if row["id"] == task_id), None)
            return self._goal_capability(row) if row else None
        return self.diary.methods.get(task_id)

    @staticmethod
    def _goal_capability(row):
        return {"purpose": row["purpose"], "state": "waiting", "effect": "ffmpeg",
                "gap": "原视频没读到字幕，其他来源也没找到答案，需要 FFmpeg 读取片段。"}

    def help_notes(self, origin, task_id, *, before=None):
        return [compact(note["text"], 160)
                for note in self.diary.family_shares.help_notes(origin, task_id, before=before)]

    def capability_help_context(self, origin, task_id, *, before):
        task = self._capability_item(origin, task_id)
        if task:
            details = study_details(task) if origin == "study" else capability_details(origin, task)
            details["user_notes"] = self.help_notes(origin, task_id, before=before)
            if origin == "chat":
                details["has_video_source"] = bool(task["source"])
                details["has_timestamp"] = task["anchor_ms"] >= 0
            return details
        return None

    def chat_about_capability(self, origin, task_id):
        if self.diary is None or self.closing or not self.is_active():
            return
        try:
            task = self._capability_item(origin, task_id)
            if task:
                title = study_details(task)["purpose"] if origin == "study" else task["purpose"]
                share_id = (task["share_id"] if origin == "chat"
                            else self.diary.family_shares.exploration_help_topic(origin, task_id, title))
                self.family_share.open(share_id=share_id, help_item=(origin, task_id), title=title)
        except sqlite3.Error:
            self.window.say(DIARY_ERROR, "whale")

    def apply_capability_help(self, origin, task_id, text):
        if origin == "study":
            return self.study.help(task_id, text)
        task = self._capability_item(origin, task_id)
        if not task:
            return ""
        if origin == "goal":
            return ""
        note = LINK.sub(" ", text)
        if len(CLOCK.findall(note)) > 1:
            return "我看到了几个时间点。这次先从哪一个试呀？"
        timestamp = start_time("", note)
        if origin == "exploration":
            if timestamp is not None and self.diary.methods.supply_time(task_id, timestamp):
                self.next_practice_check = 0
                return "这个时间点我收到了。等手边的工具就绪，我会接着试。"
            return ""
        if task["state"] not in {"source", "failed"}:
            return ""
        try:
            message = parse_shared_message(text)
        except ValueError:
            return ""
        if self.chat_capabilities.supply_source(task_id, message, message.start_ms if message.url else timestamp):
            updated = self.chat_capabilities.get(task_id)
            if updated["state"] == "queued":
                return "这下有片段可以试啦。我会先检查工具和授权，再接着做。"
            return "线索收到了。" + ("再给我一个时间点吧。" if updated["source"] else "再把公开视频链接发给我吧。")
        return ""

    def choose_capability_action(self, origin, task_id, *, install):
        if self.diary is None or self.closing or not self.is_active():
            return
        try:
            if origin == "decoder":
                self.choose_decoder_action(install)
                return
            task = self._capability_item(origin, task_id)
            if not task:
                return
            state = task["state"]
            if origin == "study":
                self.study.action(task_id, install)
            elif state in {"waiting", "install"}:
                if install and ffmpeg_install_command() is None:
                    self.choose_growth_action(None, "help")
                elif origin == "chat":
                    self.choose_chat_install(task_id, install)
                elif origin == "goal":
                    self.choose_growth_action(task_id, "install" if install else "pause")
                else:
                    self.choose_trial_action(task_id, install)
            elif origin == "chat":
                self.act_on_chat_capability(task_id)
            elif state in {"failed", "paused"}:
                self.diary.methods.retry(task_id)
                self.next_practice_check = 0
                self._refresh_capabilities()
        except sqlite3.Error:
            self.capability_panel.status.setText(DIARY_ERROR)
            self.capability_panel.status.show()

    def choose_growth_action(self, goal_id, action):
        if not self.is_active() or self.diary is None or self.closing:
            return
        self._touched()
        self.growth_status = ""
        try:
            if action == "check":
                self._sync_ffmpeg()
                self.growth_status = ("可以继续读视频了。" if shutil.which("ffmpeg")
                                      else "暂时没在系统路径上找到 FFmpeg。刚装好时可以重启桌宠再检查。")
            elif action == "help":
                QDesktopServices.openUrl(QUrl(FFMPEG_HELP))
            elif action == "install":
                self._install_ffmpeg(goal_id)
            else:
                with self.diary.db:
                    changed = self.diary.growth.choose(goal_id, action)
                if not changed:
                    self.growth_status = "这件事的状态已变更，或我手上还有三个要跟进的事。"
        except sqlite3.Error:
            self.growth_status = DIARY_ERROR
        self._refresh_growth()
        self._refresh_capabilities()

    def refresh_chat_capabilities(self):
        if self.family_share.is_open():
            share_id = self.family_share.panel.selected_id
            if share_id is not None:
                self.family_share.show_message(share_id)
        self._refresh_growth()
        self._refresh_capabilities()

    def act_on_chat_capability(self, task_id):
        if self.diary is None or self.closing or not self.is_active():
            return
        try:
            task = self.chat_capabilities.get(task_id)
            if task is None:
                return
            if task["state"] in {"permission", "connection"}:
                self.open_settings()
            elif task["state"] in {"paused", "failed"}:
                self.chat_capabilities.transition(task, "queued")
                self.chat_trials.tick()
                self.refresh_chat_capabilities()
            else:
                self.open_capabilities(selected=("chat", task_id))
        except sqlite3.Error:
            self.family_share.panel.show_error(DIARY_ERROR)

    def choose_decoder_action(self, proceed):
        item = self.decoder.card(bool(shutil.which("ffmpeg")))
        if not item or self._installation_running(time.time()):
            return
        if not proceed or item[1] == "paused":
            self.decoder.pause(not proceed)
        elif item[1] == "validate" and self.life:
            self.life.start()
        elif item[1] == "install":
            if ffmpeg_install_command() is None:
                self.choose_growth_action(None, "help")
            else:
                self._install_ffmpeg(None, decoder=True)
        self._refresh_capabilities()

    def _installation_running(self, now):
        return (self.decoder.installing(now) or self.diary.growth.install_running(now)
                or self.diary.methods.install_running(now) or self.chat_capabilities.install_running(now))

    def choose_chat_install(self, task_id, install):
        if self.diary is None or self.closing or not self.is_active() or task_id is None:
            return
        try:
            if install:
                self._install_ffmpeg(None, chat_task_id=task_id)
            elif not self.ffmpeg_install and not self._installation_running(time.time()):
                task = self.chat_capabilities.get(task_id)
                if task and task["state"] == "install":
                    self.chat_capabilities.transition(task, "paused")
        except sqlite3.Error:
            self.growth_status = DIARY_ERROR
        self.refresh_chat_capabilities()

    def choose_trial_action(self, trial_id, install):
        if self.diary is None or self.closing or not self.is_active() or trial_id is None:
            return
        try:
            if install:
                self._install_ffmpeg(None, trial_id=trial_id)
            else:
                self.diary.methods.pause_waiting(trial_id, time.time())
        except sqlite3.Error:
            self.growth_status = DIARY_ERROR
        self._refresh_growth()
        self._refresh_capabilities()

    def _install_ffmpeg(self, goal_id, *, trial_id=None, chat_task_id=None, decoder=False):
        if self._sync_ffmpeg() or shutil.which("ffmpeg"):
            self.growth_status = "已经找到 FFmpeg 了。"
            return
        command = ffmpeg_install_command()
        if command is None:
            self.growth_status = "这台电脑需要按安装说明操作。"
            return
        started = time.time()
        with self.diary.db:
            self.diary.db.execute("BEGIN IMMEDIATE")
            reserved = False
            if not self.ffmpeg_install and not self._installation_running(started):
                if decoder:
                    reserved = self.decoder.reserve(started)
                elif chat_task_id is not None:
                    reserved = self.chat_capabilities.begin_install(chat_task_id, started)
                elif trial_id is not None:
                    reserved = self.diary.methods.begin_install(trial_id, started)
                else:
                    reserved = self.diary.growth.begin_install(goal_id, started)
        if not reserved:
            self.growth_status = "安装正在进行，或这条请求已经处理过了。"
            return
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        except OSError:
            with self.diary.db:
                self._finish_install_reservation(goal_id, trial_id, started, chat_task_id, decoder)
            self.growth_status = "没能启动系统包管理器，可以查看安装说明。"
            return
        self.ffmpeg_install = (process, goal_id, trial_id, started, chat_task_id, decoder)
        self.growth_status = "安装已交给系统包管理器。"

    def _finish_install_reservation(self, goal_id, trial_id, started, chat_task_id, decoder):
        if decoder:
            self.decoder.finish_install(started)
        elif chat_task_id is not None:
            self.chat_capabilities.finish_install(chat_task_id, started)
        elif trial_id is None:
            self.diary.growth.finish_install(goal_id, started)
        else:
            self.diary.methods.finish_install(trial_id, started)

    def _check_ffmpeg_install(self):
        if self.ffmpeg_install is None:
            return
        process, goal_id, trial_id, started, chat_task_id, decoder = self.ffmpeg_install
        result = process.poll()
        if result is None:
            return
        with self.diary.db:
            self._finish_install_reservation(goal_id, trial_id, started, chat_task_id, decoder)
        self.ffmpeg_install = None
        self.next_practice_check = 0
        if self._sync_ffmpeg() or shutil.which("ffmpeg"):
            self.growth_status = "FFmpeg 已就绪，我下次会接着找。"
        elif result == 0:
            self.growth_status = "包管理器已完成。请重启桌宠，让我重新检测 FFmpeg。"
        else:
            self.growth_status = "包管理器没完成安装，可以查看安装说明或重试。"
        self._refresh_growth()
        self._refresh_capabilities()

    def open_websites(self):
        if self.diary is None:
            return
        try:
            WebsiteSettingsPanel(self, self.panel).exec()
        except sqlite3.Error:
            self.status = DIARY_ERROR
        self._refresh()

    def remove_website(self, domain):
        self.diary.remove_website(domain)
        if self.practice_job and self.practice_job.row["domain"] == domain:
            self._stop_practice()
        if self.outing and self.outing.website and self.outing.website.domain == domain:
            self._cancel("已移除这个探索网站。")

    def save_settings(self, settings):
        try:
            self.diary.save_settings(settings)
        except ValueError as error:
            return str(error)
        except sqlite3.Error:
            return DIARY_ERROR
        if not settings.automatic and self.study.active:
            pending = self.study.book.get(self.study.active.task_id)
            if pending["automatic"] and pending["kind"] == "subtitle":
                self.study.stop()
        if not settings.automatic and self.practice_job and self.practice_job.row["automatic"]:
            self._stop_practice()
        if not settings.automatic and self.outing and self.outing.automatic:
            self._cancel("已暂停自动探索。")
        elif not settings.browser and self.visit is not None:
            self._cancel("已关闭独立浏览器。")
        elif not settings.transcribe_public_video and self.outing and self.outing.stage == "transcribe":
            self.outing.audio.clear()
            self._cancel(TRANSCRIPTION_DISABLED)
        if self.outing and not settings.browser:
            self.outing.use_browser = False
        if not settings.invite_to_share:
            self._cancel_invitation()
        self.family_share.check_transcription_access()
        if self.chat_trials and self.is_active():
            self.chat_trials.tick()
        self._automatic_quota_wait = None
        self.status = ""
        self._refresh()
        return ""

    def save_connection(self, connection, old, secret):
        try:
            connection.validate()
            if secret and (not secret.isascii() or any(not 32 < ord(char) < 127 for char in secret)):
                raise ValueError("API Key 的格式有误。")
        except ValueError as error:
            return str(error)
        error = self._update_connection(connection.id, old, secret,
                                        lambda: self.diary.save_connection(connection))
        if not error and self.practice_job and self.practice_job.row["agent_id"] == connection.id:
            self._stop_practice()
        if not error and self.outing and self.outing.agent.id == connection.id:
            self._cancel("连接设置已更新。")
        return error

    def remove_connection(self, connection):
        error = self._update_connection(connection.id, connection, "" if connection.has_key else None,
                                        lambda: self.diary.remove_connection(connection.id))
        if not error and self.practice_job and self.practice_job.row["agent_id"] == connection.id:
            self._stop_practice()
        if not error and self.outing and self.outing.agent.id == connection.id:
            self._cancel("已移除此连接。")
        return error

    def _update_connection(self, connection_id, old, secret, write):
        previous_secret = None
        if secret is not None:
            try:
                previous_secret = self.credentials.get(connection_id) if old and old.has_key else None
                self.credentials.set(connection_id, secret)
            except Exception:
                return KEY_ERROR
        try:
            write()
        except (ValueError, sqlite3.Error):
            if secret is not None:
                try:
                    self.credentials.set(connection_id, previous_secret)
                except Exception:
                    return "连接更新失败，钥匙串也未能恢复。请重新保存此连接的 API Key。"
            return DIARY_ERROR
        self.status = ""
        self._refresh()
        return ""

    def _available_agents(self, automatic=False):
        return [agent for agent in self.diary.connections()
                if agent.enabled and (not automatic or agent.background)]

    def active_panel(self):
        """A window left open behind another app is not an ongoing interaction."""
        modal = QApplication.activeModalWidget()
        if modal and modal.isActiveWindow() and not modal.isMinimized():
            return "dialog"
        for name, panel in (("life", self.life.panel if self.life else None),
                            ("exploration", self.panel), ("settings", self.settings_panel),
                            ("growth", self.growth_panel), ("capability", self.capability_panel),
                            ("wishes", self.wish_panel), ("chat", self.family_share.panel)):
            if panel and panel.isVisible() and not panel.isMinimized() and panel.isActiveWindow():
                return name
        return None

    def log_wait(self, cause, *, panel=None, until=None):
        """The timer runs every second. Log changes and a sparse heartbeat, never UI text."""
        now = time.monotonic()
        key = (cause, panel)
        if key == self._last_wait and now < self._repeat_wait_at:
            return
        self._last_wait = key
        self._repeat_wait_at = now + 15 * 60
        fields = {}
        if panel:
            fields["panel"] = panel
        if until is not None:
            fields["until"] = datetime.fromtimestamp(until).astimezone().isoformat(timespec="seconds")
        diagnostics.record("exploration.wait", cause=cause, **fields)

    def _family_chat_agent(self):
        agents = self._available_agents() if self.diary else []
        return next((agent for provider in ("deepseek", "openai") for agent in agents
                     if agent.provider == provider), None)

    def _family_transcription_key(self):
        if not self.diary or not self.diary.growth.transcription_allowed():
            return None
        for agent in self._available_agents():
            if agent.provider == "deepseek" and (key := self._read_key(agent)):
                return key
        return None

    def open_wishes(self):
        if not self.diary or not self.is_active():
            return
        self._cancel_invitation()
        if self.wish_panel is None:
            from pet.growth.panel import WishPanel
            self.wish_panel = WishPanel(self)
        self.wish_panel.refresh()
        self.wish_panel.show()
        self.wish_panel.raise_()
        self.wish_panel.activateWindow()

    def _wish_time(self):
        return bool(self.life and self.life.settings.enabled and not self.life.occupied()
                    and self.diary.wishes.automatic and self.diary.settings().automatic
                    and 7 <= datetime.now().hour < 23)

    def _grow(self, local, now):
        if (now < self.next_wish_check or not self.life or not self.life.settings.enabled
                or self.life.occupied() or self.life.busy or self.outing or self.practice_job
                or self.invitation or self.chat_trials.active
                or not 7 <= local.hour < 23 or now - self.last_touch < IDLE_BEFORE_EXPLORING
                or self.active_panel()):
            return
        self.next_wish_check = now + 120
        book = self.diary.wishes
        if book.automatic:
            book.reflect(local.timestamp())
            if trial := book.next_practice(local.timestamp()):
                practice_result(self.rig, book, trial)
                self.life.report("刚做了一次小练习，收进「愿望与成长」啦。")

    def start_exploring(self, *, automatic=False, wish_id=None):
        if self.study and self.study.active:
            self.status = "我正在琢磨一句话，等一下再去逛吧。"
            self._refresh()
            return
        if self.life and self.life.busy:
            self.status = "我在听歌，等这一段结束再去逛吧。"
            self._refresh()
            return
        if self.outing is not None or not self.is_active() or self.diary is None or self.closing:
            return
        now = datetime.now()
        try:
            settings = self.diary.settings()
            if automatic and not settings.automatic:
                self.log_wait("automatic_disabled")
                return
            agents = self._available_agents(automatic)
            if not agents:
                if automatic:
                    self.log_wait("no_background_agent")
                else:
                    self.status = "先在「Agent 连接」里添加一个可用的连接。"
                    self._refresh()
                return
            capabilities = sorted({agent.capability for agent in agents})
            if self.panel is not None and not automatic:
                self.panel.finish_reading()
            today = now.date()
            tastes = self.diary.personal_tastes(today)
            music = self.music_topics(today) if self.music_topics else ()
            if wish_id is not None:
                activity = self.diary.wishes.plan(capabilities, now.timestamp(), ident=wish_id)
                if not activity:
                    self.status = "这个愿望暂时不用再找教程。"
                    return
            else:
                activity = self.diary.question_activity(capabilities)
                if not activity and automatic and self._wish_time():
                    activity = self.diary.wishes.plan(capabilities, now.timestamp())
            if activity is None:
                self._sync_ffmpeg()
                activity = self.diary.goal_activity(capabilities)
            if activity is None:
                activity = choose_activity(self.diary.recent(), capabilities, self.rng, music=music,
                                           videos=self.diary.watched_topics(today), tastes=tastes,
                                           shares=self.diary.family_shares.topics(),
                                           known_questions=self.diary.growth.known_questions())
            matching = [agent for agent in agents if agent.capability == activity.capability]
            direct = next((agent for agent in matching if activity.retry_url and agent.provider == "deepseek"), None)
            agent = direct or self.rng.choice(matching)
            agent.validate()
            website = None
            retry_url = ""
            if agent.provider == "deepseek":
                sites = self.diary.available_websites(now.timestamp())
                target = read_url(activity.retry_url) if activity.retry_url else None
                original = next((site for site in sites if target and within_website(target.hostname, site.domain)), None)
                if original and video_page(activity.retry_url):
                    website, retry_url = original, activity.retry_url
                else:
                    avoid = read_url(activity.avoid_url) if activity.avoid_url else None
                    alternatives = [site for site in sites if avoid and not within_website(avoid.hostname, site.domain)]
                    website = choose_website(alternatives or sites, now.timestamp())
                if website is None:
                    raise ValueError("先在「探索网站」里加一个网站，我再去逛。")
                if website.kind == "learned" and website.topic and not activity.from_memory:
                    activity = Activity(website.topic, activity.capability, website.topic)
            if activity.wish_id is None:
                activity = replace(activity, familiar_details=tuple(detail for detail, _ in tastes[:6]))
            key = self._read_key(agent)
            if key is None:
                if automatic:
                    self.log_wait("credentials_unavailable")
                self._refresh()
                return
            # Explicit replays and questions may need the original work.
            recent_videos = (self.diary.recent_videos(now.timestamp())
                             if automatic and not retry_url and activity.question_id is None else frozenset())
            outing_id = self.diary.reserve(agent, activity, now.timestamp(), now.date().isoformat(),
                                          settings.daily_limit, website=website, automatic=automatic)
        except ExplorationQuotaWait as wait:
            self.status = str(wait)
            self._automatic_quota_wait = (wait.retry_at, self.status)
            self.log_wait(wait.cause, until=wait.retry_at.timestamp())
            self._refresh()
            return
        except ValueError as error:
            self.status = str(error)
            if automatic:
                self.log_wait("preparation_failed")
            self._refresh()
            return
        except sqlite3.Error:
            self.status = DIARY_ERROR
            if automatic:
                self.log_wait("diary_error")
            self._refresh()
            return

        self._last_wait = None
        self.next_outing = time.monotonic() + OUTING_INTERVAL
        self.outing = Outing(outing_id, agent, automatic, activity, website, recent_videos=recent_videos)
        self.outing.log("start", automatic=automatic)
        self.request_key = key
        if website:
            # Stay inside the diary's cross-instance reservation even with retries.
            self.outing_deadline.start(240_000)
        where = f"在 {website.domain} " if website else "在"
        self.status = f"我正{where}找「{activity.topic}」。"
        self.rig.set_exploring(True)
        if activity.wish_id:
            during(self.rig, 'study')
        elif activity.capability == 'video':
            during(self.rig, 'video')
        self.outing.use_browser = bool(settings.browser and website and website.kind == "preset")
        if retry_url:
            self.outing.page_url = retry_url
            self._fetch_page()
        else:
            body = build_request(agent, activity, website=website)
            if self.outing.use_browser and website.domain == BILIBILI_DOMAIN and not activity.avoid_url:
                self._browse(body["query"].rsplit(" site:", 1)[0])
            else:
                self._post(agent.endpoint, body, stage="search" if website else "agent")
        self._refresh()

    def _post(self, endpoint, body, *, stage, content_type="application/json"):
        self.outing.stage = stage
        self.outing.stop_cause = ""
        if stage in {"search", "site_search"}:
            self.outing.searched = True
        request = QNetworkRequest(QUrl(endpoint))
        request.setRawHeader(b"Content-Type", content_type.encode("ascii"))
        accept = b"text/event-stream" if self.outing.agent.provider == "dify" else b"application/json"
        request.setRawHeader(b"Accept", accept)
        if self.request_key:
            request.setRawHeader(b"Authorization", f"Bearer {self.request_key}".encode("ascii"))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        payload = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.buffer.clear()
        self.request_error = ""
        self.reply = self.network.post(request, payload)
        timeout = {"site_search": SITE_SEARCH_TIMEOUT_MS, "fetch": FETCH_TIMEOUT_MS,
                   "transcribe": ASR_TIMEOUT_MS}.get(stage, REQUEST_TIMEOUT_MS)
        diagnostics.watch_reply(self.reply, stage, outing=self.outing.id, timeout_ms=timeout,
                                domain=self.outing.domain)
        self.reply.setReadBufferSize(MAX_RESPONSE_BYTES + 1)
        self.reply.readyRead.connect(self._read)
        self.reply.finished.connect(self._finished)
        self.deadline.start(timeout)

    def _read_key(self, agent):
        if not agent.has_key:
            return ""
        try:
            key = self.credentials.get(agent.id)
        except Exception:
            self.status = KEY_ERROR
            return None
        if not key or not key.isascii() or any(not 32 < ord(char) < 127 for char in key):
            self.status = f"「{agent.name}」需要重新保存 API Key。"
            return None
        return key

    def _read(self):
        if self.reply is None or not self.reply.isReadable():
            return
        self.buffer.extend(bytes(self.reply.readAll()))
        if len(self.buffer) > MAX_RESPONSE_BYTES:
            self._abort_request("这次返回的内容太长了。")

    def _abort_request(self, reason, *, timeout=False):
        if self.outing and self.outing.stage in {"search", "site_search", "fetch"} and timeout:
            self.outing.access_failed = True
            reason = "网站搜索或读取服务超时。"
        elif self.outing and self.outing.stage == "transcribe":
            reason = ""
        self._cancel(reason, cause="timeout" if timeout else "response_too_large")

    def stop_exploring(self):
        if self.outing:
            if self.outing.activity.wish_id:
                self.diary.wishes.cancel(self.outing.id)
            self._cancel("已停止本轮探索。", cause="user_stop")

    def _cancel(self, reason, *, cause="cancelled"):
        if self.outing:
            self.outing.stop_cause = cause
            self.outing.log("abort", stage=self.outing.stage, cause=cause)
        if self.visit is not None:
            visit, self.visit = self.visit, None
            visit.stop()
            if self.closing:
                visit.process.waitForFinished(500)
            self._finish_outing(reason)
        elif self.reply is not None:
            self.request_error = reason
            self.reply.abort()
        elif self.media_job is not None:
            self._stop_media()
            self._finish_outing(reason)

    def _finished(self):
        if self.reply is None:
            return
        reply, self.reply = self.reply, None
        outing = self.outing
        agent = outing.agent
        self.deadline.stop()
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        problem = self.request_error
        discovery = None
        learned = None
        if not problem:
            # abort() also emits finished. A cancelled transcription still needs its fallback below.
            if reply.isReadable():
                self.buffer.extend(bytes(reply.readAll()))
            if len(self.buffer) > MAX_RESPONSE_BYTES:
                outing.stop_cause = "response_too_large"
                problem = "这次返回的内容太长了。"
            elif status in {401, 403}:
                problem = f"「{agent.name}」拒绝了请求，请检查凭据和权限。"
            elif status == 429:
                problem = f"「{agent.name}」暂时限流或额度用完了。"
            elif status is not None and not 200 <= status < 300:
                problem = f"「{agent.name}」返回了 HTTP {status}。"
            elif reply.error() != QNetworkReply.NoError or status is None or not reply.isReadable():
                problem = f"这次没连上「{agent.name}」。"
                if outing.stage in {"search", "site_search", "fetch"}:
                    outing.access_failed = True
            if problem and not outing.stop_cause:
                if status is not None and not 200 <= status < 300:
                    outing.stop_cause = f"http_{status}"
                elif reply.error() == QNetworkReply.TimeoutError:
                    outing.stop_cause = "timeout"
                else:
                    outing.stop_cause = "network_error"
        reply.deleteLater()

        if (agent.provider == "http" and outing.stage == "agent" and status == 422 and not self.request_error):
            # Older adapters sometimes enforce the original JSON schema.
            body = build_request(agent, outing.activity)
            for field in ("persona", "optional_result_fields", "familiar_details", "user_question",
                          "self_question", "avoid_url"):
                body.pop(field, None)
            body["previous"].pop("observation", None)
            self._post(agent.endpoint, body, stage="legacy_agent")
            return
        if outing.stage == "transcribe":
            if self.request_error == TRANSCRIPTION_DISABLED:
                self._post_website_reaction()
                return
            if not self.request_error:
                self._receive_transcript(problem)
                return
        if (outing.pictures and outing.stage == "reaction" and not self.request_error
                and status in {400, 415, 422}):
            self._post_website_reaction(with_pictures=False)
            return
        try:
            if outing.website and self._continue_website(outing, problem, status):
                return
            if not problem:
                if outing.website:
                    discovery, learned = parse_website_reaction(
                        self.buffer, outing.results, outing.links, outing.activity, outing.pictures, outing.timed_text,
                    )
                else:
                    outing.alternative_tried = bool(outing.activity.avoid_url)
                    discovery = parse_result(agent, self.buffer)
                key = self.request_key
                if key and any(key == value or (len(key) >= 12 and key in value)
                               for record in (discovery, learned, discovery.picture, discovery.share_need) if record
                               for value in vars(record).values() if isinstance(value, str)):
                    discovery = learned = None
                    problem = "这个 Agent 把凭据写进了回复。"
        except (ValueError, RecursionError) as error:
            if outing.stage == "reaction" and outing.pictures and not problem:
                self._post_website_reaction(with_pictures=False)
                return
            outing.stop_cause = "invalid_response"
            problem = str(error)
        except sqlite3.Error:
            problem = DIARY_ERROR

        if discovery and exploration_source(discovery.url) in outing.recent_videos:
            # An external agent can return a finished result without a candidate list.
            self._finish_outing(RECENT_VIDEO, cause="recent_video")
            return
        if discovery and discovery.evidence_kind == "metadata":
            if outing.website:
                self._next_candidate(NO_EVIDENCE)
            else:
                self._finish_outing(NO_EVIDENCE)
            return
        self._finish_outing(problem, discovery, learned)

    def _finish_outing(self, problem, discovery=None, learned=None, *, cause=""):
        outing, self.outing = self.outing, None
        self.outing_deadline.stop()
        self.request_key = ""
        self.rig.set_exploring(False)
        self.buffer.clear()
        try:
            if outing.activity.wish_id and ((outing.automatic and not self._wish_time())
                                            or self.diary.wishes.stale(outing.id) or self.closing or not self.is_active()):
                self.diary.wishes.cancel(outing.id)
                discovery = learned = None
                problem = "已暂停寻找教程。"
            if outing.website and (discovery or outing.access_failed):
                minutes = self.diary.record_site_access(outing.website.domain, bool(discovery), time.time())
                if minutes:
                    action = "降低优先级" if minutes == 30 else "暂停访问"
                    problem += f" {outing.website.domain} 已{action} {minutes} 分钟。"
            remembered = self.diary.finish(outing.id, discovery, website=learned,
                                           question_id=outing.activity.question_id,
                                           video_agent=outing.agent.capability == "video" and not outing.website,
                                           goal_id=outing.activity.goal_id, blocked_video=outing.blocked_video,
                                           alternative_tried=outing.alternative_tried,
                                           avoid_url=outing.activity.avoid_url, method_agent=outing.agent.id,
                                           method_domain=outing.website.domain if outing.website else "",
                                           automatic=outing.automatic)
            if remembered:
                self.status = f"我记住了 {learned.domain}，改天还想去看看。"
            elif discovery and discovery.picture:
                self.status = "这一轮我留了一张图。"
            else:
                self.status = problem
            if outing.activity.wish_id:
                wish = self.diary.wishes.get(outing.activity.wish_id)
                if wish:
                    self.status = wish["detail"] or self.status
            if self.wish_panel and self.wish_panel.isVisible():
                self.wish_panel.refresh()
            if discovery and not outing.activity.wish_id:
                self.study.from_video(outing, discovery)
                self.status = " ".join(filter(None, (self.status, outing.browser_status, outing.video_status)))
        except sqlite3.Error:
            self.status = DIARY_ERROR
        diary_error = self.status == DIARY_ERROR
        result = cause or outing.stop_cause or ("access_failed" if outing.access_failed else "no_discovery")
        if diary_error:
            result = "diary_error"
        elif discovery:
            result = "discovered"
        outing.log("end", stage=outing.stage, cause=result, discovered=bool(discovery),
                   access_failed=outing.access_failed, diary_error=diary_error,
                   remaining=len(outing.remaining), switched=outing.switched)
        if not self.closing:
            if discovery and discovery.share_need:
                self.next_practice_check = 0
                try:
                    self._check_practice(outing)
                except sqlite3.Error:
                    self.status = DIARY_ERROR
            self._refresh()
            if self.life:
                self.life.explored(discovery, self.status)
            if not diary_error and self.is_active():
                if discovery:
                    mood = discovery_expression(discovery)
                    if mood:
                        scene(self.rig, mood)
                elif outing.activity.wish_id and result in ('no_discovery', 'access_failed'):
                    scene(self.rig, 'stuck')

    def _check_practice(self, fresh=None):
        if self.practice_job:
            job = self.practice_job
            try:
                artifact = job.result.get_nowait()
            except Empty:
                return
            try:
                self.diary.methods.finish(job.row, job.steps, job.lease, artifact)
            except sqlite3.Error:
                job.result.put(artifact)
                raise
            self.practice_job = None
            self.next_practice_check = 0
            self._refresh()
        now = time.monotonic()
        if self.outing or not self.is_active() or now < self.next_practice_check:
            return
        self.next_practice_check = now + 30
        claimed = self.diary.methods.claim(time.time(), bool(shutil.which("ffmpeg")))
        self._refresh_capabilities()
        if not claimed:
            return
        row, steps, lease = claimed
        stream = fresh.stream if fresh and fresh.id == row["outing_id"] else None
        source = row["url"], row["anchor_ms"], stream
        result, cancelled = SimpleQueue(), Event()

        def try_method():
            try:
                artifact = practice(steps, source, cancelled)
            except Exception:
                # A failed optional tool must leave the original discovery available.
                artifact = None
            result.put(artifact)

        self.practice_job = PracticeJob(row, steps, lease, cancelled, result)
        Thread(target=try_method, name="exploration-practice", daemon=True).start()

    def _stop_practice(self):
        if self.practice_job:
            job = self.practice_job
            job.cancelled.set()
            self.practice_job = None
            self.diary.methods.release(job.row["outing_id"], job.lease)

    def _can_retry(self, reason):
        outing = self.outing
        if self.closing or not self.is_active():
            self._finish_outing(reason, cause="inactive")
        elif time.monotonic() >= outing.retry_until:
            self._finish_outing(reason, cause="retry_deadline")
        else:
            return True
        return False

    def _switch_site(self, reason, cause):
        old = self.outing
        if not self._can_retry(reason):
            return
        if old.switched:
            self._finish_outing(reason, cause="site_limit")
            return
        try:
            now = time.time()
            other = self.diary.alternate_website(old.website, now)
            if other and old.access_failed:
                self.diary.record_site_access(old.website.domain, False, now)
        except (sqlite3.Error, ValueError):
            self._finish_outing(DIARY_ERROR, cause="site_selection_failed")
            return
        if not other:
            self._finish_outing(reason, cause="no_alternate_site")
            return
        old.log("retry", action="switch_site", cause=cause, remaining=0, next_domain=website_domain(other.domain))
        # Preserve the outing reservation and question, but never carry media to the new source.
        new = self.outing = Outing(old.id, old.agent, old.automatic, old.activity, other,
                                   recent_videos=old.recent_videos,
                                   switched=True, attempted=old.attempted, retry_until=old.retry_until,
                                   alternative_tried=old.alternative_tried, blocked_video=old.blocked_video)
        self.status = f"我换到 {other.domain} 继续找。"
        self._post(new.agent.endpoint, build_request(new.agent, new.activity, website=other), stage="search")
        self._refresh()

    def _next_candidate(self, reason, *, cause="no_evidence"):
        """Retain only the question, quota and search progress between different works."""
        old = self.outing
        if old.page_url:
            old.attempted.add(project_source(exploration_source(old.page_url)))
            old.site_misses += 1
        old.log("miss", cause=cause, remaining=len(old.remaining), attempted=old.site_misses)
        if not self._can_retry(reason):
            return
        if old.activity.retry_url and not old.searched:
            # Reopening one specific video after installing a decoder is not a free search.
            self._finish_outing(reason, cause="specific_video")
            return
        if old.site_misses >= MAX_CANDIDATES:
            self._switch_site(reason, "candidate_limit")
            return
        if not old.remaining and old.searched:
            if old.refreshed or cause == "no_evidence":
                self._switch_site(reason, "candidates_exhausted")
                return
            old.refreshed = True
        new = self.outing = Outing(old.id, old.agent, old.automatic, old.activity, old.website,
                                   recent_videos=old.recent_videos,
                                   remaining=old.remaining, attempted=old.attempted, searched=old.searched,
                                   switched=old.switched, site_misses=old.site_misses, refreshed=old.refreshed,
                                   alternative_tried=old.alternative_tried, blocked_video=old.blocked_video,
                                   retry_until=old.retry_until, last_miss=reason)
        if new.remaining:
            self.status = "这条没读到，我换一条试试。"
            new.results = [new.remaining.pop(0)]
            new.page_url = new.results[0]["url"]
            new.log("retry", action="next_candidate", cause=cause, remaining=len(new.remaining))
            self._fetch_page()
        else:
            self.status = "这批没找到能读的内容，我再搜一次。"
            new.access_failed = old.access_failed
            new.log("retry", action="search_again", cause=cause, remaining=0)
            body = build_request(new.agent, new.activity, website=new.website, refresh=new.refreshed)
            self._post(new.agent.endpoint, body, stage="search")
        self._refresh()

    def _search_results(self, outing):
        website = outing.website
        rows = parse_website_search(self.buffer, website, allow_articles=bool(outing.activity.avoid_url))
        seen = set(outing.attempted)
        if outing.activity.avoid_url:
            outing.alternative_tried = True
            seen.add(project_source(exploration_source(outing.activity.avoid_url)))
        candidates = []
        skipped = set()
        for row in rows:
            source = exploration_source(row["url"])
            if source in outing.recent_videos:
                skipped.add(source)
                continue
            key = project_source(source)
            if key not in seen:
                seen.add(key)
                candidates.append(row)
        outing.results = candidates[:1]
        outing.remaining = candidates[1:MAX_CANDIDATES - outing.site_misses]
        if not candidates and website.link_url:
            link = exploration_source(website.link_url)
            if link in outing.recent_videos:
                skipped.add(link)
        outing.log("candidates", stage=outing.stage, count=len(candidates), remaining=len(outing.remaining),
                   refreshed=outing.refreshed, skipped_recent=len(skipped))
        if (outing.last_miss or outing.switched) and not self._can_retry(outing.last_miss or "这轮先找到这里。"):
            return
        if not candidates and skipped:
            self._next_candidate(RECENT_VIDEO, cause="recent_video")
            return
        if outing.refreshed and not candidates:
            self._switch_site(outing.last_miss, "no_new_candidates")
            return
        outing.page_url = outing.results[0]["url"] if outing.results else website.link_url
        if outing.page_url and not outing.results and project_source(exploration_source(outing.page_url)) in seen:
            outing.page_url = ""
        if not outing.page_url and outing.stage == "site_search":
            if website.domain == "youtube.com":
                raise ValueError("这次没找到可读取的 YouTube 视频。")
            homepage = f"https://{website.domain}/"
            if project_source(homepage) not in seen:
                outing.page_url = homepage
        elif not outing.page_url and website.kind == "preset" and website.domain != BILIBILI_DOMAIN:
            self._post(outing.agent.endpoint, {"query": f"site:{website.domain}", "count": 8}, stage="site_search")
            self.status = f"刚才的话题没搜到，我在看看 {website.domain} 上的其他内容。"
            self._refresh()
            return
        if not outing.page_url:
            self._finish_outing(outing.last_miss or f"这次没在 {website.domain} 找到合适的公开内容。",
                                cause="no_candidates")
            return
        outing.access_failed = False
        self._fetch_page()

    def _continue_website(self, outing, problem, status=None):
        if outing.stage in {"search", "site_search"} and not problem:
            self._search_results(outing)
            return True
        if outing.stage != "fetch":
            return False
        # abort() emits finished as well. Only a read timeout is eligible for a repeat.
        if outing.stop_cause == "response_too_large" or (self.request_error and outing.stop_cause != "timeout"):
            return False
        if outing.stop_cause == "timeout" or status in {408, 504}:
            reason = "这次读取网页超时了。"
            if not self._can_retry(reason):
                return True
            if not outing.fetch_retried:
                outing.fetch_retried = True
                outing.access_failed = False
                outing.log("retry", action="same_page", cause="timeout", remaining=len(outing.remaining))
                self.status = "刚才没读完，我再试一次。"
                self._fetch_page()
                self._refresh()
            else:
                outing.access_failed = True
                self._next_candidate(reason, cause="timeout")
            return True
        if problem:
            if status in {404, 410}:
                self._next_candidate(f"网页读取服务返回 HTTP {status}，未取得原内容。", cause=f"http_{status}")
                return True
            return False
        try:
            title, page = read_website_page(self.buffer)
        except ValueError:
            title, page = "", ""
        return self._use_page(outing, title, page)

    def _fetch_page(self):
        outing = self.outing
        if outing.use_browser and allowed_page(outing.page_url, outing.website.domain):
            self._browse()
        else:
            self._post(DEEPSEEK_FETCH_ENDPOINT, {"url": outing.page_url}, stage="fetch")

    def _browse(self, keywords=""):
        outing = self.outing
        outing.stage = "browser"
        outing.use_browser = False  # At most one browser process per outing, even on fallback.
        visit = self.visit = BrowserVisit(self, recent_videos=outing.recent_videos if keywords else ())
        if self.life:
            visit.visible = self.life.browsing(outing.automatic)
        visit.completed.connect(lambda result: self._browser_result(visit, result))
        visit.progress.connect(lambda step: self._browser_progress(visit, step))
        self.status = (f"我在独立浏览器里搜「{keywords}」。" if keywords else
                       f"我在独立浏览器里打开 {outing.website.domain}。")
        self._refresh()
        visit.start(outing.website.domain, outing.page_url, keywords)

    def _browser_progress(self, visit, step):
        if self.visit is visit:
            self.status = "我在试着静音播放这段视频。" if step == "playing" else "我挑了一条视频，正在打开。"
            self._refresh()

    def _browser_result(self, visit, result):
        if visit is not self.visit:
            return
        self.visit = None
        outing = self.outing
        outing.log("browser", cancelled=bool(result.get("cancelled")), played=bool(result.get("played")),
                   restricted=result.get("issue") == "restricted")
        if result.get("cancelled"):
            outing.stop_cause = "browser_closed"
            self._finish_outing("已关闭浏览窗口。")
            return
        domain = outing.website.domain
        url = result.get("url", "")
        source = video_page(url)
        if allowed_page(url, domain) and result.get("issue") in {"missing", "restricted"}:
            if not outing.page_url and source:
                outing.page_url = source[1]
            if result["issue"] == "restricted":
                outing.access_failed = True
                self._finish_outing(RESTRICTED, cause="restricted")
            else:
                self._next_candidate(MISSING, cause="missing")
            return
        title = " ".join(result.get("title", "").split())[:150]
        page = result.get("text", "")[:12000]
        # A redirect must not attach another page's words or playback to this result.
        valid = (allowed_page(url, domain) and not (source and source[1] in outing.recent_videos) and
                 (not outing.page_url or exploration_source(url) == exploration_source(outing.page_url)) and
                 ((source and result.get("played") and title) or (not source and page.strip() and outing.page_url)))
        if not valid:
            outing.browser_status = "独立浏览器没读到内容，已改用原来的方式。"
            if outing.page_url:
                self._fetch_page()
            else:
                body = build_request(outing.agent, outing.activity, website=outing.website)
                self._post(outing.agent.endpoint, body, stage="search")
            self.status = "独立浏览器没读到内容，我换个方式试试。"
            self._refresh()
            return
        outing.page_url = source[1] if source else url
        if source:
            # Playback alone is not evidence. Keep the existing frame/caption pipeline.
            outing.browser_status = "独立浏览器已静音播放片段。"
            if result.get("frame"):
                outing.browser_frame = PictureCandidate(source[1], "frame", "",
                                                        base64.b64decode(result["frame"]), result["position"])
            if not outing.results:
                outing.results = [{"url": source[1], "title": title, "observation": title,
                                   "evidence_kind": "metadata"}]
        else:
            outing.browser_status = "独立浏览器已阅读正文。"
        outing.results = outing.results[:1]
        try:
            self._use_page(outing, title, page, result.get("image", ""))
        except sqlite3.Error:
            self._finish_outing(DIARY_ERROR)
        except ValueError as error:
            self._finish_outing(str(error))

    def _use_page(self, outing, title, page, image=""):
        issue = page_issue(title, page)
        if issue == "missing":
            self._next_candidate(MISSING, cause="missing")
            return True
        if issue == "restricted":
            outing.access_failed = True
            self._finish_outing(RESTRICTED, cause="restricted")
            return True
        source = video_page(outing.page_url)
        excerpt = " ".join(page.split())[:1800]
        if not source and (not excerpt or excerpt in {title, outing.page_url}
                           or (outing.results and excerpt == outing.results[0]["title"])):
            outing.access_failed = not outing.remaining
            self._next_candidate(f"{outing.website.domain} 没有返回可读正文。", cause="empty_page")
            return True
        if not outing.results:
            outing.results = [{"url": outing.page_url, "title": title or outing.website.domain,
                               "observation": title or outing.website.domain, "evidence_kind": "metadata"}]
        if not source:
            outing.results[0].update(excerpt=excerpt, observation=excerpt[:350], evidence_kind="article")
        known_domains = self.diary.known_website_domains()
        text = "\n".join((outing.results[0]["observation"], page))
        outing.links = website_links(text, known_domains)
        page_lower = page.lower()
        if image and allowed_page(image, outing.website.domain):
            page += f'<img src="{escape(image)}">'
            page_lower = page.lower()
        if source or any(
                hint in page_lower for hint in ("![", "<img", "<video", "og:image", "twitter:image")):
            self._start_media(page, outing.page_url, source)
        else:
            self._post_website_reaction()
        return True

    def _start_media(self, page, url, source):
        if source and not self.outing.activity.wish_id:
            during(self.rig, 'video')
        result, cancelled = SimpleQueue(), Event()
        browser_frame = self.outing.browser_frame
        timeout = VIDEO_TIMEOUT + PICTURE_TIMEOUT if source else PICTURE_TIMEOUT

        def read_media():
            try:
                video = collect_video(source, cancelled) if source else VideoMaterial()
            except Exception:
                video = VideoMaterial(status="这次没读到可公开播放的视频片段。")
            pictures = video.frames or ([browser_frame] if browser_frame else [])
            if not pictures and not video.access_failed and not cancelled.is_set():
                try:
                    pictures = collect_pictures(page, url, cancelled)
                except (OSError, ValueError):
                    pictures = []
            if not cancelled.is_set():
                result.put((video, pictures))

        worker = Thread(target=read_media, name="exploration-media", daemon=True)
        self.media_job = (result, cancelled, time.monotonic() + timeout, worker)
        worker.start()
        self.media_timer.start()
        if source:
            self.status = "我在读取视频片段和字幕。"
            self._refresh()

    def _stop_media(self):
        _, cancelled, _, worker = self.media_job
        cancelled.set()
        self.media_job = None
        self.media_timer.stop()
        if self.closing:
            worker.join(timeout=0.4)

    def _check_media(self):
        if self.media_job is None:
            return
        result, _, expires, _ = self.media_job
        try:
            video, pictures = result.get_nowait()
        except Empty:
            if time.monotonic() < expires:
                return
            status = "这次读视频超时了。" if video_page(self.outing.page_url) else ""
            video, pictures = VideoMaterial(status=status, access_failed=bool(status)), []
        self._stop_media()
        outing = self.outing
        outing.log("media", access_failed=video.access_failed, audio=len(video.audio),
                   captions=len(video.captions), pictures=len(pictures))
        if video.access_failed and not outing.browser_frame:
            outing.access_failed = True
            self._finish_outing(video.status)
            return
        outing.pictures = pictures or ([outing.browser_frame] if outing.browser_frame else [])
        outing.stream = video.stream
        outing.timed_text = video.captions
        outing.audio = video.audio
        outing.video_status = video.status if not outing.browser_frame else ""
        if not outing.browser_frame and video.needs_ffmpeg and outing.activity.goal_id is not None:
            outing.blocked_video = exploration_source(outing.page_url)
        self._transcribe_next()

    def _transcribe_next(self):
        if self.outing.audio:
            try:
                allowed = self.diary.growth.transcription_allowed()
            except sqlite3.Error:
                allowed = False
        else:
            allowed = False
        if not allowed:
            self.outing.audio.clear()
            self._post_website_reaction()
            return
        content_type, body = build_audio_request(self.outing.audio[0])
        self._post(DEEPSEEK_ASR_ENDPOINT, body, stage="transcribe", content_type=content_type)
        self.status = "我在把听到的话转成文字。"
        self._refresh()

    def _receive_transcript(self, problem):
        outing = self.outing
        sample = outing.audio.pop(0)
        if not problem:
            try:
                transcript = read_audio_transcript(self.buffer, sample)
                if transcript and (not self.request_key or self.request_key not in transcript.text):
                    outing.timed_text.append(transcript)
            except ValueError:
                problem = "没有可读取的转写。"
        if problem and not outing.video_status:
            outing.video_status = "部分音频没能转写，已保留读到的内容。"
        self._transcribe_next()

    def _post_website_reaction(self, *, with_pictures=True):
        outing = self.outing
        if not with_pictures:
            outing.pictures = []
        if not (outing.results[0].get("excerpt") or outing.timed_text or
                any(pic.timestamp_ms is not None and pic.kind == "frame" for pic in outing.pictures)):
            self._next_candidate(outing.video_status or NO_EVIDENCE)
            return
        body = build_website_reaction(outing.agent, outing.activity, outing.results, outing.links,
                                      outing.pictures, outing.timed_text)
        self._post(DEEPSEEK_CHAT_ENDPOINT, body, stage="reaction")
        self.status = f"我在挑 {outing.website.domain} 上感兴趣的内容。"
        self._refresh()

    def _refresh(self, *, day=None):
        self._refresh_growth()
        self._refresh_capabilities()
        if self.panel is None:
            return
        status = self.status
        entries = []
        quota = None
        available = self.diary is not None
        connected = False
        if available:
            try:
                entries = self.diary.recent()
                connected = bool(self._available_agents())
                day = day or datetime.now().date().isoformat()
                used = self.diary.calls_on(day)
                daily_limit = self.diary.settings().daily_limit
                quota = (used, daily_limit)
                self._displayed_quota_day = day
                if status == DAILY_LIMIT_REACHED and used < daily_limit:
                    self.status = status = ""
            except sqlite3.Error:
                status = DIARY_ERROR
        self.panel.refresh(status, entries, available=available, connected=connected,
                           exploring=self.outing is not None, quota=quota)

    def _touched(self):
        self.last_touch = time.monotonic()

    def _defer_discovery(self, entry_id):
        if self.closing or not self.is_active() or self.diary is None:
            return
        self._touched()
        try:
            if self.diary.growth.hold_discovery(entry_id, datetime.now()):
                self.window.say("好，我先收着。", "whale")
        except sqlite3.Error:
            self.status = DIARY_ERROR
        self._refresh()

    def reset_sharing_behavior(self):
        if self.closing or not self.is_active() or self.diary is None:
            return
        try:
            self.diary.growth.reset_sharing(datetime.now())
            self.growth_status = "恢复原来的分享节奏了，已经收好的发现还在。"
        except sqlite3.Error:
            self.growth_status = DIARY_ERROR
        self._refresh_growth()

    def _accept_invitation(self, entry):
        if self.closing or not self.is_active() or self.diary is None:
            return
        self._touched()
        try:
            picture = self.diary.picture(entry["id"])
            artifact = self.diary.methods.artifact(entry["id"])
        except sqlite3.Error:
            self.status = DIARY_ERROR
            self._refresh()
            return

        image = QImage.fromData(artifact["artifact"]) if artifact else QImage()
        if image.isNull() and picture:
            image = QImage.fromData(picture.jpeg, "JPEG")
        animation = artifact["artifact"] if artifact and artifact["effect"] == "motion" else None
        answer = ""
        if entry["answer"]:
            answer = f"上次你问「{entry['question']}」\n{entry['answer']}"
        elif entry["goal_answer"]:
            answer = f"我接着去找了「{entry['goal_question']}」\n{entry['goal_answer']}"
        intro = []
        if entry["held_for_later"]:
            intro.append("你说先留着，我就收好啦。")
        if entry["project_title"]:
            intro.append(f"「{entry['project_title']}」又多了一页。")
        if not image.isNull():
            def reveal():
                caption = answer or (artifact["purpose"] if artifact else picture.reason)
                self._share_invited_note(entry["id"], "\n".join([*intro, caption]), image, animation,
                                         familiar=entry["familiar"], excited="！" in entry["reaction"])

            style = "eager" if answer or entry["familiar"] else (
                "peek" if self.rng.random() < 0.30 else "normal")
            if self.rig.social.show_exploration_photo(image, reveal, style):
                return
            if artifact:
                reveal()
                return

        reaction, observation = entry["reaction"], entry["observation"]
        text = reaction if reaction == observation else "\n".join(filter(None, (reaction, observation)))
        self._share_invited_note(entry["id"], "\n".join([*intro, answer or text]), QImage(),
                                 familiar=entry["familiar"], excited="！" in reaction)

    def _share_invited_note(self, entry_id, text, image, animation=None, *, familiar=False, excited=False):
        if (self.closing or not self.is_active() or self.diary is None or not self.window.isVisible()
                or (self.panel is not None and self.panel.isVisible())):
            return
        try:
            pending = self.diary.pending_question()
            previous_id = pending["id"] if pending else None
            # A clue can be switched off while an invitation or photo animation is open.
            share = self.diary.family_shares.share_for_outing(entry_id)
            if self.diary.db.execute("SELECT 1 FROM memory_exclusions WHERE ref=?",
                                     (f"outing:{entry_id}",)).fetchone():
                return
            association = self.diary.archive.connection(f"outing:{entry_id}")
            if association:
                text = f"{association[2]}\n{text}"
            elif share and self.diary.archive.enabled():
                topic = compact(share["title"] or share["topic"], 40)
                reminder = f"你之前提过「{topic}」，我这回也逛到相关的了。" if topic else "这让我想起你之前分享的东西。"
                text = f"{reminder}\n{text}"
            if self.diary.mark_shared(entry_id):
                if association:
                    self.diary.archive.reinforce(association[1])
                try:
                    voice = self.family_share.offer_discovery(text, familiar=familiar, excited=excited)
                except sqlite3.Error:
                    voice = None
                self.window.share_exploration_note(
                    text, image, on_question=lambda question: self._remember_question(entry_id, question, previous_id),
                    replacing=pending is not None, animation=animation, on_voice=voice,
                )
        except sqlite3.Error:
            self.status = DIARY_ERROR
            self._refresh()

    def _remember_question(self, source_id, question, previous_id):
        if self.closing or not self.is_active() or self.diary is None:
            return "等我回来再问我吧。"
        try:
            self.diary.remember_question(source_id, question, previous_id)
        except ValueError as error:
            return str(error)
        except sqlite3.Error:
            return DIARY_ERROR
        self._touched()
        return ""

    def _cancel_invitation(self):
        if self.invitation is not None:
            self.invitation.close()

    def _maybe_invite(self, now, day):
        if day != self.invitation_day:
            self.invitation_day = day
            self.next_invitation = now + self.rng.uniform(*INVITATION_INTERVAL)
        if now < self.next_invitation or self.invitation is not None:
            return
        self.next_invitation = now + self.rng.uniform(*INVITATION_INTERVAL)
        if (self.outing is not None or now - self.last_touch < INVITATION_QUIET_SECONDS
                or (self.panel is not None and self.panel.isVisible())
                or (self.growth_panel is not None and self.growth_panel.isVisible())
                or (self.capability_panel is not None and self.capability_panel.isVisible())
                or self.family_share.is_open()
                or not self.rig.can_show_exploration() or not self.diary.settings().invite_to_share):
            return
        if self.wish_panel and self.wish_panel.isVisible():
            return
        if now - self.last_touch < INVITATION_QUIET_SECONDS + habits(self.diary.wishes).quiet:
            return
        entry = self.diary.latest_unshared()
        if not entry or not (entry["answer"] or entry["goal_answer"]):
            if self.life and self.life.settings.enabled and self.study.invite(day, DAILY_INVITATION_LIMIT, INVITATION_HOLD_MS):
                return
            if self.life and self.life.settings.enabled and self._invite_practice(day):
                return
            if self.life and self.life.settings.enabled and self._invite_memory(day):
                return
            if self.life and self.life.settings.enabled and self.life.wants_share() and self.life.offer_song(day):
                return
            request = self.diary.growth.pending_install()
            trial = self.diary.methods.waiting(unprompted=True)
            decoder = self.decoder.get()
            if (not request and not trial and decoder and not decoder["prompted"]
                    and decoder["state"] == "install" and not shutil.which("ffmpeg")):
                if not self.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT):
                    return
                with self.diary.db:
                    self.diary.db.execute("UPDATE music_decoder_need SET prompted=1 WHERE id=1")
                self._show_invitation(self.window.ask_about_exploration_capability(
                    lambda: self.open_capabilities(selected=("decoder", 1)), INVITATION_HOLD_MS))
                return
            if (request or trial) and not shutil.which("ffmpeg"):
                goal_id = request["id"] if request else None
                trial_id = trial["outing_id"] if trial and not request else None
                if not self.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT, goal_id=goal_id, trial_id=trial_id):
                    return
                prompt = self.window.ask_about_exploration_capability(
                    lambda: self.open_capabilities(selected=("goal", goal_id) if goal_id is not None
                                                            else ("exploration", trial_id)),
                    INVITATION_HOLD_MS,
                )
                self._show_invitation(prompt)
                return
        if entry is None:
            return
        if (now - self.last_touch < LEARNED_SHARE_QUIET_SECONDS
                and self.diary.growth.sharing_feedback_days() >= SHARE_LEARN_DAYS):
            return
        if not self.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT):
            self.next_invitation = float("inf")
            return
        prompt = self.window.ask_to_share_exploration(
            lambda: self._accept_invitation(entry), INVITATION_HOLD_MS,
            on_defer=lambda: self._defer_discovery(entry["id"]),
        )
        self._show_invitation(prompt)

    def _invite_practice(self, day):
        wishes = self.diary.wishes
        if not wishes.automatic or self.life.occupied() or self.life.busy or self.life.studying:
            return False
        work = wishes.db.execute("""SELECT id,revision FROM wishes WHERE NOT paused AND NOT prompted
                AND state IN ('mastered','review') ORDER BY id DESC LIMIT 1""").fetchone()
        if not work or not self.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT):
            return False
        with wishes.db:
            wishes.db.execute("UPDATE wishes SET prompted=1 WHERE id=?", (work["id"],))

        def reveal():
            if (self.closing or not self.is_active() or self.life.occupied() or not self.life.settings.enabled
                    or not self.diary.settings().invite_to_share or not wishes.automatic):
                return
            current = wishes.get(work["id"])
            if current and current["revision"] == work["revision"] and not current["paused"]:
                trial = wishes.trials(work["id"])[0]
                text = "爸爸，看看我练的「" + current["name"] + "」！\n" + trial["output"]
                image = QImage.fromData(trial["picture"], "PNG") if trial["picture"] else QImage()
                bubble = self.window.share_exploration_note(text, image)
                if current["state"] == "mastered":
                    self.rig.show_pride(bubble)

        self._show_invitation(self.window.ask_to_share_exploration(reveal, INVITATION_HOLD_MS))
        return True

    def _invite_memory(self, day):
        archive = self.diary.archive
        if self.life.occupied() or self.life.busy or self.life.studying:
            return False
        ticket = archive.invitation(day, time.time())
        if not ticket or not self.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT):
            return False
        with self.diary.db:
            self.diary.db.execute("INSERT INTO memory_invitations VALUES(?,?,?)", (day, ticket[1], ticket[0]))

        def reveal():
            if (self.closing or not self.is_active() or self.life.occupied() or self.life.busy or self.life.studying
                    or not self.life.settings.enabled or not self.diary.settings().invite_to_share):
                return
            if note := archive.accept(ticket):
                bubble = self.window.share_exploration_note(note, QImage())
                scene(self.rig, 'recall', bubble)

        self._show_invitation(self.window.ask_to_share_exploration(reveal, INVITATION_HOLD_MS))
        return True

    def _show_invitation(self, prompt):
        self.invitation = prompt
        def dismissed():
            if self.invitation is prompt:
                self.invitation = None
                # Only the natural timeout animates disappointment. A reply,
                # explicit defer, replacement or shutdown is not a rejection.
                if (getattr(prompt, '_closing', False) and not self.closing and self.is_active()
                        and getattr(self.rig, 'expressions', None)):
                    self.rig._exploration_gesture = None
                    scene(self.rig, 'ignored', prompt)
        prompt.dismissed.connect(dismissed)
        self.rig.start_exploration_gesture(self.rng.choice(("wave", "knock")), prompt)

    def _tick(self):
        if self.diary is not None:
            try:
                self._check_ffmpeg_install()
                self.diary.archive.step()
            except sqlite3.Error:
                self.growth_status = DIARY_ERROR
        if not self.is_active() or self.diary is None:
            self.log_wait("inactive_character" if self.diary is not None else "diary_error")
            if self.study and self.study.active:
                self.study.stop()
            if self.outing and (self.visit is not None or self.outing.use_browser):
                self._cancel("已暂停浏览。")
            if self.chat_trials:
                self.chat_trials.stop()
            self._stop_practice()
            self._cancel_invitation()
            return
        now = time.monotonic()
        try:
            local_time = datetime.now()
            day = local_time.date().isoformat()
            wait = self._automatic_quota_wait
            wait_ended = wait is not None and local_time >= wait[0]
            if wait_ended:
                self._automatic_quota_wait = None
                if self.status == wait[1] and self.status != DAILY_LIMIT_REACHED:
                    self.status = ""
            if (self.panel is not None and self.panel.isVisible()
                    and (day != self._displayed_quota_day or wait_ended)):
                self._refresh(day=day)
            self._check_practice()
            self.chat_trials.tick()
            self.study.tick(local_time)
            if self.study.active or (self.life and self.life.busy):
                self.log_wait("studying" if self.study.active else "listening")
                return
            if self.life and self.life.settings.enabled:
                self._grow(local_time, now)
                if not self.life.occupied() and 7 <= local_time.hour < 23:
                    self._maybe_invite(now, day)
                self.life.plan(now, local_time)
                return
            self._maybe_invite(now, day)
            if self.outing or self._automatic_quota_wait is not None:
                return
            if now - self.last_touch < IDLE_BEFORE_EXPLORING:
                self.log_wait("recent_interaction", until=time.time() + self.last_touch + IDLE_BEFORE_EXPLORING - now)
            elif now < self.next_outing:
                # Failed preflight checks have a short backoff and already logged their reason.
                if self._last_wait in (None, ("recent_interaction", None)):
                    self.log_wait("outing_interval", until=time.time() + self.next_outing - now)
            elif self.invitation:
                self.log_wait("invitation")
            elif not self.rig.can_show_exploration(browsing=True):
                self.log_wait("pet_busy")
            else:
                self.next_outing = now + 60
                self.start_exploring(automatic=True)
        except sqlite3.Error:
            self.log_wait("diary_error")
            self.status = DIARY_ERROR
            self._refresh()

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        if self.study:
            self.study.stop()
        if self.chat_trials:
            self.chat_trials.stop()
        self.family_share.shutdown()
        if self.wish_panel:
            self.wish_panel.close()
        if self.capability_panel is not None:
            self.capability_panel.close()
        if self.panel is not None:
            self.panel.finish_reading()
        self._cancel_invitation()
        if self.outing is not None:
            self._cancel("桌宠已退出。", cause="shutdown")
            if self.reply is not None:
                self._finished()
        if self.diary is not None:
            self._stop_practice()
            self.diary.close()
            self.diary = None
