"""A seated rice snack, including the beat where she notices the user."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from pet.companion import smooth

DURATION = 4.65


def stages(age, caught_at=None):
    """Bowl visibility, lift towards mouth, chewing and the stray grain."""
    t = age if caught_at is None else caught_at
    show = smooth((t - 0.65) / 0.54) * (1 - smooth((t - 2.65) / 0.46))
    lift = smooth((t - 1.36) / 0.48) * (1 - smooth((t - 2.12) / 0.48))
    bite = smooth((t - 1.80) / 0.15)
    if caught_at is None:
        chew_age = age - 1.90
        finish = 1 - smooth((age - 4.05) / 0.55)
    else:
        since = age - caught_at
        hide = smooth((since - 0.19) / 0.32)
        show *= 1 - hide
        lift *= 1 - hide
        chew_age = since - 0.40
        finish = 1 - smooth((since - 1.46) / 0.50)
    chew = bite * max(0.0, math.sin(max(0.0, chew_age) * 10)) ** 2 * finish
    return show, lift, chew, bite * finish


def _glance(age):
    left = smooth(age / 0.15) * (1 - smooth((age - 0.22) / 0.17))
    right = smooth((age - 0.28) / 0.18) * (1 - smooth((age - 0.58) / 0.27))
    return right - left


def apply_pose(pose, age, caught_at):
    _, lift, chew, _ = stages(age, caught_at)
    head = pose.nodes["head"]
    glance = _glance(age)
    head.angle += 4.2 * glance + 4.0 * lift
    head.dy += 8.5 * lift + 2 * chew
    pose.nodes["arm_left"].dy -= 5 * lift
    pose.nodes["arm_right"].dy -= 6 * lift
    if caught_at is not None:
        since = age - caught_at
        blink = smooth((since - 0.65) / 0.12) * (1 - smooth((since - 0.83) / 0.19))
        pose.eye_open *= 1 - blink
        head.angle -= 3 * smooth(since / 0.25) * (1 - smooth((since - 1.4) / 0.4))
    elif lift:
        pose.eye_open *= 1 - 0.93 * lift


def deform_vertices(bind_vertices, vertices, age, caught_at):
    """Weight the eyes, full cheek and fingertips inside their own regions."""
    _, lift, chew, _ = stages(age, caught_at)
    glance = _glance(age)
    if not (glance or lift or chew):
        return vertices
    for source, point in zip(bind_vertices, vertices):
        x, y = source.x(), source.y()
        eye = max(0.0, 1 - ((x - 256) / 95) ** 2 - ((y - 324) / 35) ** 2) ** 2
        cheek = max(0.0, 1 - ((x - 279) / 54) ** 2 - ((y - 351) / 34) ** 2) ** 2
        hands = max(0.0, 1 - ((x - 256) / 90) ** 2 - ((y - 398) / 46) ** 2) ** 2
        point.setX(point.x() + 5 * glance * eye + 4 * chew * cheek)
        point.setY(point.y() + 3 * chew * cheek - 12 * lift * hands)
    return vertices


def _paint_bowl(p, eaten):
    # A low oval rim, overlapping rice grains, and cobalt brushwork on porcelain.
    p.setPen(QPen(QColor("#4d6379"), 2.4))
    p.setBrush(QColor("#e5f0ee"))
    p.drawEllipse(QRectF(-51, -10, 102, 23))
    rice = QPainterPath(QPointF(-46, 2))
    for x, y, w in ((-45, -4, 12), (-36, -11, 15), (-25, -15, 16), (-12, -18, 15),
                    (0, -16, 15), (12, -14, 17), (24, -11, 13), (34, -6, 12)):
        rice.addEllipse(QRectF(x, y + 6 * eaten, w, 15))
    p.fillPath(rice.simplified(), QColor("#fffdf2"))
    p.setPen(QPen(QColor("#d7cdb4"), 1.6, Qt.SolidLine, Qt.RoundCap))
    for x, y in ((-34, -3), (-20, -8), (-5, -11), (9, -7), (25, -4), (-8, 0)):
        p.drawLine(QPointF(x, y + 6 * eaten), QPointF(x + 4, y - 1 + 6 * eaten))
    bowl = QPainterPath(QPointF(-51, 0))
    bowl.cubicTo(-46, 14, 43, 15, 51, 0)
    bowl.cubicTo(47, 24, 32, 39, 13, 41)
    bowl.quadTo(0, 45, -13, 41)
    bowl.cubicTo(-34, 38, -47, 24, -51, 0)
    glaze = QLinearGradient(-37, 0, 38, 37)
    glaze.setColorAt(0, QColor("#fffffa"))
    glaze.setColorAt(0.6, QColor("#e6f0f5"))
    glaze.setColorAt(1, QColor("#b4c9db"))
    p.setBrush(glaze)
    p.setPen(QPen(QColor("#506981"), 2.4))
    p.drawPath(bowl)
    p.setPen(QPen(QColor("#577ea1"), 2.2, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    stripe = QPainterPath(QPointF(-47, 8))
    stripe.cubicTo(-28, 20, 30, 21, 48, 8)
    p.drawPath(stripe)
    motif = QPainterPath(QPointF(-10, 26))
    motif.quadTo(0, 17, 10, 26)
    motif.quadTo(0, 35, -10, 26)
    motif.lineTo(-15, 21)
    motif.lineTo(-15, 31)
    motif.closeSubpath()
    p.fillPath(motif, QColor("#537aa0"))


def texture(awake, age, caught_at):
    show, lift, chew, grain = stages(age, caught_at)
    if show <= 0 and grain <= 0:
        return awake
    result = QPixmap(awake)
    p = QPainter(result)
    p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    if show > 0:
        p.save()
        # Her near curl covers the bowl as she pulls it out or stows it.
        reveal = QPainterPath(QPointF(0, 0))
        reveal.lineTo(319, 0)
        reveal.lineTo(319, 367)
        reveal.cubicTo(313, 383, 325, 397, 312, 414)
        reveal.cubicTo(305, 429, 320, 442, 311, 466)
        reveal.lineTo(311, 512)
        reveal.lineTo(0, 512)
        reveal.closeSubpath()
        p.setClipPath(reveal)
        p.translate(255 + 120 * (1 - show), 392 + 22 * (1 - show) - 21 * lift)
        p.rotate(11 * (1 - show) - 7 * lift)
        _paint_bowl(p, grain)
        p.restore()
        # Her own fingertips curl over the china.
        p.save()
        hands = QPainterPath()
        hands.addEllipse(QRectF(213, 391, 23, 21))
        hands.addEllipse(QRectF(279, 389, 22, 21))
        p.setClipPath(hands)
        p.drawPixmap(0, 0, awake)
        p.restore()
    if grain > 0:
        p.setOpacity(grain)
        p.translate(279, 355 - 1.6 * chew)
        p.rotate(-24)
        p.setPen(QPen(QColor("#b8a994"), 1.2))
        p.setBrush(QColor("#fffbee"))
        p.drawEllipse(QRectF(-4.3, -2.5, 8.6, 5))
    p.end()
    return result
