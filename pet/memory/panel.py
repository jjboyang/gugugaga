"""Local recall controls, never read by the model or the desktop automation layer."""
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QMessageBox, QVBoxLayout

from pet.explore.exploration import video_page
from pet.explore.exploration_ui import ConnectorPicker, Toggle, add_card, button, card_list, label
from pet.memory.recall import describe, moment
from pet.memory.store import EVIDENCE, LABELS


class MemoryPage:
    def __init__(self, page, archive, changed=None):
        self.changed = changed
        self.archive = archive
        self.page = page
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        row = QHBoxLayout()
        self.filter = ConnectorPicker()
        for key, title in (("", "全部经历"), ("important", "重要回忆"), *LABELS.items()):
            self.filter.addItem(title, key)
        row.addWidget(self.filter)
        self.query = QLineEdit()
        self.query.setMaxLength(100)
        self.query.setPlaceholderText("搜歌名、作品或印象，比如海边的夕阳")
        row.addWidget(self.query, 1)
        find = button("找找", "primary")
        row.addWidget(find)
        layout.addLayout(row)
        self.list = card_list("长期记忆")
        layout.addWidget(self.list, 1)
        self.detail = label("", "reaction", wrap=True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        self.enabled = Toggle("偶尔想起往事来分享")
        self.enabled.setChecked(archive.enabled())
        self.enabled.toggled.connect(archive.enable)
        actions.addWidget(self.enabled)
        actions.addStretch()
        self.position = 0
        self.next_note = button("")
        self.next_note.setAccessibleName("查看同一视频的下一条记忆")
        self.next_note.setToolTip("切换同一天的记录。记牢和忘记只针对当前这一条。")
        self.next_note.hide()
        self.next_note.clicked.connect(self._next_note)
        actions.addWidget(self.next_note)
        self.pin = button("记牢这条")
        self.pin.clicked.connect(self.toggle_pin)
        actions.addWidget(self.pin)
        self.remove = button("忘记这条", "remove")
        self.remove.clicked.connect(self.forget)
        actions.addWidget(self.remove)
        layout.addLayout(actions)
        self.list.currentRowChanged.connect(self._select)
        self.query.returnPressed.connect(self.refresh)
        self.query.textChanged.connect(self._reset)
        self.filter.currentIndexChanged.connect(self.refresh)
        find.clicked.connect(self.refresh)

    def _reset(self, text):
        if not text:
            self.refresh()

    def refresh(self, *_, keep=None):
        kind = self.filter.currentData()
        text = self.query.text().strip()
        if kind == "important":
            rows = self.archive.important(30)
            if text:
                refs = {r["ref"] for r in self.archive.search(text, limit=80)}
                rows = [r for r in rows if r["ref"] in refs]
        else:
            rows = self.archive.search(text, kind=kind, limit=60)
        # Group only matching results. Keep each source note and its controls intact.
        groups = {}
        for row in rows:
            video = video_page(row["source"]) if row["kind"] == "outing" else None
            key = (moment(row), video[1]) if video and row["stamp"] else row["ref"]
            groups.setdefault(key, []).append(row)
        self.list.clear()
        selected = position = 0
        for index, group in enumerate(groups.values()):
            row = group[0]
            refs = [r["ref"] for r in group]
            if keep in refs:
                selected, position = index, refs.index(keep)
            title = ("★  " if any(r["pinned"] for r in group) else "") + (row["title"] or row["detail"])[:80]
            subtitle = f'{moment(row)}  ·  {LABELS[row["kind"]]}'
            if len(group) > 1:
                subtitle += f"  ·  {len(group)} 条记忆"
            if row["recalled"]:
                subtitle += "  ·  重温过"
            add_card(self.list, title, subtitle, value=refs)
        if rows:
            self.list.setCurrentRow(selected)
        self.position = position
        self.show()

    def _refs(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else []

    def _select(self, *_):
        self.position = 0
        self.show()

    def _next_note(self):
        if refs := self._refs():
            self.position = (self.position + 1) % len(refs)
            self.show()

    def selected(self):
        refs = self._refs()
        return self.archive.get(refs[self.position]) if refs else None

    def show(self, *_):
        row = self.selected()
        count = len(self._refs())
        self.next_note.setVisible(count > 1)
        if count > 1:
            self.next_note.setText(f"{self.position + 1}/{count}  下一条")
        self.pin.setEnabled(bool(row))
        self.remove.setEnabled(bool(row))
        self.pin.setText("取消记牢" if row and row["pinned"] else "记牢这条")
        detail = describe(row) if row else "这里还没有匹配的回忆。"
        if row and count > 1:
            when = datetime.fromtimestamp(row["stamp"]).strftime("%H:%M")
            detail = f'{when}  ·  {EVIDENCE[row["evidence"]]}　{row["detail"]}'
        if row and row["kind"] == "chat" and self.archive.db.execute(
                "SELECT 1 FROM memory_preferences WHERE ref=? AND (until IS NOT NULL OR stance='past')",
                (row["ref"],)).fetchone():
            detail += "  ·  过去的喜好"
        self.detail.setText(detail[:130] + ("…" if len(detail) > 130 else ""))
        self.detail.setToolTip(detail)

    def toggle_pin(self):
        if row := self.selected():
            self.archive.pin(row["ref"], not row["pinned"])
            self.refresh(keep=row["ref"])

    def forget(self):
        row = self.selected()
        if row and QMessageBox.question(self.page, "忘记这条回忆？",
                "移除这条长期记忆和依赖它的愿望或练习。原聊天、日记、歌单、歌词和字幕学习记录仍保留。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.archive.forget(row["ref"])
            if self.changed:
                self.changed()
            self.refresh()
