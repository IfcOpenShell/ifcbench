"""Inner probe — runs in an env venv, imports ifcopenshell, writes JSONL.

Invoked by the runner as a subprocess:

    envs/<label>/bin/python -m ifcbench.probe \\
        --model models/foo.ifc \\
        --kernel opencascade \\
        --num-threads 1 \\
        --settings '{"use-world-coords": true}' \\
        --exclude IfcOpeningElement,IfcSpace \\
        --out results/run-42.jsonl

Output is JSONL: one record per element plus one final summary record.
The probe is stdlib-only apart from ifcopenshell itself, so it runs in any
env venv without extra installs (PYTHONPATH points at src/ for the
ifcbench.metrics import).

Failures are recorded as element rows with `error` set; only fatal
errors (can't open IFC, kernel returns no iterator) abort the probe.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

try:
    from . import metrics
except ImportError:
    from ifcbench import metrics  # type: ignore[no-redef]


def _to_jsonable(obj):
    """JSON encoder for bytes (hashes) and tuples."""
    if isinstance(obj, bytes):
        return obj.hex()
    raise TypeError(f"unhandled type {type(obj)}")


def emit(out, rec):
    out.write(json.dumps(rec, default=_to_jsonable))
    out.write("\n")


def element_error(kind: str, msg: str | None = None) -> str:
    return f"{kind}: {msg}" if msg else kind


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True, help="path to IFC file")
    p.add_argument("--kernel", required=True)
    p.add_argument("--num-threads", type=int, default=1)
    p.add_argument("--settings", default="{}",
                   help='JSON dict of settings to pass to ifcopenshell.geom.settings()')
    p.add_argument("--exclude", default="",
                   help="comma-separated IFC types to exclude")
    p.add_argument("--include", default="",
                   help="comma-separated IFC types to include (empty = all)")
    p.add_argument("--out", required=True, help="output JSONL path")
    args = p.parse_args()

    import ifcopenshell
    import ifcopenshell.geom

    settings_dict = json.loads(args.settings)
    exclude = [s for s in args.exclude.split(",") if s]
    include = [s for s in args.include.split(",") if s]

    out_f = open(args.out, "w")

    header = {
        "kind": "header",
        "ifcopenshell_version": getattr(ifcopenshell, "version", None),
        "kernel": args.kernel,
        "num_threads": args.num_threads,
        "settings": settings_dict,
        "exclude": exclude,
        "include": include,
        "model": os.path.abspath(args.model),
    }
    emit(out_f, header)

    try:
        ifc_file = ifcopenshell.open(args.model)
    except Exception as e:
        emit(out_f, {
            "kind": "fatal",
            "stage": "open_ifc",
            "error": str(e),
            "traceback": traceback.format_exc(),
        })
        out_f.close()
        sys.exit(2)

    settings = ifcopenshell.geom.settings()
    for k, v in settings_dict.items():
        try:
            settings.set(k, v)
        except Exception as e:
            emit(out_f, {"kind": "warn", "msg": f"setting {k}={v} failed: {e}"})

    iterator_kwargs = {"geometry_library": args.kernel}
    if exclude:
        iterator_kwargs["exclude"] = exclude
    if include:
        iterator_kwargs["include"] = include

    try:
        iterator = ifcopenshell.geom.iterator(
            settings, ifc_file, args.num_threads, **iterator_kwargs,
        )
    except Exception as e:
        emit(out_f, {
            "kind": "fatal",
            "stage": "create_iterator",
            "error": str(e),
            "traceback": traceback.format_exc(),
        })
        out_f.close()
        sys.exit(3)

    t0 = time.perf_counter_ns()
    init_ok = iterator.initialize()
    init_time_ns = time.perf_counter_ns() - t0

    element_count = 0
    failure_count = 0
    record_per_element_time = (args.num_threads == 1)

    if init_ok:
        last_t = time.perf_counter_ns()
        while True:
            try:
                shape = iterator.get()
            except Exception as e:
                emit(out_f, {
                    "kind": "element",
                    "express_id": None,
                    "ifc_type": None,
                    "error": element_error("get_failed", str(e)),
                })
                failure_count += 1
                if not iterator.next():
                    break
                continue

            try:
                geom = shape.geometry  # type: ignore[attr-defined]
                verts = list(geom.verts)
                faces = list(geom.faces)
                m = metrics.extract_all(verts, faces)
                rec = {
                    "kind": "element",
                    "express_id": int(shape.id),  # type: ignore[attr-defined]
                    "ifc_type": shape.type,  # type: ignore[attr-defined]
                    "guid": getattr(shape, "guid", None),
                    "n_verts": m["n_verts"],
                    "n_tris": m["n_tris"],
                    "n_edges": m["n_edges"],
                    "is_closed": m["is_closed"],
                    "is_edge_manifold": m["is_edge_manifold"],
                    "euler_char": m["euler_char"],
                    "genus": m["genus"],
                    "surface_area": m["surface_area"],
                    "volume": m["volume"],
                    "bbox_min": m["bbox_min"],
                    "bbox_max": m["bbox_max"],
                    "centroid_mean": m["centroid_mean"],
                    "centroid_area": m["centroid_area"],
                    "hash_quantised": m["hash_quantised"],
                    "n_meshes": getattr(geom, "n_subshapes", None) or len(getattr(geom, "materials", []) or []) or None,
                    "error": None if m["n_verts"] > 0 else "no_verts",
                }
                if record_per_element_time:
                    now = time.perf_counter_ns()
                    rec["time_ns"] = now - last_t
                    last_t = now
                else:
                    rec["time_ns"] = None
                if rec["error"]:
                    failure_count += 1
                emit(out_f, rec)
                element_count += 1
            except Exception as e:
                failure_count += 1
                emit(out_f, {
                    "kind": "element",
                    "express_id": int(getattr(shape, "id", 0) or 0) or None,
                    "ifc_type": getattr(shape, "type", None),
                    "error": element_error("metric_failed", str(e)),
                    "time_ns": None,
                })

            if not iterator.next():
                break

    total_time_ns = time.perf_counter_ns() - t0

    emit(out_f, {
        "kind": "summary",
        "init_ok": init_ok,
        "init_time_ns": init_time_ns,
        "total_time_ns": total_time_ns,
        "element_count": element_count,
        "failure_count": failure_count,
    })

    out_f.close()


if __name__ == "__main__":
    main()
