"""Indexed playback and continuity between the original linked clips."""
from __future__ import annotations

from math import sin, pi

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap

from pet.motion.social_gestures import fish_snack
from pet.motion.repertoire import TAKES as SCENES

# In tap.zip, 55 and 61 are exact duplicates of their predecessors. Play
# the lift at native cadence, rock once with both hands up, then settle.
# Keep the ends of each pass only once, even at a direction change.
_LIFT = tuple(i for i in range(49, 82) if i not in (55, 61))
_REQUEST = _LIFT + tuple(range(80, 68, -1)) + tuple(range(70, 82)) + _LIFT[-2:0:-1]

# Time in seconds -> original WebP number. Reversals keep the feet, lace,
# hair and face together. Stay clear of the full-body jump in 'done'.
TAKES = {
    "daze": ("look", ((0, 0), (.39, 10), (.85, 20), (2.24, 34), (2.71, 38),
                      (2.92, 42), (3.08, 36), (3.52, 12), (3.75, 6))),
    "pout": ("angry", ((0, 236), (.49, 217), (.92, 202), (1.24, 193), (2.52, 163),
                        (2.69, 191), (2.98, 208), (3.25, 222))),
    "proud": ("wave", ((0, 222), (.46, 203), (.85, 191), (1.4, 164), (1.86, 146),
                        (2.24, 190), (2.48, 203), (2.75, 217))),
    "fidget": ("done", ((0, 215), (.45, 192), (.64, 184), (1.03, 150),
                         (1.38, 139), (1.68, 141), (2.09, 146), (2.38, 140),
                         (2.62, 142), (2.86, 139), (3.26, 151), (3.72, 191), (4, 205))),
    "nod": ("hop", ((0, 0), (.65, 12), (1, 19), (1.39, 23), (1.71, 9),
                     (1.92, 8), (2.35, 18), (2.87, 28), (3.14, 25),
                     (3.36, 10), (3.75, 1))),
    "sneeze": ("shy", ((0, 220), (.54, 204), (.81, 199), (1.04, 196),
                        (1.18, 182), (1.31, 176), (1.67, 186), (1.96, 197),
                        (2.21, 204), (2.5, 219))),
    "stash": ("shy", ((0, 0), (.58, 13), (.9, 20), (1.07, 24), (1.62, 28),
                       (2.18, 34), (2.46, 40), (3.05, 36), (3.36, 41),
                       (3.77, 24), (3.95, 19), (4.5, 5))),
}
PREVIOUS = {"aloof": "peek", "nuzzle": "request", "guilty": "stash"}


def _position(t, points):
    previous, start = points[0]
    for end, target in points[1:]:
        if t <= end:
            return start + (target - start) * (t - previous) / (end - previous)
        previous, start = end, target
    return start


def source(name, t, left=False, from_age=None):
    """Return archive, frame, reflection. An interruption resumes at the visible pose."""
    if name in SCENES:
        return SCENES[name].sample(t, left)
    before = None
    if from_age is not None:
        before = source(PREVIOUS[name], from_age, left)[1]
    if name == "request":
        step = min(len(_REQUEST) - 1, max(0, int(t * 24)))
        return "tap", _REQUEST[step], left
    if name == "peek":
        # The idle clip contains both turns. Keep its own accessories and handedness.
        direction = -1 if left else 1
        turn = _position(t, ((0, 0), (.37, 5), (.86, 22), (1.86, 32),
                             (2.42, 28), (2.65, 32), (3.25, 0)))
        return "idle", round(121 + direction * turn), False
    if name == "aloof":
        direction = -1 if left else 1
        start = before if before is not None else 121
        track = ((0, start), (.49, 121 - direction*22), (.93, 121 - direction*32),
                 (1.44, 121 - direction*28), (1.99, 121 + direction*17),
                 (2.13, 121 + direction*19), (2.5, 121))
        return "idle", round(_position(t, track)), False
    if name == "nuzzle":
        # A late click can already be past cel 72. Continue into the lean
        # from the held pose without pulling the hands back first.
        start = before if before is not None else 54
        track = ((0, start), (.35, max(72, start + 9)), (.83, 102),
                 (1.14, 86), (1.56, 111), (1.78, 106), (2.23, 68), (2.5, 55))
        return "tap", round(_position(t, track)), left
    if name == "guilty":
        track = ((0, before if before is not None else 5), (.44, 46), (.76, 54),
                 (1.43, 73), (1.94, 48), (2.15, 41), (2.5, 21), (2.75, 10))
        return "shy", round(_position(t, track)), False
    clip, track = TAKES[name]
    mirror = name == "pout" and not left
    return clip, round(_position(t, track)), mirror


def _pulse(t, start, length):
    return sin(pi * min(1., max(0., (t-start) / length)))


def _spark(p, x, y, radius):
    p.save()
    p.translate(x, y)
    p.scale(radius, radius)
    p.setBrush(QColor("#ffdf75"))
    p.setPen(QPen(QColor("#ab652b"), .095))
    star = QPainterPath(QPointF(0, -1))
    star.quadTo(.08, -.12, .75, 0)
    star.quadTo(.08, .12, 0, 1)
    star.quadTo(-.08, .12, -.75, 0)
    star.quadTo(-.08, -.12, 0, -1)
    p.drawPath(star)
    p.restore()


def _snack(p, index, amount, snack):
    # Reuse the feeding prop. The paws in shy/24..42 enclose the cookie.
    x = _position(index, ((19, 167), (25, 169), (33, 171), (40, 166), (46, 166)))
    y = _position(index, ((19, 257), (22, 220), (26, 215), (41, 214), (46, 216)))
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.translate(x, y + 21*(1-amount))
    p.scale(amount, amount)
    # Leave the two knuckles in front. No edits to the source cel or character layers.
    mask = QPainterPath()
    mask.addRect(QRectF(-36, -22, 72, 44))
    for side in (-1, 1):
        mask.addEllipse(QPointF(18*side, 6.8), 8.6, 8.5)
    p.setClipPath(mask)
    p.drawPixmap(QRectF(-29, -14.5, 58, 29), snack, QRectF(snack.rect()))


class Accents:
    """Small effects for legacy clips only. Illustrated sequences bypass this class."""
    def __init__(self):
        self.snack = None

    def apply(self, frame, name, t, index, left, from_age):
        if from_age is not None and t == 0:
            name, t = PREVIOUS[name], from_age
        if name == "stash":
            amount = _position(t, ((0, 0), (.82, 0), (1.09, 1), (3.68, 1), (3.97, 0)))
        elif name == "guilty" and from_age is not None and t < .24:
            amount = 1 - (t/.24)**2
        else:
            amount = 0
        if amount <= 0 and not (
            (name == "daze" and .88 < t < 2.92)
            or (name == "proud" and .65 < t < 2.25)
            or (name == "sneeze" and 1.1 < t < 1.59)
            or (name == "nuzzle" and .45 < t < 2.04)
            or (name == "aloof" and .26 < t < 1.57)
            or (name == "guilty" and .46 < t < 1.86)
        ):
            return frame
        out = QPixmap(frame)
        p = QPainter(out)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            if amount > 0:
                if self.snack is None:
                    self.snack = fish_snack()
                _snack(p, index, amount, self.snack)
            elif name == "daze":
                p.setPen(QPen(QColor("#506793"), 1.6))
                p.setBrush(QColor("#fcfdff"))
                for i in range(3):
                    r = min(1, max(0, (t - .88 - .27*i)*6), (2.92-t)*5)
                    p.drawEllipse(QPointF(66 + i*17, 91 - i*7), 4.8*r, 4.8*r)
            elif name == "proud":
                _spark(p, 74, 127, 15*_pulse(t, .65, 1.06))
                _spark(p, 90, 102, 9*_pulse(t, 1.16, 1.09))
            elif name == "sneeze":
                u = (t - 1.1)/.49
                p.setOpacity(1 - u**2)
                for side in (-1, 1):
                    for dy in (-12, 6, 24):
                        pt = QPointF(176 + side*(113 + 24*u), 218 + dy)
                        end = pt + QPointF(side*18*sin(pi*u), dy*.48*sin(pi*u))
                        for color, size in (("#4c76a7", 6), ("#ffffff", 3)):
                            p.setPen(QPen(QColor(color), size, Qt.SolidLine, Qt.RoundCap))
                            p.drawLine(pt, end)
            elif name == "nuzzle":
                for start, x, y, scale in ((.45, 283, 127, 1.), (1.03, 260, 102, .68)):
                    k = _pulse(t, start, 1.01)
                    if k <= 0:
                        continue
                    p.save()
                    p.translate(360-x if left else x, y-28*(t-start))
                    p.scale(scale*k, scale*k)
                    p.setBrush(QColor("#ff93ac"))
                    p.setPen(QPen(QColor("#a44c69"), 1.7))
                    heart = QPainterPath(QPointF(0, 11))
                    heart.cubicTo(-27, -5, -8, -19, 0, -8)
                    heart.cubicTo(8, -19, 27, -5, 0, 11)
                    p.drawPath(heart)
                    p.restore()
            else:
                u = (t - .26) / 1.31 if name == "aloof" else (t - .46) / 1.4
                p.translate(83 if left else 269, 92 + 46*u)
                p.setOpacity(min(1, u*7, (1-u)*4))
                p.setBrush(QColor("#8ddaff"))
                p.setPen(QPen(QColor("#436ca4"), 1.55))
                drop = QPainterPath(QPointF(0, -13))
                drop.cubicTo(-28, 20, 28, 20, 0, -13)
                p.drawPath(drop)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("white"))
                p.drawEllipse(QPointF(-3, 5), 2.5, 2.5)
        finally:
            p.end()
        return out
