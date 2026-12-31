#!/usr/bin/env python3
"""Time actual Qt paint events for the four cheek takes without starting IPC."""
from __future__ import annotations

import os
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QEvent, QEventLoop, QObject, QTimer
from PySide6.QtWidgets import QApplication

from pet.animation import AnimationEngine
from pet.motion.repertoire import TAKES
from pet.motion.rig_animator import RigAnimator
from pet.resources import DAFEIYU_DIR
from pet.window import PetWindow


class PaintLog(QObject):
    """A request for a frame can be coalesced by Qt. Count only label paints."""

    def __init__(self, rig, clip, count):
        super().__init__()
        self.rig, self.clip, self.count = rig, clip, count
        self.loop = QEventLoop()
        self.indices = []
        self.times = []

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Paint:
            key = self.rig.clips.key
            if key and key[0] == self.clip and self.indices[-1:] != [key[1]]:
                self.indices.append(key[1])
                self.times.append(time.monotonic())
                if key[1] == self.count - 1:
                    self.loop.quit()
        return False

    def report(self):
        gaps = [(b - a) * 1000 for a, b in zip(self.times, self.times[1:])]
        ordered = self.indices == list(range(self.count))
        print(f"{self.clip}  {len(self.indices)}/{self.count}  顺序{'正常' if ordered else '异常'}", end="")
        if gaps:
            fps = 1000 / statistics.mean(gaps)
            print(f"  {fps:.2f} 帧/秒  间隔中位数 {statistics.median(gaps):.1f} ms"
                  f"  最长 {max(gaps):.1f} ms  超过 50 ms 共 {sum(x > 50 for x in gaps)} 次", end="")
        print(flush=True)
        return ordered


def measure(rig, name, side):
    take = TAKES[name]
    log = PaintLog(rig, take.sample(0, side < 0)[0], take.count)
    label = rig.window.label
    label.installEventFilter(log)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(log.loop.quit)
    try:
        rig.expressions.start(name, side)
        rig._last_tick = time.monotonic()
        rig._paint(0)
        rig.timer.start()
        timeout.start(round((take.duration + 2) * 1000))
        log.loop.exec()
    finally:
        timeout.stop()
        rig.timer.stop()
        label.removeEventFilter(log)
    return log.report()


def main():
    app = QApplication(sys.argv[:1])
    with patch("pet.window._load_config", return_value={}):
        window = PetWindow()
    engine = AnimationEngine(str(DAFEIYU_DIR))
    engine.set_state("idle")
    engine.set_idle_sleep_ms(120000)
    rig = RigAnimator(engine, window, DAFEIYU_DIR / "rig", use_clips=True)
    rig.frame_changed.connect(window.set_pixmap)
    window.show()
    app.processEvents()
    try:
        rig.set_enabled(True)
        rig.timer.stop()
        rig.idle_behavior.enabled = False
        results = [measure(rig, name, side) for side in (1, -1) for name in ("dodge", "counter")]
        return 0 if all(results) else 1
    finally:
        rig.stop()
        window.close()


if __name__ == "__main__":
    sys.exit(main())
