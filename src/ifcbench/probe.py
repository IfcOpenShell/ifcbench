"""Inner probe — runs in an env venv, imports ifcopenshell, writes JSONL.

Invoked by the runner as a subprocess:

    envs/<label>/bin/python -m ifcbench.probe \\
        --model models/foo.ifc \\
        --kernel opencascade \\
        --num-threads 1 \\
        --settings '{"use-world-coords": true}' \\
        --exclude IfcOpeningElement,IfcSpace \\
        --out results/run-42.jsonl

Output is JSONL: one `product` record per IfcProduct that carries a shape
representation (emitted before any geometry is attempted, so a crash still
leaves the inventory behind), one `element` record per shape the iterator
produced, and one final `summary` record. The probe is stdlib-only apart
from ifcopenshell itself, so it runs in any env venv without extra installs
(PYTHONPATH points at src/ for the ifcbench.metrics import).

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


# Quantities compared against the mesh. IfcOpenShell's own --calculate-quantities
# output is always in metres; other authors are scaled by the project units.
VOLUME_QUANTITIES = ("Volume", "NetVolume", "GrossVolume")
AREA_QUANTITIES = ("Total Surface Area",)

SI_PREFIX = {
    "EXA": 1e18, "PETA": 1e15, "TERA": 1e12, "GIGA": 1e9, "MEGA": 1e6, "KILO": 1e3,
    "HECTO": 1e2, "DECA": 1e1, None: 1.0, "DECI": 1e-1, "CENTI": 1e-2, "MILLI": 1e-3,
    "MICRO": 1e-6, "NANO": 1e-9, "PICO": 1e-12, "FEMTO": 1e-15, "ATTO": 1e-18,
}
UNIT_DIMENSION = {"LENGTHUNIT": 1, "AREAUNIT": 2, "VOLUMEUNIT": 3}


def _to_jsonable(obj):
    """JSON encoder for bytes (hashes) and tuples."""
    if isinstance(obj, bytes):
        return obj.hex()
    raise TypeError(f"unhandled type {type(obj)}")


def emit(out, rec):
    out.write(json.dumps(rec, default=_to_jsonable))
    out.write("\n")
    out.flush()


def element_error(kind: str, msg: str | None = None) -> str:
    return f"{kind}: {msg}" if kind and msg else kind


def apply_setting(settings, name: str, value) -> None:
    """Set a geometry setting by its 0.8 string name, falling back to the
    0.7 enum attribute (USE_WORLD_COORDS etc.)."""
    try:
        settings.set(name, value)
    except Exception:
        settings.set(getattr(settings, name.upper().replace("-", "_")), value)


def make_iterator(ifc_file, settings, num_threads: int, kernel: str,
                  include: list[str], exclude: list[str]):
    import ifcopenshell.geom

    kwargs = {}
    if exclude:
        kwargs["exclude"] = exclude
    if include:
        kwargs["include"] = include
    try:
        return ifcopenshell.geom.iterator(settings, ifc_file, num_threads,
                                          geometry_library=kernel, **kwargs)
    except TypeError:
        if kernel != "opencascade":
            raise RuntimeError(f"this IfcOpenShell has no kernel selection; cannot run {kernel}")
        return ifcopenshell.geom.iterator(settings, ifc_file, num_threads, **kwargs)


def unit_scale(ifc_file, unit_type: str) -> float:
    """Factor converting the project's unit for `unit_type` to SI (m, m2, m3)."""
    dim = UNIT_DIMENSION[unit_type]
    try:
        projects = ifc_file.by_type("IfcProject")
        if not projects or not projects[0].UnitsInContext:
            return 1.0
        for unit in projects[0].UnitsInContext.Units or []:
            if getattr(unit, "UnitType", None) == unit_type:
                return _unit_to_si(unit, dim)
    except Exception:
        return 1.0
    return 1.0


def _unit_to_si(unit, dim: int) -> float:
    if unit.is_a("IfcSIUnit"):
        return SI_PREFIX.get(unit.Prefix, 1.0) ** dim
    if unit.is_a("IfcConversionBasedUnit"):
        factor = unit.ConversionFactor
        value = factor.ValueComponent.wrappedValue
        return float(value) * _unit_to_si(factor.UnitComponent, dim)
    return 1.0


def product_quantities(product) -> tuple[dict, str | None]:
    """Authored volume/area quantities on `product` plus the application
    developer name of the quantity set (IfcOpenShell for --augmented files)."""
    found: dict[str, float] = {}
    author = None
    for rel in getattr(product, "IsDefinedBy", None) or []:
        if not rel.is_a("IfcRelDefinesByProperties"):
            continue
        pdef = rel.RelatingPropertyDefinition
        if pdef is None or not pdef.is_a("IfcElementQuantity"):
            continue
        for q in pdef.Quantities or []:
            if q.is_a("IfcQuantityVolume") and q.Name in VOLUME_QUANTITIES:
                found[q.Name] = float(q.VolumeValue)
            elif q.is_a("IfcQuantityArea") and q.Name in AREA_QUANTITIES:
                found[q.Name] = float(q.AreaValue)
            else:
                continue
            if author is None:
                try:
                    author = pdef.OwnerHistory.OwningApplication.ApplicationDeveloper.Name
                except Exception:
                    author = None
    return found, author


def emit_products(out, ifc_file) -> int:
    """One record per IfcProduct with a shape representation."""
    vol_scale = unit_scale(ifc_file, "VOLUMEUNIT")
    area_scale = unit_scale(ifc_file, "AREAUNIT")
    count = 0
    for product in ifc_file.by_type("IfcProduct"):
        rep = product.Representation
        if rep is None:
            continue
        identifiers = []
        for r in rep.Representations or []:
            identifiers.append(r.RepresentationIdentifier or "")
        if not identifiers:
            continue
        try:
            n_openings = len(product.HasOpenings)
        except Exception:
            n_openings = 0
        quantities, author = product_quantities(product)
        if quantities and author != "IfcOpenShell":
            quantities = {
                k: v * (area_scale if k in AREA_QUANTITIES else vol_scale)
                for k, v in quantities.items()
            }
        emit(out, {
            "kind": "product",
            "express_id": product.id(),
            "ifc_type": product.is_a(),
            "guid": getattr(product, "GlobalId", None),
            "rep_identifiers": identifiers,
            "n_openings": n_openings,
            "quantities": quantities,
            "qto_author": author,
        })
        count += 1
    return count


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

    try:
        emit_products(out_f, ifc_file)
    except Exception as e:
        emit(out_f, {"kind": "warn", "msg": f"product inventory failed: {e}"})

    settings = ifcopenshell.geom.settings()
    for k, v in settings_dict.items():
        try:
            apply_setting(settings, k, v)
        except Exception as e:
            emit(out_f, {"kind": "warn", "msg": f"setting {k}={v} failed: {e}"})

    try:
        iterator = make_iterator(ifc_file, settings, args.num_threads, args.kernel, include, exclude)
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
    # With curves enabled the iterator yields a product's curve representations (an
    # Axis polyline) as separate shapes besides its body; keep the record with
    # triangles for a product, and only fall back to a curve-only one.
    tris_seen: dict[int, int] = {}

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
                    "n_flipped_edges": m["n_flipped_edges"],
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
                eid = rec["express_id"]
                if eid in tris_seen and (tris_seen[eid] > 0 or rec["n_tris"] == 0):
                    if not iterator.next():
                        break
                    continue
                tris_seen[eid] = rec["n_tris"]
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
