"""Layer the standing atlas's fists around the hair during the overhead reach."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform


# Tight contours around the original fists, including their dark outer line.
_FIST_OUTLINES = (
    ((207, 361), (215, 370), (215, 376), (221, 382), (221, 388),
     (215, 393), (208, 394), (203, 401), (196, 402), (189, 398),
     (187, 391), (181, 386), (180, 379), (183, 370), (190, 364), (199, 359)),
    ((312, 365), (321, 359), (332, 362), (338, 370), (340, 378),
     (336, 388), (330, 394), (327, 401), (319, 404), (310, 401),
     (303, 396), (299, 389), (298, 383), (303, 376)),
)
# Shoulder, palm center, wrist and peak height, in the standing atlas's canvas.
_ARMS = (
    (QPointF(218, 352), QPointF(200, 381), QPointF(207, 367), QPointF(111, 86), -1),
    (QPointF(299, 353), QPointF(319, 382), QPointF(313, 368), QPointF(399, 85), 1),
)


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

    @staticmethod
    def _sleeve(painter, path):
        for color, width in (("#13223b", 24), ("#263c62", 19)):
            painter.setPen(QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(path)

    def texture(self, awake, pose):
        blend = pose.dance_reach_blend
        reach = max(0.0, (pose.dance_reach - 0.045) / 0.955)
        result = QPixmap(awake.size())
        result.fill(Qt.transparent)
        painter = QPainter(result)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.setOpacity(blend)
        arms = []
        for (shoulder, palm, rest_wrist, peak, side), fist, accent in zip(_ARMS, self.fists, pose.dance_arms):
            # Bow out around the cheek on the way up, then finish at the
            # crown. The fist sprite rotates with the wrist at native scale.
            location = palm + (peak - palm) * reach
            location.setX(location.x() + side * 47 * math.sin(math.pi * reach))
            location.setY(location.y() + reach * 42 * (1 - accent))
            hand = QTransform()
            hand.translate(location.x(), location.y())
            hand.rotate(-side * (93 * min(1.0, reach / 0.24) + 14 * reach))
            hand.translate(-palm.x(), -palm.y())
            wrist = hand.map(rest_wrist)
            cuff = wrist + (wrist - location) * 1.5
            sleeve = QPainterPath(shoulder)
            sleeve.quadTo(QPointF(shoulder.x(), cuff.y() + 36), cuff)
            sleeve.lineTo(wrist)
            self._sleeve(painter, sleeve)
            arms.append((cuff, wrist, hand, fist))

        # The head and long hair hide the upper sleeves. A short visible cuff
        # follows each hand where it passes the hairline.
        painter.setOpacity(1)
        painter.drawPixmap(0, 0, awake)
        painter.setOpacity(blend)
        painter.drawPixmap(0, 0, self.waist)
        for cuff, wrist, hand, (fist, origin) in arms:
            painter.setOpacity(blend * max(0.0, min(1.0, (0.72 - reach) / 0.2)))
            visible_cuff = QPainterPath(cuff + (wrist - cuff) * 0.46)
            visible_cuff.lineTo(wrist)
            self._sleeve(painter, visible_cuff)
            painter.setOpacity(blend)
            painter.setTransform(hand)
            painter.drawPixmap(origin, fist)
            painter.resetTransform()
        painter.end()
        return result
