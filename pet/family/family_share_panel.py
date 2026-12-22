"""Desktop conversation for telling Dafeiyu about the things you like."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
import json
from math import ceil
from queue import Empty, SimpleQueue
import re
import sqlite3
from threading import Event, Thread
from time import monotonic, time

from PySide6.QtCore import QObject, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap, QTextDocument, QTextOption
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QPlainTextEdit, QScrollArea, QSizePolicy, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from pet.diagnostics import diagnostics
from pet.explore.exploration_agents import DEEPSEEK_ASR_ENDPOINT, build_audio_request, read_audio_transcript
from pet.explore.exploration_panel import MemoryImage
from pet.explore.exploration_ui import Toggle, add_card, button, card_list, character, label, surface, themed_layout
from pet.explore.exploration_video import SAMPLE_SECONDS, VIDEO_TIMEOUT, playback_url, timestamp_text
from pet.family.family_capabilities import (
    CAPABILITY_REMINDER, HUM, REMINDER_HISTORY_LIMIT, SING, STATUS_TEXT, VOICE_MESSAGE, explicit_task,
)
from pet.family.family_chat import (
    FamilyChatClient, HISTORY_TURNS, MELODY_QUESTION, answer_with_caption, build_prompt, local_experience_reply, local_recall_reply,
    local_reply,
)
from pet.family.family_recall import recall_query, related_query
from pet.memory.chinese import FORGET, QUESTION
from pet.family.family_share_memory import ShareReading
from pet.family.family_shares import (
    LINK, NEXT_CLIP, classify_link, compact, media_request, parse_shared_message, read_shared_media, start_time,
)
from pet.family.voice import ARRIVAL, PRESETS, TEXT_ONLY, VoiceMessages, duration, preset
from pet.family.voice_ui import VoiceBar, VoicePlayer, VoiceSettings


SHARE_NAMES = {"text": "聊聊喜好", "video": "视频", "music": "音乐"}
SHARE_ERROR = "暂时读写不了这份聊天。"
READ_FALLBACK = "这次打开链接没能读到片段，可以点「再试着读」重试。"

CHAT_STYLE = """
QFrame[surface="chatSidebar"] { background: #eff4fc; border-right: 1px solid #dae4f3; }
QFrame[surface="chatHeader"] { background: #fcfdff; border-bottom: 1px solid #dfe8f4; }
QFrame[surface="chatComposer"] { background: #fcfdff; border-top: 1px solid #dfe8f4; }
QWidget#chatTranscript, QWidget#chatEmpty { background: #f4f7fc; }
QLabel[role="chatTitle"] { font-size: 16px; font-weight: 700; }
QLabel[role="chatTime"] { color: #596d88; font-size: 11px; }
QTextEdit#chatText { color: #203356; font-size: 14px; background: transparent; border: none; }
QLabel[role="chatYou"] {
    color: #315787;
    background: #e1ebfa;
    border-radius: 8px;
    font-weight: 600;
}
QFrame[surface="chatSent"], QFrame[surface="chatReceived"] {
    border: 1px solid #dfe8f4;
    border-radius: 12px;
}
QFrame[surface="chatSent"] {
    background: #dfebff;
    border-color: #cfdff8;
    border-top-right-radius: 4px;
}
QFrame[surface="chatReceived"] { background: #ffffff; border-top-left-radius: 4px; }
QPlainTextEdit#chatInput {
    background: #f6f8fc;
    color: #203356;
    border: 1px solid #dce6f4;
    border-radius: 9px;
    padding: 6px 8px;
    selection-background-color: #cfe2fc;
}
QPlainTextEdit#chatInput:focus { background: #ffffff; border-color: #a4bce2; }
QPushButton#listenVoice {
    background: #eff6ff; border-color: #daeaff; color: #235da7; padding: 6px 13px;
}
QPushButton#listenVoice:hover { background: #dfedff; }
QPushButton#voiceText { border: none; padding: 5px 6px; color: #526e94; }
"""


class ChatText(QTextEdit):
    """Selectable message text that wraps and grows inside the shared scroll area."""

    def __init__(self):
        super().__init__()
        self.setObjectName("chatText")
        self.setReadOnly(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.measure = QTextDocument(self)
        self.measure.setDocumentMargin(0)
        self.measure.setDefaultTextOption(self.document().defaultTextOption())
        self.message = ""

    def setText(self, text):
        if text != self.message:
            self.message = text
            self.setPlainText(text)
            self.measure.setPlainText(text)
            self.updateGeometry()

    def text(self):
        return self.message

    def sizeHint(self):
        width = self.fontMetrics().size(0, self.message).width()
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height())

    def heightForWidth(self, width):
        self.measure.setDefaultFont(self.font())
        self.measure.setTextWidth(max(1, width))
        return ceil(self.measure.size().height())

    def wheelEvent(self, event):
        event.ignore()


class ChatMessage(QWidget):
    def __init__(self, text="", *, sent=False):
        super().__init__()
        self.bubble = surface("chatSent" if sent else "chatReceived")
        self.bubble.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.content = QVBoxLayout(self.bubble)
        self.content.setContentsMargins(11, 8, 11, 8)
        self.content.setSpacing(6)
        self.text = ChatText()
        self.text.setText(text)
        self.content.addWidget(self.text)
        self.voice_bar = None

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        if sent:
            avatar = label("你", "chatYou")
            avatar.setFixedSize(30, 30)
            avatar.setAlignment(Qt.AlignCenter)
            row.addStretch()
            row.addWidget(self.bubble, 0, Qt.AlignTop)
            row.addWidget(avatar, 0, Qt.AlignTop)
        else:
            avatar = character("avatar", 30)
            row.addWidget(avatar, 0, Qt.AlignTop)
            row.addWidget(self.bubble, 0, Qt.AlignTop)
            row.addStretch()

    def set_voice(self, controller, ticket, ms, *, is_hum=False):
        if ms is None:
            if self.voice_bar:
                self.voice_bar.ticket = None
                self.voice_bar.hide()
            self.text.setVisible(bool(self.text.text()))
            return
        if self.voice_bar is None:
            self.voice_bar = VoiceBar(controller, self.text)
            self.content.insertWidget(0, self.voice_bar)
        self.voice_bar.bind(ticket, ms, is_hum=is_hum)
        self.voice_bar.show()

    def resizeEvent(self, event):
        self.bubble.setMaximumWidth(min(480, event.size().width() * 4 // 5))
        super().resizeEvent(event)


class FamilySharePanel(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window, Qt.Window)
        self.controller = controller
        self.selected_id = None
        self.help_item = None
        self.help_share_id = None
        self.draft_topic = False
        self.displayed_id = None
        self.displayed_turns = ()
        self.follow_latest = True
        self.setWindowTitle("跟大肥鱼聊聊")
        layout = themed_layout(self, 800, 640, minimum_width=580)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setStyleSheet(self.styleSheet() + CHAT_STYLE)

        content = QHBoxLayout()
        content.setSpacing(0)
        layout.addLayout(content)
        sidebar = surface("chatSidebar")
        sidebar.setFixedWidth(192)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(10, 12, 9, 10)
        sidebar_layout.setSpacing(9)
        topics = QHBoxLayout()
        topics.setContentsMargins(4, 0, 3, 0)
        topics.addWidget(label("跟她聊聊", "chatTitle"))
        topics.addStretch()
        new_topic = button("新话题")
        new_topic.clicked.connect(self._start_topic)
        topics.addWidget(new_topic)
        sidebar_layout.addLayout(topics)
        self.history = card_list("你分享过的喜好和作品")
        self.history.currentItemChanged.connect(self._select)
        sidebar_layout.addWidget(self.history, 1)
        sidebar_layout.addStretch()
        content.addWidget(sidebar)

        conversation = QVBoxLayout()
        conversation.setSpacing(0)
        content.addLayout(conversation, 1)
        chat_header = surface("chatHeader")
        heading = QHBoxLayout(chat_header)
        heading.setContentsMargins(16, 8, 14, 8)
        heading.setSpacing(9)
        heading.addWidget(character("avatar", 36))
        heading.addWidget(label("大肥鱼", "chatTitle"))
        heading.addStretch()
        voice = button("语音")
        voice.setToolTip("导入鲸鲸音色包、试听或设置本地合成")
        voice.clicked.connect(controller.open_voice)
        heading.addWidget(voice)
        self.model_status = button("")
        self.model_status.clicked.connect(controller.open_settings)
        heading.addWidget(self.model_status)
        conversation.addWidget(chat_header)

        self.pages = QStackedWidget()
        conversation.addWidget(self.pages, 1)
        self.scroll = QScrollArea()
        self.scroll.setAccessibleName("聊天记录")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(self._scroll_range_changed)
        bar.valueChanged.connect(self._scroll_value_changed)
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setSingleShot(True)
        self.scroll_timer.timeout.connect(self._scroll_to_latest)
        transcript = QWidget()
        transcript.setObjectName("chatTranscript")
        messages = QVBoxLayout(transcript)
        messages.setContentsMargins(15, 12, 15, 16)
        messages.setSpacing(12)
        self.opened_at = label(role="chatTime")
        self.opened_at.setAlignment(Qt.AlignCenter)
        messages.addWidget(self.opened_at)
        self.sent = sent = ChatMessage(sent=True)
        self.message = sent.text
        messages.addWidget(sent)
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.open_source = button("打开作品")
        self.open_source.clicked.connect(self._open_link)
        self.retry = button("再试着读")
        self.retry.clicked.connect(self._retry)
        controls.addWidget(self.open_source)
        controls.addWidget(self.retry)
        controls.addStretch()
        sent.content.addLayout(controls)

        self.received = ChatMessage()
        self.reply = self.received.text
        self.caption = label(role="muted", wrap=True)
        self.frame = label()
        self.frame.setAlignment(Qt.AlignLeft)
        self.frame.setAccessibleName("她从分享的视频里截取的画面")
        self.received.content.addWidget(self.caption)
        self.received.content.addWidget(self.frame)
        messages.addWidget(self.received)
        self.turn_layout = QVBoxLayout()
        self.turn_layout.setSpacing(12)
        messages.addLayout(self.turn_layout)
        self.capability_layout = QVBoxLayout()
        self.capability_layout.setSpacing(12)
        messages.addLayout(self.capability_layout)
        self.capability_cards = {}
        self.retry_reply = button("再回一次")
        self.retry_reply.clicked.connect(self._retry_reply)
        messages.addWidget(self.retry_reply, 0, Qt.AlignLeft)
        messages.addStretch()
        self.scroll.setWidget(transcript)
        self.pages.addWidget(self.scroll)

        self.empty = QWidget()
        self.empty.setObjectName("chatEmpty")
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(character("wave", 74), 0, Qt.AlignHCenter)
        empty_layout.addWidget(label("有想说的话，就来找她聊聊。", "muted"), 0, Qt.AlignHCenter)
        self.pages.addWidget(self.empty)

        composer = surface("chatComposer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(13, 10, 13, 10)
        composer_layout.setSpacing(6)
        conversation.addWidget(composer)
        self.input = QPlainTextEdit()
        self.input.setObjectName("chatInput")
        self.input.setAccessibleName("想对大肥鱼说的话")
        self.input.setFixedHeight(68)
        composer_layout.addWidget(self.input)
        self.help_context = label(role="muted", wrap=True)
        self.help_context.hide()
        composer_layout.insertWidget(0, self.help_context)
        self.leave_help = button("结束协助")
        self.leave_help.clicked.connect(lambda: self.set_help(None))
        self.error = label(role="error", wrap=True)
        self.error.hide()
        composer_layout.addWidget(self.error)
        actions = QHBoxLayout()
        actions.addWidget(self.leave_help)
        self.leave_help.hide()
        self.keep = Toggle("用于探索")
        self.keep.toggled.connect(self._set_use)
        actions.addWidget(self.keep)
        self.use_new = Toggle("给她当探索线索")
        self.use_new.setChecked(True)
        self.use_new.setToolTip("选中后，她可能用你写的喜好或作品名称作为搜索词。")
        actions.addWidget(self.use_new)
        actions.addStretch()
        send = button("发给她", "primary")
        send.clicked.connect(self._send)
        actions.addWidget(send)
        composer_layout.addLayout(actions)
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
            kind = "来自鲸鲸的语音" if not row["text"] else SHARE_NAMES[row["kind"]]
            add_card(self.history, summary, kind + extra, value=row["id"])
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
        next_id = item.data(Qt.UserRole) if item else None
        if next_id != self.selected_id:
            self.show_error("")
            if self.controller.player.current:
                self.controller.player.stop()
        self.selected_id = next_id
        if self.help_item and self.selected_id != self.help_share_id:
            self.set_help(None)
        if item:
            self.draft_topic = False
        self._update_composer()
        self.controller.show_message(self.selected_id)

    def _start_topic(self):
        self.draft_topic = True
        self.history.setCurrentRow(-1)
        self.input.setFocus()

    def _update_composer(self):
        self.use_new.setVisible(not self.help_item and (self.selected_id is None or bool(LINK.search(self.input.toPlainText()))))
        if self.help_item and self.help_item[0] == "study":
            placeholder = "用「意思是……」教我这句，也可以再纠正我。"
        elif self.help_item:
            placeholder = "告诉她接下来怎么试，或把能用的线索发给她…"
        else:
            placeholder = ("和她聊几句，或分享一段视频、一首歌…" if self.selected_id is None
                           else "接着聊这一件事，也可以贴个新作品链接…")
        self.input.setPlaceholderText(placeholder)

    def set_help(self, item, title=""):
        self.help_item = item
        self.help_share_id = self.selected_id if item else None
        self.help_context.setText(f"正在协助 · {title}" if item else "")
        self.help_context.setVisible(bool(item))
        self.leave_help.setVisible(bool(item))
        self._update_composer()

    def show_model(self, agent):
        provider = "DeepSeek" if agent and agent.provider == "deepseek" else "OpenAI"
        self.model_status.setText(f"{provider} 接话" if agent else "配置回复模型")
        self.model_status.setToolTip(f"用 {agent.model} 回复当前对话和公开作品片段。" if agent
                                    else "连接 DeepSeek 或 OpenAI 后，她可以根据对话接话。")

    def show_message(self, row, *, reading=False, root_reply="", waiting=(), turns=(), tasks=(),
                     voices=None, hums=()):
        voices = voices or {}
        bar = self.scroll.verticalScrollBar()
        row_id = row["id"] if row else None
        follow_latest = row_id != self.displayed_id or bar.maximum() - bar.value() <= 8
        self.displayed_id = row_id
        self.pages.setCurrentWidget(self.scroll if row else self.empty)
        message = ""
        if row:
            opened = datetime.fromtimestamp(row["created"])
            clock = opened.strftime("%H:%M")
            self.opened_at.setText(clock if opened.date() == datetime.now().date() else
                                   f"{opened.month}月{opened.day}日  {clock}")
        if row and row["url"]:
            title = row["title"] or f"你分享的{SHARE_NAMES[row['kind']]}"
            if row["artist"]:
                title += " · " + row["artist"]
            message = "\n".join(filter(None, (title, row["note"])))
        elif row:
            message = row["text"]
        self.message.setText(message)
        self.sent.setVisible(bool(message))
        missing_opening = bool(row and row["kind"] == "text" and not (root_reply or row["reply"]) and 0 not in waiting)
        progress = "正在读取歌曲片段…" if row and row["kind"] == "music" else "正在读取视频片段…"
        if reading and 0 in waiting:
            reply = progress
        elif 0 in waiting:
            reply = "鲸鲸在想…"
        elif missing_opening:
            reply = "这句还没回上。"
        else:
            reply = root_reply or (row["reply"] if row else "")
        self.reply.setText(reply)
        self.received.set_voice(self.controller, (row_id, 0), voices.get(0), is_hum=0 in hums)
        discovery = bool(row and not row["text"])
        evidence = row["reply"] if discovery else row["evidence"] if row else ""
        show_caption = bool(evidence and evidence not in reply)
        if show_caption:
            time_label = f" · {timestamp_text(row['evidence_ms'])}" if row["evidence_ms"] is not None else ""
            self.caption.setText(evidence if discovery else f"字幕{time_label}　{evidence}")
        self.caption.setVisible(show_caption)
        self.open_source.setVisible(bool(row and row["url"]))
        self.retry.setVisible(bool(row and row["url"] and not reading and
                                   (not row["audio_summary"] if row["kind"] == "music"
                                    else not (row["evidence"] or row["audio_transcript"]) or not row["jpeg"])))
        image = QImage.fromData(row["jpeg"], "JPEG") if row and row["jpeg"] else QImage()
        self.frame.setVisible(not image.isNull())
        if not image.isNull():
            self.frame.setPixmap(QPixmap.fromImage(image.scaled(224, 135, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        else:
            self.frame.clear()
        frame_ms = row["frame_ms"] if row else None
        self.frame.setToolTip(f"视频画面 · {timestamp_text(frame_ms)}" if frame_ms is not None else "")
        if row and row["audio_summary"] and not reading:
            start, end = timestamp_text(row["audio_start_ms"]), timestamp_text(row["audio_end_ms"])
            audio = f"音频片段 · {start}–{end}　{row['audio_summary']}"
            if row["melody"]:
                phrase = json.loads(row["melody"])
                audio += f"\n旋律 · {timestamp_text(phrase['start_ms'])}–{timestamp_text(phrase['end_ms'])}　{phrase['observation']}"
            if row["audio_transcript"]:
                audio += "\n转写　" + row["audio_transcript"]
            self.caption.setText(self.caption.text() + "\n" + audio if show_caption else audio)
            self.caption.show()
            show_caption = True
        self.received.setVisible(bool(reply or show_caption or not image.isNull()))
        self.keep.setVisible(bool(row and row["text"]))
        self.keep.blockSignals(True)
        self.keep.setChecked(bool(row and row["use_for_exploration"]))
        self.keep.blockSignals(False)
        display = tuple((turn["text"], turn["reply"] or (
            (progress if reading else "鲸鲸在想…") if turn["position"] in waiting else "这句还没回上。")) for turn in turns)
        if display != self.displayed_turns:
            for index, (text, answer) in enumerate(display):
                if index < len(self.displayed_turns):
                    self.turn_layout.itemAt(index * 2).widget().text.setText(text)
                    self.turn_layout.itemAt(index * 2 + 1).widget().text.setText(answer)
                else:
                    self.turn_layout.addWidget(ChatMessage(text, sent=True))
                    self.turn_layout.addWidget(ChatMessage(answer))
            while self.turn_layout.count() > len(display) * 2:
                old = self.turn_layout.takeAt(self.turn_layout.count() - 1).widget()
                old.hide()
                old.deleteLater()
            self.displayed_turns = display
        for index, turn in enumerate(turns):
            key = row_id, turn["position"]
            self.turn_layout.itemAt(index * 2 + 1).widget().set_voice(
                self.controller, key, voices.get(key[1]), is_hum=key[1] in hums)
        self.retry_reply.setVisible(missing_opening or any(not turn["reply"] and turn["position"] not in waiting
                                                         for turn in turns))
        self.show_capabilities(tasks)
        if follow_latest:
            self.scroll_timer.start(0)

    def show_capabilities(self, tasks):
        ids = {task["id"] for task in tasks}
        for task_id in self.capability_cards.keys() - ids:
            card, *_ = self.capability_cards.pop(task_id)
            self.capability_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        for task in tasks:
            task_id, state = task["id"], task["state"]
            if task_id not in self.capability_cards:
                card = ChatMessage()
                image = MemoryImage()
                image.setFixedSize(224, 126)
                image.setAccessibleName("大肥鱼试做的视频片段")
                action = button("")
                action.clicked.connect(lambda checked=False, task_id=task_id: self.controller.act_on_task(task_id))
                help_button = button("帮她想办法")
                help_button.clicked.connect(
                    lambda checked=False, task_id=task_id: self.controller.chat_about_task("chat", task_id))
                card.content.addWidget(image)
                actions = QHBoxLayout()
                actions.addWidget(action)
                actions.addWidget(help_button)
                actions.addStretch()
                card.content.addLayout(actions)
                self.capability_layout.addWidget(card)
                self.capability_cards[task_id] = card, image, action, help_button
            card, image, action, help_button = self.capability_cards[task_id]
            result = task["result_text"] or STATUS_TEXT[state]
            if state == "unsupported" and task["effect"] == VOICE_MESSAGE:
                result = f"待解决 · {task['gap']}"
            moment = f" · {timestamp_text(task['anchor_ms'])}" if task["anchor_ms"] >= 0 else ""
            card.text.setText(f"{task['purpose']}{moment}\n{result}")
            artifact = task["artifact"]
            if artifact and image.image.isNull() and image.movie is None:
                image.set_image(QImage.fromData(artifact), artifact if task["effect"] == "motion" else None)
            image.setVisible(bool(artifact))
            action.setText({"permission": "去转写设置", "connection": "去连接 Agent", "failed": "再试一次",
                            "paused": "接着做"}.get(state, "查看能力清单"))
            action.setVisible(state in {"install", "permission", "connection", "unsupported", "paused", "failed"})
            help_button.setVisible(state not in {"queued", "running", "done"})

    def hideEvent(self, event):
        self.controller.player.stop()
        super().hideEvent(event)

    def _scroll_to_latest(self):
        self.follow_latest = True
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _scroll_range_changed(self, _minimum, maximum):
        if self.follow_latest:
            self.scroll.verticalScrollBar().setValue(maximum)

    def _scroll_value_changed(self, value):
        self.follow_latest = self.scroll.verticalScrollBar().maximum() - value <= 8

    def _set_use(self, enabled):
        if self.selected_id is not None:
            self.controller.set_use(self.selected_id, enabled)

    def _open_link(self):
        self.controller.open_link(self.selected_id)

    def _retry(self):
        self.controller.read(self.selected_id)

    def _retry_reply(self):
        self.controller.retry_reply(self.selected_id)


@dataclass
class PendingRead:
    tickets: list[tuple[int, int]]
    moment: int | None
    continue_ms: int | None = None
    music_requested: bool = False


class FamilyShareController(QObject):
    def __init__(self, window, memory, is_active, *, chat_agent, read_key, open_settings, chat_experience=None,
                 capabilities=None, refresh_capabilities=None, act_on_task=None, chat_about_task=None,
                 help_details=None, use_help=None, transcription_key=None):
        super().__init__(window)
        self.window = window
        self.memory = memory
        self.is_active = is_active
        self.panel = None
        self.chat_agent = chat_agent
        self.chat_experience = chat_experience
        self.read_key = read_key
        self._open_agent_settings = open_settings
        self.capabilities = capabilities
        self.refresh_capabilities = refresh_capabilities
        self.act_on_task = act_on_task
        self.chat_about_task = chat_about_task
        self.help_details = help_details
        self.use_help = use_help
        self.transcription_key = transcription_key
        self.transcription_network = QNetworkAccessManager(self)
        self.transcription_reply = None
        self.chat = FamilyChatClient(self)
        self.player = VoicePlayer(self)
        self.player.error.connect(self._voice_error)
        self.voice_settings = None
        self.voice = VoiceMessages(self)
        self.voice.completed.connect(self._voice_ready)
        self.voice.changed.connect(self._refresh)
        if capabilities:
            capabilities.voice_available = lambda: self.voice.available
        self.wishes = None
        self.reply_queue = deque()
        self.replying = None
        self.pending = deque()
        self.read_results = {}
        self.read_tickets = {}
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

    def open_voice(self):
        if self.voice_settings is None:
            self.voice_settings = VoiceSettings(self)
        self.voice_settings.show()
        self.voice_settings.raise_()

    def _voice_error(self, message):
        if self.voice_settings and self.voice_settings.isVisible():
            self.voice_settings.status.setText(message)
        elif self.is_open():
            self.panel.show_error(message)
        elif self.is_active():
            self.window.say("暂时播放不了，语音保存在聊天里啦。", "whale")

    def play_voice(self, ticket):
        try:
            if self.memory and ticket:
                if self.panel:
                    self.panel.show_error("")
                self.player.toggle(ticket, self.memory.audio(ticket))
        except sqlite3.Error:
            self._voice_error(SHARE_ERROR)

    def _voice_ready(self, ticket, text, data):
        if self.memory is None:
            return
        try:
            ms = duration(data)
            if ms and self.memory.attach_voice(ticket, text, ms, data):
                if self.capabilities:
                    self.capabilities.voice_sent()
                    self.refresh_capabilities()
            elif not ms and self.is_open() and self.panel.selected_id == ticket[0]:
                self.panel.show_error("这句语音没合成好，先发文字啦。")
            if self.panel and self.panel.selected_id == ticket[0]:
                self.show_message(ticket[0])
        except sqlite3.Error:
            self._voice_error(SHARE_ERROR)

    def offer_discovery(self, text, *, familiar, excited):
        """Attach an invitation only to discoveries the user has already accepted."""
        if not (familiar or excited) or not self.voice.can_offer(self._desktop_activity()):
            return None
        line = "我有个小发现，想讲给你听！" if familiar else "我发现了一个好玩的，快来看！"
        data = self.voice.clip(PRESETS[line])
        if not data:
            return None
        ticket = self.memory.save_discovery_voice(text, line, duration(data), data)
        self.voice.note_sent()
        if self.capabilities:
            self.capabilities.voice_sent()
            self.refresh_capabilities()
        self._refresh()
        return lambda: self.play_voice(ticket)

    def _hum(self, ticket, row, latest, *, reaction=None):
        """An actual tune is required. Never route a humming request to speech."""
        if TEXT_ONLY.search(latest):
            reply = "好，这次只用文字聊。"
        elif not self.voice.enabled:
            reply = "语音关着呢，打开聊天上方的「语音」就能听啦。"
        elif not self.voice.installed:
            reply = "得先在聊天上方的「语音」里导入鲸鲸音色包，我才能哼给你听。"
        elif not row["audio_summary"]:
            reply = "我还没听到曲调，能发个能试听的 QQ 音乐单曲链接吗？"
        elif not row["melody"]:
            reply = "这段我还没分清调子，换一段旋律清楚点的试试？"
        elif self.is_active():
            from pet.family.melody import hum
            phrase = json.loads(row["melody"])
            voice = self.voice.clip("arrival")
            data = hum(phrase, voice) if voice else b""
            if ms := duration(data):
                reply = reaction or f"我试着学了 {timestamp_text(phrase['start_ms'])} 那几秒，听着{phrase['impression']}。"
                if not reaction:
                    self.memory.finish_turn(*ticket, reply)
                if self.memory.attach_voice(ticket, reply, ms, data, is_hum=True):
                    self.voice.note_sent()
                return
            reply = "这段我没能哼出来，换一小段试试？"
        else:
            return
        if not reaction:
            self.memory.finish_turn(*ticket, reply)

    def _direct_voice(self, ticket, latest):
        if not self.voice.enabled:
            self.memory.finish_turn(*ticket, "语音关着呢，打开聊天上方的「语音」就能让我发啦。")
            return True
        if not self.voice.installed:
            return False
        quoted = re.search(r'[「“"](.+?)[」”"]|[：:]\s*(.+)$|(?:用语音|语音[，, ]*)说(?!说|一下)(.+)$', latest)
        if quoted:
            line = (quoted[1] or quoted[2] or quoted[3]).strip(' 「」“”"')
            if not self.voice.dynamic and not preset(line):
                self.memory.finish_turn(*ticket, "这句还需要本地合成，在聊天上方的「语音」里可以安装。")
                return True
        elif re.search(r"回答|回复|说说|讲讲|告诉|介绍|聊聊|用语音说", latest):
            return False
        else:
            line = ARRIVAL
        if not line:
            return False
        self.memory.finish_turn(*ticket, line)
        if not self.voice.send(ticket, line):
            self.panel.show_error("这次没能发出语音，先保留文字。请使用不超过 64 字的中文短句。")
        return True

    def open(self, *, share_id=None, help_item=None, title=""):
        if not self.is_active():
            return
        if self.memory is None:
            self.window.say(SHARE_ERROR, "whale")
            return
        self.window.interaction_started.emit()
        if self.panel is None:
            self.panel = FamilySharePanel(self)
        self._refresh(share_id)
        if help_item and self.panel.selected_id == share_id:
            self.panel.set_help(help_item, title)
        self.panel.show()
        self.panel.raise_()
        self.panel.activateWindow()
        self.panel.input.setFocus()

    def _refresh(self, selected_id=None):
        if self.panel is not None and self.memory is not None:
            try:
                selected = self.panel.selected_id if selected_id is None else selected_id
                self.panel.refresh(self.memory.recent(selected), selected_id)
                agent = self.chat_agent()
                self.panel.show_model(agent)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)

    def send(self, text, use_for_exploration):
        if self.memory is None or not self.is_active():
            return False
        if not self.panel.help_item and not QUESTION.search(text) and (request := FORGET.fullmatch(text.strip())):
            life = getattr(self.window, "life", None)
            if life and life.archive:
                life.open_panel()
                life.panel.select(3)
                page = life.panel.memories
                page.filter.setCurrentIndex(0)
                page.query.setText(request[1].strip("「」《》"))
                page.refresh()
                return True
        try:
            help_item = self.panel.help_item
            share_id = self.panel.selected_id
            if help_item:
                text = text.strip()
                if not text or len(text) > 1200:
                    raise ValueError("写点想说的话（最多 1200 字）。")
                position = self.memory.append_turn(share_id, text, help_item)
                message = None
            elif (message := parse_shared_message(text)).url or share_id is None:
                if explicit_task(message.note or message.text):
                    message = replace(message, topic="")
                context = self._share_context(share_id) if message.url and share_id is not None else ()
                if context and not message.note and message.start_ms is None:
                    timestamp = next((ms for text in reversed(context) if (ms := start_time("", text)) is not None), None)
                    if timestamp is not None:
                        message = replace(message, start_ms=timestamp)
                share_id = self.memory.save(message, use_for_exploration, time(), context=context)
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
        if message and message.url:
            self.read(share_id)
        else:
            self._queue_reply(share_id, position)
        self._refresh(share_id)
        return True

    def _share_context(self, share_id):
        row = self.memory.get(share_id)
        if not row:
            return ()
        turns = self.memory.turns(share_id, limit=2)
        opening = row["text"] if row["kind"] == "text" else row["note"]
        if self.memory.local_only(share_id, 0):
            opening = ""
        turns = [turn for turn in turns if not self.memory.local_only(share_id, turn["position"])]
        return [compact(LINK.sub(" ", message), 240) for message in (opening, *(turn["text"] for turn in turns))
                if LINK.sub(" ", message).strip()]

    def show_message(self, share_id):
        try:
            row = self.memory.get(share_id) if share_id is not None else None
            if not row:
                self.panel.show_message(None)
                return
            waiting = [position for entry_id, position in self.reply_queue if entry_id == share_id]
            if self.replying and self.replying[0] == share_id:
                waiting.append(self.replying[1])
            turns = self.memory.turns(share_id)
            tasks = self.capabilities.for_conversation(share_id) if self.capabilities else ()
            if (self.capabilities and turns and turns[-1]["reply"]
                    and CAPABILITY_REMINDER.fullmatch(turns[-1]["text"].strip())):
                # An older version may already have answered a reminder without saving the unmet request.
                if self._record_reminder(row, turns[-1]["position"], recovering=True):
                    tasks = self.capabilities.for_conversation(share_id)
                    QTimer.singleShot(0, self, self.refresh_capabilities)
            voices = self.memory.voice_lengths(share_id)
            voices.update({key[1]: 0 for key, _ in self.voice.queue if key[0] == share_id})
            self.panel.show_message(row, reading=self._is_reading(share_id), waiting=waiting,
                                    root_reply=self.memory.root_reply(share_id), turns=turns, tasks=tasks, voices=voices,
                                    hums=self.memory.hum_positions(share_id))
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
        ticket = (share_id, 0)
        if ticket == self.replying or ticket in self.reply_queue:
            return
        self._schedule_read(ticket, None)
        self._queue_reply(*ticket)
        self._refresh()

    def _schedule_read(self, ticket, moment, continue_ms=None, latest=""):
        share_id = ticket[0]
        if not ticket[1]:
            row = self.memory.get(share_id)
            latest = row["note"] if row else ""
            if not latest:
                latest = " ".join(self.memory.share_context(share_id))
        music = bool(re.search(r"旋律|曲调|调子|这首歌|哼|配乐|音乐|BGM", latest, re.I))
        self.read_tickets[share_id] = PendingRead([ticket], moment, continue_ms, music)
        self.pending.append(share_id)
        self._start_read()

    def _read_followup(self, ticket, row, latest):
        moment = start_time("", latest)
        resume = None
        if moment is None and NEXT_CLIP.search(latest):
            if row["kind"] == "music":
                resume = row["audio_end_ms"]
            elif row["audio_end_ms"] is not None:
                # Video windows are centered on the requested timestamp.
                moment = row["audio_end_ms"] + SAMPLE_SECONDS * 1000 // 2
            elif row["frame_ms"] is not None or row["evidence_ms"] is not None:
                moment = max(row["frame_ms"] or 0, row["evidence_ms"] or 0) + SAMPLE_SECONDS * 1000
        if row["melody"] and media_request(row["kind"], latest) == "audio":
            latest = "旋律"
        self._schedule_read(ticket, moment, resume, latest)

    def _is_reading(self, share_id):
        return share_id in self.read_tickets

    def _queue_reply(self, share_id, position):
        ticket = (share_id, position)
        if ticket != self.replying and ticket not in self.reply_queue:
            self.reply_queue.append(ticket)
            if position and self._is_reading(share_id):
                # A request sent while the same clip is loading can share the result.
                pending = self.read_tickets[share_id]
                row = self.memory.get(share_id)
                latest = self.memory.turns(share_id, before=position + 1, limit=1)[0]["text"]
                moment = pending.moment if pending.moment is not None else row["start_ms"]
                if (media_request(row["kind"], latest) and not explicit_task(latest)
                        and not NEXT_CLIP.search(latest) and start_time("", latest) in (None, moment)):
                    pending.tickets.append(ticket)
        self._start_reply()

    def retry_reply(self, share_id):
        if share_id is None or self.memory is None:
            return
        try:
            row = self.memory.get(share_id)
            if row is None:
                return
            positions = [turn["position"] for turn in self.memory.turns(share_id) if not turn["reply"]]
            if row["kind"] == "text" and not (self.memory.root_reply(share_id) or row["reply"]):
                positions.insert(0, 0)
            position = next((p for p in positions if (share_id, p) not in self.reply_queue
                             and (share_id, p) != self.replying), None)
            if position is not None:
                self._queue_reply(share_id, position)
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
                root_message = row["text"] if row["kind"] == "text" else row["note"]
                latest = turns[-1]["text"] if position else root_message or "（分享了这个作品）"
                effect = explicit_task(latest)
                requested = effect == VOICE_MESSAGE and not TEXT_ONLY.search(latest)
                help_item = self.memory.help_for_turn(share_id, position) if position else None
                if help_item:
                    self._reply_to_help(ticket, row, latest, turns[:-1], help_item)
                    continue
                if self.wishes and row["kind"] == "text" and (response := self.wishes.answer(latest)):
                    self.memory.finish_turn(*ticket, response, local=True)
                    continue
                if effect == HUM:
                    moment = start_time("", latest)
                    if (position and row["url"] and ticket not in self.read_results
                            and (moment is not None or row["kind"] == "video" and not row["melody"])):
                        self.reply_queue.appendleft(ticket)
                        self._read_followup(ticket, row, latest)
                        continue
                    if ticket in self.read_results and not self.read_results[ticket].audio_summary:
                        self.memory.finish_turn(*ticket, self.read_results[ticket].reply)
                    else:
                        self._hum(ticket, row, latest)
                    continue
                if effect == SING:
                    reply = "我还不能带着歌词唱，没听清的地方也唱不出曲调。"
                    if row["melody"]:
                        reply = "我可以哼一小段，不过还不能跟着曲调唱歌词。"
                    if self.capabilities and self.capabilities.record(row, position, latest):
                        reply += "我把学唱歌放进能力清单啦。"
                        self.refresh_capabilities()
                    self.memory.finish_turn(*ticket, reply)
                    continue
                action = media_request(row["kind"], latest)
                reading = self.read_results.get(ticket)
                if (position and not effect and not reading and (action or
                        row["kind"] == "video" and not row["melody"] and re.search(r"旋律|曲调|配乐", latest))):
                    self.reply_queue.appendleft(ticket)
                    self._read_followup(ticket, row, latest)
                    continue
                if reading and not effect:
                    if not (reading.audio_summary or reading.jpeg or reading.evidence):
                        if action or not row["note"]:
                            self.memory.finish_turn(*ticket, reading.reply)
                            continue
                        # Do not use an earlier sample to answer a failed retry.
                        row = dict(row, evidence="", jpeg=None, audio_summary="", audio_transcript="", melody=None)
                    elif action == "audio" and not reading.audio_summary:
                        self.memory.finish_turn(*ticket, "这次读到了视频内容，但没取到声音。")
                        continue
                if (row["url"] and not effect and not row["melody"] and
                        (re.search(r"旋律|曲调", latest) or row["kind"] == "music" and MELODY_QUESTION.search(latest))):
                    reply = ("这段的旋律我没分辨清楚，光凭音量和节奏，猜不准它的情绪。" if row["audio_summary"]
                             else "我没读到声音，还听不出旋律。" if row["kind"] == "video" else row["reply"])
                    self.memory.finish_turn(*ticket, reply)
                    continue
                if requested and self._direct_voice(ticket, latest):
                    continue
                if caption := answer_with_caption(row, latest):
                    self.memory.finish_turn(share_id, position, caption)
                    continue
                reminder = bool(CAPABILITY_REMINDER.fullmatch(latest.strip()))
                if self.capabilities and position and reminder:
                    if task_id := self._record_reminder(row, position):
                        task = self.capabilities.get(task_id)
                        reply = f"记着呢，「{task['purpose']}」已经放在能力清单里啦。"
                        self.memory.finish_turn(share_id, position, reply)
                        self.refresh_capabilities()
                        continue
                if self.capabilities and self.capabilities.record(row, position, latest):
                    reply = ("在聊天上方的「语音」里导入鲸鲸音色包，就能听见我啦！"
                             if explicit_task(latest) == VOICE_MESSAGE else "好呀，我看看手边有什么能帮上忙。")
                    self.memory.finish_turn(share_id, position, reply)
                    self.refresh_capabilities()
                    continue
                agent = self.chat_agent()
                secret = self.read_key(agent) if agent else None
                explicit = recall_query(latest)
                related = related_query(latest) if not explicit and secret and (position or row["kind"] == "text") else None
                query = explicit or related
                memories = None
                related_memory = None
                if query:
                    if (query.phrases or query.days) and not self.memory.recall.backfill():
                        self.reply_queue.appendleft(ticket)
                        self.recall_timer.start()
                        return
                    hits = self.memory.recall.search(query, share_id, related=related is not None)
                    if explicit:
                        memories = hits
                    elif hits:
                        related_memory = hits[0]
                if (row["kind"] == "text" or position and not action) and not effect:
                    archive = self.memory.archive
                    if explicit and not archive.step():
                        self.reply_queue.appendleft(ticket)
                        self.recall_timer.start()
                        return
                    answer = archive.answer(latest, f"chat:{share_id}:{position}", explicit,
                                            has_hit=bool(memories))
                    if answer:
                        self.memory.finish_turn(*ticket, answer, local=True)
                        continue
                fallback = local_reply(row, latest, position) if memories is None else local_recall_reply(memories)
                if reminder and not fallback:
                    fallback = "是哪件事呀？给我一点提示好不好？"
                experience = {}
                if not explicit and self.chat_experience and (position or row["kind"] == "text" or row["note"]):
                    experience = self.chat_experience(latest, work_url=row["url"])
                    experience_reply = local_experience_reply(experience, row)
                    if experience.get("about_current_work") and experience_reply:
                        fallback = experience_reply
                    else:
                        fallback = fallback or experience_reply
                if reading and (position or row["kind"] == "music"):
                    fallback = reading.reply
                if reading and action == "audio" and reading.audio_summary and not reading.melody:
                    start, end = timestamp_text(reading.audio_start_ms), timestamp_text(reading.audio_end_ms)
                    if reading.jpeg or reading.evidence:
                        fallback = f"我听了 {start} 到 {end} 这一段。{reading.audio_summary}"
                if not secret:
                    if self.wishes and not fallback and not effect and not explicit and row["kind"] == "text":
                        fallback = self.wishes.personal.comfort(latest)
                    if requested and self.voice.available and not fallback:
                        fallback = "这个问题我还得想想，先在聊天上方连上回复模型吧。"
                    if fallback:
                        self.memory.finish_turn(share_id, position, fallback)
                        if self.voice.can_offer(self._desktop_activity(), latest) and preset(fallback):
                            self.voice.send(ticket, fallback)
                    continue
                opening = (self.memory.root_reply(share_id) or row["reply"]) if position else ""
                history = turns[:-1]
                self.replying = ticket
                self._request_reply(ticket, row, latest, history, opening, agent, secret, fallback,
                                    memories, related_memory, experience)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)
            finally:
                if ticket not in self.reply_queue:
                    self.read_results.pop(ticket, None)

    def _reply_to_help(self, ticket, row, latest, history, item):
        origin, task_id = item
        reply = self.use_help(origin, task_id, latest)
        self.refresh_capabilities()
        if reply:
            self.memory.finish_turn(*ticket, reply)
            return
        details = self.help_details(origin, task_id, before=ticket[1])
        fallback = "我把这条线索记在这件事下面啦。"
        if details:
            fallback += details["next_step"]
        agent = self.chat_agent()
        secret = self.read_key(agent) if agent else None
        if not secret or not details:
            self.memory.finish_turn(*ticket, fallback)
            return
        share_id, _ = ticket
        opening = self.memory.root_reply(share_id) or row["reply"]
        self.replying = ticket
        self._request_reply(ticket, row, latest, history, opening, agent, secret, fallback,
                            None, None, {}, help_context=details)

    def _record_reminder(self, row, position, *, recovering=False):
        earlier = self.memory.turns(row["id"], before=position, limit=REMINDER_HISTORY_LIMIT)
        opening = row["text"] if row["kind"] == "text" else row["note"]
        messages = [(0, opening), *((turn["position"], turn["text"]) for turn in earlier)]
        return self.capabilities.record_reminder(row, messages, recovering=recovering)

    def _resume_reply(self):
        self._start_reply()
        if not self.recall_timer.isActive():
            self._refresh()

    def _request_reply(self, ticket, row, latest, history, opening, agent, secret, fallback, memories, related_memory,
                       experience, *, with_frame=True, help_context=None):
        # A later cloud turn must not inadvertently include an on-device answer.
        history = [turn for turn in history if not self.memory.local_only(ticket[0], turn["position"])]
        if ticket[1] and self.memory.local_only(ticket[0], 0):
            row = dict(row, text="", note="")
            opening = ""
        context, frame = build_prompt(row, latest, history, opening, with_frame=with_frame,
                                      extra_frames=self.memory.extra_frames(ticket[0]) if with_frame and row["jpeg"] else (),
                                      memories=memories,
                                      related_memory=related_memory, experience=experience,
                                      desktop_activity=self._desktop_activity())
        if self.wishes:
            from pet.growth.habits import habits
            if guidance := habits(self.wishes).guidance:
                context["growth_habits"] = guidance
        if row["audio_summary"] and (not ticket[1] and row["kind"] == "music"
                                     or media_request(row["kind"], latest) == "audio"
                                     or row["melody"] and MELODY_QUESTION.search(latest)):
            context["requested_evidence"] = "audio"
        if self.capabilities and (tasks := self.capabilities.context(*ticket)):
            context["recent_capability_tasks"] = tasks
        if help_context:
            context["capability_help"] = help_context
        if row["url"] and (lead_in := self.memory.share_context(ticket[0])):
            context["messages_before_share"] = lead_in
        requested = explicit_task(latest) == VOICE_MESSAGE and not TEXT_ONLY.search(latest)
        if not help_context and (self.voice.available and requested
                                 or self.voice.can_offer(self._desktop_activity(), latest)):
            context["voice"] = self.voice.options(requested)
            if row["melody"] and not requested and not ticket[1]:
                intent = " ".join([*context.get("messages_before_share", []), latest])
                if not (TEXT_ONLY.search(intent) or re.search(r"别哼|不要哼|不用哼|不想听你哼", intent)):
                    context["can_hum"] = True
        if not row["text"] and row["reply"] and not self.memory.local_only(ticket[0], 0):
            context["shared_by_dafeiyu"] = LINK.sub(" ", row["reply"])[:260]

        def finished(output, retry_without_frame, need, delivery):
            if self.memory is None or self.replying != ticket:
                return
            if retry_without_frame and frame:
                retry_fallback = fallback or local_experience_reply(experience, row, with_frame=False)
                self._request_reply(ticket, row, latest, history, opening, agent, secret, retry_fallback, memories,
                                    related_memory, experience, with_frame=False, help_context=help_context)
                return
            self.replying = None
            try:
                if reply := output or fallback or (row["reply"] if row["kind"] != "text" else ""):
                    self.memory.finish_turn(*ticket, reply)
                    if (output and delivery == "hum" and context.get("can_hum")
                            and self.voice.can_offer(self._desktop_activity(), latest)):
                        self._hum(ticket, row, latest, reaction=reply)
                    elif (output and "voice" in context and self.is_active()
                            and (requested or delivery == "voice" and self.voice.can_offer(self._desktop_activity(), latest))):
                        if not self.voice.send(ticket, reply) and requested:
                            self.panel.show_error("这句暂时只能用文字回复。新句子需要在「语音」里安装本地合成。")
                if (need and self.capabilities and not help_context and not CAPABILITY_REMINDER.fullmatch(latest.strip())
                        and self.capabilities.record(row, ticket[1], latest, need)):
                    self.refresh_capabilities()
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)
            self._start_reply()
            self._refresh()

        self.chat.respond(agent, secret, context, frame, finished)

    def _desktop_activity(self):
        controller = getattr(self.window, "pomodoro", None)
        model = controller.model if controller is not None else None
        if model is not None and model.running:
            return model.phase
        if self.window.work_mode_active:
            return "work"
        return None

    def _start_read(self):
        while self.job is None and self.pending:
            share_id = self.pending.popleft()
            try:
                row = self.memory.begin_read(share_id)
            except sqlite3.Error:
                self.panel.show_error(SHARE_ERROR)
                row = None
            pending = self.read_tickets[share_id]
            if row is None:
                self.read_tickets.pop(share_id)
                for ticket in pending.tickets:
                    self.read_results[ticket] = ShareReading(READ_FALLBACK)
                continue
            if pending.music_requested and row["kind"] == "video":
                row = dict(row, music_requested=True)
            if pending.moment is not None:
                row = dict(row, start_ms=pending.moment)
            if pending.continue_ms is not None:
                row = dict(row, continue_ms=pending.continue_ms)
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
        if self.transcription_reply is not None:
            return
        share_id, revision, cancelled, results, deadline = self.job
        try:
            reading = results.get_nowait()
        except Empty:
            if monotonic() < deadline:
                return
            reading = ShareReading("这次等了好久也没读到片段，连接超时啦。")
        if reading.speech_sample and self.transcription_key and (secret := self.transcription_key()):
            self._transcribe_reading(reading, secret)
            return
        self._finish_read(reading)

    def _transcribe_reading(self, reading, secret):
        content_type, body = build_audio_request(reading.speech_sample)
        request = QNetworkRequest(QUrl(DEEPSEEK_ASR_ENDPOINT))
        request.setRawHeader(b"Content-Type", content_type.encode("ascii"))
        request.setRawHeader(b"Authorization", ("Bearer " + secret).encode("ascii"))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        reply = self.transcription_network.post(request, body)
        diagnostics.watch_reply(reply, "shared_audio", timeout_ms=18_000)
        self.transcription_reply = reply
        limit = 64 * 1024
        reply.setReadBufferSize(limit + 1)
        reply.readyRead.connect(lambda: reply.abort() if reply.bytesAvailable() > limit else None)
        timeout = QTimer(reply)
        timeout.setSingleShot(True)
        timeout.timeout.connect(reply.abort)
        timeout.start(18_000)

        def done():
            try:
                timeout.stop()
                if self.transcription_reply is not reply:
                    return
                self.transcription_reply = None
                result = reading
                if (reply.error() == QNetworkReply.NoError and 200 <=
                        (reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) or 0) < 300
                        and reply.bytesAvailable() <= limit and self.transcription_key() == secret):
                    try:
                        transcript = read_audio_transcript(bytes(reply.readAll()), reading.speech_sample)
                    except ValueError:
                        transcript = None
                    if transcript and secret not in transcript.text:
                        result = replace(reading, transcript=transcript.text,
                                         reply=reading.reply + f"这段的语音转写是「{compact(transcript.text, 130)}」。")
                self._finish_read(result)
            finally:
                reply.deleteLater()

        reply.finished.connect(done)

    def check_transcription_access(self):
        if self.transcription_reply is not None and not self.transcription_key():
            self.transcription_reply.abort()

    def _finish_read(self, reading):
        share_id, revision, cancelled, _, _ = self.job
        cancelled.set()
        self.job = None
        self.timer.stop()
        pending = self.read_tickets.pop(share_id)
        moment = pending.moment
        if pending.continue_ms is not None and reading.audio_summary:
            moment = (reading.audio_start_ms + reading.audio_end_ms) // 2
        try:
            self.memory.finish_read(share_id, revision, reading, moment=moment)
        except sqlite3.Error:
            self.panel.show_error(SHARE_ERROR)
            reading = ShareReading(READ_FALLBACK)
        for ticket in pending.tickets:
            self.read_results[ticket] = reading
        self._start_read()
        self._start_reply()
        self._refresh()

    def shutdown(self):
        self.voice.stop()
        self.player.stop()
        if self.voice_settings:
            self.voice_settings.shutdown()
        self.chat.shutdown()
        self.replying = None
        self.reply_queue.clear()
        self.timer.stop()
        self.recall_timer.stop()
        reply, self.transcription_reply = self.transcription_reply, None
        if reply is not None:
            reply.abort()
        if self.job:
            self.job[2].set()
            self.job = None
        self.pending.clear()
        self.read_results.clear()
        self.read_tickets.clear()
        if self.panel:
            self.panel.close()
        self.memory = None
