"""3D solids geometry for the wireframe facades.

All solids use the same orthographic projection the illustration contract defines::

    screen = (x + k*z, -(y + m*z))

so every call site shares one projection function. Circles project to ellipses; the two points
where a circle's depth is extremal are its silhouette (tangent) points, which is exactly where
the visible arc meets the hidden arc and where a cone or cylinder's side lines attach.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]
Rect = tuple[float, float, float, float]

Point3 = tuple[float, float, float]
Vector3 = tuple[float, float, float]


def add(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(a: Vector3, factor: float) -> Vector3:
    return (a[0] * factor, a[1] * factor, a[2] * factor)


def dot(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def normalize(a: Vector3) -> Vector3:
    length = math.sqrt(dot(a, a))
    if length == 0:
        return (0.0, 0.0, 1.0)
    return (a[0] / length, a[1] / length, a[2] / length)


@dataclass(frozen=True, slots=True)
class Projection:
    """The house projection with an optional 3D origin and screen offset."""

    k: float = 0.5
    m: float = 0.5
    origin: Vector3 = (0.0, 0.0, 0.0)
    origin_screen: Vec2 = (0.0, 0.0)

    def project(self, point: Vector3) -> Vec2:
        dx, dy, dz = sub(point, self.origin)
        return (
            self.origin_screen[0] + dx + self.k * dz,
            self.origin_screen[1] - (dy + self.m * dz),
        )

    def depth(self, point: Vector3) -> float:
        """Distance toward the viewer along ``(-k, -m, 1)`` (larger is nearer)."""
        return -self.k * point[0] - self.m * point[1] + point[2]

    def view(self) -> Vector3:
        return (-self.k, -self.m, 1.0)


def basis_from_normal(normal: Vector3) -> tuple[Vector3, Vector3]:
    """Two orthonormal vectors spanning the plane perpendicular to ``normal``."""
    n = normalize(normal)
    helper: Vector3 = (0.0, 0.0, 1.0) if abs(n[2]) < 0.9 else (1.0, 0.0, 0.0)
    e1 = normalize(cross(n, helper))
    e2 = normalize(cross(n, e1))
    return e1, e2


def circle_points(
    center: Vector3, radius: float, e1: Vector3, e2: Vector3, samples: int = 96
) -> list[Vector3]:
    points: list[Vector3] = []
    for index in range(samples):
        theta = 2 * math.pi * index / samples
        points.append(
            add(
                center,
                add(scale(e1, radius * math.cos(theta)), scale(e2, radius * math.sin(theta))),
            )
        )
    return points


def _cyclic(points: list[Vector3], start: int, end: int) -> list[Vector3]:
    out: list[Vector3] = []
    index = start
    while True:
        out.append(points[index])
        if index == end:
            return out
        index = (index + 1) % len(points)


def split_by_depth(
    points: list[Vector3], projection: Projection
) -> tuple[list[Vector3], list[Vector3], Vector3, Vector3]:
    """Split a closed 3D circle into (front, back) arcs at its depth extrema.

    Returns the front arc, the back arc, and the two extremal (silhouette) points.
    """
    depths = [projection.depth(point) for point in points]
    near = max(range(len(points)), key=depths.__getitem__)
    far = min(range(len(points)), key=depths.__getitem__)
    arc_a = _cyclic(points, far, near)
    arc_b = _cyclic(points, near, far)
    mean_a = sum(projection.depth(point) for point in arc_a) / len(arc_a)
    mean_b = sum(projection.depth(point) for point in arc_b) / len(arc_b)
    if mean_a >= mean_b:
        return arc_a, arc_b, points[near], points[far]
    return arc_b, arc_a, points[near], points[far]


def polyline_path(points: list[Vec2], *, closed: bool = False) -> str:
    if not points:
        return ""
    parts = [f"M {points[0][0]:.4f} {points[0][1]:.4f}"]
    parts.extend(f"L {x:.4f} {y:.4f}" for x, y in points[1:])
    if closed:
        parts.append("Z")
    return " ".join(parts)


def projected(points: list[Vector3], projection: Projection) -> list[Vec2]:
    return [projection.project(point) for point in points]


def edge_vertices(origin: Vector3, u: Vector3, v: Vector3, w: Vector3) -> list[Vector3]:
    """The eight box vertices in the contract's fixed order."""
    return [
        origin,
        add(origin, v),
        add(origin, w),
        add(origin, add(v, w)),
        add(origin, u),
        add(origin, add(v, u)),
        add(origin, add(w, u)),
        add(origin, add(v, add(w, u))),
    ]


#: The twelve box edges as vertex-index pairs (every vertex has degree three).
BOX_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1),
    (0, 2),
    (0, 4),
    (1, 3),
    (1, 5),
    (2, 3),
    (2, 6),
    (3, 7),
    (4, 5),
    (4, 6),
    (5, 7),
    (6, 7),
)
