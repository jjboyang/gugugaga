"""Schedule small, local attention gestures without owning windows or IPC.

The caller applies ``offset_x`` relative to the position where a walk started.
Returning zero on completion/cancellation lets it restore that position.  A
gesture never changes the logical AnimationEngine phase or wakes a sleeping pet.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random


@dataclass(frozen=True)
class IdleCue:
    action: str = ""
    elapsed: float = 0.0
    duration: float = 0.0
    progress: float = 0.0
    offset_x: float = 0.0
    finished: bool = False
    walk_cycle: float = 0.0
    walk_direction: int = 1
    walk_turn: float = 0.0
    walk_effort: float = 0.0
    walk_stride: float = 1.0


class IdleBehavior:
    """Choose one non-repeating idle gesture after a quiet interval.

    ``nearby`` walks stay within 80 logical pixels of their starting position.
    ``none`` still produces the walk pose but no desktop displacement.  The
    optional ``desktop`` policy emits the same bounded relative cue: mapping a
    larger allowed route to available screen geometry belongs to the caller.

    A completed action is returned once with ``finished=True`` and zero offset.
    Cancellation returns an empty cue immediately. A gap longer than 30 seconds
    is treated as application suspension and starts a fresh quiet interval.
    """

    ACTIONS = ("walk", "knock", "hop", "rice")
    WALK_RADIUS_PX = 80.0
    WALK_STEP_PX = 13.0
    TURN_SECONDS = 0.52
    WALK_SETTLE_SECONDS = 0.30
    RESUME_GAP_S = 30.0

    def __init__(self, seed=None, walk_mode="nearby", *, extra_weights=None):
        if walk_mode not in ("nearby", "none", "desktop"):
            raise ValueError("walk_mode must be nearby, none, or desktop")
        self.enabled = True
        self.walk_mode = walk_mode
        self.weights = {name: 1 if name == "rice" else 6 for name in self.ACTIONS}
        if extra_weights:
            self.weights.update(extra_weights)
        self._random = random.Random(seed)
        self._action = ""
        self._elapsed = 0.0
        self._duration = 0.0
        self._direction = 1.0
        self._walk_legs = []
        self._last_action = ""
        self._eligible = False
        self._idle_elapsed = 0.0
        self._wait = self._random.uniform(8.0, 12.0)

    def _reset_wait(self, *, first):
        self._action = ""
        self._walk_legs = []
        self._elapsed = self._duration = 0.0
        self._idle_elapsed = 0.0
        self._wait = self._random.uniform(8.0, 12.0) if first else self._random.uniform(10.0, 18.0)

    @property
    def active(self):
        return bool(self._action)

    def notify_activity(self):
        """Stop attention seeking and require a new full quiet interval."""
        self._reset_wait(first=True)

    def finish_action(self):
        """Begin the quiet interval after a completed gesture."""
        self._reset_wait(first=False)

    def cancel(self):
        """Clear an active cue without emitting a successful-completion event."""
        if self._action or self._idle_elapsed:
            self._reset_wait(first=True)
        return IdleCue()

    def force_action(self, action):
        """Start a named gesture immediately for an editor or deterministic demo.

        Eligibility is still checked by the next ``step``; this cannot make a
        sleeping/working/disabled pet run a gesture in the background.
        """
        if action not in self.weights:
            raise ValueError(f"Unknown idle action: {action}")
        if not self.enabled:
            return IdleCue()
        self._action = action
        self._last_action = action
        self._elapsed = 0.0
        self._walk_legs = []
        self._duration = self._random.uniform(10.4, 11.6) if action == "walk" else self._random.uniform(4.0, 6.0)
        self._direction = self._random.choice((-1.0, 1.0))
        return self._cue()

    def _plan_walk(self, room, step_length):
        left, right = (self.WALK_RADIUS_PX, self.WALK_RADIUS_PX) if room is None else room
        # A few pixels at the screen edge are too short for a whole step.
        left = min(self.WALK_RADIUS_PX, left) if left >= step_length else 0.0
        right = min(self.WALK_RADIUS_PX, right) if right >= step_length else 0.0
        ends = (-left, right) if self._direction < 0 else (right, -left)
        points = (0.0, *ends, 0.0)
        stationary = 2 * (self.TURN_SECONDS + self.WALK_SETTLE_SECONDS)
        seconds_per_pixel = (self._duration - stationary) / (4 * self.WALK_RADIUS_PX)
        seconds_per_pixel *= self.WALK_STEP_PX / step_length
        for start, end in zip(points, points[1:]):
            distance = abs(end - start)
            if distance > 0:
                steps = math.ceil(distance / step_length)
                stride = distance / steps / step_length
                self._walk_legs.append((start, end, distance * seconds_per_pixel, steps, stride))
        if self._walk_legs and (left, right, step_length) != (self.WALK_RADIUS_PX, self.WALK_RADIUS_PX, self.WALK_STEP_PX):
            self._duration = (sum(leg[2] for leg in self._walk_legs)
                              + (len(self._walk_legs) - 1) * self.TURN_SECONDS
                              + 2 * self.WALK_SETTLE_SECONDS)

    @staticmethod
    def walk_progress(fraction):
        """Mostly even travel with a short acceleration and braking ramp."""
        ramp = 0.18
        if fraction < ramp:
            return fraction ** 2 / (2 * ramp * (1 - ramp))
        if fraction > 1 - ramp:
            return 1 - (1 - fraction) ** 2 / (2 * ramp * (1 - ramp))
        return (fraction - ramp / 2) / (1 - ramp)

    def _walk_sample(self):
        remaining = max(0.0, self._elapsed - self.WALK_SETTLE_SECONDS)
        for index, (start, end, seconds, steps, stride) in enumerate(self._walk_legs):
            direction = 1 if end > start else -1
            if remaining <= seconds or index == len(self._walk_legs) - 1:
                fraction = min(1.0, remaining / seconds)
                travel = self.walk_progress(fraction)
                edge = min(fraction, 1 - fraction)
                ease = min(1.0, edge / min(0.24, 0.8 / steps))
                effort = ease * ease * (3 - 2 * ease)
                return start + (end - start) * travel, steps * travel / 2, direction, 0.0, effort, stride
            remaining -= seconds
            if remaining < self.TURN_SECONDS:
                turn = remaining / self.TURN_SECONDS
                return end, steps / 2, direction if turn < 0.5 else -direction, turn, 0.0, stride
            remaining -= self.TURN_SECONDS
        return 0.0, 0.0, int(self._direction), 0.0, 0.0, 1.0

    def _cue(self, *, finished=False):
        if not self._action:
            return IdleCue()
        progress = min(1.0, max(0.0, self._elapsed / self._duration))
        offset, cycle, direction, turn, effort, stride = 0.0, 0.0, 1, 0.0, 0.0, 1.0
        if self._action == "walk":
            offset, cycle, direction, turn, effort, stride = self._walk_sample()
            if self.walk_mode == "none" or finished:
                offset = 0.0
        return IdleCue(
            action=self._action, elapsed=self._elapsed, duration=self._duration,
            progress=progress, offset_x=offset, finished=finished,
            walk_cycle=cycle, walk_direction=direction, walk_turn=turn,
            walk_effort=effort, walk_stride=stride,
        )

    def step(self, dt, phase, blocked=False, *, walk_room=None, step_length=WALK_STEP_PX):
        """Advance real seconds; only ordinary, unobstructed idle is eligible."""
        elapsed = float(dt)
        elapsed = max(0.0, elapsed) if math.isfinite(elapsed) else 0.0
        eligible = self.enabled and phase == "idle" and not blocked
        if not eligible:
            # Do not draw a new random deadline every blocked frame: refresh
            # rate must not change the action sequence or quiet-time policy.
            if self._eligible or self._action:
                self._reset_wait(first=True)
            self._eligible = False
            return IdleCue()
        self._eligible = True
        if elapsed > self.RESUME_GAP_S:
            self.notify_activity()
            return IdleCue()

        if self._action:
            if self._action == "walk" and not self._walk_legs:
                self._plan_walk(walk_room, step_length)
                if not self._walk_legs:
                    return self.cancel()
            self._elapsed = min(self._duration, self._elapsed + elapsed)
            if self._elapsed >= self._duration:
                completed = self._cue(finished=True)
                self.finish_action()
                return completed
            return self._cue()

        self._idle_elapsed += elapsed
        if self._idle_elapsed < self._wait:
            return IdleCue()
        choices = [action for action in self.weights if action != self._last_action]
        # Start one gesture, never a catch-up loop of missed attention events.
        weights = [self.weights[action] for action in choices]
        return self.force_action(self._random.choices(choices, weights=weights, k=1)[0])
