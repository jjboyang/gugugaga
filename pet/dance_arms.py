"""Move the standing atlas's fists with a shoulder, elbow, and wrist chain."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform


# Tight contours around the original fists, including their dark outer line.
_FIST_OUTLINES = (
    ((207, 361), (215, 370), (215, 376), (221, 382), (221, 388),
     (215, 393), (208, 394), (203, 401), (196, 402), (189, 398),
     (187, 391), (181, 386), (180, 379), (183, 370), (190, 364), (199, 359)),
    ((312, 365), (321, 359), (332, 362), (338, 370), (340, 378),
     (336, 388), (330, 394), (327, 401), (319, 404), (310, 401),
     (303, 396), (299, 389), (298, 383), (303, 376)),
)
# Each arm's bind shoulder, elbow, wrist and palm in the standing atlas.
_ARMS = (
    (QPointF(216, 354), QPointF(191, 374), QPointF(207, 367), QPointF(200, 381), -1),
    (QPointF(302, 355), QPointF(328, 375), QPointF(313, 368), QPointF(319, 382), 1),
)
_UPPER_ARM_LENGTH = 88
_FOREARM_LENGTH = 84


def _segment(rest, length, raised_angle, lift, side):
    # Foreshorten the bent arm near the waist. Bringing it into the plane of
    # the image reveals the sleeve without changing the bone's length.
    bend = math.atan2(rest.y(), side * rest.x())
    angle = bend + (math.radians(raised_angle) - bend) * lift
    depth_angle = math.acos(math.hypot(rest.x(), rest.y()) / length) * (1 - lift)
    projected = length * math.cos(depth_angle)
    return QPointF(side * projected * math.cos(angle), projected * math.sin(angle))


def _arm_joints(arm, reach, accent):
    shoulder, rest_elbow, rest_wrist, palm, side = arm
    reach *= 0.84 + 0.16 * accent
    shoulder_lift = min(1.0, reach / 0.87)
    elbow_lift = max(0.0, (reach - 0.12) / 0.88)
    # The elbow opens outward first. The wrist follows the forearm as the
    # elbow unfolds, with a small left/right difference on the held beat.
    elbow = shoulder + _segment(rest_elbow - shoulder, _UPPER_ARM_LENGTH, -37 - 9 * accent, shoulder_lift, side)
    wrist = elbow + _segment(rest_wrist - rest_elbow, _FOREARM_LENGTH, -78 - 6 * accent, elbow_lift, side)
    rest_facing = math.atan2(palm.y() - rest_wrist.y(), palm.x() - rest_wrist.x())
    forearm_facing = math.atan2(wrist.y() - elbow.y(), wrist.x() - elbow.x())
    turn = forearm_facing - rest_facing + (math.tau if side < 0 else 0)
    return shoulder, elbow, wrist, math.degrees(turn) * min(1.0, elbow_lift * 2.4)


def _normal(segment, width):
    return QPointF(-segment.y(), segment.x()) * (width / math.hypot(segment.x(), segment.y()))


class DanceArms:
    def __init__(self, standing, cheer):
        self.fists = []
        for outline in _FIST_OUTLINES:
            mask = QPainterPath(QPointF(*outline[0]))
            for x, y in outline[1:]:
                mask.lineTo(x, y)
            mask.closeSubpath()
            bounds = mask.boundingRect().adjusted(-1, -1, 1, 1).toAlignedRect()
            fist = QPixmap(bounds.size())
            fist.fill(Qt.transparent)
            painter = QPainter(fist)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.translate(-bounds.x(), -bounds.y())
            painter.setClipPath(mask)
            painter.drawPixmap(0, 0, standing)
            painter.end()
            self.fists.append((fist, bounds.topLeft()))

        # Cover only the standing fists, using the unobstructed parts of the
        # same atlas dress. The release starts while the new fists are still
        # at the original waist position, so the two poses do not double up.
        mask = QPixmap(standing.size())
        mask.fill(Qt.transparent)
        painter = QPainter(mask)
        for _, palm, _, _, _ in _ARMS:
            painter.save()
            painter.translate(palm)
            painter.scale(32, 28)
            feather = QRadialGradient(0, 0, 1)
            feather.setColorAt(0.87, Qt.white)
            feather.setColorAt(1, Qt.transparent)
            painter.fillRect(QRectF(-1, -1, 2, 2), feather)
            painter.restore()
        painter.end()

        self.waist = QPixmap(standing.size())
        self.waist.fill(Qt.transparent)
        painter = QPainter(self.waist)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(QRectF(167, 349, 180, 63), cheer, QRectF(160, 365, 190, 52))
        painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        painter.drawPixmap(0, 0, mask)
        painter.end()

        # The low fringe and front curls sit over the rising upper sleeves.
        # Sample those regions from the current frame so their colors match.
        front = QPainterPath(QPointF(147, 302))
        front.cubicTo(154, 311, 174, 322, 182, 345)
        front.cubicTo(197, 377, 154, 376, 161, 393)
        front.cubicTo(144, 389, 142, 379, 151, 370)
        front.cubicTo(169, 353, 145, 337, 147, 302)
        front.closeSubpath()
        front.moveTo(358, 293)
        front.cubicTo(377, 324, 342, 345, 352, 361)
        front.cubicTo(361, 377, 389, 374, 368, 395)
        front.cubicTo(375, 376, 333, 385, 328, 358)
        front.cubicTo(327, 339, 352, 313, 358, 293)
        front.closeSubpath()
        self.front_hair = front

    @staticmethod
    def _sleeve(painter, shoulder, elbow, wrist):
        upper, forearm = elbow - shoulder, wrist - elbow
        shoulder_edge = _normal(upper, 13)
        upper_edge = _normal(upper, 11)
        forearm_edge = _normal(forearm, 10)
        wrist_edge = _normal(forearm, 8)
        bend = (upper_edge + forearm_edge) * 0.68
        path = QPainterPath(shoulder + shoulder_edge)
        path.lineTo(elbow - upper * 0.15 + upper_edge)
        path.quadTo(elbow + bend, elbow + forearm * 0.15 + forearm_edge)
        path.lineTo(wrist + wrist_edge)
        path.quadTo(wrist + forearm * 0.05, wrist - wrist_edge)
        path.lineTo(elbow + forearm * 0.15 - forearm_edge)
        path.quadTo(elbow - bend, elbow - upper * 0.15 - upper_edge)
        path.lineTo(shoulder - shoulder_edge)
        path.quadTo(shoulder - upper * 0.12, shoulder + shoulder_edge)
        path.closeSubpath()
        shade = QLinearGradient(elbow + QPointF(-13, 0), elbow + QPointF(13, 0))
        shade.setColorAt(0.0, QColor("#1d2e51"))
        shade.setColorAt(0.53, QColor("#314b75"))
        shade.setColorAt(1.0, QColor("#223555"))
        painter.setPen(QPen(QColor("#102039"), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(shade)
        painter.drawPath(path)
        cuff = wrist - forearm * 0.065
        painter.setPen(QPen(QColor("#6681a8"), 1.8))
        painter.drawLine(cuff - wrist_edge * 0.85, cuff + wrist_edge * 0.85)

    def texture(self, awake, pose):
        blend = pose.dance_reach_blend
        reach = max(0.0, (pose.dance_reach - 0.045) / 0.955)
        result = QPixmap(awake)
        painter = QPainter(result)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.setOpacity(blend)
        painter.drawPixmap(0, 0, self.waist)
        for arm, (fist, origin), accent in zip(_ARMS, self.fists, pose.dance_arms):
            shoulder, elbow, wrist, turn = _arm_joints(arm, reach, accent)
            painter.setOpacity(blend * min(1.0, reach / 0.16))
            self._sleeve(painter, shoulder, elbow, wrist)
            rest_wrist = arm[2]
            hand = QTransform()
            hand.translate(wrist.x(), wrist.y())
            hand.rotate(turn)
            hand.translate(-rest_wrist.x(), -rest_wrist.y())
            painter.setOpacity(blend)
            painter.setTransform(hand)
            painter.drawPixmap(origin, fist)
            painter.resetTransform()
        painter.setClipPath(self.front_hair)
        painter.drawPixmap(0, 0, awake)
        painter.end()
        return result
