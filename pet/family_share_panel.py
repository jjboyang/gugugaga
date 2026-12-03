"""Desktop conversation for telling Dafeiyu about the things you like."""
from __future__ import annotations

from collections import deque
from queue import Empty, SimpleQueue
import sqlite3
from threading import Event, Thread
from time import monotonic, time

from PySide6.QtCore import QObject, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget

from pet.exploration_ui import Toggle, add_card, button, card_list, header, label, surface, themed_layout
from pet.exploration_video import VIDEO_TIMEOUT, playback_url, timestamp_text
from pet.family_chat import FamilyChatClient, HISTORY_TURNS, build_prompt, local_recall_reply, local_reply
from pet.family_recall import recall_query
from pet.family_share_memory import ShareReading
from pet.family_shares import LINK, classify_link, parse_shared_message, read_shared_media


SHARE_NAMES = {"text": "聊聊喜好", "video": "视频", "music": "音乐"}
SHARE_ERROR = "暂时读写不了这份聊天。"
READ_FALLBACK = "链接收好啦，这次没读到内容。"


class FamilySharePanel(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window, Qt.Window)
        self.controller = controller
        self.selected_id = None
        self.draft_topic = False
        self.displayed_id = None
        self.displayed_turns = ()
        self.setWindowTitle("跟大肥鱼聊聊")
        layout = themed_layout(self, 664, 576, minimum_width=537)
        banner, _ = header("跟她聊聊", "reading", art_size=62)
        layout.addWidget(banner)

        content = QHBoxLayout()
        content.setSpacing(10)
        sidebar = QVBoxLayout()
        new_topic = button("新话题")
        new_topic.clicked.connect(self._start_topic)
        sidebar.addWidget(new_topic)
        self.history = card_list("你分享过的喜好和作品")
        self.history.setMinimumWidth(155)
        self.history.setMaximumWidth(207)
        self.history.currentItemChanged.connect(self._select)
        sidebar.addWidget(self.history, 1)
        content.addLayout(sidebar, 1)

        detail = surface()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(12, 10, 12, 9)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setSingleShot(True)
        self.scroll_timer.timeout.connect(self._scroll_to_latest)
        note = QWidget()
        note.setObjectName("familyNote")
        note.setStyleSheet("QWidget#familyNote { background: #fcfdff; }")
        note_layout = QVBoxLayout(note)
        note_layout.setContentsMargins(1, 1, 4, 2)
        self.message = label(role="section", wrap=True)
        self.reply = label(role="reaction", wrap=True)
        self.caption = label(role="muted", wrap=True)
        self.frame = label()
        self.frame.setAlignment(Qt.AlignHCenter)
        self.frame.setAccessibleName("她从分享的视频里截取的画面")
        for element in (self.message, self.reply, self.caption, self.frame):
            note_layout.addWidget(element)
        self.turn_layout = QVBoxLayout()
        self.turn_layout.setSpacing(10)
        note_layout.addLayout(self.turn_layout)
        note_layout.addStretch()
        self.scroll.setWidget(note)
        detail_layout.addWidget(self.scroll, 1)
        self.keep = Toggle("用于探索")
        self.keep.toggled.connect(self._set_use)
        detail_layout.addWidget(self.keep)
        controls = QHBoxLayout()
        self.open_source = button("打开作品")
        self.open_source.clicked.connect(self._open_link)
        self.retry = button("再试着读")
        self.retry.clicked.connect(self._retry)
        self.retry_reply = button("再回一次")
        self.retry_reply.clicked.connect(self._retry_reply)
        controls.addWidget(self.open_source)
        controls.addWidget(self.retry)
        controls.addWidget(self.retry_reply)
        controls.addStretch()
        detail_layout.addLayout(controls)
        content.addWidget(detail, 2)
        layout.addLayout(content, 1)

        self.input = QPlainTextEdit()
        self.input.setAccessibleName("想对大肥鱼说的话")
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
        self.model_status = button("")
        self.model_status.clicked.connect(controller.open_settings)
        actions.addWidget(self.model_status)
        send = button("发给她", "primary")
        send.clicked.connect(self._send)
        actions.addWidget(send)
        layout.addLayout(actions)
        self.input.textChanged.connect(self._update_composer)

    def refresh(self, rows, selected_id=None):
        if selected_id is not None:
            self.draft_topic = False
        else:
            selected_id = self.selected_id
        self.history.blockSignals(True)
        self.history.clear()
        index = 0 if rows and not self.draft_topic else -1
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
            self.scroll_timer.start(0)

    def _select(self, item):
        self.selected_id = item.data(Qt.UserRole) if item else None
        if item:
            self.draft_topic = False
        self._update_composer()
        self.controller.show_message(self.selected_id)

    def _start_topic(self):
        self.draft_topic = True
        self.history.setCurrentRow(-1)
        self.input.setFocus()

    def _update_composer(self):
        self.use_new.setVisible(self.selected_id is None or bool(LINK.search(self.input.toPlainText())))
        placeholder = ("说说你喜欢什么，或贴一个视频、音乐的分享链接…" if self.selected_id is None
                       else "接着聊这一件事，也可以贴个新作品链接…")
        self.input.setPlaceholderText(placeholder)

    def show_model(self, agent):
        provider = "DeepSeek" if agent and agent.provider == "deepseek" else "OpenAI"
        self.model_status.setText(f"{provider} 接话" if agent else "配置回复模型")
        self.model_status.setToolTip(f"用 {agent.model} 回复当前对话和公开作品片段。" if agent
                                    else "连接 DeepSeek 或 OpenAI 后，她可以根据对话接话。")

    def show_message(self, row, *, reading=False, root_reply="", waiting=(), turns=()):
        bar = self.scroll.verticalScrollBar()
        row_id = row["id"] if row else None
        follow_latest = row_id != self.displayed_id or bar.maximum() - bar.value() <= 8
        self.displayed_id = row_id
        message = "有喜欢的东西，就发给她吧。"
        if row and row["url"]:
            title = row["title"] or f"你分享的{SHARE_NAMES[row['kind']]}"
            if row["artist"]:
                title += " · " + row["artist"]
            message = "\n".join(filter(None, (title, row["note"])))
        elif row:
            message = row["text"]
        self.message.setText(message)
        if reading:
            reply = "我在读你发的链接…"
        elif 0 in waiting:
            reply = "鲸鲸在想…"
        else:
            reply = root_reply or (row["reply"] if row else "")
        self.reply.setText(reply)
        evidence = row["evidence"] if row else ""
        if evidence and evidence not in reply:
            time_label = f" · {timestamp_text(row['evidence_ms'])}" if row["evidence_ms"] is not None else ""
            self.caption.setText(f"字幕{time_label}　{evidence}")
            self.caption.show()
        else:
            self.caption.hide()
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
        display = tuple((turn["text"], turn["reply"] or (
            "鲸鲸在想…" if turn["position"] in waiting else "这句还没回上。")) for turn in turns)
        if display != self.displayed_turns:
            self.displayed_turns = display
            while self.turn_layout.count():
                old = self.turn_layout.takeAt(0)
                old.widget().hide()
                old.widget().deleteLater()
            for text, answer in display:
                pair = surface()
                pair_layout = QVBoxLayout(pair)
                pair_layout.setContentsMargins(9, 7, 9, 7)
                pair_layout.setSpacing(5)
                pair_layout.addWidget(label("你　" + text, "section", wrap=True))
                pair_layout.addWidget(label("鲸鲸　" + answer, "reaction", wrap=True))
                self.turn_layout.addWidget(pair)
        self.retry_reply.setVisible(any(not turn["reply"] and turn["position"] not in waiting for turn in turns))
        if follow_latest:
            self.scroll_timer.start(0)

    def _scroll_to_latest(self):
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _set_use(self, enabled):
        if self.selected_id is not None:
            self.controller.set_use(self.selected_id, enabled)

    def _open_link(self):
        self.controller.open_link(self.selected_id)

    def _retry(self):
        self.controller.read(self.selected_id)

    def _retry_reply(self):
        self.controller.retry_reply(self.selected_id)


class FamilyShareController(QObject):
    def __init__(self, window, memory, is_active, *, chat_agent, read_key, open_settings):
        super().__init__(window)
        self.window = window
        self.memory = memory
        self.is_active = is_active
        self.panel = None
        self.chat_agent = chat_agent
        self.read_key = read_key
        self._open_agent_settings = open_settings
        self.chat = FamilyChatClient(self)
        self.reply_queue = deque()
        self.replying = None
        self.pending = deque()
        self.job = None
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._check_read)
        self.recall_timer = QTimer(self, interval=5, singleShot=True)
        self.recall_timer.timeout.connect(self._resume_reply)
        window.family_share_requested.connect(self.open)

    def is_open(self):
        return self.panel is not None and self.panel.isVisible()

    def open_settings(self):
        self._open_agent_settings()
        self._refresh()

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
                agent = self.chat_agent()
                self.panel.show_model(agent)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)

    def send(self, text, use_for_exploration):
        if self.memory is None or not self.is_active():
            return False
        try:
            message = parse_shared_message(text)
            share_id = self.panel.selected_id
            if message.url or share_id is None:
                share_id = self.memory.save(message, use_for_exploration, time())
                position = 0
            else:
                position = self.memory.append_turn(share_id, message.text)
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
        else:
            self._queue_reply(share_id, position)
        self._refresh(share_id)
        return True

    def show_message(self, share_id):
        try:
            row = self.memory.get(share_id) if share_id is not None else None
            if not row:
                self.panel.show_message(None)
                return
            waiting = [position for entry_id, position in self.reply_queue if entry_id == share_id]
            if self.replying and self.replying[0] == share_id:
                waiting.append(self.replying[1])
            self.panel.show_message(row, reading=self._is_reading(share_id), waiting=waiting,
                                    root_reply=self.memory.root_reply(share_id), turns=self.memory.turns(share_id))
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
        if share_id is None or self.memory is None or self._is_reading(share_id):
            return
        self.pending.append(share_id)
        self._start_read()
        self._queue_reply(share_id, 0)
        self._refresh()

    def _is_reading(self, share_id):
        return bool(share_id in self.pending or self.job and self.job[0] == share_id)

    def _queue_reply(self, share_id, position):
        ticket = (share_id, position)
        if ticket != self.replying and ticket not in self.reply_queue:
            self.reply_queue.append(ticket)
        self._start_reply()

    def retry_reply(self, share_id):
        if share_id is None or self.memory is None:
            return
        try:
            turn = next((turn for turn in self.memory.turns(share_id) if not turn["reply"]
                         and (share_id, turn["position"]) not in self.reply_queue
                         and (share_id, turn["position"]) != self.replying), None)
            if turn:
                self._queue_reply(share_id, turn["position"])
                self.show_message(share_id)
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)

    def _start_reply(self):
        while self.memory is not None and self.replying is None and not self.recall_timer.isActive():
            ticket = next((ticket for ticket in self.reply_queue if not self._is_reading(ticket[0])), None)
            if ticket is None:
                return
            self.reply_queue.remove(ticket)
            share_id, position = ticket
            try:
                row = self.memory.get(share_id)
                if row is None:
                    continue
                turns = self.memory.turns(share_id, before=position + 1, limit=HISTORY_TURNS + 1) if position else []
                if position and (not turns or turns[-1]["position"] != position or turns[-1]["reply"]):
                    continue
                latest = turns[-1]["text"] if position else (
                    row["text"] if row["kind"] == "text" else row["note"] or "（分享了这个作品）")
                memories = None
                if query := recall_query(latest):
                    if (query.phrases or query.days) and not self.memory.recall.backfill():
                        self.reply_queue.appendleft(ticket)
                        self.recall_timer.start()
                        return
                    memories = self.memory.recall.search(query, share_id)
                fallback = local_reply(row, latest, position) if memories is None else local_recall_reply(memories)
                agent = self.chat_agent()
                secret = self.read_key(agent) if agent else None
                if not secret:
                    self.memory.finish_turn(share_id, position, fallback)
                    continue
                opening = (self.memory.root_reply(share_id) or row["reply"]) if position else ""
                history = turns[:-1]
                self.replying = ticket
                self._request_reply(ticket, row, latest, history, opening, agent, secret, fallback, memories)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)

    def _resume_reply(self):
        self._start_reply()
        if not self.recall_timer.isActive():
            self._refresh()

    def _request_reply(self, ticket, row, latest, history, opening, agent, secret, fallback, memories, *, with_frame=True):
        context, frame = build_prompt(row, latest, history, opening, with_frame=with_frame, memories=memories)

        def finished(output, retry_without_frame):
            if self.memory is None or self.replying != ticket:
                return
            if retry_without_frame and frame:
                self._request_reply(ticket, row, latest, history, opening, agent, secret, fallback, memories, with_frame=False)
                return
            self.replying = None
            try:
                self.memory.finish_turn(*ticket, output or fallback)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)
            self._start_reply()
            self._refresh()

        self.chat.respond(agent, secret, context, frame, finished)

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
        self._start_reply()
        self._refresh()

    def shutdown(self):
        self.chat.shutdown()
        self.replying = None
        self.reply_queue.clear()
        self.timer.stop()
        self.recall_timer.stop()
        if self.job:
            self.job[2].set()
            self.job = None
        self.pending.clear()
        if self.panel:
            self.panel.close()
        self.memory = None
