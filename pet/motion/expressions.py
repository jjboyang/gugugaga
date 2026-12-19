"""Finite, interruptible expressions for the default Dafeiyu player.

All time is supplied by the rig's existing paint clock. Nothing here changes
the phase, sends an invitation, or resets the idle-to-sleep timer on hover.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu

FPS = 48
DURATION = {
    "daze": 3.75, "peek": 3.25, "aloof": 2.5, "request": 3.5, "nuzzle": 2.5,
    "pout": 3.25, "proud": 2.75, "guilty": 2.75, "fidget": 4.0, "nod": 3.75,
    "sneeze": 2.5, "stash": 4.5,
}
DIRECTIONAL = {"peek", "aloof", "request", "nuzzle", "pout"}
IDLE_WEIGHTS = {"daze": 5, "peek": 6, "fidget": 5, "sneeze": 1, "stash": 2}
MENU = {
    "自己玩": {"发呆回神": "daze", "玩手指": "fidget", "打喷嚏": "sneeze", "小鸡啄米": "nod"},
    "想找你": {"偷偷看你": "peek", "假装没看你": "aloof", "求摸摸": "request", "开心蹭蹭": "nuzzle"},
    "小心思": {"鼓脸生闷气": "pout", "得意": "proud", "心虚": "guilty", "偷藏零食和护食": "stash"},
}


class Expressions:
    def __init__(self, rig):
        self.rig = rig
        self.window = rig.window
        self.menu = None
        self.reset()
        self.window.expressions_requested.connect(self.show_menu)
        self.window.interaction_started.connect(self.press)

    def reset(self):
        self.stop()
        self.pressed = None
        self.hover = self.cooldown = 0.0
        self.nodded = self.head_latched = False
        if self.menu:
            self.menu.close()

    def stop(self):
        self.name = ""
        self.age = 0.0
        self.from_age = None
        self.reactive = False
        self.side = 1
        self.hover = 0.0
        self.was_far = self.approached = False
        self.bubble = None

    def start(self, name, side=1, *, from_age=None, bubble=None):
        self.stop()
        self.name, self.side = name, side
        self.from_age, self.bubble = from_age, bubble
        # Exit on the front-facing idle cel, not a mid-turn left over from before the gesture.
        self.rig.clips.state = "expression"
        self.rig.clips.remaining = 0
        self.rig.idle_behavior.finish_action()
        if name in ("request", "nuzzle"):
            self.cooldown = 22.0

    def show_menu(self):
        if not self.rig.enabled:
            return
        menu = self.menu = QMenu(self.window)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.setStyleSheet("""
            QMenu {color: #FAFAFE; background: #242431; padding: 5px; border: 1px solid #48485B}
            QMenu::item {padding: 7px 22px 7px 14px; border-radius: 5px}
            QMenu::item:selected {background: #445682}
        """)
        for group, items in MENU.items():
            sub = menu.addMenu(group)
            for label, name in items.items():
                sub.addAction(label).triggered.connect(lambda _, key=name: self.play(key))
        menu.aboutToHide.connect(self._closed)
        menu.popup(QCursor.pos())

    def _closed(self):
        self.menu = None

    def play(self, name):
        rig = self.rig
        if not rig.enabled or name not in DURATION or self.window._dragging:
            return
        if (rig.work_mode or rig.pomodoro_mode != "idle" or rig._exploring
                or rig.engine.current_phase not in ("idle", "sleep")):
            self.window.say("等我忙完再试试呀", "whale")
            return
        rig.engine.notify_user_activity()
        rig.cancel_interaction()
        rig.notify_user_activity()
        rig._exploration_elapsed = None
        # In menu previews start with the hair bow on the same side as idle.
        side = -1 if name in ("request", "nuzzle", "pout") else 1
        self.start(name, side, bubble=self.window._speech_popup)

    def proud(self, bubble=None):
        rig = self.rig
        if (rig.enabled and rig.engine.current_phase == "idle" and not rig._exploring
                and not rig.work_mode and rig.pomodoro_mode == "idle"
                and not (rig.call or rig.face.kind or rig.social.kind or self.window._dragging)):
            rig.notify_user_activity()
            self.start("proud", bubble=bubble)

    def press(self):
        # Record before PetWindow resets the idle scheduler on mouse-down.
        self.pressed = (self.name, self.side, self.age) if self.name else None

    def touch(self, region, side, covered=False):
        previous, direction, age = self.pressed or ("", 1, 0)
        self.pressed = None
        if previous == "stash" and 1.05 <= age <= 3.62 and region != "head":
            self.start("guilty", from_age=age)
        elif covered:
            self.start("pout", side, bubble=self.window._speech_popup)
        elif region == "head":
            self.start("nuzzle", direction if previous == "request" else side,
                       from_age=age if previous == "request" else None)
        else:
            return False
        self.reactive = True
        return True

    def advance(self, dt, cursor, *, busy, quiet):
        rig = self.rig
        self.cooldown = max(0, self.cooldown - dt)
        remaining = rig.engine.sleep_in_ms
        if remaining < 0 or remaining > 4000:
            self.nodded = False
        if busy or rig._idle_blocked(allowed_speech=self.bubble, allow_mouse_hold=True):
            self.stop()
            return
        if self.window._left_down:
            self.hover = 0.0
            return
        point = self.window.mapFromGlobal(cursor)
        x, y = point.x() / self.window.width(), point.y() / self.window.height()
        near = (x-.5)**2 + (y-.48)**2 < .48**2
        side = -1 if x < .5 else 1
        if self.name:
            previous_age = self.age
            self.age += dt
            if self.name == "peek":
                self.was_far |= not near
                if self.was_far and near and .7 <= self.age < 2.64:
                    self.start("aloof", self.side, from_age=previous_age)
            elif self.name == "stash":
                if near and 1.42 < self.age < 2.15:
                    self.approached = True
                if self.approached and self.age < 2.22:
                    self.age = min(2.22, self.age + 1.5*dt)
            if self.age >= DURATION[self.name]:
                self.stop()
            return
        if not quiet or dt > .5:
            self.hover = 0
            return
        if 3450 <= remaining <= 3850 and rig.engine.idle_sleep_ms >= 8000 and not self.nodded:
            self.nodded = True
            self.start("nod")
            return
        on_head = .27 <= x <= .73 and .18 <= y < .48
        if not on_head:
            self.head_latched = False
        self.hover = self.hover + dt if on_head and not (self.cooldown or self.head_latched) else 0
        if self.hover >= .85:
            self.head_latched = True
            self.start("request", side)

    def frame(self):
        left = self.side < 0 and self.name in DIRECTIONAL
        return self.rig.clips.expression(self.name, self.age, left, self.from_age)
