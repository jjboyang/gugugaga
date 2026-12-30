"""Indexed transparent animation playback. Source and license in clips/CREDITS.md."""
import logging
import zipfile
from pet.resources import DAFEIYU_DIR

from PySide6.QtGui import QPixmap, QTransform

from pet.motion.expression_frames import Accents, source
from pet.motion.expressions import DURATION
from pet.motion.repertoire import FPS, TAKES
from pet.motion.sleep_timeline import TURN_SIDE_CHANGE, sleep_source, wake_source
from pet.motion.rice_motion import DURATION as RICE_DURATION

ROOT = DAFEIYU_DIR / "clips"


class ActionClips:
    def __init__(self):
        self.failed = set()
        self.accents = Accents()
        self.archive = None
        self.reset()

    def reset(self):
        if self.archive:
            self.archive.close()
        self.archive = self.key = self.frame = None
        self.accent_key = self.accent_frame = None
        self.state = self.name = self.reaction = ""
        self.age = self.remaining = 0.0
        self.sleep_flipped = False

    def react(self, name):
        if self.state in ("sleep", "wake"):
            return
        self.reaction, self.remaining = name, 2.8

    def sample(self, name, seconds, mirror=False):
        return self._sample(name, int(seconds * 24), mirror)

    def expression(self, name, seconds, left=False, from_age=None):
        tick = max(0, int(seconds * FPS + 1e-7))
        t = tick / FPS
        if from_age is not None:
            from_age = int(from_age * FPS + 1e-7) / FPS
        clip, index, mirror = source(name, t, left, from_age)
        frame = self._sample(clip, index, mirror)
        if name in TAKES or frame is None:
            return frame
        key = name, tick, left, from_age, frame.cacheKey()
        if key != self.accent_key:
            self.accent_frame = self.accents.apply(frame, name, t, index, left, from_age)
            self.accent_key = key
        return self.accent_frame

    def _sample(self, name, index, mirror):
        if name in self.failed:
            return None
        try:
            if self.name != name:
                if self.archive:
                    self.archive.close()
                self.name = ""
                self.archive = zipfile.ZipFile(ROOT / (name + ".zip"))
                self.name = name
                self.last_index = max((int(n) for n in self.archive.namelist() if n.isdigit()), default=0)
            index = min(self.last_index, max(0, index))
            key = name, index, mirror
            if key != self.key:
                frame = QPixmap()
                if not frame.loadFromData(self.archive.read(str(index)), "WEBP"):
                    raise ValueError("Invalid WebP frame")
                self.frame = frame.transformed(QTransform().scale(-1, 1)) if mirror else frame
                self.key = key
            return self.frame
        except (KeyError, OSError, ValueError, zipfile.BadZipFile):
            logging.exception("Unavailable animation %s", name)
            self.failed.add(name)
            return None

    def sleep_gesture(self, elapsed, lookahead):
        # The timer interval is chosen before play() advances age. Switch
        # out of the low-power breathing cadence before the first new cel.
        if self.state != 'sleep':
            return False
        now = self.age + elapsed
        return any(sleep_source(t)[0].startswith('illustrated/')
                   for t in (now, now + lookahead))

    def play(self, state, dt, cue, social):
        self.remaining = max(0, self.remaining - dt)
        if state in ("dragged", "angry", "walk", "rice", "eat", "typing", "scroll"):
            self.remaining = 0
        elif self.remaining and state in ("idle", "sleep"):
            state = self.reaction
        if state == "idle":
            if (self.state == "sleep" and self.age >= 4) or (self.state == "wake" and self.age + dt < 5):
                state = "wake"
            elif self.state == "dragged" or (self.state == "land" and self.age + dt < 0.55):
                state = "land"
            elif self.state in ("typing", "scroll") and self.age >= 0.35:
                state = self.state + "_end"
            elif self.state in ("typing_end", "scroll_end") and self.age + dt < 0.5:
                state = self.state
        self.age = self.age + dt if state == self.state else 0
        self.state = state
        t = self.age
        if state == "sleep":
            clip, index, flipped = sleep_source(t)
            # When woken partway through a roll, use the nearer resting side.
            # The extra nuzzle is after she has landed on the other side.
            past_middle = clip == 'illustrated/turn' and index >= TURN_SIDE_CHANGE
            self.sleep_flipped = flipped ^ past_middle
            return self._sample(clip, index, flipped)
        if state == "wake":
            return self._sample(*wake_source(t, 5, self.sleep_flipped))
        if state == "dragged":
            # Keep the release frames out of the suspended loop.
            return self.sample("drag", (10 + 48*t if t < 53/48 else 63 + (48*t - 53)/2 % 80) / 24)
        if state == "land":
            return self.sample("drag", 7.8 + t * 4)
        if state == "walk":
            # One pair of steps, sampled by distance even during deceleration.
            if cue.walk_turn or cue.walk_effort < 0.03:
                return self.sample("walk", 0)
            return self.sample("walk", (150 + 15 * (cue.walk_cycle % 1)) / 24,
                               cue.walk_direction > 0)
        if state in ("wave", "knock", "hop"):
            return self.sample(state, cue.elapsed * 10 / max(0.1, cue.duration))
        if state == "rice":
            if social.caught_at is not None:
                since = social.age - social.caught_at
                return self.expression("guilty", since * DURATION["guilty"] / 2) or self.sample("shy", since * 5)
            index = int(240 * social.age / RICE_DURATION)
            return self._sample("rice", index, False)
        if state in ("typing", "scroll"):
            # Loop similar poses while input continues. Keep the prop visible.
            first, last = (74, 183) if state == "typing" else (77, 176)
            index = 13 + t * 72
            if index >= first:
                index = first + (index - first) / 3 % (last - first)
            return self.sample(state, index / 24)
        if state in ("typing_end", "scroll_end"):
            return self.sample(state.split("_")[0], 8.2 + 3.6*t)
        if state == 'offer_food':
            return self.expression('eager', social.age % DURATION['eager'])
        if state == 'laugh':
            return self.expression('giggle', t * DURATION['giggle'] / 2.1)
        if state in ("tap", "shy", "angry", "eat", "stretch"):
            duration = {"angry": 3.5, "eat": 3.7, "stretch": 2.6}.get(state, 2.8)
            name = {"eat": "snack", "stretch": "hop"}.get(state, state)
            return self.sample(name, 10*t/duration)
        name = {"thinking": "think", "question": "think", "reading": "read",
                "writing": "typing", "executing": "scroll", "done": "done",
                "bell": "wave", "browsing": "read", "break": "look", "focus_done": "done"}.get(state, "idle")
        if name == 'idle':
            # Skip the dark lead-in frames each time a gesture returns to idle.
            return self._sample('idle', max(3, int((t % 10) * 24)), False)
        return self.sample(name, t % 10)
