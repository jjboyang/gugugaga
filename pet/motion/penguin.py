"""Penguin cel animation. Timings are milliseconds, independent of mouse events."""
from __future__ import annotations

from functools import lru_cache
import math
import time

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QMenu

from pet.animation import STATE_CONFIG
from pet.companion import CallWalk
from pet.motion.idle_behavior import IdleBehavior
from pet.motion.rig_motion import _Spring
from pet.resources import DAFEIYU_DIR

ROOT = DAFEIYU_DIR.parent / "penguin"
# Whole drawings on a 4x4 sheet. Blink only at the top of the first lift.
WAVE_ORDER = (
    # Cel 11 reaches higher than 12. Visit them in height order so the
    # flipper doesn't dip and rise again at the blink.
    *range(11), 12, 11, 13, 14, 14, 13, 15,
    12, 10, 9, 8, 7, 6, 5, 5, 6, 7, 8, 9, 10, 12, 11, 11,
    12, *range(10, -1, -1),
)
WAVE_ORIGINS = (0, 313, 627, 940)
WAVE_GRID = (*range(0, 313, 10), 313)
WAVE_FPS = 30
WAVE_TIMES = tuple((i+1)*1000 // WAVE_FPS - i*1000 // WAVE_FPS
                   for i in range(len(WAVE_ORDER)))

# Sheet, row, cel exposure order, hold times. Repeated poses let the penguin
# anticipate an action, pause at its peak, and return via a different rhythm.
ACTIONS = {
    "idle": ("greet", 0, "020", (1520, 115, 1850)),
    "look": ("greet", 0, "010320", (180, 710, 180, 730, 115, 240)),
    "wave": ("wave", 0, WAVE_ORDER, WAVE_TIMES),
    "knock": ("greet", 2, "201232", (250, 95, 155, 300, 180, 340)),
    "shy": ("greet", 3, "01232310", (150, 180, 460, 320, 145, 510, 140, 135)),
    "reading": ("study", 0, "0121310", (230, 660, 220, 510, 410, 380, 180)),
    "writing": ("study", 1, "01310", (290, 520, 590, 240, 160)),
    "scroll": ("study", 2, "0123123", (180, 120, 100, 285, 150, 105, 330)),
    "thinking": ("study", 3, "01210", (430, 630, 690, 430, 230)),
    "question": ("study", 3, "0123", (140, 325, 310, 425)),
    "walk": ("move", 0, "0123", (145, 115, 145, 115)),
    "dragged": ("move", 1, "01231321", (110, 215, 160, 155, 350, 165, 160, 420)),
    "land": ("move", 1, "10", (95, 85)),
    "sleep": ("move", 2, "0123", (500, 530, 640, 440)),
    "rest": ("move", 3, "01", (1300, 1500)),
    "wake": ("move", 3, "123", (100, 410, 570)),
    "rice": ("food", 0, "01232123", (450, 265, 300, 370, 245, 240, 250, 540)),
    "snack": ("food", 1, "0123", (480, 340, 395, 720)),
    "cup": ("food", 2, "012103", (340, 220, 660, 200, 290, 640)),
    "done": ("food", 3, "01213", (225, 100, 440, 75, 195)),
    "typing": ("mood", 0, "0123", (115, 100, 140, 100)),
    "angry": ("mood", 1, "0123", (100, 125, 130, 275)),
    "stretch": ("mood", 2, "012310", (250, 220, 660, 465, 160, 100)),
    "nod": ("mood", 3, "01213", (130, 100, 240, 90, 325)),
}
DURATION = {name: sum(times) / 1000 for name, (_, _, _, times) in ACTIONS.items()}
MENU = {
    "打招呼": {"挥挥手": "wave", "敲敲屏幕": "knock", "害羞偷看": "shy", "点点头": "nod",
              "鼓脸跺脚": "angry", "开心跳跃": "done"},
    "忙一会儿": {"翻书": "reading", "敲键盘": "typing", "滑平板": "scroll",
                "歪头思考": "thinking", "有主意了": "question", "完成工作": "writing"},
    "歇一歇": {"东张西望": "look", "伸懒腰": "stretch", "吃白饭": "rice",
              "吃小鱼烧": "snack", "喝茶碰杯": "cup", "睡个小觉": "nap"},
}


def cel(action, seconds):
    _, _, order, times = ACTIONS[action]
    tick = max(0, seconds * 1000)
    if action == "dragged" and tick >= times[0]:
        # The initial grab must not repeat during a long hold.
        tick = times[0] + (tick - times[0]) % sum(times[1:])
    elif action not in {"angry", "land", "wake", "done", "question"}:
        tick %= sum(times)
    for index, duration in zip(order, times):
        if tick < duration:
            return int(index)
        tick -= duration
    return int(order[-1])


def _register_wave(frame, offsets, index):
    """Sample one complete drawing through its continuous registration mesh."""
    from PIL import Image

    grid = WAVE_GRID
    n = len(grid)
    start = 2 * n*n * index
    shifts = memoryview(offsets)[start:start+2*n*n].cast('b')
    points = []
    for y in grid:
        for x in grid:
            k = 2 * len(points)
            points.append((x + shifts[k] / 16, y + shifts[k+1] / 16))
    mesh = []
    for j, y in enumerate(grid[:-1]):
        for i, x in enumerate(grid[:-1]):
            k = j*n+i
            quad = points[k] + points[k+n] + points[k+n+1] + points[k+1]
            mesh.append(((x, y, grid[i+1], grid[j+1]), quad))
    img = frame.toImage().convertToFormat(QImage.Format_RGBA8888_Premultiplied)
    src = Image.frombytes("RGBa", (img.width(), img.height()), bytes(img.constBits()))
    return src.transform(src.size, Image.Transform.MESH, mesh, Image.Resampling.BILINEAR)


# The far-side hair is exposed at different heights as the flipper passes.
# Trace the motion in each complete drawing, including the penumbra at its
# edge. One broad mask lets every strand behind the flipper flicker.
_WAVE_SWEEP = (
    ((186,150),(208,178),(237,224),(233,253),(201,254)),
    ((186,150),(219,178),(243,197),(260,227),(244,239),(214,227),(197,211)),
    ((186,150),(222,173),(252,191),(265,218),(248,224),(210,214),(195,199)),
    ((186,150),(231,164),(260,174),(274,195),(253,208),(214,204),(195,196)),
    ((186,151),(242,156),(269,164),(269,188),(242,199),(211,201),(195,194)),
    ((186,151),(242,154),(270,162),(270,187),(241,198),(211,201),(195,194)),
    ((186,152),(243,145),(264,148),(272,168),(249,185),(211,200),(195,191)),
    ((185,151),(240,133),(263,135),(271,151),(251,174),(211,193),(195,190)),
    ((184,152),(227,127),(251,121),(266,131),(258,156),(214,187),(195,190)),
    ((183,151),(218,122),(246,110),(262,120),(253,146),(215,183),(195,190)),
    ((182,151),(221,110),(246,101),(259,116),(243,151),(209,184),(195,190)),
    ((182,151),(218,107),(242,96),(257,109),(251,135),(210,181),(195,190)),
    ((182,151),(218,108),(242,97),(257,109),(251,135),(210,181),(195,190)),
)


@lru_cache(maxsize=16)
def _wave_motion_mask(index):
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (313, 313))
    draw = ImageDraw.Draw(mask)
    if index >= 13:
        draw.ellipse((101, 83, 151, 127), fill=255)
        draw.ellipse((161, 81, 211, 125), fill=255)
    elif index == -1:
        # Hair visible under the raised wing but hidden in the resting pose.
        draw.polygon([(198, 166), (221, 174), (263, 176), (263, 255),
                      (207, 256), (197, 206)], fill=255)
    else:
        draw.polygon(_WAVE_SWEEP[index], fill=255)
    return mask.filter(ImageFilter.GaussianBlur(1.8))


def _wave_pixmap(result):
    data = result.tobytes()
    return QPixmap.fromImage(QImage(data, *result.size, QImage.Format_RGBA8888_Premultiplied))


class PenguinArt:
    def __init__(self):
        self.sheet_name = None
        self.sheet = None
        self.frames = {}
        self.wave_offsets = None
        self.wave_references = {}

    def _wave_cel(self, index):
        """Remove shading flicker after registration, before scaling or mirroring."""
        from PIL import Image, ImageChops

        if index in self.wave_references:
            return self.wave_references[index]
        if index == -1:
            # Fixed reference for newly exposed hair. The boundary falls
            # between the two silhouettes and never tracks the moving tip.
            current = Image.composite(self._registered_cel(11), self._registered_cel(0),
                                      _wave_motion_mask(-1))
        else:
            reference = self._wave_cel(11 if index >= 13 else -1)
            drawing = self._registered_cel(index)
            mask = _wave_motion_mask(index)
            if index < 13:
                # A passing flipper can cover hair but cannot make a strand
                # transparent. Reject coverage loss along antialiased edges.
                loss = ImageChops.subtract(reference.getchannel(3), drawing.getchannel(3))
                mask = ImageChops.multiply(mask, loss.point(lambda v: 255 - 32*v))
            current = Image.composite(drawing, reference, mask)
        if index in (-1, 11):
            self.wave_references[index] = current
        return current

    def _registered_cel(self, index):
        row, col = divmod(index, 4)
        raw = self.sheet.copy(WAVE_ORIGINS[col], WAVE_ORIGINS[row], 313, 313)
        return _register_wave(raw, self.wave_offsets, index)

    def frame(self, action, seconds, *, left=False, tilt=0.0, step=None):
        if action == "sleep" and seconds >= DURATION["sleep"]:
            action, seconds = "rest", seconds - DURATION["sleep"]
        elif action == "done" and seconds >= DURATION["done"]:
            action, seconds = "wave", seconds - DURATION["done"]
        name, row, _, _ = ACTIONS[action]
        pose_count = 16 if name == "wave" else 4
        index = cel(action, seconds) if step is None else int(step * pose_count) % pose_count
        if name == "wave":
            row, index = divmod(index, 4)
        # The jumping cel has tucked feet. Follow a ballistic arc, with a
        # short compression before take-off and a separate landing drawing.
        lift = 0
        if action == "done" and index == 2:
            progress = min(1.0, max(0.0, (seconds - 0.325) / 0.44))
            lift = round(26 * 4 * progress * (1 - progress))
        if action in {"dragged", "land"} and index:
            lift = 19 + round(3 * math.sin(seconds * 4))
        key = (name, row, index, left)
        if not lift and not tilt and key in self.frames:
            return self.frames[key]
        if self.sheet_name != name:
            self.sheet = QPixmap(str(ROOT / (name + ".png")))
            if self.sheet.isNull():
                raise OSError(f"Missing penguin sheet: {name}")
            self.sheet_name = name
        side = self.sheet.width() / 4
        # Register the feet and the hood separately. The walking poses lean
        # forwards and should not wobble horizontally within their cells.
        cx, sole = 157, 300
        if name == "wave":
            sole = 296
        elif name == "study":
            cx, sole = (165, 161, 155, 151)[index], (301, 298, 297, 296)[row]
        elif name == "move":
            cx = ((174, 160, 151, 153), (165, 165, 166, 166),
                  (164, 162, 157, 154), (154, 154, 154, 154))[row][index]
            sole = (297, 302, 292, 292)[row]
        elif name == "greet":
            sole = 297
        elif name == "food":
            sole = 301
        if name == "wave":
            if self.wave_offsets is None:
                self.wave_offsets = (ROOT / "wave.offsets").read_bytes()
            src = _wave_pixmap(self._wave_cel(row*4 + index))
            sx = sy = 0
        else:
            src = self.sheet
            sx, sy = round(index * side), round(row * side)
        out = QPixmap(384, 384)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.translate(192, 49)
        p.rotate(tilt)
        if left:
            p.scale(-1, 1)
        p.drawPixmap(QRectF(-cx, 294 - sole - lift, 314, 314), src,
                     QRectF(sx, sy, 313, 313))
        p.end()
        if not lift and not tilt:
            self.frames[key] = out
        return out


class PenguinIdle(IdleBehavior):
    ACTIONS = ("walk", "knock", "look", "wave", "rice", "stretch", "snack")


class PenguinAnimator(QObject):
    """Share the app's logical phase and input sources, own only penguin visuals."""
    def __init__(self, rig):
        super().__init__(rig.window)
        self.rig, self.window, self.engine = rig, rig.window, rig.engine
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.art = None
        self.idle = PenguinIdle()
        self.window.penguin_menu_requested.connect(self.menu)
        self.window.come_here_requested.connect(self.call_over)
        self.window.penguin_tapped.connect(self.tap)
        self.window.interaction_started.connect(self.cancel)
        self.window.drag_moved.connect(self.drag)
        self.engine.frame_changed.connect(self.refresh)
        self.menu_widget = None

    def enable(self):
        self.art = PenguinArt()
        # The logical engine still owns IPC transitions and angry/done timers.
        # Give it one representative frame per phase, without loading old sprites.
        by_phase = {"executing": "walk", "waddle": "walk"}
        self.engine.frames = {
            phase: [self.art.frame(by_phase.get(phase, phase), 0)]
            for phase in sorted(STATE_CONFIG, key=lambda k: ACTIONS[by_phase.get(k, k)][0])
        }
        # Load the wave atlas and initialize the resampler before the
        # animation clock starts, so the first lift cannot skip a cel.
        self.art.frame("wave", 0)
        self.age = self.clock = self.last_drag = self.angle = 0.0
        self.sway = _Spring(0.0)
        self.action = self.last_key = None
        self.cancel()
        self.last = time.monotonic()
        self.timer.start(40)
        self.tick()

    def stop(self):
        self.timer.stop()
        if self.menu_widget:
            self.menu_widget.close()
        self.cancel()
        self.art = None

    def cancel(self):
        if self.art:
            self.automatic = False
            self.call = self.request = None
            self.idle.notify_activity()
            self.rig._walk_origin = None

    def refresh(self, _):
        if self.art and self.engine.current_phase != self.action:
            self.tick()

    def drag(self, angle, vertical):
        if self.art:
            self.angle, self.last_drag = angle, self.clock

    def call_over(self):
        if self.art:
            self.cancel()
            self.engine.notify_user_activity()
            self.call = CallWalk()
            self.window.say("指一下，我就走过去～", "bubbles")

    def tap(self, x):
        if self.art and self.engine.current_phase == "idle" and self.action != "wake":
            self.play("shy" if abs(x - 0.5) > 0.11 else "nod")

    def menu(self):
        if not self.art:
            return
        menu = self.menu_widget = QMenu(self.window)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        for group, entries in MENU.items():
            section = menu.addMenu(group)
            for title, action in entries.items():
                section.addAction(title).triggered.connect(lambda _, name=action: self.play(name))
        menu.aboutToHide.connect(self._hide_menu)
        menu.popup(QCursor.pos())

    def _hide_menu(self):
        self.menu_widget = None

    def play(self, name):
        if self.art:
            self.cancel()
            self.engine.notify_user_activity()
            self.automatic = False
            self.request = name
            self.age = 0.0
            self.started = self.clock
            self.tick()

    def choose(self, dt):
        phase = self.engine.current_phase or "idle"
        if phase in ("dragged", "angry"):
            self.cancel()
            return phase
        if self.automatic and (phase != "idle" or self.rig.work_mode or self.rig.pomodoro_mode != "idle"):
            self.cancel()
        if self.call:
            cue = self.call.advance(dt, self.window, QCursor.pos())
            if self.call.finished:
                self.call = None
            if cue.action == "walk":
                self.step, self.left = cue.walk_cycle, cue.walk_direction < 0
                return "walk"
            return "look"
        if self.request:
            elapsed = self.clock - self.started
            if self.request == "nap":
                if elapsed < 4:
                    return "sleep"
                if elapsed < 4 + DURATION["wake"]:
                    return "wake"
            elif elapsed < DURATION[self.request] * (4 if self.request == "typing" else 1):
                return self.request
            self.request = None
        if self.rig.work_mode:
            return self.rig.work_action or "idle"
        mode = self.rig.pomodoro_mode
        if mode != "idle":
            return {"focus": "typing", "focus_done": "done", "break": "cup",
                    "activity": "stretch", "break_done": "wave"}.get(mode, "idle")
        if phase != "idle":
            return {"executing": "walk", "waddle": "walk"}.get(phase, phase)
        if self.action in ("sleep", "dragged"):
            return "wake" if self.action == "sleep" else "land"
        if self.action in ("wake", "land") and self.age + dt < DURATION[self.action]:
            return self.action
        cue = self.idle.step(dt, phase, blocked=self.rig._idle_blocked(),
                             walk_room=self.rig._walk_room(),
                             step_length=13 * self.window.width() / 140)
        self.rig._apply_idle_walk(cue)
        self.automatic = bool(cue.action and not cue.finished)
        if cue.action == "walk" and not cue.finished:
            if cue.walk_turn:
                return "idle"
            self.left, self.step = cue.walk_direction < 0, cue.walk_cycle
            return "walk"
        if cue.action and not cue.finished:
            self.idle.finish_action()
            self.request, self.started = cue.action, self.clock
            return cue.action
        return "idle"

    def tick(self):
        now = time.monotonic()
        dt, self.last = max(0, now - self.last), now
        self.clock += dt
        self.left, self.step = False, None
        action = self.choose(dt)
        if action != self.action:
            self.age, self.action = 0.0, action
        elif not (self.rig.pomodoro_paused and not self.rig.work_mode
                  and not self.request and action not in ("dragged", "angry")):
            self.age += dt
        target = self.angle * 0.34 if action == "dragged" and self.clock - self.last_drag < 0.06 else 0
        angle = self.sway.advance(target, dt, 16)
        tilt = round(angle, 1) if action in ("land", "dragged") else 0
        t = self.age
        if action == "scroll" and self.rig._scroll_direction < 0:
            t = DURATION["scroll"] - t % DURATION["scroll"]
        frame = self.art.frame(action, t, left=self.left, tilt=tilt, step=self.step)
        if self.last_key != frame.cacheKey():
            self.window.set_pixmap(frame)
            self.last_key = frame.cacheKey()
        interval = 20 if action in ("dragged", "land", "walk", "done") else 40
        if action == "wave":
            # Sample more often than the shortest exposure. The cache key
            # above prevents repainting twice for a single drawing.
            interval = 1000 // (2 * WAVE_FPS)
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)
