"""Geometry metric extractors. Pure stdlib, no numpy.

Inputs are flat lists in IfcOpenShell's native form:
    verts: [x0,y0,z0, x1,y1,z1, ...]   length 3*V
    faces: [a0,b0,c0, a1,b1,c1, ...]   length 3*F  (triangle indices)

Functions return primitives suitable for direct DB insertion.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from typing import Sequence


HASH_QUANTUM = 1e-5  # 10 micrometres at IFC's typical metre scale


def vertex_count(verts: Sequence[float]) -> int:
    return len(verts) // 3


def triangle_count(faces: Sequence[int]) -> int:
    return len(faces) // 3


def bbox(verts: Sequence[float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    xs = verts[0::3]
    ys = verts[1::3]
    zs = verts[2::3]
    return (
        (min(xs), min(ys), min(zs)),
        (max(xs), max(ys), max(zs)),
    )


def centroid_vertex_mean(verts: Sequence[float]) -> tuple[float, float, float]:
    n = vertex_count(verts)
    if n == 0:
        return (0.0, 0.0, 0.0)
    sx = sum(verts[0::3])
    sy = sum(verts[1::3])
    sz = sum(verts[2::3])
    return (sx / n, sy / n, sz / n)


def _tri_iter(verts, faces):
    """Yield (a, b, c) tuples of vertex coords for each triangle."""
    for i in range(0, len(faces), 3):
        ai, bi, ci = faces[i], faces[i + 1], faces[i + 2]
        a = (verts[3 * ai], verts[3 * ai + 1], verts[3 * ai + 2])
        b = (verts[3 * bi], verts[3 * bi + 1], verts[3 * bi + 2])
        c = (verts[3 * ci], verts[3 * ci + 1], verts[3 * ci + 2])
        yield a, b, c


def _cross(u, v):
    return (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(u, v):
    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]


def _norm(v):
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def surface_area(verts, faces) -> float:
    total = 0.0
    for a, b, c in _tri_iter(verts, faces):
        n = _cross(_sub(b, a), _sub(c, a))
        total += 0.5 * _norm(n)
    return total


def signed_volume(verts, faces) -> float:
    """Signed volume via divergence theorem. Meaningful only on closed meshes
    with consistent winding. Sign tracks orientation."""
    total = 0.0
    for a, b, c in _tri_iter(verts, faces):
        total += _dot(a, _cross(b, c))
    return total / 6.0


def centroid_area_weighted(verts, faces) -> tuple[float, float, float]:
    cx = cy = cz = 0.0
    total = 0.0
    for a, b, c in _tri_iter(verts, faces):
        n = _cross(_sub(b, a), _sub(c, a))
        area = 0.5 * _norm(n)
        if area == 0.0:
            continue
        tcx = (a[0] + b[0] + c[0]) / 3.0
        tcy = (a[1] + b[1] + c[1]) / 3.0
        tcz = (a[2] + b[2] + c[2]) / 3.0
        cx += tcx * area
        cy += tcy * area
        cz += tcz * area
        total += area
    if total == 0.0:
        return centroid_vertex_mean(verts)
    return (cx / total, cy / total, cz / total)


def edge_topology(faces: Sequence[int]) -> tuple[int, bool, bool]:
    """Return (n_edges, is_closed, is_edge_manifold).

    is_closed: every undirected edge has exactly 2 incident triangles.
    is_edge_manifold: every undirected edge has 1 or 2 incident triangles.
    """
    counts = defaultdict(int)
    for i in range(0, len(faces), 3):
        a, b, c = faces[i], faces[i + 1], faces[i + 2]
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            counts[key] += 1
    if not counts:
        return 0, False, True
    n_edges = len(counts)
    max_inc = max(counts.values())
    min_inc = min(counts.values())
    is_closed = (min_inc == 2 and max_inc == 2)
    is_edge_manifold = (max_inc <= 2)
    return n_edges, is_closed, is_edge_manifold


def euler_characteristic(v: int, e: int, f: int) -> int:
    return v - e + f


def genus(euler_char: int, is_closed: bool, is_edge_manifold: bool) -> int | None:
    if not (is_closed and is_edge_manifold):
        return None
    g2 = 2 - euler_char
    if g2 < 0 or g2 % 2 != 0:
        return None
    return g2 // 2


def hash_quantised_verts(verts: Sequence[float], quantum: float = HASH_QUANTUM) -> bytes:
    """Order-independent fingerprint of the vertex set.

    Quantises to `quantum` units, sorts lexicographically, hashes. This ignores
    vertex ordering, but it still changes when tessellation produces a
    different vertex set.
    """
    inv = 1.0 / quantum
    pts = []
    for i in range(0, len(verts), 3):
        x = round(verts[i] * inv)
        y = round(verts[i + 1] * inv)
        z = round(verts[i + 2] * inv)
        pts.append((x, y, z))
    pts.sort()
    h = hashlib.blake2b(digest_size=16)
    for x, y, z in pts:
        h.update(x.to_bytes(8, "little", signed=True))
        h.update(y.to_bytes(8, "little", signed=True))
        h.update(z.to_bytes(8, "little", signed=True))
    return h.digest()


def extract_all(verts: Sequence[float], faces: Sequence[int]) -> dict:
    """Compute every metric in one pass-friendly bundle."""
    v = vertex_count(verts)
    f = triangle_count(faces)
    if v == 0 or f == 0:
        return {
            "n_verts": v,
            "n_tris": f,
            "n_edges": 0,
            "is_closed": None,
            "is_edge_manifold": None,
            "euler_char": None,
            "genus": None,
            "surface_area": None,
            "volume": None,
            "bbox_min": None,
            "bbox_max": None,
            "centroid_mean": None,
            "centroid_area": None,
            "hash_quantised": None,
        }
    bb_min, bb_max = bbox(verts)
    n_edges, closed, edge_man = edge_topology(faces)
    euler = euler_characteristic(v, n_edges, f)
    g = genus(euler, closed, edge_man)
    area = surface_area(verts, faces)
    vol = signed_volume(verts, faces) if closed else None
    return {
        "n_verts": v,
        "n_tris": f,
        "n_edges": n_edges,
        "is_closed": closed,
        "is_edge_manifold": edge_man,
        "euler_char": euler,
        "genus": g,
        "surface_area": area,
        "volume": vol,
        "bbox_min": bb_min,
        "bbox_max": bb_max,
        "centroid_mean": centroid_vertex_mean(verts),
        "centroid_area": centroid_area_weighted(verts, faces),
        "hash_quantised": hash_quantised_verts(verts),
    }
