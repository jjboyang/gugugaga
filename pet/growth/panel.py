"""Review goals, inspect practice and manage gradual changes to everyday behavior."""
from datetime import datetime
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTextEdit, QPushButton, QScrollArea, QVBoxLayout

from pet.explore.exploration_ui import (ConnectorPicker, Toggle, add_card, button, card_list, header,
                                        label, surface, themed_layout)
from pet.growth.aspirations import ACTIVE, KINDS, MAX_LENGTH, describe, guess_kind
from pet.growth.habits import habits
from pet.growth.practice import TEXT_OPS, compile_lesson, method
from pet.growth.wishes import STATES
from pet.motion.expressions import practice_result, scene

VERDICTS = {"review": "等你点评", "pass": "通过", "fail": "再试试"}


class WishInput(QTextEdit):
    def __init__(self, submit):
        super().__init__()
        self.submit = submit
        self.setAcceptRichText(False)
        self.setAccessibleName("新愿望")
        self.setTabChangesFocus(True)
        self.setFixedHeight(67)
        self.setStyleSheet("""
            QTextEdit { padding: 4px 6px; background: #fcfdff; border: 1px solid #cddaf0;
                        border-radius: 9px; color: #203356; selection-background-color: #dceaff; }
            QTextEdit:focus { border-color: #5d85c4; }
        """)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers():
            self.submit()
            return
        super().keyPressEvent(event)


class WishPanel(QDialog):
    def __init__(self, controller):
        super().__init__(controller.window, Qt.Window)
        self.controller, self.book = controller, controller.diary.wishes
        self.setWindowTitle("鲸鲸的愿望与成长")
        layout = themed_layout(self, 860, 738, minimum_width=680)
        self.summary = label("", "reaction")
        banner, self.caption = header("愿望与成长", "thinking", metric=self.summary,
                                       subtitle="有些事想学会，有些事想慢慢长大了再懂。")
        layout.addWidget(banner)
        controls = QHBoxLayout()
        self.automatic = Toggle("自主许愿、回想和练习")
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
        left.setMinimumWidth(223)
        left.setMaximumWidth(268)
        side = QVBoxLayout(left)
        side.setContentsMargins(13, 14, 13, 14)
        side.addWidget(label("愿望清单", "section"))
        self.list = card_list("愿望清单")
        self.list.currentRowChanged.connect(self.show_wish)
        side.addWidget(self.list, 1)
        self.category = ConnectorPicker()
        self.category.setAccessibleName("愿望类型")
        self.category.addItem("自动识别类型", "auto")
        for key, title in KINDS.items():
            self.category.addItem(title + (" · 公开技能名" if key == "skill" else " · 仅本机"), key)
        side.addWidget(self.category)
        self.name = WishInput(self.add)
        side.addWidget(self.name)
        self.hint = label("", "muted", wrap=True)
        side.addWidget(self.hint)
        self.suggest = button("记个新愿望")
        self.suggest.clicked.connect(self.add)
        side.addWidget(self.suggest)
        self.category.currentIndexChanged.connect(self.input_hint)
        self.name.textChanged.connect(self.input_hint)
        self.input_hint()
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
        active = sum(w["state"] in ACTIVE and not w["paused"] for w in rows)
        verified = sum(w["state"] == "mastered" for w in rows)
        self.summary.setText(f"{active} 个心愿在尝试  ·  {verified} 项技能已验证")
        self.list.blockSignals(True)
        self.list.clear()
        index = 0
        for i, row in enumerate(rows):
            state = "paused" if row["paused"] else row["state"]
            date = datetime.fromtimestamp(row["created"]).strftime("%m 月 %d 日")
            add_card(self.list, row["name"], f'{KINDS[row["kind"]]}  ·  {STATES[state]}  ·  {date}', value=row["id"])
            if row["id"] == ident:
                index = i
        self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        reasons = habits(self.book).reasons
        self.changes.setText(("\n".join(reasons[-2:]) or "等不同日子里有了相似的经历，我再告诉你。")
                             if self.adapt.isChecked() else "日常安排暂时不参考这些变化。")
        self.changes.setToolTip("\n".join(reasons))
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
            note = "自主许愿和练习已关闭。仍可手动回想、找教程、练习和点评。"
        elif not self.controller.life or not self.controller.life.settings.enabled:
            note = "开启「自己安排日常」后，鲸鲸才会自动找教程、做练习。"
        elif not self.controller.diary.settings().automatic:
            note = "自动探索已关闭。你可以手动找教程，已有的方法仍能在本机练习。"
        else:
            note = "自动找教程每天最多两轮，计入探索额度。自动练习每天最多三次。"
        self.notice.setText(note)
        if not wish:
            self.caption.setText("想学的本领，好奇的事，还有想成为的样子。")
            self.title.setText("等我许下第一个愿望")
            self.info.setText("你也可以写下一句话，让我想一想。")
            for title, example in (("认知", "为什么人会怀念过去？"), ("性格", "希望你有自己的主见"),
                                   ("情感", "爸爸累的时候，想陪他坐一会儿"), ("技能", "双色渐变图案")):
                page.addWidget(label(f"{title}   ·   {example}", wrap=True))
            page.addStretch()
            return
        state = wish["state"]
        long_name = len(wish["name"]) > 32
        self.title.setText(wish["name"][:30] + "…" if long_name else wish["name"])
        if long_name:
            original = label(wish["name"], wrap=True)
            original.setTextInteractionFlags(Qt.TextSelectableByMouse)
            page.addWidget(original)
        self.info.setText("暂时放下了，进度还在。" if wish["paused"] else wish["detail"] or "我准备去找个入门教程。")
        self.pause.setText("继续" if wish["paused"] else "先放下")
        origins = self.book.origins(wish["id"])
        by = "鲸鲸自己许的愿" if origins else "你给鲸鲸的想法"
        self.caption.setText(f'{by}  ·  {KINDS[wish["kind"]]}  ·  '
                             + datetime.fromtimestamp(wish["created"]).strftime("%Y 年 %m 月 %d 日"))
        if wish["kind"] != "skill":
            self.show_personal(wish, page, origins)
            return
        page.addWidget(label(wish["reason"], wrap=True))
        for row in origins:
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

    def show_personal(self, wish, page, origins):
        book = self.book.personal
        if not self.book.automatic:
            note = "自动回想已关，仍可以手动回想。"
        elif not self.controller.life or not self.controller.life.settings.enabled:
            note = "开启「自己安排日常」后，我会在空闲时回想。"
        else:
            note = "空闲时我会自己回想，一天只记一件相关的事。"
        self.notice.setText("这条愿望仅保存在本机，不会用来搜教程。" + note)
        if origins:
            page.addWidget(label("为什么许这个愿", "section"))
            page.addWidget(label(wish["reason"], wrap=True))
            for event in origins:
                date = datetime.fromtimestamp(event["stamp"]).strftime("%m 月 %d 日")
                name = event["title"] or "我们的一次聊天"
                page.addWidget(label(f"{date}  ·  {name}", "muted", wrap=True))
        if wish["state"] in ACTIVE:
            card = surface("bubble")
            inner = QVBoxLayout(card)
            inner.addWidget(label("我想这样试试", "section"))
            inner.addWidget(label(book.plan_text(wish), wrap=True))
            page.addWidget(card)
            events = book.moments(wish["id"])
            page.addWidget(label("和这个愿望有关的经历", "section"))
            if not events:
                page.addWidget(label("等遇到相关的事，我会把它记在这里。", "muted", wrap=True))
            for index, event in enumerate(events):
                note = {"like": "  ·  你鼓励了我", "change": "  ·  你建议换个做法"}.get(event["feedback"], "")
                page.addWidget(label(event["day"] + note, "muted"))
                page.addWidget(label(describe(event), wrap=True))
                if event["kind"] in ("outing", "skill"):
                    page.addWidget(label(event["detail"][:100], "muted", wrap=True))
                if not index and not wish["paused"] and not event["feedback"]:
                    controls = QHBoxLayout()
                    self.another, self.encourage = button("换个做法"), button("继续加油")
                    self.another.clicked.connect(lambda _, ref=event["ref"]: self.respond(ref, False))
                    self.encourage.clicked.connect(lambda _, ref=event["ref"]: self.respond(ref, True))
                    controls.addWidget(self.another)
                    controls.addWidget(self.encourage)
                    controls.addStretch()
                    page.addLayout(controls)
        elif wish["state"] == "thinking":
            page.addWidget(label("我会想想这是不是自己愿意做的事。也许换个做法，也许等一等。", wrap=True))
        else:
            page.addWidget(label("可以换个说法，再给我一个新的想法。原来的愿望会留在这里。", wrap=True))
        page.addStretch()
        if not wish["paused"]:
            self.action.setText({"thinking": "想一想", "deferred": "换个说法"}.get(wish["state"], "回想一下"))
            self.action.setEnabled(True)
            self.action.show()

    def respond(self, ref, liked):
        if self.book.personal.feedback(self.selected(), ref, liked):
            if liked:
                self.controller.rig.show_pride()
            else:
                scene(self.controller.rig, 'puzzled')
        self.refresh()

    def input_kind(self):
        choice = self.category.currentData()
        return guess_kind(self.name.toPlainText()) if choice == "auto" else choice

    def input_hint(self):
        text = self.name.toPlainText().strip()
        kind = self.input_kind()
        self.name.setPlaceholderText({"auto": "希望你慢慢有自己的主见", "skill": "比如双色渐变图案",
                                      "character": "我想变得更勇敢", "mind": "人为什么会怀念过去？",
                                      "feeling": "想在爸爸累的时候陪陪他"}[self.category.currentData()])
        if kind == "skill":
            hint = f"公开技能  ·  {len(text)}/24 字，可能联网搜索教程"
        else:
            title = KINDS[kind] if text or self.category.currentData() != "auto" else "心愿"
            hint = f"{title}  ·  仅本机  ·  {len(text)}/{MAX_LENGTH} 字"
        self.hint.setText(hint)
        self.suggest.setText("记录公开技能" if kind == "skill" else "记个新愿望")

    def add(self):
        kind = self.input_kind()
        ident = self.book.suggest(self.name.toPlainText(), time.time(), kind)
        if ident:
            self.name.clear()
            self.category.setCurrentIndex(0)
            self.refresh(ident)
        elif kind == "skill":
            self.notice.setText("请填 2 到 24 字的公开技能名，避开网址、个人信息和操作指令。")
        else:
            self.notice.setText(f"请写下 2 到 {MAX_LENGTH} 字的愿望，至少包含两个文字或数字。")

    def searching(self):
        outing = self.controller.outing
        return outing and outing.activity.wish_id == self.selected()

    def advance(self):
        wish = self.book.get(self.selected())
        if not wish or wish["paused"]:
            return self.refresh()
        if wish["kind"] != "skill":
            if wish["state"] == "deferred":
                if self.name.toPlainText().strip():
                    self.notice.setText("左边还有没记下的想法，先写完它吧。")
                    return
                self.category.setCurrentIndex(self.category.findData(wish["kind"]))
                self.name.setPlainText(wish["name"])
                self.name.setFocus()
                self.name.selectAll()
                return
            changed = self.book.personal.consider(wish["id"], time.time())
            self.refresh()
            if not changed:
                self.notice.setText("还没有新的相关经历，等真的遇到了再记吧。")
            return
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
            practice_result(self.controller.rig, self.book, trial)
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
        if self.book.evaluate(self.work[0]["id"], passed):
            if passed:
                self.controller.rig.show_pride()
            else:
                scene(self.controller.rig, 'defiant')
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
