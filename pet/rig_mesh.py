"""Preserve the original sitting artwork and animate it with a weighted mesh.

The bind texture is rendered from the original atlas with AnimationEngine's
anchor/scale convention.  Every shared mesh vertex blends continuous bone
weights.  No character pixels are redrawn, cut into replacement body parts, or
generated here; joints therefore cannot expose missing artwork underneath.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPixmap, QTransform

from pet.rig_motion import NodePose, RigPose


def _smooth(low, high, value):
    value = max(0.0, min(1.0, (value - low) / (high - low)))
    return value * value * (3.0 - 2.0 * value)


def _gaussian(x, y, cx, cy, width, height):
    return math.exp(-0.5 * (((x - cx) / width) ** 2 + ((y - cy) / height) ** 2))


class OriginalMeshRenderer:
    """A small CPU-skinned triangle renderer using only the existing Qt runtime.

    ``asset_dir`` is the ``dafeiyu/rig`` directory; the immutable source artwork
    and its crop manifest are read from its parent.  ``texture`` is the neutral
    512px bind image.  ``_texture_for_pose`` is the composition hook for original
    expression/prop patches before the *same* mesh deformation is applied.
    """

    size = [512, 512]

    def __init__(self, asset_dir):
        self.asset_dir = Path(asset_dir)
        source_dir = self.asset_dir.parent
        manifest_path = source_dir / "atlas.json"
        try:
            self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            frame_index = self.manifest["phases"]["idle"][0]
            frame = self.manifest["frames"][frame_index]
            source_size = self.manifest["canvas_size"]
            if len(source_size) != 2 or any(float(v) <= 0 for v in source_size):
                raise ValueError("Invalid original canvas size")
            source_scale = float(self.manifest["scale"])
            baseline = float(self.manifest["baseline"])
            anchor_x, anchor_y = (float(v) for v in frame["anchor"])
            if source_scale <= 0 or not all(math.isfinite(v) for v in (
                source_scale, baseline, anchor_x, anchor_y,
            )):
                raise ValueError("Invalid original frame anchor/scale")
            rect = frame["rect"]
            if len(rect) != 4 or any(not isinstance(v, int) for v in rect):
                raise ValueError("Invalid original frame crop")
            atlas = QPixmap(str(source_dir / self.manifest["image"]))
            if atlas.isNull():
                raise ValueError("Cannot load original character atlas")
            crop = QRect(*rect)
            if crop.isEmpty() or not atlas.rect().contains(crop):
                raise ValueError("Original frame crop lies outside its atlas")
        except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"Cannot load original DaFeiYu mesh source: {exc}") from exc

        self.texture = QPixmap(*self.size)
        self.texture.fill(Qt.transparent)
        painter = QPainter(self.texture)
        try:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.scale(self.size[0] / source_size[0], self.size[1] / source_size[1])
            painter.translate(source_size[0] / 2, baseline)
            painter.scale(source_scale, source_scale)
            painter.drawPixmap(QPointF(-anchor_x, -anchor_y), atlas.copy(crop))
        finally:
            painter.end()
        self.base_pixmap = self.texture

        factor_x, factor_y = self.size[0] / source_size[0], self.size[1] / source_size[1]
        self._content_rect = QRectF(
            factor_x * (source_size[0] / 2 - anchor_x * source_scale),
            factor_y * (baseline - anchor_y * source_scale),
            crop.width() * source_scale * factor_x,
            crop.height() * source_scale * factor_y,
        ).adjusted(-2, -2, 2, 2)

        # Absolute bind pivots are measured on the unchanged sitting image.
        self.pivots = {
            "root": (256.0, 475.0), "body": (256.0, 435.0),
            "head": (256.0, 365.0), "hair_left": (155.0, 280.0),
            "hair_right": (355.0, 280.0), "arm_left": (230.0, 402.0),
            "arm_right": (283.0, 402.0), "leg_left": (224.0, 448.0),
            "leg_right": (286.0, 448.0), "eyes": (256.0, 325.0),
            "mouth": (256.0, 357.0), "headdress": (256.0, 170.0),
            "book": (256.0, 421.0),
        }
        parents = {
            "root": None, "body": "root", "head": "body",
            "hair_left": "head", "hair_right": "head", "eyes": "head",
            "mouth": "head", "headdress": "head", "arm_left": "body",
            "arm_right": "body", "leg_left": "body", "leg_right": "body",
            "book": "body",
        }
        self.bones = {}
        for name, pivot in self.pivots.items():
            parent = parents[name]
            origin = self.pivots[parent] if parent else (0.0, 0.0)
            self.bones[name] = {
                "parent": parent,
                "position": [pivot[0] - origin[0], pivot[1] - origin[1]],
            }
        config_path = self.asset_dir / "manifest.json"
        try:
            self.rig_manifest = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
            columns = self.rig_manifest.get("mesh_columns", 16)
            rows = self.rig_manifest.get("mesh_rows", 16)
            if any(not isinstance(v, int) or not 4 <= v <= 32 for v in (columns, rows)):
                raise ValueError("Mesh rows and columns must be integers from 4 to 32")
            anchor = self.rig_manifest.get("suspension_anchor", [257.0, 72.0])
            if len(anchor) != 2 or any(not math.isfinite(float(v)) for v in anchor):
                raise ValueError("Invalid suspension anchor")
            self.suspension_anchor = tuple(float(v) for v in anchor)
            if any(v < 0 or v > extent for v, extent in zip(self.suspension_anchor, self.size)):
                raise ValueError("Suspension anchor lies outside the canvas")
            contact = self.rig_manifest.get("knock_contact", [312.0, 309.0])
            if len(contact) != 2 or any(not math.isfinite(float(v)) or not 0 <= float(v) <= 512 for v in contact):
                raise ValueError("Invalid knocking contact")
            self.knock_contact = tuple(float(v) for v in contact)
        except (OSError, TypeError, ValueError) as exc:
            raise ValueError(f"Cannot load DaFeiYu mesh configuration: {exc}") from exc
        self._make_grid(columns, rows)

    def _weights_at(self, x, y):
        # Hair below the cheeks inherits the head, but receives its own slower
        # secondary transform. Smooth ownership avoids rigid cutout boundaries.
        lower_hair = _smooth(260.0, 345.0, y) * (1.0 - _smooth(440.0, 505.0, y))
        hair_left = 0.88 * (1.0 - _smooth(160.0, 222.0, x)) * lower_hair
        hair_right = 0.88 * _smooth(290.0, 352.0, x) * lower_hair
        remaining = 1.0 - hair_left - hair_right
        upper = 1.0 - _smooth(340.0, 410.0, y)
        headdress = 0.50 * _gaussian(x, y, 256.0, 164.0, 98.0, 62.0)
        raw = {
            "hair_left": hair_left, "hair_right": hair_right,
            "headdress": remaining * upper * headdress,
            "head": remaining * upper * (1.0 - headdress),
            "body": remaining * (1.0 - upper),
        }
        # Hands and feet remain in their original folded/sitting locations.
        # Their influence deforms existing pixels rather than attaching new limbs.
        limb_region = remaining * (1.0 - upper)
        limbs = {
            "arm_left": 0.72 * _gaussian(x, y, 230.0, 402.0, 19.0, 23.0),
            "arm_right": 0.72 * _gaussian(x, y, 283.0, 402.0, 19.0, 23.0),
            "leg_left": 0.82 * _gaussian(x, y, 224.0, 451.0, 23.0, 22.0),
            "leg_right": 0.82 * _gaussian(x, y, 286.0, 451.0, 23.0, 22.0),
        }
        total_limb = sum(limbs.values())
        fraction = min(0.88, total_limb)
        raw["body"] *= 1.0 - fraction
        if total_limb > 0:
            for name, weight in limbs.items():
                raw[name] = limb_region * fraction * weight / total_limb
        # Tiny far-away influences add work but no visible deformation.
        raw = {name: weight for name, weight in raw.items() if weight > 0.0001}
        total = sum(raw.values())
        return {name: weight / total for name, weight in raw.items()}

    def _make_grid(self, columns, rows):
        self.vertices, self.weights, self.triangles = [], [], []
        self._skin_points = []
        self._triangle_sources = []
        for row in range(rows + 1):
            for column in range(columns + 1):
                x, y = column * self.size[0] / columns, row * self.size[1] / rows
                self.vertices.append(QPointF(x, y))
                weights = self._weights_at(x, y)
                self.weights.append(weights)
                self._skin_points.append(tuple(
                    (bone, x - self.pivots[bone][0], y - self.pivots[bone][1], weight)
                    for bone, weight in weights.items()
                ))
        for row in range(rows):
            for column in range(columns):
                a = row * (columns + 1) + column
                b, c, d = a + 1, a + columns + 2, a + columns + 1
                for triangle in ((a, b, c), (a, c, d)):
                    self.triangles.append(triangle)
                    p, q, r = (self.vertices[index] for index in triangle)
                    u1, v1 = q.x() - p.x(), q.y() - p.y()
                    u2, v2 = r.x() - p.x(), r.y() - p.y()
                    determinant = u1 * v2 - u2 * v1
                    rect = QRectF(
                        min(p.x(), q.x(), r.x()), min(p.y(), q.y(), r.y()),
                        max(p.x(), q.x(), r.x()) - min(p.x(), q.x(), r.x()),
                        max(p.y(), q.y(), r.y()) - min(p.y(), q.y(), r.y()),
                    ).adjusted(-1, -1, 1, 1)
                    # Sleep's ZZZ and the lifted pose extend beyond idle's
                    # bounds. Keep the complete shared mesh for every texture.
                    self._triangle_sources.append((p.x(), p.y(), u1, v1, u2, v2, determinant, rect))

    def transforms(self, pose):
        """Return bone-origin world transforms and inherited opacity, as before."""
        result = {}
        suspension = max(0.0, min(1.0, getattr(pose, "suspension", 0.0)))

        def resolve(name):
            if name in result:
                return result[name]
            bone = self.bones[name]
            parent = bone["parent"]
            parent_transform, opacity = resolve(parent) if parent else (QTransform(), 1.0)
            node = pose.nodes.get(name, NodePose())
            x, y = bone["position"]
            transform = QTransform(parent_transform)
            if name == "root" and suspension > 0:
                # Keep all bind positions unchanged while rotating the same
                # skeleton about its grip instead of about the resting feet.
                anchor_x, anchor_y = self.suspension_anchor
                pivot_x = x + (anchor_x - x) * suspension
                pivot_y = y + (anchor_y - y) * suspension
                transform.translate(pivot_x + node.dx, pivot_y + node.dy)
                transform.rotate(node.angle)
                transform.scale(node.sx, node.sy)
                transform.translate(x - pivot_x, y - pivot_y)
            else:
                transform.translate(x + node.dx, y + node.dy)
                transform.rotate(node.angle)
                transform.scale(node.sx, node.sy)
            result[name] = transform, opacity * node.opacity
            return result[name]

        for name in self.bones:
            resolve(name)
        return result

    def _texture_for_pose(self, pose):
        """Compose optional original-art eye/prop patches before skinning."""
        return self.base_pixmap

    def deformed_vertices(self, pose):
        """Expose the shared skinned vertices for rig editors and validation."""
        return self._deformed_vertices(self.transforms(pose), pose)

    def _deformed_vertices(self, transforms, pose=None):
        maps = {bone: transform.map for bone, (transform, _) in transforms.items()}
        vertices = []
        for influences in self._skin_points:
            x = y = 0.0
            for bone, bind_x, bind_y, weight in influences:
                mapped_x, mapped_y = maps[bone](bind_x, bind_y)
                x += mapped_x * weight
                y += mapped_y * weight
            vertices.append(QPointF(x, y))
        idle_action = pose.idle_action if pose is not None and pose.phase == "idle" else ""
        if idle_action in {"walk", "dance"} and pose.standing_blend:
            self._skin_standing(vertices, pose)
        if idle_action == "dance" and pose.dance_blend:
            self._skin_dance_arms(vertices, transforms["body"][0], pose)
        if idle_action == "wave":
            # The atlas's raised hand lies above the standing shoulder weights.
            swing = pose.nodes.get("arm_right", NodePose()).angle * pose.hop_blend
            for original, point in zip(self.vertices, vertices):
                weight = _gaussian(original.x(), original.y(), 368.0, 323.0, 24.0, 26.0)
                point.setX(point.x() + swing * weight)
                point.setY(point.y() - swing * 0.45 * weight)
        if idle_action == "knock":
            # The forward fist sits in front of the face, above the ordinary
            # shoulder weights. Deform that small connected mesh region so a
            # tap moves the hand itself instead of only flashing contact rings.
            strength = max(0.0, min(1.0, pose.knock_impact * pose.knock_blend))
            cx, cy = self.knock_contact
            for original, point in zip(self.vertices, vertices):
                u, v = (original.x() - cx) / 30.0, (original.y() - cy) / 34.0
                weight = max(0.0, 1.0 - u * u - v * v) ** 2
                if weight:
                    point.setX(point.x() + (original.x() - cx) * 0.13 * strength * weight)
                    point.setY(point.y() + ((original.y() - cy) * 0.13 - 8.0) * strength * weight)
        suspension = max(0.0, min(1.0, getattr(pose, "suspension", 0.0)))
        if suspension > 0:
            if pose.hem_pull:
                # Vertical pulls reach the hanging skirt first and the shoes last.
                # Keep the face rigid and the cloth at the fingertips anchored.
                for source, point in zip(self.vertices, vertices):
                    point.setY(point.y() + pose.hem_pull * suspension * _smooth(318, 493, source.y()))
            # Pin the actual *painted triangle*, not just a theoretical bone
            # point: breathing/head springs must not pull cloth off the fingers.
            triangle, barycentric = self._grip_triangle()
            actual_x = sum(weight * vertices[index].x() for index, weight in zip(triangle, barycentric))
            actual_y = sum(weight * vertices[index].y() for index, weight in zip(triangle, barycentric))
            dx = (self.suspension_anchor[0] - actual_x) * suspension
            dy = (self.suspension_anchor[1] - actual_y) * suspension
            vertices = [QPointF(point.x() + dx, point.y() + dy) for point in vertices]
        return vertices

    def _skin_standing(self, vertices, pose):
        # Weight the standing shoes around their soles. Here the legs supply
        # their own position so that the torso's bob cannot lift a planted foot.
        left_foot = pose.nodes.get("leg_left", NodePose())
        right_foot = pose.nodes.get("leg_right", NodePose())
        left_arm = pose.nodes.get("arm_left", NodePose())
        right_arm = pose.nodes.get("arm_right", NodePose())
        standing = pose.standing_blend
        dancing = pose.dance_blend > 0
        # Side steps need the full width of each shoe to follow the foot.
        # Spread the weight up the leg so the knee can bend during the lift.
        ground_top, outer_edge, shoe_edge = (416, 80, 170) if dancing else (439, 155, 194)
        right_shoe_edge, right_outer_edge = (342, 432) if dancing else (317, 356)
        for source, point in zip(self.vertices, vertices):
            x, y = source.x(), source.y()
            ground = _smooth(ground_top, 471, y) * standing
            right_share = _smooth(234, 274, x)
            left = ground * (1 - right_share) * _smooth(outer_edge, shoe_edge, x)
            right = ground * right_share * (1 - _smooth(right_shoe_edge, right_outer_edge, x))
            arm_left = _gaussian(x, y, 202, 381, 20, 16) * pose.walk_blend
            arm_right = _gaussian(x, y, 321, 382, 20, 16) * pose.walk_blend
            gaze = _gaussian(x, y, 256, 295, 89, 41) * (1 - _smooth(324, 346, y))
            point.setX(point.x() * (1 - left - right) + (x + left_foot.dx) * left
                       + (x + right_foot.dx) * right + 11 * gaze * pose.walk_heading
                       + 0.65 * (arm_left * left_arm.dx + arm_right * right_arm.dx))
            point.setY(point.y() * (1 - left - right) + (y + left_foot.dy) * left
                       + (y + right_foot.dy) * right
                       + 0.65 * (arm_left * left_arm.dy + arm_right * right_arm.dy))

    def _skin_dance_arms(self, vertices, body_transform, pose):
        # Keep the atlas's standing fists and sleeves together. Rotate around
        # each shoulder on the moving torso, with the weight fading into the
        # bodice and hair. The center of each fist gets the full rotation.
        arms = ((219, 352, 201, 1), (299, 353, 319, -1))
        body_x, body_y = self.pivots["body"]
        grounded = 1 - pose.dance_reach_blend
        for (shoulder_x, shoulder_y, fist_x, side), lift in zip(arms, pose.dance_arms):
            lift *= grounded
            if lift <= 0:
                continue
            pivot = body_transform.map(QPointF(shoulder_x - body_x, shoulder_y - body_y))
            rotation = QTransform()
            rotation.translate(pivot.x(), pivot.y())
            rotation.rotate(side * 29 * lift)
            rotation.translate(-pivot.x(), -pivot.y())
            for source, point in zip(self.vertices, vertices):
                y = source.y()
                if not 340 < y < 439:
                    continue
                sleeve = _smooth(340, 372, y) * (1 - _smooth(403, 439, y))
                weight = sleeve * (1 - _smooth(24, 58, abs(source.x() - fist_x)))
                if weight:
                    rotated = rotation.map(point)
                    point += (rotated - point) * weight

    def _grip_triangle(self):
        cached = getattr(self, "_grip_triangle_cache", None)
        if cached is not None and cached[0] == self.suspension_anchor:
            return cached[1], cached[2]
        x, y = self.suspension_anchor
        for triangle in self.triangles:
            a, b, c = (self.vertices[index] for index in triangle)
            determinant = ((b.y() - c.y()) * (a.x() - c.x())
                           + (c.x() - b.x()) * (a.y() - c.y()))
            wa = ((b.y() - c.y()) * (x - c.x()) + (c.x() - b.x()) * (y - c.y())) / determinant
            wb = ((c.y() - a.y()) * (x - c.x()) + (a.x() - c.x()) * (y - c.y())) / determinant
            wc = 1.0 - wa - wb
            if min(wa, wb, wc) >= -1e-9:
                barycentric = (wa, wb, wc)
                self._grip_triangle_cache = self.suspension_anchor, triangle, barycentric
                return triangle, barycentric
        raise ValueError("Suspension anchor has no painted mesh triangle")

    def render(self, pose: RigPose, scale=1.0, *, texture=None, vertex_deformer=None):
        """Skin original or supplied bind art, with optional local grip motion."""
        scale = float(scale)
        if not math.isfinite(scale) or scale <= 0 or scale > 4:
            raise ValueError("Render scale must be greater than 0 and at most 4")
        image = QPixmap(round(self.size[0] * scale), round(self.size[1] * scale))
        image.setDevicePixelRatio(scale)
        image.fill(Qt.transparent)
        root_opacity = max(0.0, min(1.0, pose.nodes.get("root", NodePose()).opacity))
        if root_opacity <= 0:
            return image
        texture = self._texture_for_pose(pose) if texture is None else texture
        transforms = self.transforms(pose)
        vertices = self._deformed_vertices(transforms, pose)
        if vertex_deformer is not None:
            vertices = vertex_deformer(vertices)
        neutral = all(
            abs(a.x() - b.x()) < 1e-8 and abs(a.y() - b.y()) < 1e-8
            for a, b in zip(self.vertices, vertices)
        )
        if neutral and scale == 1.0 and root_opacity == 1.0:
            return QPixmap(texture)
        painter = QPainter(image)
        try:
            painter.setOpacity(root_opacity)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            if neutral:
                # A bind pose has exactly the same artwork and rasterization as
                # drawing the original frame: no needless mesh edge resampling.
                painter.drawPixmap(QPointF(0, 0), texture)
                return image
            # Aliased shared clips partition coverage without fractional-alpha
            # cracks. Source composition makes a shared raster edge idempotent,
            # preserving transparent hair pixels instead of doubling their alpha.
            painter.setRenderHint(QPainter.Antialiasing, False)
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            coordinates = [(point.x(), point.y()) for point in vertices]
            for (a, b, c), source in zip(self.triangles, self._triangle_sources):
                x0, y0, u1, v1, u2, v2, determinant, rect = source
                px, py = coordinates[a]
                qx, qy = coordinates[b]
                rx, ry = coordinates[c]
                dx1, dy1 = qx - px, qy - py
                dx2, dy2 = rx - px, ry - py
                m11 = (dx1 * v2 - dx2 * v1) / determinant
                m21 = (dx2 * u1 - dx1 * u2) / determinant
                m12 = (dy1 * v2 - dy2 * v1) / determinant
                m22 = (dy2 * u1 - dy1 * u2) / determinant
                affine = QTransform(
                    m11, m12, m21, m22,
                    px - m11 * x0 - m21 * y0,
                    py - m12 * x0 - m22 * y0,
                )
                clip = QPainterPath(vertices[a])
                clip.lineTo(vertices[b])
                clip.lineTo(vertices[c])
                clip.closeSubpath()
                painter.save()
                painter.setClipPath(clip, Qt.ReplaceClip)
                painter.setWorldTransform(affine)
                painter.drawPixmap(rect, texture, rect)
                painter.restore()
        finally:
            painter.end()
        return image
