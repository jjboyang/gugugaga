"""Finite, interruptible expressions for the default Dafeiyu player.

All time is supplied by the rig's existing paint clock. Nothing here changes
the phase, sends an invitation, or resets the idle-to-sleep timer on hover.
"""
from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu

from pet.motion.repertoire import CHEEK_ACTIONS, CHEEK_FPS, FPS, MENU, TAKES, cheek_route
from pet.motion.sleep_timeline import GESTURES, PREVIEW_EXTRA, preview_source

DURATION = {
    "daze": 3.75, "peek": 3.25, "aloof": 2.5, "request": 3.5, "nuzzle": 2.5,
    "pout": 3.25, "proud": 2.75, "guilty": 2.75, "fidget": 4.0, "nod": 3.75,
    "sneeze": 2.5, "stash": 4.5,
}
DURATION.update({name: take.duration for name, take in TAKES.items()})
DIRECTIONAL = {"peek", "aloof", "request", "nuzzle", "pout"} | {
    name for name, take in TAKES.items() if take.toward
}
# Boundaries between drawings, with the book, tablet or headphones in
# matching positions on both sides of the loop. End is exclusive. Once
# the task finishes the remaining drawings play through to the release.
_BROWSING_LOOPS = {'video': (9, 35), 'study': (9, 40), 'listen': (7, 42)}

IDLE_WEIGHTS = {
    "daze": 5, "peek": 6, "fidget": 5, "sneeze": 1, "stash": 2,
    "belly": 2, "scratch": 2, "bubbles": 2, "count": 2, "sway": 2, "mirror": 1,
    "tidy": 2, "offer": 1, "stuffed": 1, "giggle": 1, "happy": 2, "puzzled": 1, "recall": 1,
}
ASK_AFTER = 50.0
ASK_COOLDOWN = 180.0
STEP_SECONDS = 1.35


def scene(rig, name, bubble=None):
    """Deliver a short reaction to the active default player only."""
    player = getattr(rig, 'expressions', None)
    if player is not None:
        player.react(name, bubble)


def during(rig, name):
    player = getattr(rig, 'expressions', None)
    if player is not None and rig._exploring and player.browsing != name:
        player.browsing = name
        player.browsing_age = 0.


def discovery_expression(discovery):
    """Illustrate the recorded reaction without writing new judgements to memory."""
    if discovery.evidence_kind == 'metadata':
        return None
    if discovery.liked_detail:
        return 'favorite'
    text = discovery.reaction
    if any(word in text for word in ('有点无聊', '看困了', '看得犯困', '没什么意思')):
        return 'bored'
    if any(word in text for word in ('我不喜欢', '不太喜欢', '不合胃口')):
        return 'dislike'
    if any(word in text for word in ('无语了', '说不出话', '不知道说什么')):
        return 'speechless'
    if any(word in text for word in ('吓了我一跳', '太震惊', '惊呆了')):
        return 'shock'
    if discovery.video and (discovery.share_need or '太精彩' in text):
        return 'exciting'
    if discovery.followup_answer:
        return 'aha'
    return None


def practice_result(rig, book, trial):
    """Use the recorded verdict, distinguishing a passing trial from mastery."""
    if not trial or not getattr(rig, 'expressions', None):
        return
    outcome = book.practice_outcome(trial)
    if outcome:
        verdict, state = outcome
        if verdict == 'pass':
            scene(rig, 'mastered' if state == 'mastered' else 'aha')
        elif verdict == 'fail':
            scene(rig, 'failed')
        elif verdict == 'review':
            scene(rig, 'eager')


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
        self.nodded = self.head_latched = self.sleepy = False
        self.absence = self.ask_wait = self.meal_wait = 0.0
        self.after_drop = self.just_woke = False
        self.before_bed = 0
        self.browsing = ''
        self.browsing_age = 0.
        self.last_food = ''
        if self.menu:
            self.menu.close()

    def stop(self):
        self.name = ""
        self.age = 0.0
        self.cheek_frames = ()
        self.from_age = None
        self.reactive = False
        self.side = 1
        self.hover = 0.0
        self.was_far = self.approached = False
        self.bubble = None
        self.initiated = False
        self.sleep_preview = False
        self.finishing_browse = False
        self.origin = self.walk = None

    def start(self, name, side=1, *, from_age=None, bubble=None):
        self.stop()
        self.name, self.side = name, side
        if name in CHEEK_ACTIONS:
            take = TAKES[name]
            self.cheek_frames = tuple(take.sample(i / CHEEK_FPS, side < 0) for i in range(take.count))
        self.from_age, self.bubble = from_age, bubble
        # Exit on the front-facing idle cel, not a mid-turn left over from before the gesture.
        self.rig.clips.state = "expression"
        self.rig.clips.remaining = 0
        self.rig.idle_behavior.finish_action()
        if name in ("request", "nuzzle"):
            self.cooldown = 22.0

    def react(self, name, bubble=None):
        rig = self.rig
        if (rig.enabled and rig.engine.current_phase == 'idle' and not rig._exploring
                and not (self.window._dragging or self.window._left_down or rig.call or rig.face.kind
                         or rig.social.kind or rig._exploration_gesture or rig.idle_behavior.active)
                and not rig._idle_blocked(allowed_speech=bubble)
                and (not self.name or self.finishing_browse)):
            rig._exploration_elapsed = None
            self.start(name, bubble=bubble)

    def browsing_frame(self, dt):
        # Begin at pickup even when the task changes late in an outing. Keep
        # the book, headset or screen in hand until the task actually ends.
        take = TAKES[self.browsing]
        first, stop = _BROWSING_LOOPS[self.browsing]
        start, end = take.ends[first - 1] / FPS, take.ends[stop - 1] / FPS
        self.browsing_age += min(dt, .10)
        if self.browsing_age >= end:
            self.browsing_age = start + (self.browsing_age - end) % (end - start)
        return self.rig.clips.expression(self.browsing, self.browsing_age)

    def finish_browsing(self):
        name, self.browsing = self.browsing, ''
        rig = self.rig
        if (name and self.browsing_age and not self.name and not rig._exploring
                and rig.engine.current_phase == 'idle' and not rig.work_mode
                and rig.pomodoro_mode == 'idle' and rig.can_show_exploration()):
            rig._exploration_elapsed = None
            self.start(name)
            self.age = self.browsing_age
            self.finishing_browse = True
        self.browsing_age = 0.

    def _seek(self, cursor, side):
        self.start('request', side)
        self.initiated = True
        self.absence, self.ask_wait = 0., ASK_COOLDOWN
        # Stay on the current screen and leave room between the pointer and
        # the pet. A press or drag cancels the return trip at the visible spot.
        w = self.window
        gap = abs(cursor.x()-w.frameGeometry().center().x()) - .65*w.width()
        room = self.rig._walk_room()[int(side > 0)]
        distance = round(min(36, .23*w.width(), gap, room))
        if distance >= 8:
            self.origin = w.pos()
            self.walk = (self.origin, side*distance, 0., False)

    def _step(self, dt):
        start, distance, elapsed, returning = self.walk
        elapsed += dt
        u = min(1., elapsed/STEP_SECONDS)
        progress = u*u*(3-2*u)
        target = start + QPoint(round(distance*progress), 0)
        screen = self.window.screen()
        if screen is not None and screen.availableGeometry().contains(
                self.window.frameGeometry().translated(target-self.window.pos())):
            self.window.move(target)
        self.walk = (start, distance, elapsed, returning) if u < 1 else None
        if not self.walk and returning:
            self.stop()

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
        self.sleep_preview = name in GESTURES

    def proud(self, bubble=None):
        rig = self.rig
        if (rig.enabled and rig.engine.current_phase == "idle" and not rig._exploring
                and not rig.work_mode and rig.pomodoro_mode == "idle"
                and not (rig.call or rig.face.kind or rig.social.kind or self.window._dragging)):
            rig.notify_user_activity()
            self.start("proud", bubble=bubble)

    def press(self):
        # Record before PetWindow resets the idle scheduler on mouse-down.
        self.pressed = (self.name, self.side, self.age) if self.name and not self.walk else None
        self.just_woke = (self.rig.engine.current_phase == "sleep"
                          and self.rig.clips.state == "sleep" and self.rig.clips.age >= 4)
        self.absence = 0.

    def touch(self, region, side, covered=False):
        previous, direction, age = self.pressed or ("", 1, 0)
        self.pressed = None
        # PetWindow emits the body notification before the head notification.
        # A body reaction already selected on this release takes priority.
        if self.reactive and self.name in ('blush', 'joy', 'guilty') and region == 'head':
            return True
        if previous == "stash" and 1.05 <= age <= 3.62 and region != "head":
            self.start("guilty", from_age=age)
        elif covered:
            self.start("pout", side, bubble=self.window._speech_popup)
        elif self.just_woke:
            self.just_woke = False
            self.start("grumpy")
        elif previous == 'offer' and region != 'head':
            self.start('joy')
        elif previous == 'hug':
            self.start('blush')
        elif region == 'cheek':
            name = 'counter' if len(self.rig.face.cheek_times) == 2 else 'dodge'
            visible = self.rig.clips.key
            self.start(name, side)
            if name == 'counter' and previous == 'dodge' and visible and visible[0] == 'idle':
                # A quick second tap can land during the turn towards the
                # pointer. Finish that turn and keep the first tap's hand.
                approach = cheek_route('dodge', direction < 0, visible)
                first = TAKES['dodge'].sample(0, direction < 0)
                turn = tuple(key for key in approach if key[0] == 'idle')
                self.cheek_frames = turn + (first,) + cheek_route(name, side < 0, first)
            else:
                self.cheek_frames = cheek_route(name, side < 0, visible) or self.cheek_frames
        elif region == "head":
            self.start("nuzzle", direction if previous == "request" else side,
                       from_age=age if previous == "request" else None)
        else:
            return False
        self.reactive = True
        return True

    def advance(self, dt, cursor, *, busy, quiet, drawing_step):
        rig = self.rig
        self.cooldown = max(0, self.cooldown - dt)
        remaining = rig.engine.sleep_in_ms
        self.ask_wait = max(0., self.ask_wait-dt)
        self.meal_wait = max(0., self.meal_wait-dt)
        if remaining < 0 or remaining > 4000:
            self.nodded = False
        if remaining < 0 or remaining > 11500:
            self.sleepy = False
        if busy or rig._idle_blocked(allowed_speech=self.bubble, allow_mouse_hold=True):
            self.absence = 0.
            self.after_drop = False
            self.last_food = ''
            self.stop()
            return
        if self.window._left_down:
            self.hover = 0.0
            return
        point = self.window.mapFromGlobal(cursor)
        x, y = point.x() / self.window.width(), point.y() / self.window.height()
        near = (x-.5)**2 + (y-.48)**2 < .48**2
        side = -1 if x < .5 else 1
        self.absence += dt
        if self.walk:
            self._step(dt)
            return
        if self.name:
            previous_age = self.age
            self.age += drawing_step
            if self.name == "peek":
                self.was_far |= not near
                if self.was_far and near and .7 <= self.age < 2.64:
                    self.start("aloof", self.side, from_age=previous_age)
            elif self.name == "stash":
                if near and 1.42 < self.age < 2.15:
                    self.approached = True
                if self.approached and self.age < 2.22:
                    self.age = min(2.22, self.age + 1.5*dt)
            duration = len(self.cheek_frames) / CHEEK_FPS if self.cheek_frames else DURATION[self.name]
            # A sum of ninety 1/30 steps can end a few ulps below three.
            if self.age + 1e-9 >= duration + (PREVIEW_EXTRA if self.sleep_preview else 0):
                origin = self.origin
                if self.name == 'request' and self.initiated:
                    self.start('hurt')
                    self.origin = origin
                elif self.name == 'hurt' and origin is not None:
                    self.walk = (self.window.pos(), origin.x()-self.window.x(), 0., True)
                elif self.name == 'hug':
                    self.start('lost')
                elif self.name == 'nuzzle' and self.reactive and not near:
                    self.start('stay', side)
                else:
                    self.stop()
            return
        if self.after_drop and self.rig.clips.state == 'idle':
            self.after_drop = False
            self.start('after_drop')
            return
        if self.last_food:
            name, self.last_food = self.last_food, ''
            self.start(name)
            return
        if not quiet or dt > .5:
            self.hover = 0
            return
        if 3450 <= remaining <= 3850 and rig.engine.idle_sleep_ms >= 8000 and not self.nodded:
            self.nodded = True
            self.start("nod")
            return
        if 9600 <= remaining <= 11000 and rig.engine.idle_sleep_ms >= 15000 and not self.sleepy:
            self.sleepy = True
            sleepy_actions = ('rub', 'resist', 'yawn')
            self.start(sleepy_actions[self.before_bed % len(sleepy_actions)])
            self.before_bed += 1
            return
        on_head = .27 <= x <= .73 and .18 <= y < .48
        if not on_head:
            self.head_latched = False
        self.hover = self.hover + dt if on_head and not (self.cooldown or self.head_latched) else 0
        if self.hover >= .85:
            self.head_latched = True
            self.start("request", side)
        elif (not near and self.absence >= ASK_AFTER and not self.ask_wait and not self.cooldown
              and (remaining < 0 or remaining > 20000)):
            self._seek(cursor, side)

    def idle_choice(self, name):
        # Keep meal anticipation out of the general idle lottery at night.
        if name == 'belly' and not self.meal_wait and datetime.now().hour in (7, 8, 11, 12, 17, 18):
            self.meal_wait = 900.
            return 'meal'
        return name

    def frame(self):
        if self.cheek_frames:
            index = min(int(self.age * CHEEK_FPS + 1e-7), len(self.cheek_frames) - 1)
            return self.rig.clips.cheek_frame(self.cheek_frames, index)
        if self.sleep_preview:
            return self.rig.clips._sample(*preview_source(self.name, self.age))
        if self.walk:
            _, distance, elapsed, _ = self.walk
            step = int(64*elapsed/STEP_SECONDS)
            return self.rig.clips._sample('walk', 8+step if step < 34 else 141+step, distance > 0)
        left = self.side < 0 and self.name in DIRECTIONAL
        return self.rig.clips.expression(self.name, self.age, left, self.from_age)
