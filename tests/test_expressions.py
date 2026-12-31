"""Validate native frame playback and mouse-driven transitions in real Qt."""
import os
import unittest
from hashlib import sha256
from itertools import combinations, groupby
from unittest.mock import patch, PropertyMock
from zipfile import ZipFile

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QPixmap, QTransform
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from pet.animation import AnimationEngine
from pet.motion.action_clips import ActionClips, ROOT
from pet.motion.expression_frames import PREVIOUS, source
from pet.motion.repertoire import CHEEK_ACTIONS, TAKES, cheek_route
from pet.motion.sleep_timeline import GET_UP, SETTLE, SIT_DOWN
from pet.motion.expressions import ASK_AFTER, STEP_SECONDS, scene, during, discovery_expression
from pet.explore.exploration import Discovery, VideoMoment
from pet.motion.expressions import DURATION, FPS, DIRECTIONAL, MENU
from pet.motion.rig_animator import RigAnimator
from pet.resources import DAFEIYU_DIR
from pet.window import PetWindow


class TestExpressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch("pet.window._load_config", return_value={}):
            self.window = w = PetWindow()
        self.engine = e = AnimationEngine(str(DAFEIYU_DIR))
        e.set_state("idle")
        e.set_idle_sleep_ms(120000)
        self.rig = r = RigAnimator(e, w, DAFEIYU_DIR / "rig", use_clips=True)
        self.expr = r.expressions
        w.interaction_started.connect(e.notify_user_activity)
        w.interaction_started.connect(r.notify_user_activity)
        w.pet_tapped.connect(e.notify_pet_tap)
        w.pet_tapped.connect(r.notify_tap)
        w.face_tapped.connect(r.touch_face)
        r.frame_changed.connect(w.set_pixmap)
        w.show()
        self.app.processEvents()
        r.set_enabled(True)
        r.timer.stop()
        self.point = QPoint(w.width()//3, w.height()//3)
        self.head = w.mapToGlobal(self.point)
        self.far = self.head - QPoint(600, 0)

    def tearDown(self):
        self.rig.stop()
        self.window.close()
        self.window.deleteLater()
        self.engine.deleteLater()
        self.app.processEvents()

    def tick(self, seconds, location=None):
        with patch("pet.motion.rig_animator.QCursor.pos", return_value=location or self.far):
            self.rig._paint(seconds)

    def test_menu_lists_all_actions_and_plays_once(self):
        self.window.contextMenuEvent(None)
        self.app.processEvents()
        popup = QApplication.activePopupWidget()
        next(b for b in popup.findChildren(QPushButton) if b.text() == "鲸鲸动作").click()
        menu = self.expr.menu
        labels = [a.text() for group in menu.actions() for a in group.menu().actions()]
        names = {label: name for items in MENU.values() for label, name in items.items()}
        self.assertEqual(labels, list(names))
        self.assertEqual(set(names.values()), set(DURATION))
        self.assertEqual(len(names), 61)
        group = next(a for a in menu.actions() if a.text() == '小馋猫')
        sub = group.menu()
        menu.setActiveAction(group)
        QTest.keyClick(menu, Qt.Key_Right)
        self.app.processEvents()
        self.assertTrue(sub.isVisible())
        QTest.mouseClick(sub, Qt.LeftButton, pos=sub.actionGeometry(sub.actions()[0]).center())
        self.assertIsNone(self.expr.menu)
        self.tick(.4)
        self.assertEqual(self.expr.name, "stash")
        self.assertEqual(self.rig.clips.name, "shy")
        self.tick(4.15)
        self.assertEqual(self.rig.clips.name, "idle")
        self.assertEqual(self.expr.name, "")

    def test_full_sequence_uses_existing_cels(self):
        player = ActionClips()
        self.addCleanup(player.reset)
        archives = {}
        for name, sec in DURATION.items():
            for left in ([False, True] if name in DIRECTIONAL else [False]):
                with self.subTest(name=name, left=left):
                    for tick in range(round(sec*FPS)):
                        t = tick / FPS
                        clip, index, flip = source(name, t, left)
                        if name in TAKES:
                            folder = 'illustrated/left/' if left and name in CHEEK_ACTIONS else 'illustrated/'
                            self.assertEqual(clip, folder + name)
                        else:
                            self.assertIn(clip, {"idle", "shy", "angry", "tap", "wave", "look", "hop", "done"})
                        if clip not in archives:
                            archives[clip] = ZipFile(ROOT / (clip + ".zip"))
                            self.addCleanup(archives[clip].close)
                        self.assertIn(str(index), archives[clip].NameToInfo)
                        frame = player.expression(name, t, left)
                        self.assertEqual(player.key, (clip, index, flip))
                        self.assertTrue(frame.hasAlphaChannel())
                        self.assertEqual((frame.width(), frame.height()), (360, 360))
                        if tick % 6:
                            continue
                        expected = QPixmap()
                        self.assertTrue(expected.loadFromData(archives[clip].read(str(index)), "WEBP"))
                        if flip:
                            expected = expected.transformed(QTransform().scale(-1, 1))
                        self.assertEqual(player.frame.toImage(), expected.toImage())
                        if name in TAKES:
                            # No character layers, procedural expressions or prop overlays.
                            self.assertEqual(frame.toImage(), expected.toImage())
                        else:
                            for region in [(113, 100, 130, 95), (85, 277, 190, 56)]:
                                self.assertEqual(frame.copy(*region).toImage(), expected.copy(*region).toImage())

    def test_distinct_native_actions_cannot_repackage_the_same_cels(self):
        # Ignore speed, mirroring, direction and decorative overlays. The old
        # "proud/happy", "joy/mastered" and "hurt/ignored" pairs failed this.
        sources = {name: {source(name, i/FPS)[:2] for i in range(round(sec*FPS))}
                   for name, sec in DURATION.items()}
        for a, b in combinations(sources, 2):
            common = sources[a] & sources[b]
            self.assertLess(len(common)/len(sources[a] | sources[b]), .55, (a, b))

    def test_new_sequences_play_every_cel_once_in_order(self):
        self.assertEqual(len(TAKES), 49)
        self.assertEqual({p.stem for p in (ROOT / 'illustrated').glob('*.zip')}, set(TAKES))
        self.assertEqual({p.stem for p in (ROOT / 'illustrated/left').glob('*.zip')}, {'dodge', 'counter'})
        for name, take in TAKES.items():
            with self.subTest(name=name):
                cheek = name in ('dodge', 'counter')
                self.assertEqual(take.count, 90 if cheek else 48)
                self.assertEqual(DURATION[name], take.duration)
                self.assertGreaterEqual(take.duration, 3)
                self.assertLess(take.duration, 4)
                brisk = {'joy', 'shock', 'aha', 'giggle', 'after_drop'}
                exposures = np.diff((0, *take.ends))
                if cheek:
                    self.assertEqual(take.clock, 30)
                    self.assertEqual(list(exposures), [1] * 90)
                else:
                    self.assertGreaterEqual(min(exposures), 3)
                    self.assertLessEqual(max(exposures), FPS // (16 if name in brisk else 12))
                for hz in (30, 60):
                    sampled = (source(name, t / hz)[1] for t in range(round(take.duration * hz)))
                    self.assertEqual([i for i, _ in groupby(sampled)], list(range(take.count)))
                for left in (True, False):
                    sequence = [source(name, tick / FPS, left)
                                for tick in range(round(take.duration * FPS))]
                    folder = 'illustrated/left/' if left and cheek else 'illustrated/'
                    expected = [(folder + name, i, left and take.toward and not cheek)
                                for i in range(take.count)]
                    self.assertEqual([key for key, _ in groupby(sequence)], expected)
                    self.assertEqual(source(name, take.duration, left), expected[-1])

    def test_illustrated_cels_are_unique_transparent_complete_frames(self):
        player = ActionClips()
        self.addCleanup(player.reset)
        seen = {}
        with patch.object(player.accents, 'apply', side_effect=AssertionError('painted overlay')):
            for name, take in TAKES.items():
                for i in range(take.count):
                    with self.subTest(name=name, cel=i):
                        frame = player.expression(name, take.ends[i-1] / take.clock if i else 0)
                        self.assertIs(frame, player.frame)
                        if not i:
                            self.assertEqual(player.archive.namelist(), [str(n) for n in range(take.count)])
                        img = frame.toImage()
                        digest = sha256(img.constBits()).digest()
                        self.assertNotIn(digest, seen, (name, i, seen.get(digest)))
                        seen[digest] = (name, i)
                        alpha = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(360, 360, 4)[:, :, 3]
                        self.assertGreater(np.count_nonzero(alpha > 125), 19000)
                        self.assertLess(np.count_nonzero(alpha > 125), 72000)
                        self.assertFalse(alpha[[0, -1], :].any() or alpha[:, [0, -1]].any())
                        expected = QPixmap()
                        self.assertTrue(expected.loadFromData(player.archive.read(str(i)), 'WEBP'))
                        self.assertEqual(img, expected.toImage())

    def test_hair_colour_and_opacity_across_illustrated_sequences(self):
        # Measure the blue midtones only. Exclude dark outlines, bright glints,
        # skin and lace. A dim or translucent cel flashes on a light desktop.
        def hair(pixmap):
            img = pixmap.toImage().convertToFormat(QImage.Format_RGBA8888)
            rgba = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(-1, 4).astype(np.int16)
            r, g, b, a = rgba.T
            return rgba[(a > 206) & (b > g + 19) & (b > r + 28) & (r < 155) & (b < 212)]

        clips = self.rig.clips
        reference = np.median(hair(clips._sample('idle', 5, False))[:, :3], axis=0)
        for name, take in TAKES.items():
            last = None
            for i in range(take.count):
                with self.subTest(name=name, cel=i):
                    pixels = hair(clips._sample('illustrated/' + name, i, False))
                    self.assertGreater(pixels[:, 3].mean(), 253)
                    if i in (0, take.count - 1):
                        colour = np.median(pixels[:, :3], axis=0)
                        self.assertLessEqual(np.max(np.abs(colour - reference)), 6)
                    light = pixels[:, :3].mean(axis=0) @ [.2126, .7152, .0722]
                    if last is not None:
                        self.assertLess(abs(light - last), 2.5)
                    last = light

    def test_browsing_loops_with_prop_and_finishes_after_work(self):
        self.rig.set_exploring(True)
        loops = {'video': (9, 35), 'study': (9, 40), 'listen': (7, 42)}
        for name, (first, stop) in loops.items():
            during(self.rig, name)
            self.tick(.04)
            self.assertEqual(self.rig.clips.key, source(name, 0))
            seen = []
            for i in range(250):
                self.tick(.032)
                if i > 100:
                    seen.append(self.rig.clips.key[1])
            self.assertEqual(set(seen), set(range(first, stop)))
            order = [i for i, _ in groupby(seen)]
            for a, b in zip(order, order[1:]):
                self.assertEqual(b, first if a == stop - 1 else a + 1)
        age = self.expr.browsing_age
        self.rig.set_exploring(False)
        self.tick(.04)
        self.assertEqual(self.rig.clips.key, source('listen', age + .04))
        self.tick(DURATION['listen'] - age - .08)
        self.assertEqual(self.rig.clips.key, ('illustrated/listen', TAKES['listen'].count - 1, False))
        self.tick(.08)
        self.assertEqual(self.rig.clips.name, 'idle')

    def test_late_timer_callbacks_keep_drawings_in_order(self):
        self.rig.idle_behavior.enabled = False
        for name in ('offer', 'dodge', 'counter', 'request', 'turn'):
            with self.subTest(name=name), patch('pet.motion.rig_animator.QCursor.pos', return_value=self.far):
                if name == 'turn':
                    self.engine.set_state('sleep')
                    self.tick(0)
                    self.tick(53.9)
                else:
                    self.expr.play(name)
                # The menu mirrors the original head-tap clip to keep the
                # bow on the same side as the idle drawing.
                frames = (source(name, i / FPS, left=name == 'request')
                          for i in range(round(DURATION[name] * FPS)))
                expected = [k for k, _ in groupby(frames)]
                shown = []
                now = self.rig._last_tick
                for i in range(320):
                    now += .19 if i % 23 == 0 else .016
                    with patch('pet.motion.rig_animator.time.monotonic', return_value=now):
                        self.rig._tick()
                    key = self.rig.clips.key
                    if key[0] == expected[0][0]:
                        shown.append(key)
                    elif shown:
                        break
                self.assertEqual([k for k, _ in groupby(shown)], expected)

    def test_automatic_sleep_reaches_every_drawing_at_runtime_timer_intervals(self):
        self.engine.set_state("sleep")
        self.tick(0)
        self.tick(9.64)
        self.assertEqual(self.rig.timer.interval(), self.rig.QUIET_FRAME_MS)
        shown = []
        for _ in range(300):
            if self.rig.clips.age >= 14:
                break
            self.tick(self.rig.timer.interval() / 1000)
            name, index, _ = self.rig.clips.key
            if name == 'illustrated/plush':
                self.assertEqual(self.rig.timer.interval(), self.rig.ACTIVE_FRAME_MS)
                shown.append(index)
        self.assertEqual([i for i, _ in groupby(shown)], list(range(TAKES['plush'].count)))
        self.assertEqual(self.rig.timer.interval(), self.rig.QUIET_FRAME_MS)

    def test_menu_sleep_includes_sitting_down_and_waking_up(self):
        for name in ('turn', 'dream', 'plush'):
            self.expr.play(name)
            self.tick(.1)
            self.assertEqual(self.rig.clips.name, 'start')
            self.tick(SIT_DOWN)
            self.assertEqual(self.rig.clips.key, source(name, .1))
            self.tick(DURATION[name])
            self.assertEqual(self.rig.clips.name, 'sleep')
            self.assertEqual(self.rig.clips.key[2], name == 'turn')
            self.tick(SETTLE)
            self.assertEqual(self.rig.clips.name, 'wake')
            self.assertEqual(self.rig.clips.key[2], name == 'turn')
            self.tick(GET_UP)
            self.assertEqual(self.rig.clips.name, 'idle')
            self.assertEqual(self.engine.current_phase, 'idle')

    def test_request_changes_at_native_cadence_in_both_directions(self):
        player = ActionClips()
        self.addCleanup(player.reset)
        self.assertEqual(DURATION["request"], 3.5)
        for left in (False, True):
            previous = None
            for tick in range(round(DURATION["request"] * FPS)):
                image = player.expression("request", tick / FPS, left).toImage()
                # Compare decoded pixels, since distinct ZIP entries may be duplicates.
                if previous is not None:
                    changed = tick * 24 // FPS != (tick - 1) * 24 // FPS
                    self.assertEqual(image != previous, changed, (left, tick))
                previous = image

    def test_head_tap_continues_forward_from_every_request_pose(self):
        for left in (False, True):
            for tick in range(round(DURATION["request"] * FPS)):
                age = tick / FPS
                pose = source("request", age, left)
                self.assertEqual(source("nuzzle", 0, left, age), pose)
                steps = [source("nuzzle", i / FPS, left, age)[1] for i in range(40)]
                self.assertEqual(steps, sorted(steps))
                self.assertGreater(steps[2], pose[1])

    def test_link_starts_on_the_exact_visible_frame(self):
        player = ActionClips()
        self.addCleanup(player.reset)
        for name, previous in PREVIOUS.items():
            for left in ([False, True] if name in DIRECTIONAL else [False]):
                for age in (1.07, 1.44, 2.32, 2.57):
                    with self.subTest(name=name, age=age, left=left):
                        end = player.expression(previous, age, left).toImage()
                        begin = player.expression(name, 0, left, age).toImage()
                        self.assertEqual(end, begin)

    def test_accents_never_leak_into_the_cached_original(self):
        player = ActionClips()
        self.addCleanup(player.reset)
        snack = player.expression("stash", 2.42)
        clip, index, mirror = player.key
        clean = player.sample(clip, index/24, mirror)
        self.assertNotEqual(snack.toImage(), clean.toImage())
        raw = QPixmap()
        with ZipFile(ROOT / (clip + ".zip")) as pack:
            self.assertTrue(raw.loadFromData(pack.read(str(index)), "WEBP"))
        self.assertEqual(clean.toImage(), raw.toImage())

    def test_auto_peek_then_approach_has_a_directional_bridge(self):
        self.rig.idle_behavior.force_action("peek")
        self.tick(0)
        self.tick(1.1)
        self.assertEqual((self.expr.name, self.expr.side), ("peek", -1))
        before = self.rig.clips.key
        self.tick(.02, self.head)
        self.assertEqual((self.expr.name, self.expr.side), ("aloof", -1))
        self.assertEqual(self.rig.clips.key, before)
        self.tick(.8, self.head)
        self.assertGreater(self.rig.clips.key[1], 121)
        self.tick(1.8, self.head)
        self.assertFalse(self.expr.name)

    def test_hover_head_click_link_and_cooldown(self):
        for _ in range(9):
            self.tick(.1, self.head)
        self.assertEqual(self.expr.name, "request")
        self.tick(1.3, self.head)
        key = self.rig.clips.key
        QTest.mousePress(self.window, Qt.LeftButton, pos=self.point)
        self.tick(.13, self.head)
        self.assertEqual(self.rig.clips.key, key)
        QTest.mouseRelease(self.window, Qt.LeftButton, pos=self.point)
        self.tick(.04, self.head)
        self.assertEqual((self.expr.name, self.expr.side), ("nuzzle", -1))
        self.assertAlmostEqual(self.expr.from_age, 1.3)
        self.assertEqual(self.rig.clips.name, "tap")
        self.tick(2.6, self.head)
        for _ in range(16):
            self.tick(.1, self.head)
        self.assertEqual(self.expr.name, "")
        self.expr.cooldown = 0
        for _ in range(11):
            self.tick(.1, self.head)
        self.assertEqual(self.expr.name, "")
        self.tick(.1, self.far)
        for _ in range(11):
            self.tick(.1, self.head)
        self.assertEqual(self.expr.name, "request")

    def test_caught_snacks_and_rapid_cheeks(self):
        self.expr.play("stash")
        self.tick(2.42)
        QTest.mouseClick(self.window, Qt.LeftButton, pos=QPoint(70, 97))
        self.tick(.24)
        self.assertEqual(self.expr.name, "guilty")
        self.assertAlmostEqual(self.expr.from_age, 2.42)
        self.assertEqual(self.rig.clips.name, "shy")
        self.tick(3)
        for _ in range(3):
            QTest.mouseClick(self.window, Qt.LeftButton, pos=QPoint(75, 86))
        self.tick(.32)
        self.assertEqual(self.expr.name, "pout")
        self.assertEqual(self.rig.clips.name, "angry")
        self.assertEqual(self.window._speech_popup.reply.text, "别吵别吵")

    def test_doze_does_not_delay_sleep_or_repeat(self):
        with patch.object(AnimationEngine, "sleep_in_ms", new_callable=PropertyMock, return_value=3800):
            with patch.object(self.engine, "notify_user_activity") as reset:
                self.tick(.01)
                self.assertEqual(self.expr.name, "nod")
                self.tick(3.8)
                self.tick(.03)
                self.assertFalse(self.expr.name)
                reset.assert_not_called()
        self.engine.set_state("sleep")
        self.tick(.1)
        self.assertEqual(self.rig.clips.name, "start")

    def test_rice_ball_and_yawn_use_the_illustrated_sequences_automatically(self):
        self.rig.idle_behavior.force_action("stuffed")
        self.tick(0)
        self.assertEqual(self.rig.clips.name, "illustrated/stuffed")
        self.tick(DURATION["stuffed"])
        self.expr.before_bed = 2
        with patch.object(AnimationEngine, "sleep_in_ms", new_callable=PropertyMock, return_value=10000):
            self.tick(.05)
            self.assertEqual(self.rig.clips.name, "illustrated/yawn")
            self.tick(DURATION["yawn"])
            self.assertFalse(self.expr.name)

    def test_new_idle_gesture_does_not_displace_nod(self):
        with patch.object(AnimationEngine, "sleep_in_ms", new_callable=PropertyMock, return_value=6500):
            self.rig.idle_behavior.force_action("stash")
            self.tick(0)
            self.assertFalse(self.expr.name)
            self.assertFalse(self.rig.idle_behavior.active)
        self.engine.set_idle_sleep_ms(0)
        self.rig.idle_behavior.force_action("stash")
        self.tick(0)
        self.assertEqual(self.expr.name, "stash")

    def test_pride_never_preempts_work_drag_or_penguin(self):
        self.rig.show_pride()
        self.tick(.27)
        self.assertEqual(self.expr.name, "proud")
        self.assertEqual(self.rig.clips.name, "wave")
        self.rig.set_work_mode(True)
        self.rig.set_work_action("typing")
        self.rig.show_pride()
        self.tick(.13)
        self.assertEqual(self.rig.clips.name, "typing")
        self.rig.set_work_mode(False)
        self.expr.play("sneeze")
        self.engine.begin_drag()
        self.rig.notify_drag_started()
        self.assertFalse(self.expr.name)
        self.assertEqual(self.rig.clips.name, "drag")
        self.rig.set_enabled(False)
        self.window.set_character("penguin")
        self.rig.show_pride()
        self.assertFalse(self.expr.name)
        self.assertIsNone(self.rig.clips.archive)

    def auto_request(self):
        self.window.move(350, 280)
        self.far = self.window.mapToGlobal(QPoint(-240, 0))
        self.expr.absence = ASK_AFTER - .1
        self.tick(.15)
        self.assertTrue(self.expr.initiated)
        self.assertEqual(self.expr.name, 'request')
        self.assertIsNotNone(self.expr.walk)

    def test_unanswered_request_steps_back_and_does_not_delay_sleep(self):
        with patch.object(self.engine, 'notify_user_activity') as reset:
            self.auto_request()
            origin = self.window.pos()
            self.tick(STEP_SECONDS)
            self.assertLess(self.window.x(), origin.x())
            self.assertLessEqual(origin.x()-self.window.x(), 36)
            self.tick(DURATION['request'])
            self.assertEqual(self.expr.name, 'hurt')
            scene(self.rig, 'listen')
            self.assertEqual(self.expr.name, 'hurt')
            self.tick(DURATION['hurt'])
            self.tick(STEP_SECONDS)
            self.assertEqual(self.window.pos(), origin)
            self.assertFalse(self.expr.name)
            self.expr.absence = 90.
            self.tick(.04)
            self.assertFalse(self.expr.name)
            reset.assert_not_called()

    def test_auto_request_contact_continues_and_can_be_interrupted(self):
        self.auto_request()
        self.tick(STEP_SECONDS)
        self.tick(1.7)
        pos = self.window.pos()
        before = self.window._last_original_pixmap.toImage()
        QTest.mouseClick(self.window, Qt.LeftButton, pos=self.point)
        self.tick(0, self.window.mapToGlobal(self.point))
        self.assertEqual(self.expr.name, 'nuzzle')
        self.assertEqual(self.window._last_original_pixmap.toImage(), before)
        self.tick(2.55)
        self.assertEqual(self.expr.name, 'stay')
        self.rig.set_work_mode(True)
        self.tick(.2)
        self.assertFalse(self.expr.name)
        self.assertEqual(self.window.pos(), pos)

    def test_never_walks_out_of_bounds_or_requests_while_busy(self):
        self.window.move(self.window.screen().availableGeometry().topLeft())
        self.far = self.window.mapToGlobal(QPoint(-200, 0))
        self.expr.absence = ASK_AFTER
        self.tick(.04)
        self.assertEqual(self.expr.name, 'request')
        self.assertIsNone(self.expr.walk)
        self.expr.reset()
        with patch.object(AnimationEngine, 'sleep_in_ms', new_callable=PropertyMock, return_value=6800):
            self.expr.absence = ASK_AFTER
            self.tick(.04)
            self.assertFalse(self.expr.name)
        self.rig.set_pomodoro('focus')
        self.expr.absence = ASK_AFTER
        self.tick(.05)
        self.assertFalse(self.expr.name)
        self.rig.set_pomodoro('idle')
        self.expr.absence = ASK_AFTER
        self.tick(31.)
        self.assertFalse(self.expr.name)
        self.tick(.04)
        self.assertFalse(self.expr.name)

    def test_illustrated_cheek_reactions_face_the_clicked_side(self):
        for direction in (-1, 1):
            self.rig.face.clear()
            folder = 'illustrated/left/' if direction < 0 else 'illustrated/'
            self.rig.touch_face('cheek', direction)
            self.tick(.15)
            self.assertEqual(self.rig.clips.key, (folder + 'dodge', 4, False))
            self.rig.touch_face('cheek', direction)
            self.tick(0)
            self.assertEqual(self.expr.name, 'counter')
            self.assertEqual(self.rig.clips.key, (folder + 'dodge', 5, False))
            seen = [self.rig.clips.key]
            for _ in range(len(self.expr.cheek_frames) - 1):
                self.tick(1 / 30)
                seen.append(self.rig.clips.key)
            self.assertEqual(tuple(seen), self.expr.cheek_frames)
            self.assertEqual(seen[-1], (folder + 'counter', 89, False))
            self.assertEqual(len(set(seen)), len(seen))
            self.assertEqual([k for k, _ in groupby(clip for clip, _, _ in seen)],
                             [folder + 'dodge', folder + 'counter'])
            self.assertFalse(any(mirror for _, _, mirror in seen))
            self.tick(.04)
            self.assertEqual(self.rig.clips.key, ('idle', 3, False))
            self.tick(.04)
            self.assertEqual(self.rig.clips.key, ('idle', 4, False))

    def test_cheek_timer_targets_next_drawing_without_accumulating_roundoff(self):
        self.rig.idle_behavior.enabled = False
        for name in CHEEK_ACTIONS:
            self.expr.start(name)
            self.rig._paint(0)
            start = self.rig._last_tick
            now = start
            with patch('pet.motion.rig_animator.QCursor.pos', return_value=self.far):
                seen = [0]
                for _ in range(200):
                    now += self.rig.timer.interval() / 1000
                    with patch('pet.motion.rig_animator.time.monotonic', return_value=now):
                        self.rig._tick()
                    if self.expr.name != name:
                        break
                    i = self.rig.clips.key[1]
                    if i != seen[-1]:
                        self.assertAlmostEqual(now - start, i / 30, delta=.0011)
                        seen.append(i)
                self.assertEqual(seen, list(range(90)))
                self.assertAlmostEqual(now - start, 3, delta=.0011)

    def test_cheek_late_callback_does_not_flash_the_next_cel(self):
        self.rig.idle_behavior.enabled = False
        self.expr.start('dodge')
        self.rig._paint(0)
        now = self.rig._last_tick
        # Stall halfway through a drawing, then resume at the normal cadence.
        with patch("pet.motion.rig_animator.QCursor.pos", return_value=self.far):
            for dt, expected in ((.016, 0), (.095, 1), (.016, 1), (.018, 2)):
                now += dt
                with patch("pet.motion.rig_animator.time.monotonic", return_value=now):
                    self.rig._tick()
                self.assertEqual(self.rig.clips.key[1], expected)
                if dt == .095:
                    self.assertGreaterEqual(self.rig.timer.interval(), 33)

    def test_cheek_slow_paint_leaves_the_new_cel_visible(self):
        self.rig.idle_behavior.enabled = False
        self.expr.start('dodge')
        self.rig._paint(0)
        now = self.rig._last_tick
        with patch("pet.motion.rig_animator.QCursor.pos", return_value=self.far), \
                patch("pet.motion.rig_animator.time") as clock:
            clock.monotonic.return_value = now + .016
            self.rig._tick()
            clock.monotonic.side_effect = (now + .034, now + .121)
            self.rig._tick()
            self.assertEqual(self.rig.clips.key[1], 1)
            self.assertGreaterEqual(self.rig.timer.interval(), 32)

    def test_cheek_prefetch_switches_sides_without_showing_the_old_target(self):
        player = self.rig.clips
        start = source('dodge', 1., True)
        left = tuple(source('counter', i / 30, True) for i in range(10, 19))
        right = tuple(source('counter', i / 30, False) for i in range(10, 19))
        player.cheek_frame((start,) + left, 0)
        self.assertEqual(tuple(player._ahead), left[:4])
        player.cheek_frame((start,) + right, 0)
        self.assertEqual(player.key, start)
        self.assertEqual(tuple(player._ahead), right[:4])
        player._ahead[right[0]].result(timeout=5)
        with patch.object(player, '_decode', side_effect=AssertionError("unexpected synchronous decode")):
            ready = player.cheek_frame(right, 0)
        self.assertEqual(player.key, right[0])
        self.assertEqual(ready.toImage(), player._decode(right[0][1]).toImage())
        player.reset()
        self.assertFalse(player._ahead)
        self.assertIsNone(player._reader)

    def test_cheek_drawings_are_independent_at_30_fps(self):
        player = self.rig.clips
        seen = set()
        for name in ('counter', 'dodge'):
            for left in (True, False):
                for i in range(90):
                    frame = player.expression(name, i / 30, left)
                    self.assertEqual(player.key, source(name, i / 30, left))
                    self.assertEqual(player.key[1:], (i, False))
                    img = frame.toImage().convertToFormat(QImage.Format_RGBA8888)
                    digest = sha256(img.constBits()).digest()
                    self.assertNotIn(digest, seen)
                    seen.add(digest)
                    rgba = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(360, 360, 4)
                    alpha = rgba[:, :, 3]
                    self.assertGreater((alpha > 125).sum(), 19000)
                    self.assertFalse(alpha[[0, -1], :].any() or alpha[:, [0, -1]].any())
                    player.expression(name, (i + .99) / 30, left)
                    self.assertEqual(player.key[1], i)

    def test_late_cheek_contact_and_switching_sides(self):
        for left in (True, False):
            approach = cheek_route('dodge', left, ('idle', 167, False))
            self.assertEqual(approach[0], ('idle', 173, False))
            for other in (left, not left):
                for i in range(45):
                    current = source('dodge', i / 30, left)
                    path = cheek_route('counter', other, current)
                    self.assertEqual(path[-1], source('counter', 3, other))
                    self.assertNotIn(current, path)
                    self.assertFalse(any(c == 'idle' or flip for c, _, flip in path))
                    self.assertEqual(len(path), len(set(path)))

    def test_cheek_contact_during_turn_keeps_both_hands_in_order(self):
        self.rig.clips._sample('idle', 167, False)
        self.rig.touch_face('cheek', -1)
        self.tick(0)
        self.assertEqual(self.rig.clips.key, ('idle', 173, False))
        self.expr.press()
        self.rig.touch_face('cheek', 1)
        route = self.expr.cheek_frames
        self.assertEqual([name for name, _ in groupby(key[0] for key in route)],
                         ['idle', 'illustrated/left/dodge', 'illustrated/counter'])
        self.assertNotIn(('idle', 173, False), route)

    def test_cheek_cels_keep_head_shadows_and_feet_steady(self):
        # At source resolution a local change in the bangs can disappear
        # in a whole-character colour average. Include both side locks.
        poses = {}
        for left in (True, False):
            for name in CHEEK_ACTIONS:
                centres = []
                for i in range(90):
                    key = source(name, i / 30, left)
                    img = self.rig.clips._sample(*key).toImage().convertToFormat(QImage.Format_RGBA8888)
                    rgba = np.frombuffer(img.constBits(), np.uint8).reshape(360, 360, 4)
                    opaque = rgba[:, :, 3] > 125
                    head = np.where(opaque[72:151])[1].mean()
                    centres.append(head)
                    self.assertLess(abs(head - 176), 3, key)
                    r, g, b, a = rgba[320:].transpose(2, 0, 1)
                    shoes = np.where((a > 135) & (r < 65) & (g < 80) & (b < 115))[1]
                    self.assertGreater(len(shoes), 0, key)
                    self.assertLessEqual(abs(int(shoes.min()) - 148), 2, key)
                    self.assertLessEqual(abs(int(shoes.max()) - 200), 2, key)
                    self.assertLessEqual(abs(int(np.where(opaque)[0].max()) - 329), 1, key)
                    rgb = rgba[:, :, :3]
                    brightness = np.array([region.mean((0, 1)) @ [.2126, .7152, .0722]
                                           for region in (rgb[116:153, 145:194], rgb[155:196, 107:122],
                                                          rgb[141:182, 220:230])])
                    # Copy the samples before Qt releases the image buffer.
                    poses[key] = (head, opaque[:152].copy(), brightness, rgb[101:154, 123:215].astype(np.int16))
                self.assertLess(np.ptp(centres), 3, (name, left))

        def check(keys):
            for a, b in zip(keys, keys[1:]):
                head, silhouette, light, fringe = poses[a]
                next_head, next_silhouette, next_light, next_fringe = poses[b]
                self.assertLess(abs(next_head - head), 1.5, (a, b))
                self.assertLess(np.count_nonzero(next_silhouette != silhouette), 220, (a, b))
                self.assertLess(np.abs(next_light - light).max(), 3, (a, b))
                self.assertLess(np.abs(next_fringe - fringe).mean(), 5, (a, b))

        for left in (True, False):
            for name in CHEEK_ACTIONS:
                check([source(name, i / 30, left) for i in range(90)])
            first = source('dodge', 0, left)
            for target in (True, False):
                check((first,) + cheek_route('counter', target, first))
                late = source('dodge', 80 / 30, left)
                route = cheek_route('counter', target, late)
                self.assertEqual(route[:9], tuple(source('dodge', i / 30, left) for i in range(81, 90)))
                self.assertEqual(route[9], source('counter', 0, target))
                check((late,) + route)

    def test_cheek_hands_guard_then_poke_towards_the_click(self):
        def skin(name, i, left, rows, columns):
            frame = self.rig.clips.expression(name, i / 30, left)
            img = frame.toImage().convertToFormat(QImage.Format_RGBA8888)
            rgba = np.frombuffer(img.constBits(), np.uint8).reshape(360, 360, 4)
            r, g, b, a = rgba[rows, columns].astype(np.int16).transpose(2, 0, 1)
            return np.where((a > 190) & (r > 189) & (g > 130) & (r > b + 15))

        for left, columns in [(True, slice(80, 136)), (False, slice(206, 262))]:
            # A stationary body alone must not pass. Both fists rise and
            # settle, and the fingertip moves beyond the cheek, then back.
            for half in (slice(105, 170), slice(174, 240)):
                heights = []
                for i in (4, 42, 80):
                    y, _ = skin('dodge', i, left, slice(213, 277), half)
                    self.assertGreater(len(y), 75, (left, i, half))
                    heights.append(np.median(y))
                self.assertGreater(min(heights[0], heights[2]) - heights[1], 33)
            areas, widths = [], []
            for i in range(31, 36):
                y, x = skin('counter', i, left, slice(220, 262), columns)
                self.assertGreater(len(x), 110, (left, i))
                self.assertLessEqual(np.ptp(y), 18, (left, i))
                self.assertLessEqual(np.ptp(x), 24, (left, i))
                if left:
                    self.assertLessEqual(x.min() + columns.start, 104, i)
                else:
                    self.assertGreaterEqual(x.max() + columns.start, 230, i)
                areas.append(len(x))
                widths.append(np.ptp(x))
            self.assertLess(max(areas) / min(areas), 1.4)
            self.assertGreaterEqual(max(widths), 16)
            tip = slice(80, 110) if left else slice(229, 262)
            for i in (0, 75, 89):
                self.assertLess(len(skin('counter', i, left, slice(220, 255), tip)[0]), 10)

    def test_cheek_repaints_clear_previous_opaque_pixels(self):
        # Render successive window frames into the *same* nonempty surface.
        dpr = self.window.devicePixelRatioF()
        canvas = QImage(self.window.size() * dpr, QImage.Format_ARGB32_Premultiplied)
        canvas.setDevicePixelRatio(dpr)
        canvas.fill(Qt.red)
        for left in (False, True):
            for name in ('dodge', 'counter'):
                take = TAKES[name]
                for i in range(take.count):
                    self.window.set_pixmap(self.rig.clips.expression(name, i / take.clock, left))
                    self.window.render(canvas)
                    rendered = canvas.convertToFormat(QImage.Format_RGBA8888)
                    expected = self.window.label.pixmap().toImage().convertToFormat(QImage.Format_RGBA8888)
                    self.assertEqual(rendered.size(), expected.size())
                    self.assertTrue(rendered.constBits() == expected.constBits(), (name, left, i))

    def test_cheeks_chain_and_hug(self):
        for expected in ('dodge', 'counter', 'pout'):
            QTest.mouseClick(self.window, Qt.LeftButton, pos=QPoint(75,86))
            self.tick(.04)
            self.assertEqual(self.expr.name, expected)
        self.window._dismiss_speech_bubble()
        self.expr.play('hug')
        self.tick(.9)
        QTest.mouseClick(self.window, Qt.LeftButton, pos=self.point)
        self.tick(.04)
        self.assertEqual(self.expr.name, 'blush')

    def test_settles_after_landing_and_real_sleep_transitions(self):
        self.engine.begin_drag()
        self.rig.notify_drag_started()
        self.engine.end_drag()
        self.rig.notify_drag_ended()
        self.tick(.25)
        self.assertEqual(self.rig.clips.state, 'land')
        self.tick(.4)
        self.tick(.03)
        self.assertEqual(self.expr.name, 'after_drop')
        self.engine.set_state('sleep')
        self.tick(.01)
        self.tick(11.)
        self.assertEqual(self.rig.clips.state, 'sleep')
        self.assertEqual(self.rig.clips.name, 'illustrated/plush')
        self.assertEqual(self.rig.clips.key, source('plush', 1.))
        self.tick(19.)
        self.assertEqual(self.rig.clips.key, source('dream', 1.))
        self.assertFalse(self.expr.name)
        self.tick(25.)
        self.assertEqual(self.rig.clips.name, 'illustrated/turn')
        self.assertEqual(self.engine.current_phase, 'sleep')
        QTest.mouseClick(self.window, Qt.LeftButton, pos=self.point)
        self.tick(.01)
        self.assertEqual(self.expr.name, 'grumpy')

    def test_events_dont_leak_out_of_browsing_or_replace_interaction(self):
        self.rig.set_exploring(True)
        during(self.rig, 'video')
        self.tick(.2)
        self.assertEqual(self.rig.clips.name, 'illustrated/video')
        self.rig.set_exploring(False)
        self.assertFalse(self.expr.browsing)
        scene(self.rig, 'favorite')
        self.tick(.04)
        self.assertEqual(self.expr.name, 'favorite')
        self.expr.play('request')
        scene(self.rig, 'listen')
        self.assertEqual(self.expr.name, 'request')
        self.rig.set_enabled(False)
        scene(self.rig, 'listen')
        self.assertFalse(self.expr.name)

    def test_discovery_reacts_to_evidence_without_inventing_a_preference(self):
        for kind, words, detail, expected in (
            ('metadata', '太精彩', '', None), ('transcript', '太精彩', '', 'exciting'),
            ('transcript', '有点无聊', '', 'bored'), ('article', '惊呆了', '', 'shock'),
            ('article', '不太喜欢', '', 'dislike'), ('article', '无语了', '', 'speechless'),
            ('article', '好像见过', '', None), ('article', '好像见过', '尾巴', 'favorite')
        ):
            with self.subTest(kind=kind, words=words):
                record = Discovery('鲸鱼', 'https://example.com', kind, '看到了鲸鱼', words,
                                   video=VideoMoment() if kind == 'transcript' else None,
                                   liked_detail=detail)
                self.assertEqual(discovery_expression(record), expected)

    def test_meal_offer_and_snack_reactions(self):
        self.expr.play('offer')
        self.tick(1.7)
        QTest.mouseClick(self.window, Qt.LeftButton, pos=QPoint(70, 93))
        self.tick(.04)
        self.assertEqual(self.expr.name, 'joy')
        for hiccup, expected in ((False, 'lick'), (True, 'full')):
            self.rig.social.offer_snack()
            self.tick(.05)
            self.assertEqual(self.rig.clips.name, 'illustrated/eager')
            self.rig.social.take_snack(QPoint(70, 88))
            self.rig.social.hiccup = hiccup
            self.tick(2.5)
            self.tick(1.25)
            self.assertEqual(self.expr.name, expected)
            self.assertGreater(self.expr.meal_wait, 890)

    def test_background_tasks_do_not_awaken_or_interrupt(self):
        self.engine.set_state("sleep")
        self.rig.show_pride()
        self.tick(.03)
        self.assertFalse(self.expr.name)
        self.engine.set_state("idle")
        self.expr.play("fidget")
        self.rig.set_exploring(True)
        self.tick(.04)
        self.assertEqual(self.rig.clips.name, "read")
        self.assertFalse(self.expr.name)
