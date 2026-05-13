#!/usr/bin/env python3
"""Probe one element through the iterator and dump the raw mesh."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import ifcopenshell
import ifcopenshell.geom

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from ifcbench import metrics


def edge_list(faces: list[int]) -> list[tuple[int, int]]:
    edges = set()
    for i in range(0, len(faces), 3):
        a, b, c = faces[i], faces[i + 1], faces[i + 2]
        for u, v in ((a, b), (b, c), (c, a)):
            edges.add((u, v) if u < v else (v, u))
    return sorted(edges)


def chunk3(values: list[float] | list[int]) -> list[tuple[float, float, float] | tuple[int, int, int]]:
    return [
        (values[i], values[i + 1], values[i + 2])
        for i in range(0, len(values), 3)
    ]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=str(ROOT / "models" / "dental_clinic.ifc"))
    parser.add_argument("--id", type=int, default=3059)
    parser.add_argument("--kernel", default="cgal-simple")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    model_path = Path(args.model).resolve()
    model = ifcopenshell.open(str(model_path))
    element = model.by_id(args.id)
    if element is None:
        print(f"element #{args.id} not found")
        return 1

    openings = list(getattr(element, "HasOpenings", []) or [])

    settings = ifcopenshell.geom.settings()
    iterator = ifcopenshell.geom.iterator(
        settings,
        model,
        num_threads=1,
        include=[element],
        geometry_library=args.kernel,
    )

    init_ok = iterator.initialize()

    print(f"model={model_path}")
    print(f"element_id={args.id}")
    print(f"element_type={element.is_a()}")
    print(f"global_id={getattr(element, 'GlobalId', None)}")
    print(f"has_openings={bool(openings)}")
    print(f"opening_count={len(openings)}")
    print(f"kernel={args.kernel}")
    print(f"initialize={init_ok}")

    yielded = 0
    if init_ok:
        while True:
            shape = iterator.get()
            geom = shape.geometry
            verts = list(geom.verts)
            faces = list(geom.faces)
            metric_bundle = metrics.extract_all(verts, faces)
            edges = edge_list(faces)
            yielded += 1

            print(
                f"yielded[{yielded}] "
                f"shape_id={getattr(shape, 'id', None)} "
                f"type={getattr(shape, 'type', None)} "
                f"guid={getattr(shape, 'guid', None)} "
                f"n_verts={metric_bundle['n_verts']} "
                f"n_faces={metric_bundle['n_tris']}"
            )
            print(f"n_edges={metric_bundle['n_edges']}")
            print(f"is_closed={metric_bundle['is_closed']}")
            print(f"is_edge_manifold={metric_bundle['is_edge_manifold']}")
            print(f"euler_char={metric_bundle['euler_char']}")
            print(f"genus={metric_bundle['genus']}")
            print(f"surface_area={metric_bundle['surface_area']}")
            print(f"volume={metric_bundle['volume']}")
            print(f"bbox_min={metric_bundle['bbox_min']}")
            print(f"bbox_max={metric_bundle['bbox_max']}")
            print(f"centroid_mean={metric_bundle['centroid_mean']}")
            print(f"centroid_area={metric_bundle['centroid_area']}")
            print(f"hash_quantised={metric_bundle['hash_quantised'].hex() if metric_bundle['hash_quantised'] else None}")
            print(f"verts[{len(verts) // 3}]={chunk3(verts)}")
            print(f"faces[{len(faces) // 3}]={chunk3(faces)}")
            print(f"edges[{len(edges)}]={edges}")
            if not iterator.next():
                break

    print(f"yielded_count={yielded}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
