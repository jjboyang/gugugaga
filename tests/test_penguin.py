import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QPushButton

from pet.motion.penguin import (ACTIONS, DURATION, MENU, WAVE_FPS, WAVE_ORDER,
                                 PenguinAnimator, PenguinArt, cel)


class PenguinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Exercise main() with the same real Qt wiring as the movement suite.
        from test_idle_integration import IdleIntegrationTests
        self.case = IdleIntegrationTests()
        self.case.app = self.app
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.window = self.case.window
        self.rig = self.case.rig
        self.engine = self.case.engine
        self.player = self.window.findChild(PenguinAnimator)
        self.assertIsNone(self.player.art)
        self.window.character_switch_requested.emit()
        self.player.timer.stop()

    def test_menu_and_switch_back(self):
        self.window.contextMenuEvent(None)
        popup = self.app.activePopupWidget()
        next(b for b in popup.findChildren(QPushButton) if b.text() == "企鹅动作").click()
        menu = self.player.menu_widget
        self.assertEqual(len(menu.actions()), len(MENU))
        menu.actions()[0].menu().actions()[0].trigger()
        self.assertEqual(self.player.action, "wave")
        self.window.character_switch_requested.emit()
        self.assertIsNone(self.player.art)
        self.assertFalse(self.player.timer.isActive())
        self.assertTrue(self.rig.enabled)
        self.assertIsNone(self.player.menu_widget)

    def test_sleep_wake_drag_and_work(self):
        self.engine.set_state("sleep")
        self.assertEqual(self.player.action, "sleep")
        self.player.last -= 3
        self.player.tick()
        self.engine.notify_user_activity()
        self.assertEqual(self.player.action, "wake")
        self.rig.set_work_mode(True)
        self.rig.set_work_action("typing")
        self.player.tick()
        self.assertEqual(self.player.action, "typing")
        self.engine.begin_drag()
        self.assertEqual(self.player.action, "dragged")
        self.rig.set_work_action("scroll", -1)
        self.engine.end_drag()
        self.assertEqual(self.player.action, "scroll")
        self.rig.set_work_mode(False)
        self.rig.set_pomodoro("focus", paused=True)
        self.player.tick()
        self.assertEqual(self.player.action, "typing")
        self.player.last -= 1
        self.player.tick()
        self.assertEqual(self.player.age, 0)

    def test_random_walk_interrupt(self):
        self.player.idle.force_action("walk")
        self.player.last -= 0.9
        self.player.tick()
        self.assertEqual(self.player.action, "walk")
        self.rig.set_work_mode(True)
        self.player.tick()
        self.assertIsNone(self.rig._walk_origin)
        self.assertEqual(self.player.action, "idle")


class ArtTests(unittest.TestCase):
    def test_wave_drawings_and_blink_registration(self):
        app = QApplication.instance() or QApplication([])
        art = PenguinArt()
        sequence = [cel("wave", i / WAVE_FPS) for i in range(len(WAVE_ORDER))]
        self.assertEqual(tuple(sequence), WAVE_ORDER)
        self.assertEqual(sequence[12:18], [11, 13, 14, 14, 13, 15])
        self.assertEqual(sequence[0], sequence[-1])
        frames = [art.frame("wave", 0, step=i / 16).toImage() for i in range(16)]
        self.assertEqual(len({hash(bytes(f.constBits())) for f in frames}), 16)
        # Hood and feet must remain level, especially through the blink.
        for frame in frames:
            for y, visible in [(56, False), (57, True), (344, True), (345, False)]:
                self.assertEqual(any(frame.pixelColor(x, y).alpha() > 160
                                     for x in range(100, 280)), visible)
        self.assertEqual(art.frame("done", DURATION["done"]).toImage(), frames[0])

    def test_wave_static_features_do_not_shift_by_a_pixel(self):
        app = QApplication.instance() or QApplication([])
        art = PenguinArt()
        frames = [art.frame("wave", 0, step=i / 16).toImage() for i in range(16)]
        regions = {"hood": (117, 58, 140, 63), "hair": (98, 112, 42, 75),
                   "zip": (180, 192, 40, 35), "feet": (135, 321, 115, 29),
                   "eyes": (145, 136, 90, 31)}
        for name, (x, y, w, h) in regions.items():
            def sample(frame, dx, dy):
                patch = frame.copy(x+dx, y+dy, w, h).convertToFormat(QImage.Format_Grayscale8)
                return bytes(patch.constBits())

            reference = sample(frames[0], 0, 0)
            for i, frame in enumerate(frames):
                if name == "eyes" and i in (13, 14):
                    continue  # Blink drawings intentionally change the eyelids.
                def error(dx, dy):
                    return sum(abs(a-b) for a, b in zip(reference, sample(frame, dx, dy)))

                shifted = min(error(1, 0), error(-1, 0), error(0, 1), error(0, -1))
                self.assertLessEqual(error(0, 0), shifted, (name, i))

    def test_wave_shading_stays_steady_through_motion_and_blink(self):
        app = QApplication.instance() or QApplication([])
        art = PenguinArt()
        # Start on the closed drawing to exercise lazy reference creation.
        closed = art.frame("wave", 0, step=14/16).toImage()
        frames = [art.frame("wave", 0, step=i/16).toImage() for i in range(16)]
        for frame in frames:
            for rect in [(116, 60, 148, 60), (102, 125, 30, 90),
                         (160, 232, 60, 57), (130, 310, 125, 36)]:
                self.assertEqual(frame.copy(*rect), frames[0].copy(*rect))
        wing = (255, 158, 70, 120)
        self.assertNotEqual(frames[0].copy(*wing), frames[11].copy(*wing))
        for frame in frames[13:]:
            self.assertEqual(frame.copy(*wing), frames[11].copy(*wing))
        eyes = (145, 136, 90, 31)
        self.assertNotEqual(closed.copy(*eyes), frames[11].copy(*eyes))
        self.assertEqual(closed, PenguinArt().frame("wave", 0, step=14/16).toImage())

    def test_wave_revealed_hair_and_lift_direction(self):
        app = QApplication.instance() or QApplication([])
        art = PenguinArt()
        frames = [art.frame("wave", 0, step=i / 16).toImage() for i in range(16)]
        # The same hair is visible above the lowered flipper and below the
        # raised one. Only compare regions outside its sweep for each pose.
        for rect, subset in [((249, 165, 21, 13), frames[:6]),
                             ((262, 181, 23, 14), frames[:6]),
                             ((259, 254, 24, 23), frames[6:])]:
            for frame in subset:
                self.assertEqual(frame.copy(*rect), subset[0].copy(*rect))
        heights = []
        for index in WAVE_ORDER[1:13]:
            frame = frames[index]
            tip = [y for y in range(140, 292) for x in range(275, 310)
                   if (color := frame.pixelColor(x, y)).alpha() > 150
                   and color.blue() - color.red() > 20]
            heights.append(sum(tip) / len(tip))
        self.assertEqual(heights, sorted(heights, reverse=True))

    def test_all_cels_and_transparent_edges(self):
        app = QApplication.instance() or QApplication([])
        art = PenguinArt()
        for name, (_, _, order, times) in ACTIONS.items():
            self.assertEqual(len(order), len(times))
            for index in set(order):
                frame = art.frame(name, 0, step=int(index) / (16 if name == "wave" else 4)).toImage()
                self.assertFalse(frame.isNull())
                self.assertTrue(frame.hasAlphaChannel())
                self.assertGreater(frame.pixelColor(192, 190).alpha(), 200)
                for pos in (0, 383):
                    self.assertEqual(frame.pixelColor(pos, 192).alpha(), 0)
                    self.assertEqual(frame.pixelColor(192, pos).alpha(), 0)
        self.assertEqual(cel("dragged", 0), 0)
        for n in range(1, 20):
            self.assertNotEqual(cel("dragged", n * DURATION["dragged"]), 0)
