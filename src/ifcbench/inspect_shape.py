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


def bbox_extents(verts: list[float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    return metrics.bbox(verts)


def center_and_scale(verts: list[float]) -> tuple[list[tuple[float, float, float]], float]:
    bb_min, bb_max = bbox_extents(verts)
    cx = (bb_min[0] + bb_max[0]) / 2.0
    cy = (bb_min[1] + bb_max[1]) / 2.0
    cz = (bb_min[2] + bb_max[2]) / 2.0
    dx = bb_max[0] - bb_min[0]
    dy = bb_max[1] - bb_min[1]
    dz = bb_max[2] - bb_min[2]
    extent = max(dx, dy, dz, 1.0)
    pts = []
    for x, y, z in chunk3(verts):
        pts.append(((x - cx) / extent, (y - cy) / extent, (z - cz) / extent))
    return pts, extent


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


def project_view(
    verts: list[float],
    faces: list[int],
    title: str,
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
    ox: float,
    oy: float,
    size: float,
) -> str:
    pts, _extent = center_and_scale(verts)
    rotated = [rotate_xyz(p, rx_deg, ry_deg, rz_deg) for p in pts]
    projected = [(x, -y, z) for x, y, z in rotated]
    scaled = [
        (ox + size * (0.5 + 0.9 * x), oy + size * (0.5 + 0.9 * y), z)
        for x, y, z in projected
    ]

    tris = []
    for i in range(0, len(faces), 3):
        ia, ib, ic = faces[i], faces[i + 1], faces[i + 2]
        pa = scaled[ia]
        pb = scaled[ib]
        pc = scaled[ic]
        depth = (pa[2] + pb[2] + pc[2]) / 3.0
        tris.append((depth, pa, pb, pc))
    tris.sort(key=lambda item: item[0])

    parts = [
        f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{size:.1f}" height="{size:.1f}" fill="#fbfaf5" stroke="#d9d3c3"/>',
        f'<text x="{ox + 12:.1f}" y="{oy + 22:.1f}" font-size="14" font-family="monospace" fill="#3b3428">{title}</text>',
    ]
    for _depth, pa, pb, pc in tris:
        points = " ".join(f"{p[0]:.1f},{p[1]:.1f}" for p in (pa, pb, pc))
        parts.append(
            f'<polygon points="{points}" fill="#d9c27a" fill-opacity="0.55" stroke="#5b4b22" stroke-width="0.8"/>'
        )
    return "\n".join(parts)


def write_preview_svg(path: Path, payload: dict) -> None:
    verts = payload["verts"]
    faces = payload["faces"]
    size = 280.0
    gap = 20.0
    width = 2 * size + 3 * gap
    height = 2 * size + 3 * gap + 40.0
    views = [
        ("front", 0.0, 0.0, 0.0),
        ("top", 90.0, 0.0, 0.0),
        ("side", 0.0, 90.0, 0.0),
        ("iso", 35.264, 45.0, 0.0),
    ]

    cells = []
    for idx, (title, rx, ry, rz) in enumerate(views):
        col = idx % 2
        row = idx // 2
        ox = gap + col * (size + gap)
        oy = gap + row * (size + gap) + 40.0
        cells.append(project_view(verts, faces, title, rx, ry, rz, ox, oy, size))

    header = (
        f"{payload['ifc_type']} #{payload['express_id']}  "
        f"{payload['kernel']}  verts={payload['metrics']['n_verts']}  tris={payload['metrics']['n_tris']}"
    )
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" viewBox="0 0 {width:.0f} {height:.0f}">
<rect width="100%" height="100%" fill="#f3efe3"/>
<text x="20" y="26" font-size="18" font-family="monospace" fill="#2b2418">{header}</text>
{os.linesep.join(cells)}
</svg>
"""
    path.write_text(svg)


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
