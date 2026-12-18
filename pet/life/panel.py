"""The pet's current activity, local listening shelves and revocable permissions."""
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QStackedWidget, QVBoxLayout

from pet.explore.exploration_ui import (ConnectorPicker, Toggle, add_card, button, card_list, header,
                                        label, surface, themed_layout)
from pet.life.listening import Song


MODES = {
    "background": ("后台活动", "只在独立浏览器和静音试听里活动，不操作桌面。"),
    "free": ("自由活动", "电脑闲置 5 分钟后才使用桌面。你一动键鼠，我就让开。"),
    "together": ("一起玩", "你点「去逛逛」才展示浏览器，点「一起听」才播放。"),
}


class LifePanel(QDialog):
    def __init__(self, life):
        super().__init__(life.window, Qt.Window)
        self.life = life
        self.setWindowTitle("鲸鲸的日常")
        layout = themed_layout(self, 592, 596, minimum_width=514)
        self.stop = button("停止活动", "remove")
        self.stop.clicked.connect(lambda: life.stop())
        banner, self.caption = header("鲸鲸的日常", "reading", metric=self.stop)
        self.caption.show()
        layout.addWidget(banner)
        controls = QHBoxLayout()
        self.mode = ConnectorPicker()
        for key, (name, _) in MODES.items():
            self.mode.addItem(name, key)
        self.mode.setCurrentIndex(self.mode.findData(life.settings.mode))
        self.mode.currentIndexChanged.connect(lambda: life.change("mode", self.mode.currentData()))
        controls.addWidget(self.mode)
        self.hint = label("", "muted", wrap=True)
        controls.addWidget(self.hint, 1)
        layout.addLayout(controls)
        nav = QHBoxLayout()
        self.nav = []
        self.stack = QStackedWidget()
        for idx, name in enumerate(("今天在忙什么", "听歌小记", "活动权限", "长期记忆")):
            tab = button(name)
            tab.clicked.connect(lambda _, i=idx: self.select(i))
            nav.addWidget(tab)
            self.nav.append(tab)
            self.stack.addWidget(surface())
        layout.addLayout(nav)
        layout.addWidget(self.stack, 1)
        self.build_today()
        self.build_music()
        self.build_settings()
        self.memories = None
        if life.archive:
            from pet.memory.panel import MemoryPage
            self.memories = MemoryPage(self.stack.widget(3), life.archive, self.memory_changed)
        else:
            self.nav[3].setEnabled(False)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)
        self.select(0)
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self.refresh_status)

    def memory_changed(self):
        panel = self.life.explore.wish_panel
        if panel and panel.isVisible():
            panel.refresh()

    def build_today(self):
        page = QVBoxLayout(self.stack.widget(0))
        page.setContentsMargins(14, 14, 14, 14)
        page.addWidget(label("最近的日常", "section"))
        self.events = card_list("最近的日常")
        page.addWidget(self.events, 1)
        row = QHBoxLayout()
        self.explore = button("去逛逛")
        self.explore.clicked.connect(self.go)
        row.addWidget(self.explore)
        diary = button("探索日记")
        diary.clicked.connect(lambda: self.life.explore.open_panel())
        row.addWidget(diary)
        self.wishes = button("愿望与成长")
        self.wishes.setEnabled(bool(self.life.explore.diary))
        self.wishes.clicked.connect(self.life.explore.open_wishes)
        row.addWidget(self.wishes)
        row.addStretch()
        self.pick = button("让鲸鲸挑首歌", "primary")
        self.pick.clicked.connect(lambda: self.life.start())
        row.addWidget(self.pick)
        page.addLayout(row)

    def go(self):
        self.life.explore.start_exploring()
        self.life.status = self.life.explore.status or "去找点有意思的。"
        self.refresh_status()

    def build_music(self):
        page = QVBoxLayout(self.stack.widget(1))
        page.setContentsMargins(14, 14, 14, 14)
        row = QHBoxLayout()
        self.shelf = ConnectorPicker()
        self.shelf.addItems(["鲸鲸挑的", "一起听过", "全部试听", "反复回听"])
        self.shelf.currentIndexChanged.connect(self.refresh_songs)
        row.addWidget(self.shelf)
        row.addStretch()
        self.study = button("读歌词")
        self.study.clicked.connect(self.study_song)
        row.addWidget(self.study)
        self.skip = button("换一首")
        self.skip.clicked.connect(self.life.skip)
        row.addWidget(self.skip)
        history = button("你听过的歌")
        history.clicked.connect(self.life.music.open_panel)
        row.addWidget(history)
        page.addLayout(row)
        self.songs = card_list("本地歌单")
        self.songs.currentRowChanged.connect(self.show_note)
        page.addWidget(self.songs, 1)
        self.note = label("", "muted", wrap=True)
        page.addWidget(self.note)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setMaxLength(100)
        self.search.setPlaceholderText("歌名或歌手，发给 QQ 音乐搜索")
        self.search.returnPressed.connect(self.find)
        row.addWidget(self.search, 1)
        self.find_btn = button("静音试听")
        self.find_btn.clicked.connect(self.find)
        row.addWidget(self.find_btn)
        self.listen = button("一起听", "primary")
        self.listen.clicked.connect(self.play)
        row.addWidget(self.listen)
        page.addLayout(row)
        self.help = label("", "muted", wrap=True)
        page.addWidget(self.help)

    def find(self):
        if query := self.search.text().strip():
            self.shelf.setCurrentIndex(2)
            self.search.clear()
            self.life.start(query)

    def study_song(self):
        item = self.songs.currentItem()
        if item and self.life.explore.study:
            self.life.explore.study.from_song(item.data(Qt.UserRole), manual=True)

    def play(self):
        item = self.songs.currentItem()
        if item and (row := item.data(Qt.UserRole)):
            self.life.start(Song.from_row(row), together=True)

    def build_settings(self):
        page = QVBoxLayout(self.stack.widget(2))
        page.setContentsMargins(18, 12, 18, 12)
        self.toggles = {}
        for key, title, desc in (
            ("enabled", "自己安排日常", "关闭后恢复原来的探索节奏。网站范围和次数仍由探索设置控制。"),
            ("music", "自己去 QQ 音乐挑歌", "每天最多 6 轮，间隔至少半小时。沿用听歌记忆里的歌名分享设置。"),
            ("sound", "允许出声试听", "自由活动时可在你离开后播放。一起玩时只在你点「一起听」后播放。"),
            ("client", "允许操作 QQ 音乐客户端", "可打开、搜索、播放和暂停。客户端可能保留搜索与播放记录。"),
        ):
            toggle = Toggle(title)
            toggle.setChecked(getattr(self.life.settings, key))
            toggle.toggled.connect(lambda on, name=key: self.life.change(name, on))
            page.addWidget(toggle)
            page.addWidget(label(desc, "muted", wrap=True))
            self.toggles[key] = toggle
        page.addStretch()
        row = QHBoxLayout()
        for title, action in (("探索设置", self.life.explore.open_settings),
                              ("听歌记忆", self.life.music.open_panel)):
            btn = button(title)
            btn.clicked.connect(lambda _, fn=action: fn())
            row.addWidget(btn)
        page.addLayout(row)

    def select(self, idx):
        self.stack.setCurrentIndex(idx)
        for i, tab in enumerate(self.nav):
            tab.setProperty("role", "primary" if i == idx else "")
            tab.style().unpolish(tab)
            tab.style().polish(tab)
        self.refresh()

    def refresh_songs(self):
        index = self.shelf.currentIndex()
        current = self.songs.currentItem()
        selected = current.data(Qt.UserRole)["mid"] if current else ""
        if self.life.current:
            selected = self.life.current.song.mid
        self.songs.clear()
        chosen = 0
        for row in self.life.journal.songs():
            if ((index == 0 and not row["picked"]) or (index == 1 and not row["shared"])
                    or (index == 3 and row["picked"] < 2)):
                continue
            times = (f"一起听了 {row['shared']} 次" if index == 1 else f"试听 {row['listens']} 次"
                     if index == 2 else f"自己挑了 {row['picked']} 次")
            if row["mid"] == selected:
                chosen = self.songs.count()
            add_card(self.songs, row["title"], f"{row['artist']}  ·  {times}", value=dict(row))
        if self.songs.count():
            self.songs.setCurrentRow(chosen)
        self.show_note()

    def show_note(self):
        item = self.songs.currentItem()
        row = item.data(Qt.UserRole) if item else None
        task = self.life.explore.study.book.song(row["mid"]) if row and self.life.explore.study else None
        self.study.setText("学习记录" if task else "读歌词")
        self.study.setToolTip("用这首歌的编号向 QQ 音乐查找一小句公开外语歌词。")
        note = row["note"] if row else "还没有这类记录。可以搜一首歌试试。"
        if task and task["state"] == "done":
            note += f"\n我还学到一句{task['lang']}，大意是「{task['answer']}」。"
        self.note.setText(note)
        self.refresh_status()

    def refresh_status(self):
        life, s = self.life, self.life.settings
        outing = life.explore.outing
        self.caption.setText((life.explore.status if outing else life.status)[:110])
        self.hint.setText(MODES[s.mode][1])
        busy = life.busy or life.studying or bool(outing)
        if life.studying:
            self.caption.setText("正在查一句话，进度在能力清单里。")
        self.study.setEnabled(bool(life.explore.study and self.songs.currentItem()))
        self.stop.setEnabled(busy)
        self.skip.setEnabled(bool(life.current and not life.automatic and not life.next_song))
        for btn in (self.pick, self.explore, self.find_btn):
            btn.setEnabled(not busy)
        sound = s.sound and s.mode != "background"
        self.listen.setEnabled(bool(sound and not busy and self.songs.currentItem()))
        self.help.setText(("用 QQ 音乐客户端播放，约 18 秒后尝试暂停。" if s.client else "用桌宠播放公开片段。")
                          if sound else "一起听需要切换到「一起玩」并在活动权限中允许出声。")
        self.toggles["client"].setEnabled((s.sound and s.mode != "background") or s.client)

    def refresh(self):
        self.refresh_status()
        self.events.clear()
        for stamp, text in self.life.journal.log():
            item = datetime.fromtimestamp(stamp).strftime("%m月%d日  %H:%M")
            add_card(self.events, text, item)
        if not self.events.count():
            add_card(self.events, "还没有活动，先在这里陪你。", "可以让我挑首歌，或者一起去逛逛。")
        self.refresh_songs()
        if self.memories and self.stack.currentIndex() == 3:
            self.memories.refresh()

    def showEvent(self, event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)
