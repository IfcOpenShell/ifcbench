"""Inspect one IFC element and export raw/debug/viewable artifacts.

Runs inside a benchmark env, so dependencies stay limited to stdlib +
ifcopenshell. Produces:
  - mesh.json  structured raw geometry + metrics
  - mesh.txt   human-readable V/F/E dump
  - mesh.obj   easy external viewing
  - preview.svg headless multi-view contact sheet
"""

from __future__ import annotations

import argparse
import json
import math
import os
import traceback
from pathlib import Path

try:
    from . import metrics
except ImportError:
    from ifcbench import metrics  # type: ignore[no-redef]


def edge_list(faces: list[int]) -> list[tuple[int, int]]:
    edges = set()
    for i in range(0, len(faces), 3):
        a, b, c = faces[i], faces[i + 1], faces[i + 2]
        for u, v in ((a, b), (b, c), (c, a)):
            edges.add((u, v) if u < v else (v, u))
    return sorted(edges)


def invalid_face_indices(verts: list[float], faces: list[int]) -> list[int]:
    max_vertex_index = (len(verts) // 3) - 1
    return [index for index in faces if index < 0 or index > max_vertex_index]


def chunk3(values: list[float] | list[int]) -> list[tuple[float, float, float] | tuple[int, int, int]]:
    return [
        (values[i], values[i + 1], values[i + 2])
        for i in range(0, len(values), 3)
    ]


def json_default(obj):
    if isinstance(obj, bytes):
        return obj.hex()
    raise TypeError(f"unhandled type {type(obj)}")


def write_mesh_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, default=json_default) + "\n")


def write_mesh_txt(path: Path, payload: dict) -> None:
    verts = payload["verts"]
    faces = payload["faces"]
    edges = payload["edges"]
    lines = [
        f"model={payload['model']}",
        f"element_id={payload['express_id']}",
        f"element_type={payload['ifc_type']}",
        f"global_id={payload['guid']}",
        f"kernel={payload['kernel']}",
        f"num_threads={payload['num_threads']}",
        f"settings={json.dumps(payload['settings'], sort_keys=True)}",
        f"exclude={payload['exclude']}",
        f"include={payload['include']}",
        f"n_verts={payload['metrics']['n_verts']}",
        f"n_faces={payload['metrics']['n_tris']}",
        f"n_edges={payload['metrics']['n_edges']}",
        f"is_closed={payload['metrics']['is_closed']}",
        f"is_edge_manifold={payload['metrics']['is_edge_manifold']}",
        f"euler_char={payload['metrics']['euler_char']}",
        f"genus={payload['metrics']['genus']}",
        f"surface_area={payload['metrics']['surface_area']}",
        f"volume={payload['metrics']['volume']}",
        f"bbox_min={payload['metrics']['bbox_min']}",
        f"bbox_max={payload['metrics']['bbox_max']}",
        f"centroid_mean={payload['metrics']['centroid_mean']}",
        f"centroid_area={payload['metrics']['centroid_area']}",
        f"hash_quantised={payload['metrics']['hash_quantised'].hex() if payload['metrics']['hash_quantised'] else None}",
        f"invalid_face_index_count={payload['invalid_face_index_count']}",
        f"invalid_face_indices_sample={payload['invalid_face_indices_sample']}",
        "",
        f"verts[{len(verts) // 3}]={chunk3(verts)}",
        f"faces[{len(faces) // 3}]={chunk3(faces)}",
        f"edges[{len(edges)}]={edges}",
        "",
    ]
    path.write_text("\n".join(lines))


def write_obj(path: Path, verts: list[float], faces: list[int]) -> None:
    max_vertex_index = (len(verts) // 3) - 1
    with path.open("w") as f:
        f.write("# ifcbench inspect-shape\n")
        for x, y, z in chunk3(verts):
            f.write(f"v {x:.12g} {y:.12g} {z:.12g}\n")
        for a, b, c in chunk3(faces):
            if min(a, b, c) < 0 or max(a, b, c) > max_vertex_index:
                continue
            f.write(f"f {a + 1} {b + 1} {c + 1}\n")


def rotate_xyz(point: tuple[float, float, float], rx_deg: float, ry_deg: float, rz_deg: float) -> tuple[float, float, float]:
    x, y, z = point
    rx = math.radians(rx_deg)
    ry = math.radians(ry_deg)
    rz = math.radians(rz_deg)

    cy, sy = math.cos(rx), math.sin(rx)
    y, z = (y * cy - z * sy), (y * sy + z * cy)

    cy, sy = math.cos(ry), math.sin(ry)
    x, z = (x * cy + z * sy), (-x * sy + z * cy)

    cz, sz = math.cos(rz), math.sin(rz)
    x, y = (x * cz - y * sz), (x * sz + y * cz)
    return (x, y, z)


# Polygon styles by group style key; emitted once as CSS so each polygon only carries a class.
STYLE_CSS = ('<style>polygon{stroke-width:.6}.n{fill:#d9c27a;fill-opacity:.55;stroke:#5b4b22}'
             '.e{fill:#e05252;fill-opacity:.6;stroke:#7a1c1c}.w{fill:#f0a640;fill-opacity:.6;stroke:#7a4a0c}'
             '.g{fill:none;stroke:#9a9a9a}</style>')
STYLE_CLASS = {"normal": "n", "error": "e", "warn": "w", "ghost": "g"}


def _normalise(groups: list[dict]) -> list[list[tuple[float, float, float]]]:
    """Centre and scale every group's vertices with one shared transform so
    the products keep their relative placement."""
    all_verts: list[float] = []
    for g in groups:
        all_verts.extend(g["verts"])
    bb_min, bb_max = metrics.bbox(all_verts)
    centre = [(bb_min[i] + bb_max[i]) / 2.0 for i in range(3)]
    extent = max(bb_max[0] - bb_min[0], bb_max[1] - bb_min[1], bb_max[2] - bb_min[2], 1e-9)
    return [[((x - centre[0]) / extent, (y - centre[1]) / extent, (z - centre[2]) / extent)
             for x, y, z in chunk3(g["verts"])] for g in groups]


def _triangles(groups: list[dict], pts: list[list[tuple[float, float, float]]], max_tris: int):
    """(group index, ia, ib, ic) for every triangle; the largest ones are
    kept when there are more than max_tris so the silhouette survives."""
    tris = []
    for gi, g in enumerate(groups):
        p = pts[gi]
        for ia, ib, ic in chunk3(g["faces"]):
            if max(ia, ib, ic) >= len(p):
                continue
            a, b, c = p[ia], p[ib], p[ic]
            ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            area2 = (uy * vz - uz * vy) ** 2 + (uz * vx - ux * vz) ** 2 + (ux * vy - uy * vx) ** 2
            tris.append((area2, gi, ia, ib, ic))
    if len(tris) > max_tris:
        tris.sort(key=lambda t: -t[0])
        tris = tris[:max_tris]
    return [t[1:] for t in tris]


def _view(groups, pts, tris, title, rx, ry, rz, ox, oy, size) -> str:
    rotated = [[rotate_xyz(p, rx, ry, rz) for p in group_pts] for group_pts in pts]
    scaled = [[(ox + size * (0.5 + 0.9 * x), oy + size * (0.5 - 0.9 * y), z) for x, y, z in group_pts]
              for group_pts in rotated]
    polys = []
    for gi, ia, ib, ic in tris:
        pa, pb, pc = scaled[gi][ia], scaled[gi][ib], scaled[gi][ic]
        polys.append(((pa[2] + pb[2] + pc[2]) / 3.0, gi, pa, pb, pc))
    polys.sort(key=lambda item: item[0])
    parts = [f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{size:.1f}" height="{size:.1f}" fill="#fbfaf5" stroke="#d9d3c3"/>',
             f'<text x="{ox + 8:.1f}" y="{oy + 16:.1f}" font-size="12" font-family="monospace" fill="#3b3428">{title}</text>']
    for _depth, gi, pa, pb, pc in polys:
        cls = STYLE_CLASS.get(groups[gi].get("style", "normal"), "n")
        points = " ".join(f"{p[0]:.0f},{p[1]:.0f}" for p in (pa, pb, pc))
        parts.append(f'<polygon class="{cls}" points="{points}"/>')
    return "\n".join(parts)


def render_sheet(groups: list[dict], header: str, max_tris: int = 2500) -> str:
    """One SVG for a set of meshes: a large isometric view with front, top and
    side views stacked beside it. `groups` are dicts with verts, faces and a
    style key (normal / error / warn / ghost); the transform is shared so the
    products keep their relative placement."""
    groups = [g for g in groups if g["verts"] and g["faces"]]
    big, small, gap, top = 420.0, 132.0, 12.0, 44.0
    width = gap + big + gap + small + gap
    height = top + big + gap + 16.0
    cells = []
    if groups:
        pts = _normalise(groups)
        tris = _triangles(groups, pts, max_tris)
        cells.append(_view(groups, pts, tris, "iso", 35.264, 45.0, 0.0, gap, top, big))
        small_tris = _triangles(groups, pts, max_tris // 3) if len(tris) > max_tris // 3 else tris
        for i, (title, rx, ry, rz) in enumerate((("front", 0.0, 0.0, 0.0), ("top", 90.0, 0.0, 0.0),
                                                 ("side", 0.0, 90.0, 0.0))):
            cells.append(_view(groups, pts, small_tris, title, rx, ry, rz, gap + big + gap, top + i * (small + gap), small))
    else:
        cells.append(f'<text x="{gap:.0f}" y="{top + 40:.0f}" font-size="14" font-family="monospace" fill="#7a1c1c">'
                     "no triangulated geometry</text>")
    ly = height - 8
    legend = ('<g font-size="11" font-family="monospace" fill="#3b3428">'
              f'<rect x="{width - 230:.0f}" y="{ly - 10:.0f}" width="10" height="10" fill="#e05252"/><text x="{width - 216:.0f}" y="{ly:.0f}">error</text>'
              f'<rect x="{width - 170:.0f}" y="{ly - 10:.0f}" width="10" height="10" fill="#f0a640"/><text x="{width - 156:.0f}" y="{ly:.0f}">warn</text>'
              f'<rect x="{width - 110:.0f}" y="{ly - 10:.0f}" width="10" height="10" fill="none" stroke="#9a9a9a"/><text x="{width - 96:.0f}" y="{ly:.0f}">opening/space</text></g>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
            f'viewBox="0 0 {width:.0f} {height:.0f}">\n{STYLE_CSS}\n<rect width="100%" height="100%" fill="#f3efe3"/>\n'
            f'<text x="{gap:.0f}" y="26" font-size="14" font-family="monospace" fill="#2b2418">{header}</text>\n'
            f"{legend}\n{os.linesep.join(cells)}\n</svg>\n")


def write_preview_svg(path: Path, payload: dict) -> None:
    header = (f"{payload['ifc_type']} #{payload['express_id']}  {payload['kernel']}  "
              f"verts={payload['metrics']['n_verts']}  tris={payload['metrics']['n_tris']}")
    group = {"verts": payload["verts"], "faces": payload["faces"], "style": "normal"}
    path.write_text(render_sheet([group], header))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--id", required=True, type=int)
    parser.add_argument("--kernel", required=True)
    parser.add_argument("--num-threads", type=int, default=1)
    parser.add_argument("--settings", default="{}")
    parser.add_argument("--exclude", default="")
    parser.add_argument("--include", default="")
    parser.add_argument("--out-dir", required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    import ifcopenshell
    import ifcopenshell.geom

    settings_dict = json.loads(args.settings)
    exclude = [s for s in args.exclude.split(",") if s]
    include = [s for s in args.include.split(",") if s]

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        model = ifcopenshell.open(args.model)
        element = model.by_id(args.id)
        if element is None:
            raise ValueError(f"element #{args.id} not found")

        settings = ifcopenshell.geom.settings()
        for key, value in settings_dict.items():
            settings.set(key, value)

        element_type = element.is_a()
        if exclude and element_type in exclude:
            raise ValueError(f"element #{args.id} is excluded by setting filters ({element_type})")
        if include and element_type not in include:
            raise ValueError(f"element #{args.id} does not match setting include filters ({element_type})")

        iterator_kwargs = {
            "include": [element],
            "geometry_library": args.kernel,
        }

        iterator = ifcopenshell.geom.iterator(
            settings,
            model,
            num_threads=args.num_threads,
            **iterator_kwargs,
        )
        if not iterator.initialize():
            raise RuntimeError("iterator.initialize() returned False")

        captured = None
        yielded_count = 0
        while True:
            shape = iterator.get()
            yielded_count += 1
            if captured is None:
                geom = shape.geometry
                verts = list(geom.verts)
                faces = list(geom.faces)
                captured = {
                    "express_id": int(getattr(shape, "id", args.id)),
                    "ifc_type": getattr(shape, "type", element_type),
                    "guid": getattr(shape, "guid", getattr(element, "GlobalId", None)),
                    "n_meshes": getattr(geom, "n_subshapes", None) or len(getattr(geom, "materials", []) or []) or None,
                    "verts": verts,
                    "faces": faces,
                }
            if not iterator.next():
                break
        if captured is None:
            raise RuntimeError("iterator yielded no shapes")

        verts = captured["verts"]
        faces = captured["faces"]
        edges = edge_list(faces)
        invalid_indices = invalid_face_indices(verts, faces)
        metric_error = None
        try:
            metric_bundle = metrics.extract_all(verts, faces)
        except Exception as exc:
            metric_error = str(exc)
            metric_bundle = {
                "n_verts": len(verts) // 3,
                "n_tris": len(faces) // 3,
                "n_edges": len(edges),
                "is_closed": None,
                "is_edge_manifold": None,
                "euler_char": None,
                "genus": None,
                "surface_area": None,
                "volume": None,
                "bbox_min": metrics.bbox(verts)[0] if verts else None,
                "bbox_max": metrics.bbox(verts)[1] if verts else None,
                "centroid_mean": metrics.centroid_vertex_mean(verts) if verts else None,
                "centroid_area": None,
                "hash_quantised": metrics.hash_quantised_verts(verts) if verts else None,
            }

        payload = {
            "model": os.path.abspath(args.model),
            "ifcopenshell_version": getattr(ifcopenshell, "version", None),
            "kernel": args.kernel,
            "num_threads": args.num_threads,
            "settings": settings_dict,
            "exclude": exclude,
            "include": include,
            "express_id": captured["express_id"],
            "requested_express_id": args.id,
            "ifc_type": captured["ifc_type"],
            "guid": captured["guid"],
            "yielded_count": yielded_count,
            "n_meshes": captured["n_meshes"],
            "verts": verts,
            "faces": faces,
            "edges": edges,
            "invalid_face_index_count": len(invalid_indices),
            "invalid_face_indices_sample": invalid_indices[:20],
            "metric_error": metric_error,
            "metrics": metric_bundle,
        }

        write_mesh_json(out_dir / "mesh.json", payload)
        write_mesh_txt(out_dir / "mesh.txt", payload)
        write_obj(out_dir / "mesh.obj", verts, faces)
        if verts and faces:
            write_preview_svg(out_dir / "preview.svg", payload)

        manifest = {
            "artifacts": {
                "mesh_json": "mesh.json",
                "mesh_txt": "mesh.txt",
                "mesh_obj": "mesh.obj",
                "preview_svg": "preview.svg" if verts and faces else None,
            }
        }
        (out_dir / "artifacts.json").write_text(json.dumps(manifest, indent=2) + "\n")
        return 0
    except Exception as exc:
        error = {
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }
        (out_dir / "error.json").write_text(json.dumps(error, indent=2) + "\n")
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
