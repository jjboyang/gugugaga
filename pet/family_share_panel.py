"""Desktop conversation for telling Dafeiyu about the things you like."""
from __future__ import annotations

from collections import deque
from datetime import datetime
from queue import Empty, SimpleQueue
import sqlite3
from threading import Event, Thread
from time import monotonic, time

from PySide6.QtCore import QObject, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget

from pet.exploration_ui import Toggle, add_card, button, card_list, header, label, surface, themed_layout
from pet.exploration_video import VIDEO_TIMEOUT, playback_url, timestamp_text
from pet.family_share_memory import ShareReading
from pet.family_shares import classify_link, parse_shared_message, read_shared_media


SHARE_NAMES = {"text": "聊聊喜好", "video": "视频", "music": "音乐"}
SHARE_ERROR = "暂时读写不了这份聊天。"
READ_FALLBACK = "链接收好啦，这次没读到内容。"


class FamilySharePanel(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window, Qt.Window)
        self.controller = controller
        self.selected_id = None
        self.setWindowTitle("跟大肥鱼聊聊")
        layout = themed_layout(self, 664, 576, minimum_width=537)
        banner, _ = header("跟她聊聊", "reading", art_size=62)
        layout.addWidget(banner)

        content = QHBoxLayout()
        content.setSpacing(10)
        self.history = card_list("你分享过的喜好和作品")
        self.history.setMinimumWidth(155)
        self.history.setMaximumWidth(207)
        self.history.currentItemChanged.connect(self._select)
        content.addWidget(self.history, 1)

        detail = surface()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(12, 10, 12, 9)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        note = QWidget()
        note.setObjectName("familyNote")
        note.setStyleSheet("QWidget#familyNote { background: #fcfdff; }")
        note_layout = QVBoxLayout(note)
        note_layout.setContentsMargins(1, 1, 4, 2)
        self.message = label(role="section", wrap=True)
        self.reply = label(role="reaction", wrap=True)
        self.frame = label()
        self.frame.setAlignment(Qt.AlignHCenter)
        self.frame.setAccessibleName("她从分享的视频里截取的画面")
        for element in (self.message, self.reply, self.frame):
            note_layout.addWidget(element)
        note_layout.addStretch()
        scroll.setWidget(note)
        detail_layout.addWidget(scroll, 1)
        self.keep = Toggle("用于探索")
        self.keep.toggled.connect(self._set_use)
        detail_layout.addWidget(self.keep)
        controls = QHBoxLayout()
        self.open_source = button("打开作品")
        self.open_source.clicked.connect(self._open_link)
        self.retry = button("再试着读")
        self.retry.clicked.connect(self._retry)
        controls.addWidget(self.open_source)
        controls.addWidget(self.retry)
        controls.addStretch()
        detail_layout.addLayout(controls)
        content.addWidget(detail, 2)
        layout.addLayout(content, 1)

        self.input = QPlainTextEdit()
        self.input.setAccessibleName("想对大肥鱼说的话")
        self.input.setPlaceholderText("说说你喜欢什么，或贴一个视频、音乐的分享链接…")
        self.input.setFixedHeight(76)
        self.input.setStyleSheet(
            "QPlainTextEdit {background:#fcfdff; color:#203356; border:1px solid #d1def3;"
            "border-radius:10px; padding:8px; selection-background-color:#cfe2fc;}"
        )
        layout.addWidget(self.input)
        self.error = label(role="error", wrap=True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        self.use_new = Toggle("给她当探索线索")
        self.use_new.setChecked(True)
        self.use_new.setToolTip("选中后，她可能用你写的喜好或作品名称作为搜索词。")
        actions.addWidget(self.use_new)
        actions.addStretch()
        send = button("发给她", "primary")
        send.clicked.connect(self._send)
        actions.addWidget(send)
        layout.addLayout(actions)

    def refresh(self, rows, selected_id=None):
        selected_id = selected_id if selected_id is not None else self.selected_id
        self.history.blockSignals(True)
        self.history.clear()
        index = 0 if rows else -1
        for i, row in enumerate(rows):
            summary = row["title"] or " ".join(row["text"].split())[:80]
            extra = " · " + row["artist"] if row["artist"] else ""
            add_card(self.history, summary, SHARE_NAMES[row["kind"]] + extra, value=row["id"])
            if row["id"] == selected_id:
                index = i
        self.history.setCurrentRow(index)
        self.history.blockSignals(False)
        self.history.setVisible(bool(rows))
        self._select(self.history.currentItem())

    def show_error(self, error):
        self.error.setText(error)
        self.error.setVisible(bool(error))

    def _send(self):
        if self.controller.send(self.input.toPlainText(), self.use_new.isChecked()):
            self.input.clear()
            self.input.setFocus()

    def _select(self, item):
        self.selected_id = item.data(Qt.UserRole) if item else None
        self.controller.show_message(self.selected_id)

    def show_message(self, row, *, reading=False):
        message = "有喜欢的东西，就发给她吧。"
        if row and row["url"]:
            title = row["title"] or f"你分享的{SHARE_NAMES[row['kind']]}"
            if row["artist"]:
                title += " · " + row["artist"]
            message = "\n".join(filter(None, (title, row["note"])))
        elif row:
            message = row["text"]
        self.message.setText(message)
        self.reply.setText("我在读你发的链接…" if reading else row["reply"] if row else "")
        self.open_source.setVisible(bool(row and row["url"]))
        self.retry.setVisible(bool(row and row["url"] and not reading and not row["evidence"]
                                   and not row["jpeg"] and (row["kind"] == "video" or not row["title"])))
        image = QImage.fromData(row["jpeg"], "JPEG") if row and row["jpeg"] else QImage()
        self.frame.setVisible(not image.isNull())
        if not image.isNull():
            self.frame.setPixmap(QPixmap.fromImage(image.scaled(300, 135, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        else:
            self.frame.clear()
        if row and row["frame_ms"] is not None:
            self.frame.setToolTip(f"视频画面 · {timestamp_text(row['frame_ms'])}")
        self.keep.setVisible(row is not None)
        self.keep.blockSignals(True)
        self.keep.setChecked(bool(row and row["use_for_exploration"]))
        self.keep.blockSignals(False)

    def _set_use(self, enabled):
        if self.selected_id is not None:
            self.controller.set_use(self.selected_id, enabled)

    def _open_link(self):
        self.controller.open_link(self.selected_id)

    def _retry(self):
        self.controller.read(self.selected_id)


class FamilyShareController(QObject):
    def __init__(self, window, memory, is_active):
        super().__init__(window)
        self.window = window
        self.memory = memory
        self.is_active = is_active
        self.panel = None
        self.pending = deque()
        self.job = None
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._check_read)
        window.family_share_requested.connect(self.open)

    def is_open(self):
        return self.panel is not None and self.panel.isVisible()

    def open(self):
        if not self.is_active():
            return
        if self.memory is None:
            self.window.say(SHARE_ERROR, "whale")
            return
        self.window.interaction_started.emit()
        if self.panel is None:
            self.panel = FamilySharePanel(self)
        self._refresh()
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.input.setFocus()

    def _refresh(self, selected_id=None):
        if self.panel is not None and self.memory is not None:
            try:
                self.panel.refresh(self.memory.recent(), selected_id)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)

    def send(self, text, use_for_exploration):
        if self.memory is None or not self.is_active():
            return False
        try:
            message = parse_shared_message(text)
            share_id = self.memory.save(message, use_for_exploration, time())
        except ValueError as error:
            self.panel.show_error(str(error))
            return False
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)
            return False
        self.window.interaction_started.emit()
        self.panel.show_error("")
        if message.url:
            self.read(share_id)
        self._refresh(share_id)
        return True

    def show_message(self, share_id):
        try:
            row = self.memory.get(share_id) if share_id is not None else None
            reading = share_id is not None and (share_id in self.pending or self.job and self.job[0] == share_id)
            self.panel.show_message(row, reading=bool(reading))
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)

    def set_use(self, share_id, enabled):
        if self.memory is None:
            return
        try:
            self.memory.set_use(share_id, enabled)
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)
            self.show_message(share_id)

    def open_link(self, share_id):
        if self.memory is None:
            return
        try:
            row = self.memory.get(share_id)
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)
            return
        if row and classify_link(row["url"]) == row["kind"]:
            QDesktopServices.openUrl(QUrl(playback_url(row["url"], row["start_ms"])))

    def read(self, share_id):
        if share_id is None or self.memory is None or share_id in self.pending or (self.job and share_id == self.job[0]):
            return
        self.pending.append(share_id)
        self._start_read()
        self._refresh()

    def _start_read(self):
        while self.job is None and self.pending:
            share_id = self.pending.popleft()
            try:
                row = self.memory.begin_read(share_id)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)
                continue
            if row is None:
                continue
            cancelled, results = Event(), SimpleQueue()

            def worker():
                try:
                    reading = read_shared_media(row, cancelled)
                except Exception:
                    reading = ShareReading(READ_FALLBACK)
                if not cancelled.is_set():
                    results.put(reading)

            self.job = (share_id, row["revision"], cancelled, results, monotonic() + VIDEO_TIMEOUT + 24)
            Thread(target=worker, name="dafeiyu-family-share", daemon=True).start()
            self.timer.start()

    def _check_read(self):
        if self.job is None or self.memory is None:
            return
        share_id, revision, cancelled, results, deadline = self.job
        try:
            reading = results.get_nowait()
        except Empty:
            if monotonic() < deadline:
                return
            reading = ShareReading(READ_FALLBACK)
        cancelled.set()
        self.job = None
        self.timer.stop()
        try:
            self.memory.finish_read(share_id, revision, reading)
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)
        self._start_read()
        self._refresh()

    def shutdown(self):
        self.timer.stop()
        if self.job:
            self.job[2].set()
            self.job = None
        self.pending.clear()
        if self.panel:
            self.panel.close()
        self.memory = None
