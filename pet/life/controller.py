"""Orchestrate a single activity. Qt, preferences, logs and memories stay on the UI thread."""
from datetime import datetime
from io import BytesIO
from queue import SimpleQueue
import random
import sqlite3
from threading import Event, Thread
import time
import wave

from PySide6.QtCore import QBuffer, QIODevice, QObject, QTimer

from pet.diagnostics import diagnostics
from pet.motion.expressions import during, scene
from pet.explore.exploration_controller import (DAILY_INVITATION_LIMIT, IDLE_BEFORE_EXPLORING,
                                                INVITATION_HOLD_MS)
from pet.explore.exploration_video import DecoderMissing, MusicUnavailable
from pet.life import desktop
from pet.growth.habits import habits
from pet.life.listening import Song, listen, pick_query
from pet.life.planner import Journal, REASONS


class LifeController(QObject):
    def __init__(self, window, exploration, music, occupied):
        super().__init__(window)
        self.window, self.explore, self.music, self.occupied = window, exploration, music, occupied
        self.rig = exploration.rig
        self.rng = random.Random()
        self.panel = self.job = self.audio = self.current = self.owned = None
        self.archive = self.journal = None
        self.foreground = self.closing = self.shared = False
        self.sent = Event()
        self.job_kind = ""
        self.next_song = None
        self.inbox = SimpleQueue()
        self.status = "在你身边待一会儿。"
        self.last_touch = 0
        self.next_company = 0
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)
        window.life_requested.connect(self.open_panel)
        window.activity_stop_requested.connect(self.stop)
        window.character_switch_requested.connect(self.switched)
        window.interaction_started.connect(self.touch)
        if not music.history:
            return
        try:
            self.journal = Journal(music.history.connection, time.time())
        except (sqlite3.Error, ValueError, TypeError):
            return
        self.settings = self.journal.settings
        exploration.life = self
        self.archive = exploration.diary.archive if exploration.diary else None
        if self.archive:
            self.archive.listening = music.history
            self.archive.prepare(self.journal.db)
        music.is_pet_playback = self.is_owned

    @property
    def busy(self):
        return self.job is not None or self.audio is not None

    @property
    def studying(self):
        return bool(self.explore.study and self.explore.study.active)

    def is_owned(self, track):
        if self.sent.is_set() and self.owned and desktop.matches(self.owned, track):
            return True
        if not self.busy:
            self.owned = None
        return False

    def open_panel(self):
        if not self.journal:
            self.window.say("暂时打不开本地日常记录。", "whale")
            return
        if not self.panel:
            from pet.life.panel import LifePanel
            self.panel = LifePanel(self)
        self.panel.refresh()
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()

    def refresh(self):
        if self.panel and self.panel.isVisible():
            self.panel.refresh()

    def report(self, text, event=None):
        self.status = text
        j = self.journal
        j.advance(time.time())
        if event:
            j.mood.feedback(event)
        j.save(text)
        self.refresh()

    def touch(self):
        if (self.journal and self.settings.enabled and self.explore.is_active()
                and time.monotonic() - self.last_touch >= 60):
            self.last_touch = time.monotonic()
            self.journal.advance(time.time())
            self.journal.mood.feedback("touch")
            self.journal.save()

    def change(self, key, value):
        if getattr(self.settings, key) != value:
            self.stop()
            setattr(self.settings, key, value)
            self.journal.save()
            self.refresh()

    def plan(self, now, local):
        """Called by the existing exploration tick. Preserve all diary quotas and cooldowns."""
        e, j = self.explore, self.journal
        stamp, day = local.timestamp(), local.date().isoformat()
        if not self.settings.enabled or self.closing or not e.is_active() or not e.diary or e.outing:
            return
        if self.busy or e.invitation:
            return e.log_wait("listening" if self.busy else "invitation")
        if self.occupied():
            return e.log_wait("work_or_focus")
        if panel := e.active_panel():
            return e.log_wait("active_panel", panel=panel)
        idle_left = e.last_touch + IDLE_BEFORE_EXPLORING - now
        if idle_left > 0:
            return e.log_wait("recent_interaction", until=stamp + idle_left)
        if stamp < j.due:
            return e.log_wait("next_decision", until=j.due)
        if not self.rig.can_show_exploration(browsing=True):
            return e.log_wait("pet_busy")
        j.advance(stamp)
        quiet = local.hour < 7 or local.hour >= 23
        allowed = []
        reason = "night"
        if not quiet:
            if not e.diary.settings().automatic:
                reason = "automatic_disabled"
            elif e._automatic_quota_wait is not None:
                reason = "quota_wait"
            elif now < e.next_outing:
                reason = "outing_interval"
            elif not e._available_agents(True):
                reason = "no_background_agent"
            else:
                reason = "eligible"
                allowed.append("explore")
            if j.music_available(day, stamp):
                allowed.append("music")
            idle = desktop.idle_seconds()
            if (now >= self.next_company and idle is not None and idle < 120
                    and self.rig.can_show_exploration()):
                allowed.append("company")
        action = j.mood.decide(allowed, j.last, self.rng, habits(e.diary.wishes, stamp).scores)
        j.due = stamp + self.rng.randint(480, 840)
        diagnostics.record("exploration.plan", action=action, eligibility=reason,
                           energy=round(j.mood.energy), low_energy=j.mood.energy < 25,
                           next_decision=datetime.fromtimestamp(j.due).astimezone().isoformat(timespec="seconds"))
        j.last = action
        if action == "company":
            self.next_company = now + 3600
            j.mood.feedback("company")
            bubble = self.window.say(REASONS[action], "whale", hold_ms=3800)
            scene(self.rig, 'hug', bubble)
        j.save(REASONS[action])
        if self.archive:
            self.archive.routine(action, stamp, REASONS[action])
        self.status = REASONS[action]
        if action == "explore":
            e.next_outing = now + 60
            e.start_exploring(automatic=True)
            if not e.outing and e.status:
                self.report(e.status)
        elif action == "music" and j.reserve_music(day, stamp):
            self.start(automatic=True)
        self.refresh()

    def wants_share(self):
        return (self.journal.mood.decide(["share"], self.journal.last, self.rng,
                                         habits(self.explore.diary.wishes).scores) == "share"
                and not self.occupied() and not self.busy)

    def offer_song(self, day):
        if not self.settings.music or not self.settings.sound or self.settings.mode == "background":
            return False
        for row in self.journal.songs():
            if row["invited"] or not row["picked"] or row["shared"]:
                continue
            if not self.explore.diary.reserve_invitation(day, DAILY_INVITATION_LIMIT):
                return False
            self.journal.invite(row["mid"])
            song = Song.from_row(row)
            prompt = self.window.ask_to_listen(song.title, lambda: self.start(song, together=True),
                                               INVITATION_HOLD_MS)
            self.explore._show_invitation(prompt)
            self.report(f"想邀你一起听《{song.title}》。", "invite")
            return True
        return False

    def browsing(self, automatic):
        if self.occupied() or (automatic and not self.settings.enabled):
            return False
        visible = ((self.settings.mode == "free" and desktop.away())
                   or (self.settings.mode == "together" and not automatic))
        if visible:
            self.foreground = True
            self.timer.start()
        return visible

    def explored(self, discovery, status):
        self.foreground = False
        if not self.busy:
            self.timer.stop()
        if not self.closing:
            cancelled = status in ("已关闭浏览窗口。", "已停止本轮探索。", "已暂停浏览。")
            if self.settings.enabled and not cancelled:
                self.report("发现了新东西，收进探索日记啦。" if discovery else status or "这次没读到新内容。",
                            "explore" if discovery else "failed")
            else:
                self.status = status or "这次逛完啦。"
                self.refresh()

    def skip(self):
        if not self.current or self.automatic:
            return
        self.next_song = (self.current.song, self.together)
        self.stop("换一首。", skip=True)
        if not self.busy:
            self.play_next()

    def play_next(self):
        if self.next_song and not self.closing:
            song, together = self.next_song
            self.next_song = None
            self.start(song.artist, together=together, exclude=song.mid)

    def start(self, query=None, *, automatic=False, together=False, exclude=""):
        if self.busy or self.studying or self.explore.outing or self.closing or not self.explore.is_active():
            return
        if self.occupied():
            self.status = "工作或专注中，先不打扰你。"
            self.refresh()
            return
        if together and (not self.settings.sound or self.settings.mode == "background"):
            self.status = "想一起听的话，请先选「一起玩」并允许出声。"
            self.refresh()
            return
        self.automatic, self.together, self.shared = automatic, together, False
        rows = self.journal.songs()
        self.picked = not query or bool(exclude)
        if not query:
            topics = list(self.music.exploration_topics(datetime.now().date()))
            if self.explore.study and self.explore.study.automatic:
                topics.extend(self.explore.study.book.interests(rows))
            query = pick_query(rows, topics, self.rng)
        seen = {r["mid"] for r in rows}
        preferred = {r["shape"] for r in rows if r["picked"] >= 2 and r["shape"]} if self.picked else set()
        if self.picked and not preferred:
            energy = self.journal.mood.energy
            preferred = {"紧凑上扬", "紧凑回旋"} if energy > 60 else {"舒缓下落", "舒缓回旋"}
        self.status = "正在 QQ 音乐找公开片段，听听旋律和节奏。"
        self.rig.set_exploring(True)
        client = self.settings.client and self.settings.sound and (
            together or (automatic and self.settings.mode == "free" and desktop.away()))
        self.run_job("listen", lambda cancel, _: listen(query, seen, preferred, cancel,
                                                       exclude=exclude, client=client), 75)

    def run_job(self, kind, run, seconds):
        self.job_kind = kind
        cancel = self.job = Event()
        self.deadline = time.monotonic() + seconds
        inbox = self.inbox

        def work():
            try:
                value = run(cancel, lambda text: inbox.put((cancel, "progress", text)))
                inbox.put((cancel, kind, value))
            except DecoderMissing as exc:
                inbox.put((cancel, "decoder", str(exc)))
            except MusicUnavailable as exc:
                inbox.put((cancel, "failed", str(exc)))
            except Exception:
                inbox.put((cancel, "failed", "这次没能完成操作，已停下。"))

        Thread(target=work, daemon=kind != "client", name="pet-life-" + kind).start()
        self.timer.start()
        self.refresh()

    def poll(self):
        stopping = self.job and self.job.is_set()
        if not stopping and (self.occupied() or not self.explore.is_active()):
            self.stop()
            return
        if not stopping and self.foreground and self.settings.mode == "free" and not desktop.away():
            self.stop("你回来啦，电脑交还给你。")
            return
        if self.busy and time.monotonic() >= self.deadline:
            if stopping:
                self.next_song = None
                self.finish("请在 QQ 音乐中检查播放状态。")
            else:
                self.stop("这次操作等得有点久，已停下。")
            return
        while not self.inbox.empty():
            token, kind, value = self.inbox.get()
            if token is not self.job or (token.is_set() and kind in ("progress", "heard")):
                continue
            if kind == "heard":
                if not self.current.wav:
                    self.record_song(self.current.song, "客户端确认了播放，没拿到可分析的音频。", "")
                self.mark_together()
                continue
            if kind == "progress":
                self.status = value
                self.refresh()
                continue
            self.job = None
            if kind in ("failed", "decoder"):
                if kind == "decoder" and self.explore.decoder:
                    self.explore.decoder.missing()
                    self.explore._refresh_capabilities()
                    value += "我把它记在能力清单里了。"
                self.next_song = None
                self.finish(value, "failed")
            elif kind == "listen":
                self.listened(value)
            elif kind == "sessions":
                if value == []:
                    self.play_sample()
                else:
                    self.finish("正在播放别的内容，或没法确认播放状态。这次只静音试听。")
            elif kind == "client":
                if value:
                    self.next_song = None
                else:
                    self.owned = None
                self.finish(value or "QQ 音乐已暂停这一段。")
                self.play_next()
        if self.audio:
            self.check_sample()

    def record_song(self, song, note, shape):
        j = self.journal
        j.advance(time.time())
        j.heard(song, note, shape, self.picked)
        if self.archive:
            self.archive.song(song, j.updated, picked=self.picked, note=note)
        if self.picked and self.explore.study:
            self.explore.study.from_song(j.db.execute("SELECT * FROM life_songs WHERE mid=?", (song.mid,)).fetchone())
        self.report(f"听了《{song.title}》的片段。{note}", "music")

    def listened(self, result):
        self.current = result
        song = result.song
        if result.missing_decoder and self.explore.decoder:
            self.explore.decoder.missing()
            self.explore._refresh_capabilities()
        if result.wav:
            if self.explore.decoder and self.explore.decoder.decoded():
                self.explore._refresh_capabilities()
            self.record_song(song, result.note, result.shape)
            during(self.rig, 'listen')
        free = self.settings.mode == "free" and self.automatic and desktop.away()
        if self.settings.sound and (self.together or free):
            self.foreground = free
            if self.settings.client:
                self.owned = song
                sent = self.sent = Event()
                self.status = "正在检查 QQ 音乐，确认没有打扰别人。"
                self.run_job("client", lambda event, post: self.native(song, event, free, post, sent), 70)
            elif result.wav:
                self.run_job("sessions", lambda *_: desktop.sessions(), 6)
            else:
                self.finish("没拿到能在本机播放的音频。")
        else:
            self.finish("" if result.wav else "没拿到公开音频，这次没有播放。")

    def native(self, song, event, free, post, sent):
        try:
            status = self.monitor(song, event, free, post, sent)
        finally:
            paused = not sent.is_set() or desktop.pause_owned(song)
        if not paused:
            return "未确认暂停，已让出控制。请检查 QQ 音乐。"
        return status

    def monitor(self, song, event, free, post, sent):
        error = desktop.operate(song, event, free, post, sent)
        if error:
            return error
        post(f"QQ 音乐正在播放《{song.title}》。")
        started = time.monotonic()
        confirmed = False
        while time.monotonic() - started < 18 and not event.wait(1):
            tracks = desktop.sessions()
            if event.is_set():
                break
            if not tracks or len(tracks) != 1 or not desktop.matches(song, tracks[0]):
                return "播放器状态变了，已让出控制。"
            if not confirmed and time.monotonic() - started >= 3:
                self.inbox.put((event, "heard", None))
                confirmed = True
        return ""

    def play_sample(self):
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
            with wave.open(BytesIO(self.current.wav), "rb") as stream:
                fmt = QAudioFormat()
                fmt.setSampleRate(stream.getframerate())
                fmt.setChannelCount(1)
                fmt.setSampleFormat(QAudioFormat.Int16)
                device = QMediaDevices.defaultAudioOutput()
                if device.isNull() or not device.isFormatSupported(fmt):
                    self.finish("没找到可用的音频输出，这次只静音试听。")
                    return
                self.audio = QAudioSink(device, fmt, self)
                self.audio.setVolume(.28)
                self.buffer = QBuffer(self.audio)
                self.buffer.setData(stream.readframes(stream.getnframes()))
                self.buffer.open(QIODevice.ReadOnly)
                self.audio.start(self.buffer)
                self.deadline = time.monotonic() + 24
                self.status = f"正在播放《{self.current.song.title}》的试听片段。"
                self.refresh()
        except (ImportError, OSError, RuntimeError, wave.Error):
            self.finish("没能播放声音，这次只静音试听。")

    def check_sample(self):
        from PySide6.QtMultimedia import QAudio
        if self.audio.processedUSecs() >= 3000000:
            self.mark_together()
        if self.audio.state() in (QAudio.IdleState, QAudio.StoppedState):
            self.finish("试听结束。" if self.audio.processedUSecs() > 0 else "没有确认播放成功。")

    def mark_together(self):
        during(self.rig, 'listen')
        if self.together and not self.shared:
            self.shared = True
            self.journal.shared(self.current.song.mid)
            if self.archive:
                self.archive.song(self.current.song, time.time(), together=True)
            self.report(f"和你一起听了《{self.current.song.title}》。", "together")

    def finish(self, text="", event=None):
        if self.job:
            self.job.set()
            self.job = None
        if self.audio:
            self.audio.stop()
            self.audio.deleteLater()
            self.audio = None
        self.current = None
        self.foreground = False
        self.timer.stop()
        self.rig.set_exploring(False)
        if text and not self.closing:
            self.report(text, event)
        else:
            self.refresh()

    def stop(self, text="已停止活动。", *, skip=False):
        if not skip:
            self.next_song = None
        if self.studying:
            self.explore.study.stop()
        if self.explore.outing:
            self.explore.stop_exploring()
        if self.job and self.job_kind == "client":
            self.job.set()
            self.foreground = False
            self.status = text
            self.deadline = time.monotonic() + 15
        elif self.busy:
            self.finish(text)
        self.explore._cancel_invitation()
        if self.journal:
            self.journal.due = time.time() + 600
            self.journal.save()
        self.refresh()

    def switched(self):
        self.stop()
        if self.explore.wish_panel:
            self.explore.wish_panel.close()
        if self.panel:
            self.panel.close()

    def shutdown(self):
        self.closing = True
        self.switched()
        self.timer.stop()
