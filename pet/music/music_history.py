"""Local listening history and background media metadata polling."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import sqlite3
import sys
from threading import Thread
import time

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout

from pet.diagnostics import diagnostics
from pet.explore.exploration_ui import Toggle, add_card, card_list, label, themed_layout
from pet.music.music_sources import PlayingTrack, mac_media_control_path, read_playback


_POLL_SECONDS = 4
_MIN_LISTEN_SECONDS = 8
_RECENT_DAYS = 7
_LEGACY_VIDEO_TITLE = re.compile(
    r"^(?:【弹幕】|\[弹幕\])|哔哩哔哩|(?<![a-z0-9])bilibili(?![a-z0-9])|\s-\s(?:youtube|tiktok)$",
    re.I,
)


class ListeningHistory:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        # Keep stored melodies for compatibility with existing listening databases.
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS music_memory (id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL);
            INSERT OR IGNORE INTO music_memory (id, enabled) VALUES (1, 0);
            CREATE TABLE IF NOT EXISTS music_exploration (
                id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS music_tracks (
                track_key TEXT PRIMARY KEY, title TEXT NOT NULL, artist TEXT NOT NULL, melody TEXT
            );
            CREATE TABLE IF NOT EXISTS music_days (
                day TEXT NOT NULL, track_key TEXT NOT NULL, seconds REAL NOT NULL, last_seen REAL NOT NULL,
                PRIMARY KEY (day, track_key),
                FOREIGN KEY (track_key) REFERENCES music_tracks (track_key)
            );
        """)
        self._archive_unverified_history()

    def _archive_unverified_history(self):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if self.connection.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            # Older rows contain no playback source. Retain the original rows locally
            # while removing likely videos and unverifiable titles from active memory.
            tracks = self.connection.execute("SELECT track_key, title, artist, melody FROM music_tracks")
            unverified = [track for track in tracks
                          if not track["artist"].strip() or _LEGACY_VIDEO_TITLE.search(track["title"])]
            if unverified:
                self.connection.execute("CREATE TABLE music_unverified_tracks AS SELECT * FROM music_tracks WHERE 0")
                self.connection.executemany("INSERT INTO music_unverified_tracks VALUES (?, ?, ?, ?)", unverified)
                self.connection.execute("""
                    CREATE TABLE music_unverified_days AS
                    SELECT d.* FROM music_days d JOIN music_unverified_tracks t USING (track_key)
                """)
                self.connection.execute(
                    "DELETE FROM music_days WHERE track_key IN (SELECT track_key FROM music_unverified_tracks)"
                )
                self.connection.execute(
                    "DELETE FROM music_tracks WHERE track_key IN (SELECT track_key FROM music_unverified_tracks)"
                )
            self.connection.execute("PRAGMA user_version = 1")

    def enabled(self):
        return bool(self.connection.execute("SELECT enabled FROM music_memory WHERE id = 1").fetchone()[0])

    def set_enabled(self, enabled):
        with self.connection:
            self.connection.execute("UPDATE music_memory SET enabled = ? WHERE id = 1", (bool(enabled),))

    def exploration_enabled(self):
        return bool(self.connection.execute("SELECT 1 FROM music_exploration WHERE enabled = 1").fetchone())

    def set_exploration_enabled(self, enabled):
        with self.connection:
            self.connection.execute("INSERT OR REPLACE INTO music_exploration VALUES (1, ?)", (enabled,))

    def exploration_topics(self, today):
        if not self.enabled():
            return []
        oldest = (today - timedelta(days=_RECENT_DAYS - 1)).isoformat()
        rows = self.connection.execute("""
            SELECT t.title, t.artist, COUNT(*) + SUM(MIN(d.seconds, 300)) / 180.0 AS weight
            FROM music_days d JOIN music_tracks t USING (track_key)
            WHERE d.day BETWEEN ? AND ? AND d.seconds >= ? GROUP BY t.track_key
            ORDER BY weight DESC, MAX(d.last_seen) DESC LIMIT 16
        """, (oldest, today.isoformat(), _MIN_LISTEN_SECONDS))
        if self.exploration_enabled():
            return [(" ".join(filter(None, (title[:60], artist[:40]))), weight) for title, artist, weight in rows]
        # Local-only listening memory contributes broad subjects, never track identifiers.
        formats = ((r"现场|演唱会|\blive\b", "音乐现场"), (r"钢琴|\bpiano\b", "钢琴曲"),
                   (r"合唱|\bchoir\b", "合唱"), (r"原声|配乐|\bost\b", "影视原声"),
                   (r"不插电|\bacoustic\b", "不插电演奏"), (r"翻唱|\bcover\b", "歌曲翻唱"))
        subjects = {}
        for title, _, weight in rows:
            subject = next((label for pattern, label in formats if re.search(pattern, title, re.I)), "歌曲")
            subjects[subject] = subjects.get(subject, 0) + weight
        return list(subjects.items())

    def add_listen(self, track, day, seconds, last_seen):
        with self.connection:
            self.connection.execute(
                "INSERT OR IGNORE INTO music_tracks (track_key, title, artist) VALUES (?, ?, ?)",
                (track.key, track.title, track.artist),
            )
            self.connection.execute("""
                INSERT INTO music_days (day, track_key, seconds, last_seen) VALUES (?, ?, ?, ?)
                ON CONFLICT (day, track_key) DO UPDATE SET
                    seconds = seconds + excluded.seconds, last_seen = excluded.last_seen
            """, (day, track.key, seconds, last_seen))

    def days(self):
        return [row[0] for row in self.connection.execute(
            "SELECT DISTINCT day FROM music_days WHERE seconds >= ? ORDER BY day DESC",
            (_MIN_LISTEN_SECONDS,),
        )]

    def songs(self, day):
        return self.connection.execute("""
            SELECT t.title, t.artist
            FROM music_days d JOIN music_tracks t USING (track_key)
            WHERE d.day = ? AND d.seconds >= ? ORDER BY d.last_seen DESC
        """, (day, _MIN_LISTEN_SECONDS)).fetchall()


@dataclass(frozen=True)
class Observation:
    track: PlayingTrack | None
    wall: datetime
    monotonic: float


class MusicMemory(QObject):
    listening = Signal()

    def __init__(self, window, *, path=None):
        super().__init__(window)
        self.window = window
        self.panel = None
        self.error = ""
        self.is_pet_playback = None
        self._announced = None
        self.previous = None
        self.next_poll = 0.0
        self.poll_in_progress = False
        self.replies = SimpleQueue()
        self.epoch = 0
        self.history = None
        path = path if path is not None else os.environ.get(
            "DESKTOP_PET_MUSIC_HISTORY_PATH", Path.home() / ".desktop-pet" / "music.sqlite3",
        )
        try:
            self.history = ListeningHistory(path)
            self.enabled = self.history.enabled()
        except (OSError, sqlite3.Error):
            self.enabled = False
            self.error = "暂时无法打开听歌记忆。"

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        if self.enabled:
            self.timer.start()
        window.music_history_requested.connect(self.open_panel)

    def set_enabled(self, enabled):
        if self.history is None or self.enabled == enabled:
            return
        try:
            self.history.set_enabled(enabled)
        except sqlite3.Error:
            self.error = "暂时无法保存听歌设置。"
            self._refresh()
            return
        self.enabled = enabled
        self.error = ""
        self.epoch += 1
        self.previous = None
        self.next_poll = 0.0
        if enabled:
            self.timer.start()
            self._tick()
        else:
            self.timer.stop()
        self._refresh()

    def exploration_topics(self, today):
        try:
            return self.history.exploration_topics(today) if self.enabled and self.history else []
        except sqlite3.Error:
            return []

    def _record(self, observation):
        if observation.track and self.is_pet_playback and self.is_pet_playback(observation.track):
            self.previous = None
            return
        previous, self.previous = self.previous, observation
        track = observation.track
        if previous is None or track is None or previous.track is None or previous.track.playback_id != track.playback_id:
            self._announced = None
            return
        elapsed = observation.monotonic - previous.monotonic
        if not 0 < elapsed <= 16:
            return
        if self._announced != track.playback_id:
            self._announced = track.playback_id
            self.listening.emit()
        day = observation.wall.date().isoformat()
        previous_day = previous.wall.date().isoformat()
        if day != previous_day:
            if observation.wall.date() - previous.wall.date() != timedelta(days=1):
                return
            midnight = observation.wall.replace(hour=0, minute=0, second=0, microsecond=0)
            since_midnight = (observation.wall - midnight).total_seconds()
            today_seconds = min(elapsed, since_midnight)
            if elapsed > today_seconds:
                self.history.add_listen(track, previous_day, elapsed - today_seconds, previous.wall.timestamp())
            elapsed = today_seconds
        if elapsed:
            self.history.add_listen(track, day, elapsed, observation.wall.timestamp())

    def _tick(self):
        try:
            epoch, observation = self.replies.get_nowait()
        except Empty:
            pass
        else:
            self.poll_in_progress = False
            if self.enabled and epoch == self.epoch:
                try:
                    self._record(observation)
                except sqlite3.Error:
                    self.error = "暂时无法写入听歌记忆。"
                if self.panel is not None and self.panel.isVisible():
                    self._refresh()
        now = time.monotonic()
        if not self.enabled or self.poll_in_progress or now < self.next_poll:
            return
        self.next_poll = now + _POLL_SECONDS
        self.poll_in_progress = True
        epoch = self.epoch

        def poll():
            try:
                track = read_playback()
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
                track = None
            observation = Observation(track, datetime.now(), time.monotonic())
            self.replies.put((epoch, observation))

        Thread(target=poll, name="music-playback", daemon=True).start()

    def open_panel(self):
        if self.panel is None:
            self.panel = MusicHistoryPanel(self)
        self._refresh()
        self.panel.show()
        diagnostics.window(self.panel)
        self.panel.raise_()

    def _refresh(self):
        if self.panel is not None:
            self.panel.refresh()

    def shutdown(self):
        self.timer.stop()
        self.enabled = False
        if self.history is not None:
            self.history.connection.close()
            self.history = None


class MusicHistoryPanel(QDialog):
    def __init__(self, memory):
        super().__init__(memory.window, Qt.Window)
        self.memory = memory
        self.setWindowTitle("听歌记忆")
        layout = themed_layout(self, 500, 430)
        self.toggle = Toggle("记住我听过的音乐")
        self.toggle.toggled.connect(memory.set_enabled)
        layout.addWidget(self.toggle)
        layout.addWidget(label("开启后在本机记录受支持播放器的曲名、歌手和收听时长。", "muted", wrap=True))
        self.explore_music = Toggle("探索时用具体歌名和歌手搜索")
        self.explore_music.toggled.connect(self._set_explore_music)
        layout.addWidget(self.explore_music)
        layout.addWidget(label("选中一首歌去探索时，会用它的曲名和歌手向探索服务搜索。", "muted", wrap=True))
        self.qq_music_setup = label("Mac 上识别 QQ 音乐需先在终端运行 brew install media-control。", "muted", wrap=True)
        self.qq_music_setup.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.qq_music_setup)
        self.day = QComboBox()
        self.day.setAccessibleName("听歌日期")
        dates = QHBoxLayout()
        dates.addWidget(label("听歌记录", "section"), 1)
        dates.addWidget(self.day)
        layout.addLayout(dates)
        self.songs = card_list("听歌记录")
        layout.addWidget(self.songs, 1)
        self.empty = label(role="muted", wrap=True)
        layout.addWidget(self.empty)
        self._rendered = None
        self._today = None
        self.day.currentTextChanged.connect(self.refresh)

    def _set_explore_music(self, enabled):
        try:
            self.memory.history.set_exploration_enabled(enabled)
        except sqlite3.Error:
            self.memory.error = "暂时无法保存听歌设置。"
        self.refresh()

    def refresh(self):
        memory = self.memory
        self.toggle.blockSignals(True)
        self.toggle.setEnabled(memory.history is not None)
        self.toggle.setChecked(memory.enabled)
        self.toggle.blockSignals(False)
        self.qq_music_setup.setVisible(sys.platform == "darwin" and memory.enabled and mac_media_control_path() is None)
        today = datetime.now().date().isoformat()
        selected = self.day.currentText()
        day = selected if selected and selected != self._today else today
        self._today = today
        try:
            self.explore_music.setEnabled(memory.enabled)
            explore_tracks = bool(memory.history and memory.history.exploration_enabled())
            self.explore_music.blockSignals(True)
            self.explore_music.setChecked(explore_tracks)
            self.explore_music.blockSignals(False)
            stored_days = memory.history.days() if memory.history is not None else []
            days = list(dict.fromkeys([today, *stored_days]))
            if day not in days:
                day = today
            songs = tuple(tuple(row) for row in memory.history.songs(day)) if memory.history is not None else ()
        except sqlite3.Error:
            self.empty.setText("暂时无法读取听歌记忆。")
            self.empty.show()
            return
        if [self.day.itemText(i) for i in range(self.day.count())] != days:
            self.day.blockSignals(True)
            self.day.clear()
            self.day.addItems(days)
            self.day.setCurrentText(day)
            self.day.blockSignals(False)
        if songs != self._rendered:
            self._rendered = songs
            self.songs.clear()
            for title, artist in songs:
                add_card(self.songs, title, artist)
        if day == today and memory.enabled:
            empty = "今天还没有听歌记录。播放一首能提供曲名的歌，听一会儿就会出现。"
        else:
            empty = "这天还没有听歌记录。"
        self.empty.setText(memory.error or (empty if not songs else ""))
        self.empty.setVisible(bool(memory.error or not songs))
