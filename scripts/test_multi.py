#!/usr/bin/env python3
"""Run one model/kernel multiple times and compare yielded express IDs."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import ifcopenshell
import ifcopenshell.geom

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from ifcbench import metrics


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="Path to IFC model")
    parser.add_argument("--kernel", required=True, help="Geometry library name")
    parser.add_argument("--runs", type=int, default=5, help="Number of repeated runs")
    parser.add_argument("--threads", type=int, default=1, help="Iterator thread count")
    return parser.parse_args()


def collect_shapes(model_path: Path, kernel: str, threads: int) -> dict[int, dict[str, object]]:
    model = ifcopenshell.open(str(model_path))
    settings = ifcopenshell.geom.settings()
    iterator = ifcopenshell.geom.iterator(
        settings,
        model,
        num_threads=threads,
        geometry_library=kernel,
    )

    if not iterator.initialize():
        raise RuntimeError("iterator.initialize() returned False")

    shapes: dict[int, dict[str, object]] = {}
    while True:
        shape = iterator.get()
        express_id = getattr(shape, "id", None)
        if express_id is not None:
            verts = list(shape.geometry.verts)
            faces = list(shape.geometry.faces)
            shapes[express_id] = {
                "n_verts": len(verts) // 3,
                "n_tris": len(faces) // 3,
                "hash_quantised": metrics.hash_quantised_verts(verts).hex() if verts else None,
            }
        if not iterator.next():
            break
    return shapes


def main() -> int:
    args = parse_args()
    model_path = Path(args.model).resolve()
    if args.runs < 2:
        raise SystemExit("--runs must be at least 2")

    run_shapes: list[dict[int, dict[str, object]]] = []
    for index in range(args.runs):
        shapes = collect_shapes(model_path, args.kernel, args.threads)
        run_shapes.append(shapes)
        print(f"run={index + 1} yielded={len(shapes)}")

    baseline = run_shapes[0]
    any_diff = False
    for index, current in enumerate(run_shapes[1:], start=2):
        baseline_ids = set(baseline.keys())
        current_ids = set(current.keys())
        missing = sorted(baseline_ids - current_ids)
        new = sorted(current_ids - baseline_ids)
        changed = sorted(
            express_id
            for express_id in (baseline_ids & current_ids)
            if baseline[express_id] != current[express_id]
        )
        if missing or new or changed:
            any_diff = True
        print(f"\ncompare baseline=1 run={index}")
        print(f"  baseline_count={len(baseline_ids)}")
        print(f"  run_count={len(current_ids)}")
        print(f"  missing_from_run={len(missing)}")
        if missing:
            print(f"  missing_ids={missing}")
        print(f"  new_in_run={len(new)}")
        if new:
            print(f"  new_ids={new}")
        print(f"  changed_geometry={len(changed)}")
        for express_id in changed:
            baseline_sig = baseline[express_id]
            current_sig = current[express_id]
            print(
                f"  changed_id={express_id}  "
                f"baseline=(verts={baseline_sig['n_verts']}, tris={baseline_sig['n_tris']}, hash={baseline_sig['hash_quantised']})  "
                f"run=(verts={current_sig['n_verts']}, tris={current_sig['n_tris']}, hash={current_sig['hash_quantised']})"
            )

    if not any_diff:
        print("\nno express ID or geometry differences detected")
        return 0

    print("\nexpress ID or geometry differences detected")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
