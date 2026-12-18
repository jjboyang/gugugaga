"""The standalone capability list and the next step for each item."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from pet.explore.exploration_growth import INSTALL_FFMPEG, PUBLIC_SOURCES, PUBLIC_TRANSCRIPTION
from pet.explore.exploration_methods import available_results, method_description
from pet.explore.exploration_ui import Toggle, add_card, button, card_list, header, label, surface, themed_layout
from pet.family.family_capabilities import STATUS_TEXT, VOICE_MESSAGE


CAPABILITY_STATUS = {**STATUS_TEXT, "ready": "准备试做", "waiting": STATUS_TEXT["install"], "unsupported": "待解决"}


def capability_details(origin, row):
    state = row["state"]
    status = CAPABILITY_STATUS[state]
    if state == "done":
        return {"purpose": row["purpose"], "status": status, "blocker": "",
                "next_step": row["result_text"] if origin == "chat" and row["result_text"] else "可以回去看她做出的结果。"}
    next_step = {
        "queued": "条件已齐，她会自己试做并检查结果。",
        "ready": "条件已齐，她会自己试做并检查结果。",
        "running": "她正在试做，完成后会留下结果。",
        "waiting": "你可以确认安装 FFmpeg。装好后她会接着试。",
        "install": "你可以确认安装 FFmpeg。装好后她会接着试。",
        "permission": "你可以在转写设置里授权公开视频短音频的用途。",
        "connection": "连接所需的 Agent 后，她会接着试。",
        "failed": "可以给她一条新线索，或让她再试一次。",
        "paused": "可以继续讨论，准备好时再接着做。",
        "source": "把公开视频链接和时间点发给她，例如 00:12。",
        "unsupported": "可以先和她聊一个能试的办法，等工具就绪后再继续。",
    }[state]
    if row["effect"] == VOICE_MESSAGE:
        next_step = "打开「跟她聊聊 → 语音」，导入鲸鲸音色包后，发一句「给我发条语音」试试。"
    elif origin == "exploration" and state == "unsupported" and row["effect"] in available_results():
        next_step = "可以告诉她原视频该从哪里截，例如 00:12。"
    return {"purpose": row["purpose"], "status": status, "blocker": row["gap"], "next_step": next_step}


class CapabilityPanel(QDialog):
    def __init__(self, controller, parent):
        super().__init__(parent, Qt.Window)
        self.controller = controller
        self.rows = []
        self._cards = []
        self.study = controller.study
        self.setWindowTitle("大肥鱼的能力清单")
        layout = themed_layout(self, 766, 630)
        banner, _ = header("能力清单", "thinking", art_size=54)
        layout.addWidget(banner)
        self.status = label(role="muted", wrap=True)
        layout.addWidget(self.status)

        columns = QHBoxLayout()
        self.items = card_list("能力事项")
        self.items.setMinimumWidth(225)
        self.items.currentRowChanged.connect(self._show_item)
        columns.addWidget(self.items, 1)
        detail = surface()
        details = QVBoxLayout(detail)
        details.setContentsMargins(13, 12, 13, 12)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        scroll.setWidget(page)
        page.setAutoFillBackground(False)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")
        content = QVBoxLayout(page)
        content.setContentsMargins(0, 0, 6, 0)
        self.title = label(role="section", wrap=True)
        self.blocker = label(wrap=True)
        self.next_step = label(wrap=True)
        self.notes_title = label("你给的线索", "section")
        self.notes = label(role="muted", wrap=True)
        for entry in (self.title, self.blocker, self.next_step, self.notes_title, self.notes):
            content.addWidget(entry)
        content.addStretch()
        details.addWidget(scroll, 1)
        self.chat = button("跟她聊这件事", "primary")
        self.chat.clicked.connect(self._chat)
        self.action = button("")
        self.action.clicked.connect(self._act)
        self.skip = button("这次先放下")
        self.skip.clicked.connect(self._skip)
        actions = QHBoxLayout()
        for control in (self.chat, self.action, self.skip):
            actions.addWidget(control)
        actions.addStretch()
        details.addLayout(actions)
        columns.addWidget(detail, 2)
        layout.addLayout(columns, 1)

        access = surface()
        settings = QVBoxLayout(access)
        settings.setContentsMargins(13, 8, 13, 8)
        heading = QHBoxLayout()
        heading.addWidget(label("工具与授权", "section"))
        heading.addStretch()
        wishes = button("愿望与成长")
        wishes.clicked.connect(controller.open_wishes)
        heading.addWidget(wishes)
        configure = button("转写设置")
        configure.clicked.connect(controller.open_settings)
        heading.addWidget(configure)
        settings.addLayout(heading)
        self.capability_rows = [label(wrap=True) for _ in range(3)]
        for row in self.capability_rows:
            settings.addWidget(row)
        self.learned_methods = label(wrap=True)
        settings.addWidget(self.learned_methods)
        toggles = QHBoxLayout()
        self.auto_study = Toggle("自主学歌词和字幕")
        self.auto_study.setToolTip("只从已允许的自主选歌和网站探索里挑短句。查歌词时向 QQ 音乐发送歌曲编号。")
        self.auto_study.clicked.connect(lambda on: self.study.configure(automatic=on))
        self.translate = Toggle("允许 DeepSeek 理解公开短句（每天 3 次）")
        self.translate.setToolTip("每天最多 3 次，每次只发一句公开歌词或字幕和语种。可以随时关闭。")
        self.translate.clicked.connect(lambda on: self.study.configure(cloud=on))
        toggles.addWidget(self.auto_study)
        toggles.addWidget(self.translate)
        toggles.addStretch()
        self.study_count = label("", "muted")
        toggles.addWidget(self.study_count)
        settings.addLayout(toggles)
        layout.addWidget(access)

    def refresh(self, rows, status, *, ffmpeg, can_install, installing, transcription, connected, methods,
                selected=None):
        current = self._current()
        target = selected or (current[0] if current else None)
        self.rows = rows
        self.can_install, self.installing = can_install, installing
        cards = [(key, details["purpose"], details["status"]) for key, _, details in rows]
        self.items.blockSignals(True)
        if cards != self._cards:
            self._cards = cards
            self.items.clear()
            for key, purpose, state in cards:
                origin = {"chat": "聊天", "study": "短句学习", "decoder": "听歌"}.get(key[0], "探索")
                add_card(self.items, purpose, f"{origin} · {state}")
        self.items.setCurrentRow(next((i for i, row in enumerate(rows) if row[0] == target), 0 if rows else -1))
        self.items.blockSignals(False)
        self._show_item(self.items.currentRow())
        self.status.setText(status)
        self.status.setVisible(bool(status))
        labels = (
            (INSTALL_FFMPEG, "已就绪" if ffmpeg else "安装需确认"),
            (PUBLIC_TRANSCRIPTION, "已授权" if transcription else "可在设置里授权"),
            (PUBLIC_SOURCES, "她可以自己用" if connected else "等待 Agent 连接"),
        )
        for line, (ability, state) in zip(self.capability_rows, labels):
            line.setText(f"{'一二三'[ability.level - 1]}级 · {ability.name} · {state}")
            line.setToolTip(ability.scope)
        self.learned_methods.setText("\n".join(
            f"三级 · {method_description(row['steps'])} · 成功 {row['uses']} 次" for row in methods))
        self.learned_methods.setVisible(bool(methods))
        self.auto_study.setChecked(self.study.automatic)
        self.translate.setChecked(self.study.cloud)
        counts = self.study.book.summary()
        self.study_count.setText(f"已理解 {counts['successes']} 条  ·  复用 {counts['reused']} 次")

    def _current(self):
        index = self.items.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def _show_item(self, index):
        item = self.rows[index] if 0 <= index < len(self.rows) else None
        details = item[2] if item else {}
        state = item[1] if item else ""
        self.title.setText(details.get("purpose", "还没有能力事项"))
        self.blocker.setText(details.get("blocker", ""))
        self.blocker.setVisible(bool(details.get("blocker")))
        self.next_step.setText(details.get("next_step", "她在聊天或探索中遇到的能力缺口会出现在这里。"))
        notes = self.controller.help_notes(*item[0]) if item else []
        self.notes.setText("\n".join(notes))
        self.notes_title.setVisible(bool(notes))
        self.notes.setVisible(bool(notes))
        self.chat.setVisible(bool(item))
        install = state in {"install", "waiting"}
        action = ("允许安装 FFmpeg" if self.can_install else "查看安装说明") if install else {
            "permission": "去转写设置", "connection": "连接 Agent", "failed": "再试一次", "paused": "接着做",
        }.get(state, "")
        study = bool(item and item[0][0] == "study")
        if study:
            action = {"permission": "仅这句发给 DeepSeek", "connection": "连接 Agent", "failed": "再试一次",
                      "paused": "接着做"}.get(state, "")
            self.chat.setVisible(bool(self.study.book.get(item[0][1])["line"]))
        self.chat.setText(("纠正这句" if state == "done" else "我来教她") if study else "跟她聊这件事")
        if item and item[0][0] == "decoder":
            self.chat.hide()
            if state == "validate":
                action = "静音挑歌试试"
        self.action.setText(action)
        self.action.setVisible(bool(action))
        self.action.setEnabled(not install or not self.installing)
        self.skip.setVisible(install or (study and state not in ("paused", "done")))
        self.skip.setText("先放下" if study else "这次先放下")
        self.skip.setEnabled(study or not self.installing)

    def _chat(self):
        if item := self._current():
            self.controller.chat_about_capability(*item[0])

    def _act(self):
        if item := self._current():
            self.controller.choose_capability_action(*item[0], install=True)

    def _skip(self):
        if item := self._current():
            self.controller.choose_capability_action(*item[0], install=False)
