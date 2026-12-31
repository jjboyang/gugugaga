"""Transparent, always-on-top, draggable pet window."""
import ctypes
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, QPoint, QStandardPaths, QTimer, Signal
from PySide6.QtGui import (
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QColor,
    QBrush,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QFileDialog, QMessageBox, QWidget, QLabel, QVBoxLayout, QHBoxLayout, QPushButton, QSlider,
)
from pet.diagnostics import diagnostics
from pet.speech_bubble import DiscoveryBubble, Reply, SpeechBubble, choose_reply


# Logical pet footprint (sprites scale to fit). 30% smaller than the prior 200px default.
DEFAULT_PET_SIZE = 140
MIN_PET_SIZE = 80
MAX_PET_SIZE = 300

# Movement below this (logical px) counts as a tap, not a drag.
_DRAG_COMMIT_THRESHOLD_PX = 12

_CONFIG_PATH = Path.home() / ".desktop-pet-config.json"


def _load_config():
    try:
        if _CONFIG_PATH.exists():
            return json.loads(_CONFIG_PATH.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _save_config(data):
    _CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


class PetWindow(QWidget):
    quit_requested = Signal()
    drag_started = Signal()
    drag_ended = Signal()
    drag_moved = Signal(float, float)
    interaction_started = Signal()
    character_switch_requested = Signal()
    penguin_menu_requested = Signal()
    expressions_requested = Signal()
    expressions_available = False
    penguin_tapped = Signal(float)
    pomodoro_requested = Signal()
    work_mode_requested = Signal()
    exploration_requested = Signal()
    capabilities_requested = Signal()
    family_share_requested = Signal()
    music_history_requested = Signal()
    life_requested = Signal()
    activity_stop_requested = Signal()
    feed_requested = Signal()
    snack_given = Signal(QPoint)
    rice_caught = Signal()
    toast_clicked = Signal()
    joke_answered = Signal()
    come_here_requested = Signal()
    face_tapped = Signal(str, int)
    pet_tapped = Signal()
    question_answered = Signal(str)  # selected option label
    waddle_completed = Signal()

    def __init__(self, parent=None, debug=False):
        super().__init__(parent)
        self._debug = debug
        self.work_mode_active = False

        config = _load_config()
        self._pet_size = config.get("pet_size", DEFAULT_PET_SIZE)
        self._pet_size = max(MIN_PET_SIZE, min(MAX_PET_SIZE, self._pet_size))

        # On macOS, Qt.Tool maps to NSPanel which is auto-hidden when the
        # owning app loses activation. Combined with WA_ShowWithoutActivating
        # the window may never appear. Use a plain top-level window there.
        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        if sys.platform != "darwin":
            flags |= Qt.Tool
        self.setWindowFlags(flags)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)
        # Child dialogs and their tooltips paint their own backgrounds.
        self.setStyleSheet("PetWindow { background: transparent; }")
        self.setFixedSize(self._pet_size, self._pet_size)

        # availableGeometry() is in global coordinates; on macOS / multi-monitor
        # setups x() and y() are non-zero and must be included, otherwise the
        # window can land off-screen. Fall back to the primary screen if the
        # widget isn't yet attached to one (can happen before show()).
        screen = self.screen() or QGuiApplication.primaryScreen()
        geom = screen.availableGeometry()
        margin = 30
        self.move(
            geom.x() + geom.width() - self.width() - margin,
            geom.y() + geom.height() - self.height() - margin,
        )

        self.label = QLabel(self)
        self.label.setFixedSize(self._pet_size, self._pet_size)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setAttribute(Qt.WA_TranslucentBackground)
        self.label.setStyleSheet("background: transparent;")
        self.label.setGeometry(0, 0, self._pet_size, self._pet_size)

        # Try to drop the Windows DWM drop-shadow that some compositors keep
        # drawing around frameless top-level windows. Best-effort; safe if it
        # fails (e.g. non-Windows, older Win10 builds).
        self._disable_windows_shadow()
        self._disable_mac_shadow()

        self._drag_offset = QPoint()
        self._dragging = False
        self._left_down = False
        self.mouth_y_ratio = 0.69
        self.face_rise_ratio = 0.0
        self._press_global = QPoint()
        self._last_global_pos = QPoint()
        # Smoothed horizontal drag velocity → pendulum-like sway angle (degrees).
        self._sway_velocity_smooth = 0.0
        self._sway_angle = 0.0
        # Layered characters handle sway in their individual bones. Sprite
        # characters retain the original whole-image drag rotation below.
        self._rig_handles_sway = False
        # Belly triple-tap easter egg
        self.cup_offered = False
        self.snack_offered = False
        self.rice_visible = False
        self._character = "dafeiyu"
        self._last_reply_text = None
        self._belly_tap_times = []
        self._speech_popup = None
        self._question_popup = None
        self._settings_popup = None
        self._last_scaled_pixmap = QPixmap()
        self._last_original_pixmap = QPixmap()
        self._waddle_move_timer = QTimer(self)
        self._waddle_move_timer.timeout.connect(self._waddle_tick)
        self._waddle_anim = {}

    def set_character(self, character):
        self._character = character
        self._belly_tap_times.clear()
        self._last_reply_text = None
        self._dismiss_speech_bubble()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._position_speech_bubble()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_speech_bubble()

    def closeEvent(self, event):
        self._dismiss_speech_bubble()
        super().closeEvent(event)

    def _disable_windows_shadow(self):
        """Strip every DWM decoration Windows 11 still draws around frameless
        translucent windows: drop shadow, 1px non-client border, rounded
        corner outline, and any extended client-area frame."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = int(self.winId())
            dwm = ctypes.windll.dwmapi
            HWND = wintypes.HWND(hwnd)

            # 1) Disable non-client rendering (kills the drop shadow / glow).
            DWMWA_NCRENDERING_POLICY = 2
            DWMNCRP_DISABLED = 1
            v = ctypes.c_int(DWMNCRP_DISABLED)
            dwm.DwmSetWindowAttribute(
                HWND, wintypes.DWORD(DWMWA_NCRENDERING_POLICY),
                ctypes.byref(v), ctypes.sizeof(v))

            # 2) Don't extend any DWM frame into the client area.
            class MARGINS(ctypes.Structure):
                _fields_ = [
                    ("cxLeftWidth",   ctypes.c_int),
                    ("cxRightWidth",  ctypes.c_int),
                    ("cyTopHeight",   ctypes.c_int),
                    ("cyBottomHeight",ctypes.c_int),
                ]
            margins = MARGINS(0, 0, 0, 0)
            dwm.DwmExtendFrameIntoClientArea(HWND, ctypes.byref(margins))

            # 3) Windows 11 22000+: explicitly hide the thin border outline.
            DWMWA_BORDER_COLOR = 34
            DWMWA_COLOR_NONE   = 0xFFFFFFFE  # special: no border drawn at all
            bc = ctypes.c_uint32(DWMWA_COLOR_NONE)
            dwm.DwmSetWindowAttribute(
                HWND, wintypes.DWORD(DWMWA_BORDER_COLOR),
                ctypes.byref(bc), ctypes.sizeof(bc))

            # 4) Windows 11 22000+: square corners (default rounding can look
            #    like a faint outlined rectangle around translucent windows).
            DWMWA_WINDOW_CORNER_PREFERENCE = 33
            DWMWCP_DONOTROUND = 1
            cp = ctypes.c_int(DWMWCP_DONOTROUND)
            dwm.DwmSetWindowAttribute(
                HWND, wintypes.DWORD(DWMWA_WINDOW_CORNER_PREFERENCE),
                ctypes.byref(cp), ctypes.sizeof(cp))
        except (OSError, AttributeError):
            # Older Windows builds without these attributes - harmless.
            pass

    def _disable_mac_shadow(self):
        """Remove NSWindow shadow and enforce transparent background."""
        if sys.platform != "darwin":
            return
        try:
            objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")

            objc.objc_getClass.restype = ctypes.c_void_p
            objc.objc_getClass.argtypes = [ctypes.c_char_p]
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]

            msg_addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value

            # (id, SEL) -> id
            _SID = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
            send_id = _SID(msg_addr)

            # (id, SEL, BOOL) -> void
            _SVB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)
            send_void_bool = _SVB(msg_addr)

            # (id, SEL, id) -> void
            _SVI = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
            send_void_id = _SVI(msg_addr)

            view = ctypes.c_void_p(int(self.winId()))
            sel_window = objc.sel_registerName(b"window")
            window = send_id(view, sel_window)

            if not window:
                return

            # [window setHasShadow:NO]
            send_void_bool(window, objc.sel_registerName(b"setHasShadow:"), ctypes.c_bool(False))

            # [window setOpaque:NO]
            send_void_bool(window, objc.sel_registerName(b"setOpaque:"), ctypes.c_bool(False))

            # [window setBackgroundColor:[NSColor clearColor]]
            cls_color = objc.objc_getClass(b"NSColor")
            sel_clear = objc.sel_registerName(b"clearColor")
            clear_color = send_id(cls_color, sel_clear)
            if clear_color:
                send_void_id(window, objc.sel_registerName(b"setBackgroundColor:"), clear_color)
        except (OSError, AttributeError):
            pass

    def showEvent(self, event):
        # Some DWM attributes only stick once the window has a composited
        # surface, so re-apply them on first show.
        super().showEvent(event)
        self._disable_windows_shadow()
        self._disable_mac_shadow()

    def paintEvent(self, event):
        # WA_NoSystemBackground leaves clearing to us. Clear the damaged region
        # in the same backing-store pass as the child label, including the
        # pixels that were opaque in the previous cel but are transparent now.
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.fillRect(event.rect(), Qt.transparent)
        if self._debug:
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(QColor(255, 0, 0, 80))
            painter.setPen(QColor(255, 0, 0, 255))
            painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        painter.end()
        super().paintEvent(event)

    def set_pixmap(self, pixmap: QPixmap):
        self._last_original_pixmap = pixmap
        dpr = max(1.0, self.devicePixelRatioF())
        physical_size = round(self._pet_size * dpr)
        scaled = pixmap.scaled(
            physical_size, physical_size, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        scaled.setDevicePixelRatio(dpr)
        self._last_scaled_pixmap = scaled
        self._apply_label_pixmap()

    def _apply_label_pixmap(self):
        """Apply optional drag sway rotation to the last scaled sprite."""
        pm = self._last_scaled_pixmap
        if pm.isNull():
            return
        # During drag, apply rotation once tilt exceeds ~0.25° (below that looks flat).
        if self._rig_handles_sway or not self._dragging or abs(self._sway_angle) < 0.25:
            self.label.setPixmap(pm)
            return
        t = QTransform()
        t.translate(pm.width() / 2.0, pm.height() / 2.0)
        t.rotate(self._sway_angle)
        t.translate(-pm.width() / 2.0, -pm.height() / 2.0)
        rotated = pm.transformed(t, Qt.SmoothTransformation)
        dpr = pm.devicePixelRatioF()
        physical_size = round(self._pet_size * dpr)
        rotated = rotated.scaled(
            physical_size,
            physical_size,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        rotated.setDevicePixelRatio(dpr)
        self.label.setPixmap(rotated)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() in (Qt.LeftButton, Qt.RightButton):
            self.interaction_started.emit()
        if event.button() == Qt.LeftButton:
            self._waddle_move_timer.stop()
            self._waddle_anim = {}
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._left_down = True
            self._dragging = False
            self._press_global = event.globalPosition().toPoint()
            self._last_global_pos = self._press_global
            self._drag_sample_time = event.timestamp() / 1000 or time.perf_counter()
            self._sway_velocity_smooth = 0.0
            self._sway_angle = 0.0

    def mouseMoveEvent(self, event: QMouseEvent):
        if event.buttons() & Qt.LeftButton:
            cur = event.globalPosition().toPoint()
            if self._left_down and not self._dragging:
                moved = max(
                    abs(cur.x() - self._press_global.x()),
                    abs(cur.y() - self._press_global.y()),
                )
                if moved >= _DRAG_COMMIT_THRESHOLD_PX:
                    self._dragging = True
                    try:
                        self.grabMouse()
                    except Exception:
                        pass
                    self.drag_started.emit()

            if not self._dragging:
                return

            dx = cur.x() - self._last_global_pos.x()
            dy = cur.y() - self._last_global_pos.y()
            self._last_global_pos = cur

            vertical = 0.0
            if self._rig_handles_sway:
                # Sample pixels per second rather than pixels per mouse event.
                now = event.timestamp() / 1000 or time.perf_counter()
                dt = max(0.001, now - self._drag_sample_time)
                self._drag_sample_time = now
                speed_unit = max(180.0, self.width() * 3.2)
                self._sway_angle = 26 * math.tanh(dx / (dt * speed_unit))
                vertical = math.tanh(dy / (dt * speed_unit))
            else:
                # Drive sway from BOTH axes: purely vertical drags often have dx≈0 and looked "dead".
                # Horizontal dominates; vertical contributes ~35% so diagonal / vertical drag still rocks.
                combined = 1.35 * float(dx) + 0.42 * float(dy)
                self._sway_velocity_smooth = (
                    0.58 * self._sway_velocity_smooth + 0.42 * combined
                )

                sens = 0.95
                max_deg = 26.0
                target = max(
                    -max_deg,
                    min(max_deg, self._sway_velocity_smooth * sens),
                )
                # Faster angle response so rotation is obvious while dragging.
                self._sway_angle = 0.38 * self._sway_angle + 0.62 * target

                # Gentle settle only when the pointer really stopped (no micro-jitter kill).
                speed = math.hypot(float(dx), float(dy))
                if speed < 0.35:
                    self._sway_angle *= 0.91
                    self._sway_velocity_smooth *= 0.88

            self.move(cur - self._drag_offset)
            self._apply_label_pixmap()
            self.drag_moved.emit(self._sway_angle, vertical)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            was_drag = self._dragging
            self._left_down = False
            self._drag_offset = QPoint()
            self._dragging = False
            self._sway_velocity_smooth = 0.0
            self._sway_angle = 0.0
            try:
                self.releaseMouse()
            except Exception:
                pass
            self._apply_label_pixmap()
            if was_drag:
                self.drag_ended.emit()
            else:
                pos = event.position().toPoint()
                x, y = pos.x() / self.width(), pos.y() / self.height()
                if self._character == "dafeiyu":
                    popup = self._speech_popup
                    if popup is not None and popup.answer_on_pet_tap and popup.accept_answer():
                        return
                    if self.rice_visible:
                        self.rice_caught.emit()
                        return
                    if self.snack_offered and self.at_mouth(pos):
                        self.snack_given.emit(pos)
                        return
                    if self.cup_offered and 0.36 <= x <= 0.64 and 0.69 <= y <= 0.87:
                        self.toast_clicked.emit()
                        return
                    y += self.face_rise_ratio
                    if 0.32 <= x <= 0.68 and 0.58 <= y <= 0.73:
                        self.face_tapped.emit("cheek", -1 if x < 0.5 else 1)
                        return
                    if 0.25 <= x <= 0.75 and 0.19 <= y < 0.58:
                        self.pet_tapped.emit()
                        self.face_tapped.emit("head", 0)
                        return
                self.pet_tapped.emit()
                if self._character == "penguin":
                    self.penguin_tapped.emit(x)
                self._check_belly_tap(pos)

    def at_mouth(self, pos):
        x, y = pos.x() / self.width(), pos.y() / self.height()
        return ((x - 0.5) / 0.13) ** 2 + ((y - self.mouth_y_ratio) / 0.085) ** 2 <= 1

    # --- Belly triple-tap easter egg ---
    _BELLY_Y_MIN_RATIO = 0.55
    _BELLY_TAP_WINDOW_S = 1.5
    _BELLY_TAP_COUNT = 3

    def _check_belly_tap(self, pos):
        """Detect triple-tap on the belly area."""
        belly_y = int(self._pet_size * self._BELLY_Y_MIN_RATIO)
        if pos.y() < belly_y:
            return

        now = time.monotonic()
        self._belly_tap_times = [t for t in self._belly_tap_times if now - t < self._BELLY_TAP_WINDOW_S]
        self._belly_tap_times.append(now)

        if len(self._belly_tap_times) >= self._BELLY_TAP_COUNT:
            self._belly_tap_times.clear()
            reply = choose_reply(self._character, self._last_reply_text)
            self._last_reply_text = reply.text
            answer = {"deep deep": "seek seek", "seek seek": "deep deep"}.get(reply.text, "")
            self._show_speech_bubble(reply, answer=answer)

    def say(self, text, mood, *, hold_ms=None):
        return self._show_speech_bubble(Reply(text, mood), hold_ms=hold_ms)

    def ask_about_study(self, language, on_reply, hold_ms):
        return self._show_speech_bubble(
            Reply(f"有句{language}我不太懂，能教教我吗？", "whale"),
            answer="看看", hold_ms=hold_ms, on_answer=on_reply,
        )

    def ask_to_listen(self, title, on_reply, hold_ms):
        return self._show_speech_bubble(
            Reply(f"陪我听一小段《{title[:20]}》好不好？", "whale"),
            answer="一起听", hold_ms=hold_ms, on_answer=on_reply,
        )

    def ask_to_share_exploration(self, on_reply, hold_ms, *, on_defer=None):
        return self._show_speech_bubble(
            Reply("在吗？", "whale"), answer="在呀", hold_ms=hold_ms,
            on_answer=on_reply, answer_on_pet_tap=True, on_defer=on_defer,
        )

    def ask_about_exploration_capability(self, on_reply, hold_ms):
        return self._show_speech_bubble(
            Reply("有件事想请你帮忙。", "whale"), answer="看看", hold_ms=hold_ms,
            on_answer=on_reply, answer_on_pet_tap=True,
        )

    def share_exploration_note(self, text, image, *, on_question=None, replacing=False, animation=None, on_voice=None):
        self._dismiss_speech_bubble()
        popup = DiscoveryBubble(text, image, self._pet_size, self, on_question=on_question, replacing=replacing,
                                animation=animation, on_voice=on_voice)
        return self._present_speech_bubble(popup)

    def _show_speech_bubble(self, reply, *, answer="", hold_ms=None, on_answer=None,
                            answer_on_pet_tap=False, on_defer=None):
        """Replace the previous reply without an old timer hiding the new one."""
        self._dismiss_speech_bubble()
        if isinstance(reply, str):
            reply = Reply(reply, "bubbles")
        popup = SpeechBubble(reply, self._character, self._pet_size, self, answer=answer, hold_ms=hold_ms,
                             answer_accessible_name=answer if on_answer else "", answer_on_pet_tap=answer_on_pet_tap,
                             defer="忙时先留着" if on_defer else "")
        if answer:
            popup.answered.connect(on_answer if on_answer is not None else self.joke_answered)
        if on_defer:
            popup.defer_button.setToolTip("先收好这份发现，等我有空再来。")
            popup.deferred.connect(on_defer)
        return self._present_speech_bubble(popup)

    def _present_speech_bubble(self, popup):
        self._speech_popup = popup
        popup.dismissed.connect(lambda: self._speech_dismissed(popup))
        self._position_speech_bubble()
        popup.show()
        return popup

    def _position_speech_bubble(self):
        popup = getattr(self, "_speech_popup", None)
        if popup is not None:
            screen = self.screen() or QGuiApplication.primaryScreen()
            if screen:
                timer = getattr(self, "pomodoro", None)
                avoid = timer.badge.geometry() if timer and timer.badge.isVisible() else None
                popup.place(self.frameGeometry(), screen.availableGeometry(), avoid)

    def _speech_dismissed(self, popup):
        if self._speech_popup is popup:
            self._speech_popup = None

    def _dismiss_speech_bubble(self):
        popup = getattr(self, "_speech_popup", None)
        self._speech_popup = None
        if popup is not None:
            try:
                popup.close()
            except RuntimeError:
                pass

    # --- Waddle to center ---
    _WADDLE_ACTIVE_MOVE_S = 4.5       # total active movement time (excluding pauses)
    _WADDLE_INTERVAL_MS = 16
    _WADDLE_FREQ_HZ = 1.8
    _WADDLE_AMPLITUDE_PX = 18.0
    _WADDLE_ROTATION_DEG = 8.0
    _WADDLE_PAUSE_MIN_S = 0.3
    _WADDLE_PAUSE_MAX_S = 1.0
    _WADDLE_BURST_MIN = 0.06           # min progress per move burst
    _WADDLE_BURST_MAX = 0.18           # max progress per move burst

    def stop_waddle(self):
        self._waddle_move_timer.stop()
        self._waddle_anim = {}
        self._sway_angle = 0.0
        self._apply_label_pixmap()

    def start_waddle(self):
        screen = self.screen() or QGuiApplication.primaryScreen()
        geom = screen.availableGeometry()
        target_x = geom.x() + (geom.width() - self.width()) // 2
        target_y = geom.y() + (geom.height() - self.height()) // 2

        import random
        rng = random.Random()
        first_pause = rng.uniform(self._WADDLE_BURST_MIN, self._WADDLE_BURST_MAX)

        now = time.monotonic()
        self._waddle_anim = {
            "start_x": self.x(),
            "start_y": self.y(),
            "target_x": target_x,
            "target_y": target_y,
            "progress": 0.0,
            "active_elapsed": 0.0,
            "paused_until": 0.0,
            "next_pause_at": first_pause,
            "move_speed": 1.0 / self._WADDLE_ACTIVE_MOVE_S,
            "last_tick": now,
        }
        self._waddle_move_timer.start(self._WADDLE_INTERVAL_MS)

    def _waddle_tick(self):
        state = self._waddle_anim
        if not state:
            self._waddle_move_timer.stop()
            return

        now = time.monotonic()
        dt = now - state["last_tick"]
        state["last_tick"] = now

        # --- paused: hold position with subtle idle sway ---
        if now < state["paused_until"]:
            idle_phase = now * 1.2 * 2 * math.pi
            self._sway_angle = math.sin(idle_phase) * 2.5
            self._apply_label_pixmap()
            return

        # --- moving ---
        state["active_elapsed"] += dt
        state["progress"] += state["move_speed"] * dt

        if state["progress"] >= 1.0:
            self.move(state["target_x"], state["target_y"])
            self._sway_angle = 0.0
            self._apply_label_pixmap()
            self._waddle_move_timer.stop()
            self._waddle_anim = {}
            self.waddle_completed.emit()
            return

        # --- decide whether to pause ---
        if state["progress"] >= state["next_pause_at"] and state["progress"] < 0.92:
            import random
            rng = random.Random()
            state["paused_until"] = now + rng.uniform(
                self._WADDLE_PAUSE_MIN_S, self._WADDLE_PAUSE_MAX_S
            )
            state["next_pause_at"] = min(
                state["progress"] + rng.uniform(self._WADDLE_BURST_MIN, self._WADDLE_BURST_MAX),
                0.98,
            )
            return

        # --- move with wobble ---
        t = state["progress"]
        if t < 0.5:
            ease = 2.0 * t * t
        else:
            ease = -1.0 + (4.0 - 2.0 * t) * t

        cur_x = state["start_x"] + (state["target_x"] - state["start_x"]) * ease
        cur_y = state["start_y"] + (state["target_y"] - state["start_y"]) * ease

        decay = 1.0 - t
        wobble_phase = state["active_elapsed"] * self._WADDLE_FREQ_HZ * 2 * math.pi
        wobble_offset = math.sin(wobble_phase) * self._WADDLE_AMPLITUDE_PX * decay
        rotation = math.cos(wobble_phase) * self._WADDLE_ROTATION_DEG * decay

        self.move(int(cur_x + wobble_offset), int(cur_y))
        self._sway_angle = rotation
        self._apply_label_pixmap()

    def contextMenuEvent(self, event):
        popup = QWidget(self, Qt.Popup | Qt.FramelessWindowHint)
        popup.setAttribute(Qt.WA_DeleteOnClose)
        popup.setAttribute(Qt.WA_TranslucentBackground)
        popup.setAttribute(Qt.WA_ShowWithoutActivating)
        popup.setStyleSheet("""
            QWidget#menuPanel {
                background: rgba(30, 30, 30, 0.92);
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 10px;
            }
            QPushButton {
                color: #e0e0e0;
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 8px 20px;
                font-size: 14px;
                text-align: left;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 0.12);
                color: #ffffff;
            }
            QPushButton:pressed {
                background: rgba(255, 255, 255, 0.06);
            }
        """)

        panel = QWidget(popup)
        panel.setObjectName("menuPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(2)

        call_btn = QPushButton("过来一下")
        call_btn.setCursor(Qt.PointingHandCursor)
        call_btn.setToolTip("选中后，把鼠标移到想让她停下的位置")
        call_btn.clicked.connect(lambda: self._on_menu_action(popup, "call"))
        layout.addWidget(call_btn)
        if self._character == "penguin":
            actions = QPushButton("企鹅动作")
            actions.setCursor(Qt.PointingHandCursor)
            actions.clicked.connect(lambda: self._on_menu_action(popup, "penguin"))
            layout.addWidget(actions)
        else:
            if self.expressions_available:
                actions = QPushButton("鲸鲸动作")
                actions.setCursor(Qt.PointingHandCursor)
                actions.clicked.connect(lambda: self._on_menu_action(popup, "expressions"))
                layout.addWidget(actions)
            feed_btn = QPushButton("收起小鱼干" if self.snack_offered else "递小鱼干")
            feed_btn.setCursor(Qt.PointingHandCursor)
            feed_btn.clicked.connect(lambda: self._on_menu_action(popup, "feed"))
            layout.addWidget(feed_btn)
            share_btn = QPushButton("跟她聊聊", popup)
            share_btn.setCursor(Qt.PointingHandCursor)
            share_btn.clicked.connect(lambda: self._on_menu_action(popup, "family_share"))
            layout.addWidget(share_btn)
            exploration_btn = QPushButton("她在干嘛", popup)
            exploration_btn.setCursor(Qt.PointingHandCursor)
            exploration_btn.clicked.connect(lambda: self._on_menu_action(popup, "exploration"))
            layout.addWidget(exploration_btn)
            capability_btn = QPushButton("能力清单", popup)
            capability_btn.setCursor(Qt.PointingHandCursor)
            capability_btn.clicked.connect(lambda: self._on_menu_action(popup, "capabilities"))
            layout.addWidget(capability_btn)
            life_btn = QPushButton("鲸鲸的日常", popup)
            life_btn.setCursor(Qt.PointingHandCursor)
            life_btn.clicked.connect(lambda: self._on_menu_action(popup, "life"))
            layout.addWidget(life_btn)
            life = getattr(self, "life", None)
            if life and (life.busy or life.studying or life.explore.outing):
                stop_btn = QPushButton("停止活动", popup)
                stop_btn.setCursor(Qt.PointingHandCursor)
                stop_btn.clicked.connect(lambda: self._on_menu_action(popup, "activity_stop"))
                layout.addWidget(stop_btn)
            music_btn = QPushButton("听歌记忆", popup)
            music_btn.setCursor(Qt.PointingHandCursor)
            music_btn.clicked.connect(lambda: self._on_menu_action(popup, "music_history"))
            layout.addWidget(music_btn)

        character_btn = QPushButton("切换角色：企鹅 / 大肥鱼")
        character_btn.setCursor(Qt.PointingHandCursor)
        character_btn.clicked.connect(lambda: self._on_menu_action(popup, "character"))
        layout.addWidget(character_btn)

        work_btn = QPushButton("结束工作模式" if self.work_mode_active else "开启工作模式")
        work_btn.setCursor(Qt.PointingHandCursor)
        work_btn.clicked.connect(lambda: self._on_menu_action(popup, "work"))
        layout.addWidget(work_btn)

        pomodoro_btn = QPushButton("番茄时钟 · 专注统计")
        pomodoro_btn.setCursor(Qt.PointingHandCursor)
        pomodoro_btn.clicked.connect(lambda: self._on_menu_action(popup, "pomodoro"))
        layout.addWidget(pomodoro_btn)

        settings_btn = QPushButton("设置")
        settings_btn.setCursor(Qt.PointingHandCursor)
        settings_btn.clicked.connect(lambda: self._on_menu_action(popup, "settings"))
        layout.addWidget(settings_btn)

        sep1 = QWidget()
        sep1.setFixedHeight(1)
        sep1.setStyleSheet("background: rgba(255,255,255,0.10); margin: 3px 8px;")
        layout.addWidget(sep1)

        quit_btn = QPushButton("退出")
        quit_btn.setCursor(Qt.PointingHandCursor)
        quit_btn.clicked.connect(lambda: self._on_menu_action(popup, "quit"))
        layout.addWidget(quit_btn)

        panel_layout = QVBoxLayout(popup)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.addWidget(panel)

        popup.adjustSize()

        pet_geom = self.frameGeometry()
        popup_x = pet_geom.right() + 8
        popup_y = pet_geom.top()

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            if popup_x + popup.width() > avail.right():
                popup_x = pet_geom.left() - popup.width() - 8
            if popup_y + popup.height() > avail.bottom():
                popup_y = avail.bottom() - popup.height()

        popup.move(popup_x, popup_y)
        popup.show()

    def _on_menu_action(self, popup, action):
        popup.close()
        diagnostics.record("menu.select", action=action)
        if action == "settings":
            self._show_settings_popup()
        elif action == "expressions":
            self.expressions_requested.emit()
        elif action == "penguin":
            self.penguin_menu_requested.emit()
        elif action == "feed":
            self.feed_requested.emit()
        elif action == "call":
            self.come_here_requested.emit()
        elif action == "character":
            self.character_switch_requested.emit()
        elif action == "pomodoro":
            self.pomodoro_requested.emit()
        elif action == "work":
            self.work_mode_requested.emit()
        elif action == "exploration":
            self.exploration_requested.emit()
        elif action == "capabilities":
            self.capabilities_requested.emit()
        elif action == "family_share":
            self.family_share_requested.emit()
        elif action == "life":
            self.life_requested.emit()
        elif action == "activity_stop":
            self.activity_stop_requested.emit()
        elif action == "music_history":
            self.music_history_requested.emit()
        elif action == "quit":
            self.quit_requested.emit()

    def _show_settings_popup(self):
        if self._settings_popup is not None:
            try:
                self._settings_popup.close()
            except RuntimeError:
                pass
            self._settings_popup = None

        popup = QWidget(None, Qt.Popup | Qt.FramelessWindowHint)
        popup.setAttribute(Qt.WA_TranslucentBackground)
        popup.setAttribute(Qt.WA_ShowWithoutActivating)
        popup.setStyleSheet("""
            QWidget#settingsPanel {
                background: rgba(30, 30, 30, 0.94);
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 12px;
            }
            QLabel#settingsTitle {
                color: #ffffff;
                font-size: 15px;
                font-weight: bold;
            }
            QLabel#sizeValue {
                color: #cccccc;
                font-size: 14px;
                min-width: 40px;
            }
            QPushButton {
                color: #f0f0f0;
                background: rgba(255, 255, 255, 0.10);
                border: none;
                border-radius: 7px;
                padding: 7px;
                font-size: 13px;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 0.18); }
            QSlider::groove:horizontal {
                height: 6px;
                background: rgba(255, 255, 255, 0.12);
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                width: 16px;
                height: 16px;
                margin: -5px 0;
                background: #ffffff;
                border-radius: 8px;
            }
            QSlider::sub-page:horizontal {
                background: rgba(255, 255, 255, 0.25);
                border-radius: 3px;
            }
        """)

        panel = QWidget(popup)
        panel.setObjectName("settingsPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        title = QLabel("人物大小")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(10)

        slider = QSlider(Qt.Horizontal)
        slider.setMinimum(MIN_PET_SIZE)
        slider.setMaximum(MAX_PET_SIZE)
        slider.setValue(self._pet_size)
        slider.setPageStep(10)
        slider.setCursor(Qt.PointingHandCursor)
        row.addWidget(slider, 1)

        value_label = QLabel(str(self._pet_size))
        value_label.setObjectName("sizeValue")
        row.addWidget(value_label)

        layout.addLayout(row)

        export = QPushButton("导出诊断日志")
        export.setCursor(Qt.PointingHandCursor)
        export.setToolTip("仅保存在本机。包含探索网站域名，不含完整网址、聊天正文和密钥。")
        export.clicked.connect(self._export_diagnostics)
        layout.addWidget(export)

        panel_layout = QVBoxLayout(popup)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.addWidget(panel)

        popup.adjustSize()
        popup.setFixedWidth(240)

        pet_geom = self.frameGeometry()
        popup_x = pet_geom.right() + 8
        popup_y = pet_geom.top()

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            if popup_x + popup.width() > avail.right():
                popup_x = pet_geom.left() - popup.width() - 8
            if popup_y + popup.height() > avail.bottom():
                popup_y = avail.bottom() - popup.height()

        popup.move(popup_x, popup_y)

        def on_slider_changed(value):
            value_label.setText(str(value))
            self._on_size_changed(value)

        slider.valueChanged.connect(on_slider_changed)
        self._settings_popup = popup
        popup.show()

    def _export_diagnostics(self):
        self._settings_popup.close()
        desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
        folder = Path(desktop) if desktop and Path(desktop).is_dir() else Path.home()
        proposed = folder / f"大肥鱼_诊断日志_{datetime.now():%Y%m%d_%H%M%S}.log"
        filename, _ = QFileDialog.getSaveFileName(self, "导出诊断日志", str(proposed), "诊断日志 (*.log)")
        if not filename:
            return
        try:
            diagnostics.export(filename)
        except OSError:
            QMessageBox.warning(self, "导出诊断日志", "未能导出日志，请检查本机存储空间和文件夹写入权限。")

    def _on_size_changed(self, size):
        self._pet_size = size
        self.setFixedSize(size, size)
        self.label.setFixedSize(size, size)
        self.label.setGeometry(0, 0, size, size)
        if not self._last_original_pixmap.isNull():
            dpr = max(1.0, self.devicePixelRatioF())
            physical_size = round(size * dpr)
            scaled = self._last_original_pixmap.scaled(
                physical_size, physical_size, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            scaled.setDevicePixelRatio(dpr)
            self._last_scaled_pixmap = scaled
            self._apply_label_pixmap()
        _save_config({"pet_size": size})

    def show_question(self, text, options):
        popup = QWidget(None, Qt.Popup | Qt.FramelessWindowHint)
        popup.setAttribute(Qt.WA_TranslucentBackground)
        popup.setAttribute(Qt.WA_ShowWithoutActivating)
        popup.setStyleSheet("""
            QWidget#questionPanel {
                background: rgba(30, 30, 30, 0.94);
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 12px;
            }
            QLabel#questionText {
                color: #ffffff;
                font-size: 14px;
                font-weight: bold;
                padding: 2px 4px;
            }
            QPushButton {
                color: #e0e0e0;
                background: rgba(255, 255, 255, 0.06);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
                padding: 10px 18px;
                font-size: 13px;
                text-align: left;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 0.18);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.25);
            }
            QPushButton:pressed {
                background: rgba(255, 255, 255, 0.08);
            }
        """)

        panel = QWidget(popup)
        panel.setObjectName("questionPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        max_width = 260

        qlabel = QLabel(text)
        qlabel.setObjectName("questionText")
        qlabel.setWordWrap(True)
        qlabel.setMaximumWidth(max_width)
        layout.addWidget(qlabel)

        for opt in options:
            label = opt.get("label", "")
            desc = opt.get("description", "")
            btn_text = label if not desc else f"{label}\n{desc}"

            btn = QPushButton(btn_text)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMaximumWidth(max_width)

            def make_handler(selected_label):
                return lambda: self._on_question_action(popup, selected_label)

            btn.clicked.connect(make_handler(label))
            layout.addWidget(btn)

        panel_layout = QVBoxLayout(popup)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.addWidget(panel)

        popup.adjustSize()

        pet_geom = self.frameGeometry()
        popup_x = pet_geom.right() + 8
        popup_y = pet_geom.top()

        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            if popup_x + popup.width() > avail.right():
                popup_x = pet_geom.left() - popup.width() - 8
            if popup_y + popup.height() > avail.bottom():
                popup_y = avail.bottom() - popup.height()
            if popup_y < avail.top():
                popup_y = avail.top()

        popup.move(popup_x, popup_y)
        # Close previous question popup if still visible
        if self._question_popup is not None:
            try:
                self._question_popup.close()
            except RuntimeError:
                pass
        self._question_popup = popup
        popup.show()

    def _on_question_action(self, popup, selected):
        self._question_popup = None
        popup.close()
        self.question_answered.emit(selected)
