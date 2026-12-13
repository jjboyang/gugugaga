import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from pet.motion.action_clips import ActionClips, ROOT
from pet.motion.idle_behavior import IdleCue


class ClipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clips = ActionClips()
        self.addCleanup(self.clips.reset)

    def step(self, state, dt=0.04):
        return self.clips.play(state, dt, IdleCue(), SimpleNamespace(age=1, caught_at=None))

    def test_pack(self):
        packs = list(ROOT.glob("*.zip"))
        self.assertEqual(len(packs), 20)
        for path in packs:
            for t in (0, 5, 10):
                frame = self.clips.sample(path.stem, t)
                self.assertEqual(len(self.clips.archive.filelist), 241)
                self.assertTrue(frame.hasAlphaChannel())
                self.assertEqual(frame.width(), 360)
                self.assertEqual(frame.height(), 360)
                self.assertEqual(frame.toImage().pixelColor(0, 0).alpha(), 0)

    def test_sleep_click_and_interrupt(self):
        self.step("sleep")
        self.assertEqual(self.clips.name, "start")
        self.step("sleep", 18)
        self.assertEqual(self.clips.name, "sleep")
        self.clips.react("tap")
        self.step("idle")
        self.assertEqual(self.clips.name, "wake")
        self.step("dragged")
        self.step("dragged", 34)
        self.assertLess(self.clips.key[1], 143)
        self.step("idle")
        self.assertEqual(self.clips.state, "land")
        self.step("idle", 1)
        self.assertEqual(self.clips.name, "idle")

    def test_work_loop_and_release(self):
        for mode in ("typing", "scroll"):
            self.step(mode)
            self.step(mode, 45)
            self.assertEqual(self.clips.name, mode)
            self.assertTrue(74 <= self.clips.key[1] < 183)
            self.step("idle")
            self.assertEqual(self.clips.state, mode + "_end")
            self.step("idle", 0.6)
            self.assertEqual(self.clips.name, "idle")
