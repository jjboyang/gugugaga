import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from pet.motion.action_clips import ActionClips, ROOT
from pet.motion.idle_behavior import IdleCue
from pet.motion.repertoire import FPS, TAKES
from pet.motion.sleep_timeline import INTRO, PERIOD, SCENES, sleep_source


class ClipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.clips = ActionClips()
        self.addCleanup(self.clips.reset)

    def step(self, state, dt=0.04):
        return self.clips.play(state, dt, IdleCue(), SimpleNamespace(age=1, caught_at=None))

    def test_cheek_lookahead_never_changes_the_visible_pose_or_crosses_sides(self):
        clips = self.clips
        with patch.object(clips, '_decode', wraps=clips._decode) as decode:
            first = clips.expression('dodge', 0)
            self.assertIs(first, clips.expression('dodge', .016))
            self.assertEqual(clips.key, ('illustrated/dodge', 0, False))
            self.assertEqual(decode.call_count, 2)
            right = clips.expression('dodge', 1 / 30)
            self.assertEqual(decode.call_count, 2)
            self.assertIs(right, clips.expression('dodge', .05))
            left = clips.expression('dodge', 2 / 30, True)
            self.assertEqual(decode.call_count, 4)
            self.assertEqual(clips.key, ('illustrated/left/dodge', 2, False))
            clips.reset()
            self.assertEqual(left.toImage(), clips.expression('dodge', 2 / 30, True).toImage())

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

    def test_every_sleep_gesture_joins_quiet_breaths_on_the_correct_side(self):
        for period in range(2):
            flipped = False
            for at, name in SCENES:
                age = INTRO + period * PERIOD + at
                end = age + TAKES[name].duration
                with self.subTest(age=age, name=name):
                    clip, index, side = sleep_source(age - 1/FPS)
                    self.assertEqual((clip, side), ('sleep', flipped))
                    self.assertTrue(index <= 10 or index >= 230)
                    self.assertEqual(sleep_source(age), ('illustrated/' + name, 0, flipped))
                    self.assertEqual(sleep_source(end - 1/FPS), ('illustrated/' + name, TAKES[name].count - 1, flipped))
                    if name == 'turn':
                        flipped = not flipped
                    self.assertEqual(sleep_source(end), ('sleep', 4, flipped))
                    self.assertEqual(sleep_source(end + 1)[2], flipped)
                    self.assertLess(sleep_source(end + 1)[1], 40)
            self.assertFalse(flipped)

    def test_sleep_silhouettes_match_on_both_sides_of_each_cut(self):
        def silhouette(age):
            img = self.clips._sample(*sleep_source(age)).toImage()
            return np.frombuffer(img.constBits(), dtype=np.uint8).reshape(-1, 4)[:, 3] > 127

        for at, name in SCENES:
            for cut in (INTRO + at, INTRO + at + TAKES[name].duration):
                before, after = silhouette(cut - 1/FPS), silhouette(cut)
                overlap = np.count_nonzero(before & after) / np.count_nonzero(before | after)
                self.assertGreater(overlap, .90, (name, cut))

    def test_wake_starts_on_the_side_of_the_last_turn(self):
        self.step('sleep')
        self.step('sleep', INTRO + 53)
        self.assertTrue(self.clips.key[2])
        self.step('idle')
        self.assertEqual(self.clips.key, ('wake', 0, True))
        self.step('idle', 4)
        self.assertFalse(self.clips.key[2])

    def test_interrupt_turn_during_the_drawn_settling_motion(self):
        take = TAKES['turn']
        for at, mirrored in ((48, False), (84, True)):
            for cel, new_side in ((11, False), (12, True), (21, True), (45, True)):
                with self.subTest(at=at, cel=cel):
                    self.clips.reset()
                    self.step('sleep')
                    self.step('sleep', INTRO + at + take.ends[cel - 1] / FPS)
                    self.assertEqual(self.clips.key, ('illustrated/turn', cel, mirrored))
                    self.step('idle')
                    self.assertEqual(self.clips.key, ('wake', 0, mirrored ^ new_side))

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
