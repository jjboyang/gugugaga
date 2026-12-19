"""Review goals, inspect practice and manage gradual changes to everyday behavior."""
from datetime import datetime
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QScrollArea, QVBoxLayout

from pet.explore.exploration_ui import (ConnectorPicker, Toggle, add_card, button, card_list, header,
                                        label, surface, themed_layout)
from pet.growth.habits import habits
from pet.growth.practice import TEXT_OPS, compile_lesson, method
from pet.growth.wishes import STATES

VERDICTS = {"review": "等你点评", "pass": "通过", "fail": "再试试"}


class WishPanel(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window, Qt.Window)
        self.controller, self.book = controller, controller.diary.wishes
        self.setWindowTitle("鲸鲸的愿望与成长")
        layout = themed_layout(self, 820, 710, minimum_width=660)
        self.summary = label("", "reaction")
        banner, self.caption = header("愿望与成长", "thinking", metric=self.summary,
                                       subtitle="我想试试自己喜欢的事，隔天换道题再练一次。")
        layout.addWidget(banner)
        controls = QHBoxLayout()
        self.automatic = Toggle("自己找方法、做练习")
        self.adapt = Toggle("让经历影响日常")
        self.automatic.clicked.connect(self.change_automatic)
        self.adapt.clicked.connect(self.change_adapt)
        controls.addWidget(self.automatic)
        controls.addWidget(self.adapt)
        controls.addStretch()
        self.reset = button("从现在重新观察")
        self.reset.setToolTip("从现在开始重新积累日常倾向，保留记忆和练习。")
        self.reset.clicked.connect(self.reset_habits)
        controls.addWidget(self.reset)
        layout.addLayout(controls)
        body = QHBoxLayout()
        left = surface()
        left.setMinimumWidth(188)
        left.setMaximumWidth(250)
        side = QVBoxLayout(left)
        side.setContentsMargins(13, 14, 13, 14)
        side.addWidget(label("愿望清单", "section"))
        self.list = card_list("愿望清单")
        self.list.currentRowChanged.connect(self.show_wish)
        side.addWidget(self.list, 1)
        self.name = QLineEdit()
        self.name.setPlaceholderText("比如双色渐变图案")
        self.name.setMaxLength(24)
        self.name.returnPressed.connect(self.add)
        side.addWidget(self.name)
        self.suggest = button("记个新愿望")
        self.suggest.clicked.connect(self.add)
        side.addWidget(self.suggest)
        side.addWidget(label("请只填公开的技能名，之后可能用它搜索教程。", "muted", wrap=True))
        body.addWidget(left, 1)
        right = surface()
        main = QVBoxLayout(right)
        main.setContentsMargins(16, 14, 16, 14)
        self.title = label("", "noteTitle", wrap=True)
        main.addWidget(self.title)
        self.info = label("", "reaction", wrap=True)
        main.addWidget(self.info)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        main.addWidget(self.scroll, 1)
        actions = QHBoxLayout()
        self.pause = button("先放下")
        self.pause.clicked.connect(self.toggle_pause)
        actions.addWidget(self.pause)
        actions.addStretch()
        self.action = button("", "primary")
        self.action.clicked.connect(self.advance)
        actions.addWidget(self.action)
        main.addLayout(actions)
        body.addWidget(right, 3)
        layout.addLayout(body, 1)
        self.notice = label("", "muted", wrap=True)
        layout.addWidget(self.notice)
        recent = surface("followup")
        foot = QVBoxLayout(recent)
        foot.addWidget(label("我最近的变化", "section"))
        self.changes = label("", wrap=True)
        foot.addWidget(self.changes)
        layout.addWidget(recent)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)

    def selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def refresh(self, ident=None):
        ident = ident or self.selected()
        self.automatic.setChecked(self.book.automatic)
        self.adapt.setChecked(bool(self.book.options()["adapt"]))
        self.reset.setEnabled(self.adapt.isChecked())
        rows = self.book.rows()
        self.summary.setText(f'{sum(w["state"] == "mastered" for w in rows)} 项已验证')
        self.list.blockSignals(True)
        self.list.clear()
        index = 0
        for i, row in enumerate(rows):
            state = "paused" if row["paused"] else row["state"]
            date = datetime.fromtimestamp(row["created"]).strftime("%m 月 %d 日")
            add_card(self.list, row["name"], f"{STATES[state]}  ·  {date}", value=row["id"])
            if row["id"] == ident:
                index = i
        self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        reasons = habits(self.book).reasons
        self.changes.setText(("\n".join(reasons) or "等不同日子里有了相似的经历，我再告诉你。")
                             if self.adapt.isChecked() else "日常安排暂时不参考这些变化。")
        self.show_wish()

    def show_wish(self):
        wish = self.book.get(self.selected())
        self.pause.setVisible(bool(wish))
        self.action.hide()
        item = surface()
        self.scroll.setWidget(item)
        page = QVBoxLayout(item)
        page.setContentsMargins(14, 14, 14, 14)
        page.setSpacing(9)
        if not self.book.automatic:
            note = "自主学习已关闭。仍可手动找教程、练习和点评。"
        elif not self.controller.life or not self.controller.life.settings.enabled:
            note = "开启「自己安排日常」后，鲸鲸才会自动找教程、做练习。"
        elif not self.controller.diary.settings().automatic:
            note = "自动探索已关闭。你可以手动找教程，已有的方法仍能在本机练习。"
        else:
            note = "自动找教程每天最多两轮，计入探索额度。自动练习每天最多三次。"
        self.notice.setText(note)
        if not wish:
            self.title.setText("还在找感兴趣的事")
            self.info.setText("等我有了想试的事，就把它记在这里。")
            page.addWidget(label("比如隔几天又喜欢上了晚霞的颜色，我可能会想学画渐变。"
                                 "你也可以在左边给我一个点子。", wrap=True))
            page.addStretch()
            return
        state = wish["state"]
        self.title.setText(wish["name"])
        self.info.setText("暂时放下了，进度还在。" if wish["paused"] else wish["detail"] or "我准备去找个入门教程。")
        self.pause.setText("继续" if wish["paused"] else "先放下")
        page.addWidget(label(wish["reason"], wrap=True))
        for row in self.book.origins(wish["id"]):
            page.addWidget(label("从这里想到的  ·  " + row["title"], "muted", wrap=True))
        self.work = self.book.trials(wish["id"])
        if self.work:
            self.picker = ConnectorPicker()
            for number, trial in enumerate(self.work):
                self.picker.addItem(f'第 {len(self.work)-number} 次练习  ·  {trial["day"]}  ·  {VERDICTS[trial["verdict"]]}')
            page.addWidget(self.picker)
            self.result = surface("bubble")
            artwork = QHBoxLayout(self.result)
            result = QVBoxLayout()
            self.exercise = label("", "section", wrap=True)
            self.picture = label()
            self.picture.setAlignment(Qt.AlignCenter)
            self.output = label("", "reaction", wrap=True)
            self.output.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.check = label("", "muted", wrap=True)
            artwork.addWidget(self.picture)
            artwork.addLayout(result, 1)
            for widget in (self.exercise, self.output, self.check):
                result.addWidget(widget)
            feedback = QHBoxLayout()
            self.redo = button("再改改")
            self.like = button("这次不错", "primary")
            self.redo.clicked.connect(lambda: self.rate(False))
            self.like.clicked.connect(lambda: self.rate(True))
            feedback.addStretch()
            feedback.addWidget(self.redo)
            feedback.addWidget(self.like)
            result.addLayout(feedback)
            page.addWidget(self.result)
            self.picker.currentIndexChanged.connect(self.show_trial)
        self.method = label("", "section", wrap=True)
        self.evidence = label("", "muted", wrap=True)
        self.evidence.setTextInteractionFlags(Qt.TextSelectableByMouse)
        page.addWidget(self.method)
        page.addWidget(self.evidence)
        if self.work:
            self.show_trial(0)
        if not self.work or state == "ready":
            self.show_lesson(wish["lesson"])
        searches = self.book.searches(wish["id"])
        if searches:
            page.addWidget(label("最近找过的方法", "section"))
            for row in searches:
                page.addWidget(label(f'{row["day"]}  ·  {row["note"] or "正在找…"}', "muted", wrap=True))
        page.addStretch()
        if wish["paused"] or state == "review":
            return
        if self.searching():
            title = "停止搜索"
        elif state == "blocked":
            title = "重新找方法"
        elif self.book.can_search(wish):
            title = "找一次教程"
        elif state == "revisit" and time.time() < wish["due"]:
            title = "明天再练"
        elif state == "mastered" and self.book.written(wish):
            return
        else:
            title = "换个例子" if state == "mastered" else "练一次"
        self.action.setText(title)
        self.action.setEnabled(title != "明天再练")
        self.action.show()

    def show_lesson(self, ident):
        lesson = self.book.lesson(ident)
        if lesson:
            wish = self.book.get(lesson["wish"])
            steps = compile_lesson(wish["name"], lesson["passage"])
            self.method.setText("练习方法  ·  " + method(steps))
            self.evidence.setText(f'《{lesson["title"]}》\n{lesson["passage"]}\n{lesson["source"].removeprefix("//")}')
            if wish["state"] == "mastered" and not wish["paused"] and steps and set(steps) <= TEXT_OPS:
                self.notice.setText(f'可以在聊天里试试说「用{wish["name"]}处理“春风春雨”」。')

    def show_trial(self, index):
        if index < 0:
            return
        trial = self.work[index]
        wish = self.book.get(trial["wish"])
        if not wish:
            return self.refresh()
        self.exercise.setText(trial["exercise"])
        self.output.setText(trial["output"])
        self.check.setText({"like": "你觉得这次不错。", "redo": "你希望我再改一改。"}.get(trial["feedback"],
                           trial["check_note"]))
        self.picture.setVisible(bool(trial["picture"]))
        if trial["picture"]:
            image = QPixmap()
            image.loadFromData(trial["picture"], "PNG")
            self.picture.setPixmap(image.scaled(128, 128, Qt.KeepAspectRatio))
        enabled = (not index and not wish["paused"] and not trial["feedback"] and trial["verdict"] != "fail"
                   and wish["state"] in ("review", "revisit", "mastered"))
        self.redo.setVisible(enabled)
        self.like.setVisible(enabled)
        self.show_lesson(trial["lesson"])

    def add(self):
        ident = self.book.suggest(self.name.text(), time.time())
        if ident:
            self.name.clear()
            self.refresh(ident)
        else:
            self.notice.setText("请填 2 到 24 字的公开技能名，避开网址、个人信息和操作指令。")

    def searching(self):
        outing = self.controller.outing
        return outing and outing.activity.wish_id == self.selected()

    def advance(self):
        wish = self.book.get(self.selected())
        if not wish or wish["paused"]:
            return self.refresh()
        if self.searching():
            self.controller.stop_exploring()
            return self.refresh()
        if wish["state"] == "blocked":
            self.book.retry(wish["id"])
            wish = self.book.get(wish["id"])
        if self.book.can_search(wish):
            if self.controller.outing:
                self.notice.setText("正在逛别的内容，等这轮结束再试。")
                return
            self.controller.start_exploring(wish_id=wish["id"])
            self.refresh()
            self.notice.setText(self.controller.status or "正在找方法…")
        else:
            trial = self.book.run(wish["id"], time.time())
            self.refresh()
            if not trial:
                self.notice.setText("这轮没有新题了，先看看以前的作品吧。")

    def toggle_pause(self):
        if wish := self.book.get(self.selected()):
            self.book.pause(wish["id"], not wish["paused"])
            if self.searching():
                self.controller.stop_exploring()
        self.refresh()

    def rate(self, passed):
        if self.book.evaluate(self.work[0]["id"], passed) and passed:
            self.controller.rig.show_pride()
        self.refresh()

    def change_automatic(self, enabled):
        self.book.configure(automatic=enabled)
        outing = self.controller.outing
        if not enabled and outing and outing.automatic and outing.activity.wish_id:
            self.controller.stop_exploring()
        self.refresh()

    def change_adapt(self, enabled):
        self.book.configure(adapt=enabled)
        self.refresh()

    def reset_habits(self):
        self.book.configure(reset=time.time())
        self.refresh()
