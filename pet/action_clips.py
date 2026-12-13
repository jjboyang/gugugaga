"""Indexed transparent animation playback. Source and license in clips/CREDITS.md."""
import logging
import zipfile
from pathlib import Path

from PySide6.QtGui import QPixmap, QTransform

from pet.rice_motion import DURATION as RICE_DURATION

ROOT = Path(__file__).parent / "characters" / "dafeiyu" / "clips"


class ActionClips:
    def __init__(self):
        self.failed = set()
        self.archive = None
        self.reset()

    def reset(self):
        if self.archive:
            self.archive.close()
        self.archive = self.key = self.frame = None
        self.state = self.name = self.reaction = ""
        self.age = self.remaining = 0.0

    def react(self, name):
        if self.state in ("sleep", "wake"):
            return
        self.reaction, self.remaining = name, 2.8

    def sample(self, name, seconds, mirror=False):
        if name in self.failed:
            return None
        try:
            if self.name != name:
                if self.archive:
                    self.archive.close()
                self.name = ""
                self.archive = zipfile.ZipFile(ROOT / (name + ".zip"))
                self.name = name
            index = min(len(self.archive.filelist) - 1, max(0, int(seconds * 24)))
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
            if t < 6:
                return self.sample("start", t * 10 / 6)
            return self.sample("sleep", (t - 6) % 10)
        if state == "wake":
            return self.sample("wake", t * 2)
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
                return self.sample("shy", (social.age - social.caught_at) * 5)
            return self.sample("rice", social.age * 10 / RICE_DURATION)
        if state in ("typing", "scroll"):
            # Loop similar poses while input continues. Keep the prop visible.
            first, last = (74, 183) if state == "typing" else (77, 176)
            index = 13 + t * 72
            if index >= first:
                index = first + (index - first) / 3 % (last - first)
            return self.sample(state, index / 24)
        if state in ("typing_end", "scroll_end"):
            return self.sample(state.split("_")[0], 8.2 + 3.6*t)
        if state in ("tap", "shy", "angry", "eat", "laugh", "stretch"):
            duration = {"angry": 3.5, "eat": 3.7, "laugh": 2.1, "stretch": 2.6}.get(state, 2.8)
            name = {"eat": "snack", "laugh": "tap", "stretch": "hop"}.get(state, state)
            return self.sample(name, 10*t/duration)
        name = {"thinking": "think", "question": "think", "reading": "read",
                "writing": "typing", "executing": "scroll", "done": "done",
                "bell": "wave", "browsing": "read", "break": "look", "focus_done": "done"}.get(state, "idle")
        return self.sample(name, t % 10)
