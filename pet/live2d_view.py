"""Optional Native Cubism drawing surface for the desktop pet's idle poses."""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget


logger = logging.getLogger(__name__)
DEFAULT_DANCE = Path(__file__).with_name("characters") / "dafeiyu" / "live2d" / "dance.motion3.json"


class CubismView(QOpenGLWidget):
    def __init__(self, window, model_path):
        path = Path(model_path).expanduser().resolve()
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
        references = settings["FileReferences"]
        for filename in (references["Moc"], *references["Textures"]):
            if not (path.parent / filename).is_file():
                raise FileNotFoundError(f"Cubism model asset is missing: {filename}")

        # The default PNG renderer can run without installing this dependency.
        import live2d

        super().__init__(window)
        self._window = window
        self._sdk = live2d
        self._model_path = path
        self._dance_seconds = 0.0
        for name, clips in references.get("Motions", {}).items():
            if name.casefold() == "dance" and clips:
                motion_path = path.parent / clips[0]["File"]
                metadata = json.loads(motion_path.read_text(encoding="utf-8-sig"))["Meta"]
                duration = float(metadata["Duration"])
                if math.isfinite(duration) and duration > 0:
                    self._dance_seconds = duration
                break
        self._model = None
        self._runtime_started = False
        self._failed = False
        self._first_frame = False
        self._actions = {}
        self._requested = None
        self._playing = None
        self._elapsed = 0.0

        surface = QSurfaceFormat(self.format())
        surface.setAlphaBufferSize(8)
        surface.setStencilBufferSize(8)
        self.setFormat(surface)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(window.rect())
        self.stackUnder(window.label)

    def show_pose(self, action, elapsed=0.0, duration=0.0):
        """Return whether the Live2D view has taken over from the PNG sprite."""
        if action is None or self._failed or (self._model and action and action not in self._actions):
            self._requested = self._playing = None
            self._elapsed = 0.0
            self._window.label.show()
            self.hide()
            return False

        if action != self._requested:
            self._requested = action
            self._elapsed = 0.0
        play_rate = self._dance_seconds / duration if action == "dance" and self._dance_seconds and duration else 1.0
        if not self.isHidden():
            self._elapsed += min(elapsed, 0.1) * play_rate
        self.setGeometry(self._window.rect())
        self.show()
        self.update()
        if not self._first_frame:
            return False
        self._window.label.hide()
        return True

    def initializeGL(self):
        if self._failed:
            return
        try:
            self._sdk.init()
            self._runtime_started = True
            self.context().aboutToBeDestroyed.connect(self.release_model)
            self._sdk.glInit()
            self._model = self._sdk.Model()
            self._model.LoadModelJson(str(self._model_path))
            if not self._model.GetDrawableIds():
                raise ValueError("Cubism model has no drawable parts")
            self._actions = {name.casefold(): name for name, count in self._model.GetMotionGroups().items() if count}
            if "dance" not in self._actions:
                clip = json.loads(DEFAULT_DANCE.read_text(encoding="utf-8"))
                animated = {curve["Id"] for curve in clip["Curves"] if curve["Target"] == "Parameter"}
                if animated.issubset(self._model.GetParamIds()):
                    self._model.LoadExtraMotion("Dance", str(DEFAULT_DANCE))
                    self._actions["dance"] = "Dance"
                    self._dance_seconds = clip["Meta"]["Duration"]
            self._model.SetAutoBlink(True)
            self._model.SetAutoBreath(True)
            self.resizeGL(self.width(), self.height())
        except (OSError, RuntimeError, ValueError) as exc:
            self._fallback(exc)

    def resizeGL(self, width, height):
        if self._model:
            dpr = self.devicePixelRatioF()
            self._model.Resize(max(1, round(width * dpr)), max(1, round(height * dpr)))

    def paintGL(self):
        if not self._model or self._failed or self._requested is None:
            return
        try:
            if self._playing != self._requested:
                self._model.StopAllMotions()
                group = self._actions.get(self._requested or "idle")
                if group:
                    self._model.StartMotion(group, 0, self._sdk.MotionPriority.FORCE)
                self._playing = self._requested
            self._sdk.clearBuffer()
            if not self._requested:
                cursor = self.mapFromGlobal(QCursor.pos())
                dpr = self.devicePixelRatioF()
                self._model.Drag(cursor.x() * dpr, cursor.y() * dpr)
            self._model.Update(self._elapsed)
            self._elapsed = 0.0
            self._model.Draw()
            self._first_frame = True
        except (OSError, RuntimeError, ValueError) as exc:
            self._fallback(exc)

    def _fallback(self, error):
        self._failed = True
        logger.warning("Live2D renderer fell back to the PNG sprite: %s", error)
        QTimer.singleShot(0, self, lambda: self.show_pose(None))

    def release_model(self):
        self._first_frame = False
        if not self._runtime_started:
            return
        self.makeCurrent()
        try:
            self._model = None
            self._playing = None
            self._sdk.dispose()
        finally:
            self._runtime_started = False
            self.doneCurrent()
