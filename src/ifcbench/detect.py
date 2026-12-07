"""Detectors: turn one run's rows (plus an optional sibling run made with
`disable-opening-subtractions`) into `findings`.

Each detector yields (model_id, express_id, ifc_type, detector, severity,
measured, expected, detail). Severity is `error` for things that are wrong
by construction (crash, inverted solid, mismatch against IfcOpenShell's own
authored quantities), `warn` for strong hints that need a human look, and
`info` for context that helps triage.

`evaluate()` scores a run against the IfcOpenShell/files naming convention
(`123--wall--segfault.ifc`), which is the only ground truth the corpus has.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from pathlib import Path

from . import accept, db

MODELS_DIR = Path(__file__).resolve().parent.parent.parent / "models"

# Products whose representation never produces a Body shape in the iterator.
NO_BODY_TYPES = {
    "IfcOpeningElement", "IfcOpeningStandardCase", "IfcSpace", "IfcAnnotation",
    "IfcGrid", "IfcVirtualElement", "IfcProjectionElement", "IfcAlignment",
    "IfcPositioningElement", "IfcReferent", "IfcLinearPositioningElement",
}
# Representation identifiers that are not solid geometry.
NON_BODY_IDENTIFIERS = {
    "Axis", "FootPrint", "Annotation", "Box", "Clearance", "Profile", "Reference",
    "CoG", "Lighting", "Surface", "Plan", "SurveyPoints", "Outline", "Analysis", "",
}
# Mesh defects on these are reported as warnings: their geometry is drawn, not built.
LOW_PRIORITY_MESH_TYPES = {"IfcAnnotation"}
DEGENERATE_VOLUME_M3 = 1e-9
CRASH_KINDS = {"segfault", "abort", "timeout", "killed", "fatal"}

# Tolerances for authored quantities vs mesh. IfcOpenShell's --calculate-quantities
# values are exact (BRep) while the mesh is inscribed in the curved surfaces, so
# the mesh may only fall short of them, by at most the tessellation deficit for
# the run's angular deflection (see tessellation_deficit); it may never exceed
# them by more than QTO_TOL_IFCOPENSHELL. Vendor quantities are analytic and may
# legitimately differ a little either way.
QTO_TOL_IFCOPENSHELL = 0.01
QTO_TOL_VENDOR = 0.05
DEFAULT_ANGULAR_DEFLECTION = 0.5  # radians, the kernel default for mesher-angular-deflection
# Below this relative difference two volumes are considered identical.
SAME_VOLUME_TOL = 1e-6
MAX_EXTENT_M = 1e5


def _rel_diff(measured: float, expected: float) -> float:
    return abs(measured - expected) / max(abs(expected), 1e-9)


def tessellation_deficit(angular_deflection: float) -> tuple[float, float]:
    """Largest relative (volume, area) shortfall of an inscribed tessellation
    at this angular deflection: a full circle becomes an n-gon with
    n = ceil(2 pi / deflection), and a doubly curved surface (sphere, torus,
    swept disk along an arc) loses that much in both directions."""
    n = max(3, math.ceil(2 * math.pi / angular_deflection))
    area_1d = 1 - n / (2 * math.pi) * math.sin(2 * math.pi / n)  # n-gon vs circle area
    length_1d = 1 - n / math.pi * math.sin(math.pi / n)  # n-gon vs circle perimeter
    return 1 - (1 - area_1d) ** 2, 1 - (1 - length_1d) ** 2


def run_angular_deflection(run: dict | None) -> float:
    settings = json.loads((run or {}).get("settings_json") or "{}")
    try:
        return float(settings.get("mesher-angular-deflection") or DEFAULT_ANGULAR_DEFLECTION)
    except (TypeError, ValueError):
        return DEFAULT_ANGULAR_DEFLECTION


def _finite(*values) -> bool:
    return all(v is not None and math.isfinite(v) for v in values)


def load_run(conn, run_id: int) -> dict:
    """Everything the detectors need, keyed by model_id."""
    run = db.get_run_info(conn, run_id)
    if run is None:
        raise ValueError(f"run {run_id} not found")
    exclude = set(json.loads(run.get("exclude_json") or "[]"))

    model_runs = {}
    for row in conn.execute(
        "SELECT model_id, exit_kind, exit_code, wall_ns, last_express_id, fatal_stage, fatal_msg, "
        "element_count, failure_count FROM model_runs WHERE run_id = ?", (run_id,)):
        model_runs[row[0]] = dict(zip(
            ["model_id", "exit_kind", "exit_code", "wall_ns", "last_express_id",
             "fatal_stage", "fatal_msg", "element_count", "failure_count"], row))

    elements = defaultdict(dict)
    for row in conn.execute(
        "SELECT model_id, express_id, ifc_type, n_verts, n_tris, is_closed, is_edge_manifold, n_flipped_edges, "
        "surface_area, volume, bbox_min_x, bbox_min_y, bbox_min_z, bbox_max_x, bbox_max_y, bbox_max_z, "
        "error FROM elements WHERE run_id = ?", (run_id,)):
        rec = dict(zip(
            ["model_id", "express_id", "ifc_type", "n_verts", "n_tris", "is_closed", "is_edge_manifold",
             "n_flipped_edges",
             "surface_area", "volume", "min_x", "min_y", "min_z", "max_x", "max_y", "max_z", "error"], row))
        elements[rec["model_id"]][rec["express_id"]] = rec

    products = defaultdict(dict)
    for row in conn.execute(
        "SELECT model_id, express_id, ifc_type, rep_identifiers, n_openings, quantities_json, qto_author "
        "FROM products WHERE run_id = ?", (run_id,)):
        rec = dict(zip(["model_id", "express_id", "ifc_type", "rep_identifiers", "n_openings",
                        "quantities", "qto_author"], row))
        rec["rep_identifiers"] = json.loads(rec["rep_identifiers"] or "[]")
        rec["quantities"] = json.loads(rec["quantities"] or "{}")
        products[rec["model_id"]][rec["express_id"]] = rec

    return {"run": run, "exclude": exclude, "model_runs": model_runs,
            "elements": elements, "products": products}


# ---------------------------------------------------------------- detectors

def detect_crash(data: dict):
    for model_id, mr in data["model_runs"].items():
        kind = mr["exit_kind"]
        if kind in CRASH_KINDS or (kind and kind.startswith(("exit", "signal"))):
            detail = f"exit_kind={kind} rc={mr['exit_code']}"
            if mr.get("fatal_msg"):
                detail += f" stage={mr['fatal_stage']} msg={mr['fatal_msg'][:200]}"
            if mr.get("last_express_id"):
                detail += f" last_element=#{mr['last_express_id']}"
            yield (model_id, None, None, "crash", "error",
                   (mr["wall_ns"] or 0) / 1e9, None, detail)


def has_body(product: dict) -> bool:
    if product["ifc_type"] in NO_BODY_TYPES or product["ifc_type"].startswith("IfcStructural"):
        return False
    return any(ident not in NON_BODY_IDENTIFIERS for ident in product["rep_identifiers"])


def detect_no_geometry(data: dict):
    exclude = data["exclude"] | NO_BODY_TYPES
    for model_id, products in data["products"].items():
        if data["model_runs"].get(model_id, {}).get("exit_kind") != "ok":
            continue  # a crash already explains the missing shapes
        elements = data["elements"].get(model_id, {})
        for eid, product in products.items():
            if product["ifc_type"] in exclude or not has_body(product):
                continue
            element = elements.get(eid)
            if element is None:
                yield (model_id, eid, product["ifc_type"], "no_geometry", "error",
                       None, None, f"has {product['rep_identifiers']} representation but the iterator produced no shape")
            elif element["error"] or not element["n_verts"]:
                yield (model_id, eid, product["ifc_type"], "no_geometry", "error",
                       element["n_verts"], None, f"shape produced but empty: {element['error']}")


def detect_element_error(data: dict):
    for model_id, elements in data["elements"].items():
        for eid, element in elements.items():
            if element["error"] and element["n_verts"]:
                yield (model_id, eid, element["ifc_type"], "element_error", "warn",
                       None, None, element["error"][:200])


def detect_mesh_invariant(data: dict):
    for model_id, elements in data["elements"].items():
        for eid, el in elements.items():
            if not el["n_verts"]:
                continue
            if not el["n_tris"]:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "info",
                       el["n_verts"], None, "vertices but no triangles (curve or point geometry)")
                continue
            extent = [el["max_x"], el["max_y"], el["max_z"], el["min_x"], el["min_y"], el["min_z"]]
            if not _finite(*extent) or max(abs(v) for v in extent) > MAX_EXTENT_M:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "error",
                       max(abs(v) for v in extent if v is not None and math.isfinite(v)) if any(
                           v is not None and math.isfinite(v) for v in extent) else None,
                       MAX_EXTENT_M, f"bbox not finite or beyond {MAX_EXTENT_M:g} m: {extent}")
                continue
            if el["surface_area"] is not None and el["surface_area"] <= 0:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "error",
                       el["surface_area"], None, "zero surface area with vertices present")
                continue
            severity = "warn" if el["ifc_type"] in LOW_PRIORITY_MESH_TYPES else "error"
            if el["is_closed"] and el["volume"] is not None and abs(el["volume"]) < DEGENERATE_VOLUME_M3:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "info",
                       el["volume"], None, "closed mesh with zero volume (degenerate, flat)")
            elif el["is_closed"] and el["volume"] is not None and el["volume"] < 0:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", severity,
                       el["volume"], None, "closed mesh with negative volume (inverted winding)")
            elif el["n_flipped_edges"]:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", severity,
                       el["n_flipped_edges"], 0,
                       "inconsistent face winding (edges whose two triangles disagree on orientation)")
            elif el["is_edge_manifold"] == 0:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "warn",
                       None, None, "non-manifold edges (an edge shared by more than two triangles)")
            elif el["is_closed"] == 0:
                yield (model_id, eid, el["ifc_type"], "mesh_invariant", "info",
                       None, None, "open mesh (boundary edges)")


def detect_quantity_mismatch(data: dict):
    """Mesh volume/area vs quantities authored in the file. IfcOpenShell's own
    quantities are checked one-sidedly: the mesh may fall short by the
    tessellation deficit but not exceed them."""
    volume_deficit, area_deficit = tessellation_deficit(run_angular_deflection(data.get("run")))
    for model_id, products in data["products"].items():
        elements = data["elements"].get(model_id, {})
        for eid, product in products.items():
            q = product["quantities"]
            if not q:
                continue
            el = elements.get(eid)
            if el is None or not el["n_verts"]:
                continue  # no_geometry covers this
            ios = product["qto_author"] == "IfcOpenShell"
            tol = QTO_TOL_IFCOPENSHELL if ios else QTO_TOL_VENDOR
            severity = "error" if ios else "warn"
            expected_volume = q.get("Volume") if ios else (q.get("NetVolume") or q.get("GrossVolume"))
            if expected_volume and expected_volume > 0 and el["volume"] is not None:
                measured = abs(el["volume"])
                diff = _rel_diff(measured, expected_volume)
                allowed = tol if measured >= expected_volume or not ios else volume_deficit
                if diff > allowed:
                    key = "Volume" if ios else ("NetVolume" if q.get("NetVolume") else "GrossVolume")
                    yield (model_id, eid, product["ifc_type"], "quantity_mismatch", severity,
                           measured, expected_volume,
                           f"mesh volume differs {diff * 100:.1f}% from authored {key} ({product['qto_author']})")
            elif expected_volume and expected_volume > 0 and el["volume"] is None:
                yield (model_id, eid, product["ifc_type"], "quantity_mismatch", "warn",
                       None, expected_volume, "authored volume but mesh is not closed, volume undefined")
            area = q.get("Total Surface Area")
            if ios and area and area > 0 and el["surface_area"] is not None:
                diff = _rel_diff(el["surface_area"], area)
                allowed = tol if el["surface_area"] >= area else area_deficit
                if diff > allowed:
                    yield (model_id, eid, product["ifc_type"], "quantity_mismatch", severity,
                           el["surface_area"], area,
                           f"mesh area differs {diff * 100:.1f}% from authored Total Surface Area (IfcOpenShell)")


def detect_missing_subtraction(data: dict, nosub: dict | None):
    """Elements with openings whose geometry does not change when
    subtractions are disabled, or whose mesh matches the authored gross
    volume rather than the net volume."""
    for model_id, products in data["products"].items():
        elements = data["elements"].get(model_id, {})
        nosub_elements = nosub["elements"].get(model_id, {}) if nosub else {}
        for eid, product in products.items():
            if not product["n_openings"]:
                continue
            el = elements.get(eid)
            if el is None or not el["n_verts"]:
                continue
            q = product["quantities"]
            net, gross = q.get("NetVolume"), q.get("GrossVolume")
            if net and gross and gross > net * (1 + QTO_TOL_VENDOR) and el["volume"] is not None:
                measured = abs(el["volume"])
                if _rel_diff(measured, gross) <= QTO_TOL_VENDOR and _rel_diff(measured, net) > QTO_TOL_VENDOR:
                    detail = (f"mesh volume matches authored GrossVolume {gross:.4g}, not NetVolume {net:.4g}; "
                              f"{product['n_openings']} opening(s)")
                    yield (model_id, eid, product["ifc_type"], "missing_subtraction", "error",
                           measured, net, detail)
                    continue
            other = nosub_elements.get(eid)
            if other is None or not other["n_verts"]:
                continue
            v_sub, v_nosub = el["volume"], other["volume"]
            if v_sub is not None and v_nosub is not None:
                if _rel_diff(abs(v_sub), abs(v_nosub)) <= SAME_VOLUME_TOL:
                    yield (model_id, eid, product["ifc_type"], "missing_subtraction", "warn",
                           abs(v_sub), abs(v_nosub),
                           f"volume identical with and without opening subtraction; {product['n_openings']} opening(s)")
            elif el["n_tris"] == other["n_tris"] and el["surface_area"] is not None \
                    and other["surface_area"] is not None \
                    and _rel_diff(el["surface_area"], other["surface_area"]) <= SAME_VOLUME_TOL:
                yield (model_id, eid, product["ifc_type"], "missing_subtraction", "warn",
                       el["surface_area"], other["surface_area"],
                       f"open mesh identical with and without opening subtraction; {product['n_openings']} opening(s)")


DETECTORS = ["crash", "no_geometry", "element_error", "mesh_invariant", "quantity_mismatch",
             "missing_subtraction"]


def run_detectors(conn, run_id: int, nosub_run_id: int | None = None) -> dict[str, int]:
    data = load_run(conn, run_id)
    nosub = load_run(conn, nosub_run_id) if nosub_run_id else None
    rows = []
    rows += list(detect_crash(data))
    rows += list(detect_no_geometry(data))
    rows += list(detect_element_error(data))
    rows += list(detect_mesh_invariant(data))
    rows += list(detect_quantity_mismatch(data))
    rows += list(detect_missing_subtraction(data, nosub))
    files = {mid: MODELS_DIR / file for mid, file in conn.execute("SELECT model_id, file FROM models")}
    rows, _, _ = accept.apply(rows, files)
    db.replace_findings(conn, run_id, rows)
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[f"{row[3]}/{row[4]}"] += 1
    return dict(sorted(counts.items()))


# ---------------------------------------------------------------- evaluation

# IfcOpenShell/files tag -> detectors that are expected to fire (any one suffices).
TAG_EXPECTATIONS = {
    "segfault": {"crash"},
    "abort": {"crash"},
    "timeout": {"crash"},
    "infiniteloop": {"crash"},
    "outofmemory": {"crash"},
    "no-geometry": {"no_geometry", "element_error", "crash"},
    "wrong-geometry": {"quantity_mismatch", "mesh_invariant"},
    "missing-subtraction": {"missing_subtraction", "quantity_mismatch"},
    "failedtoconvertface": {"element_error", "no_geometry", "mesh_invariant"},
}
TAG_ALIASES = {
    "nogeometry": "no-geometry", "wronggeometry": "wrong-geometry",
    "missingsubtraction": "missing-subtraction", "missingsubtractions": "missing-subtraction",
    "missing-subtractions": "missing-subtraction", "infinite-loop": "infiniteloop",
    "out-of-memory": "outofmemory",
}


def tags_from_name(file: str) -> set[str]:
    """`1077--wall--missingSubtraction--augmented.ifc` -> {'missing-subtraction'}."""
    name = file.rsplit("/", 1)[-1]
    name = re.sub(r"\.(ifc_?|ifczip|ifcxml)$", "", name, flags=re.IGNORECASE)
    tags = set()
    for part in name.split("--")[1:]:
        key = part.lower()
        key = TAG_ALIASES.get(key, key)
        if key in TAG_EXPECTATIONS:
            tags.add(key)
    return tags


def settings_from_name(file: str) -> dict:
    """`418--walls--segfault--reorient-shells.ifc` -> {'reorient-shells': True}.

    The IfcOpenShell/files README marks a file whose face sets are schema-legal but
    inconsistently wound with `--reorient-shells`; it is converted with that setting on."""
    name = file.rsplit("/", 1)[-1]
    name = re.sub(r"\.(ifc_?|ifczip|ifcxml)$", "", name, flags=re.IGNORECASE)
    parts = {part.lower() for part in name.split("--")[1:]}
    return {"reorient-shells": True} if "reorient-shells" in parts else {}


def evaluate(conn, run_id: int) -> dict:
    """Score findings against file-name tags. Returns per-tag recall rows and
    the per-file table used to print them."""
    fired: dict[str, set[str]] = defaultdict(set)
    severities: dict[str, dict[str, str]] = defaultdict(dict)
    for f in db.findings_for_run(conn, run_id):
        fired[f["file"]].add(f["detector"])
        severities[f["file"]][f["detector"]] = f["severity"]

    files = [row[0] for row in conn.execute(
        "SELECT m.file FROM model_runs mr JOIN models m ON m.model_id = mr.model_id "
        "WHERE mr.run_id = ? ORDER BY m.file", (run_id,))]

    per_file = []
    per_tag: dict[str, dict[str, int]] = defaultdict(lambda: {"tagged": 0, "detected": 0})
    for file in files:
        tags = tags_from_name(file)
        detectors = fired.get(file, set())
        hits = {}
        for tag in tags:
            ok = bool(TAG_EXPECTATIONS[tag] & detectors)
            hits[tag] = ok
            per_tag[tag]["tagged"] += 1
            per_tag[tag]["detected"] += int(ok)
        per_file.append({"file": file, "tags": sorted(tags), "hits": hits,
                         "fired": sorted(detectors), "severities": severities.get(file, {})})
    return {"per_tag": dict(sorted(per_tag.items())), "per_file": per_file}


# ---------------------------------------------------------------- cross-run matrix

def matrix(conn, run_ids: list[int], severities: set[str] | None = None) -> dict:
    """Per-file detector sets for several runs (typically one per IfcOpenShell
    version), so a file can be classified as resolved, persistent or regressed.

    Returns {"runs": [{"run_id", "env_label", "ios_version"}...],
             "files": [{"file", "tags", "fired": [set per run]}...]}.
    """
    runs = []
    for run_id in run_ids:
        info = db.get_run_info(conn, run_id)
        if info is None:
            raise ValueError(f"run {run_id} not found")
        runs.append({"run_id": run_id, "env_label": info["env_label"], "ios_version": info.get("ios_version")})

    fired: dict[str, list[set[str]]] = defaultdict(lambda: [set() for _ in run_ids])
    for i, run_id in enumerate(run_ids):
        for f in db.findings_for_run(conn, run_id):
            if severities and f["severity"] not in severities:
                continue
            fired[f["file"]][i].add(f["detector"])
        for (file,) in conn.execute(
            "SELECT m.file FROM model_runs mr JOIN models m ON m.model_id = mr.model_id WHERE mr.run_id = ?",
            (run_id,)):
            fired.setdefault(file, [set() for _ in run_ids])

    files = [{"file": file, "tags": sorted(tags_from_name(file)), "fired": sets}
             for file, sets in sorted(fired.items())]
    return {"runs": runs, "files": files}


def classify_row(sets: list[set[str]]) -> str:
    """Oldest run first; the status describes the newest run. 'persistent'
    fires in the newest and the oldest, 'regressed' fires in the newest but
    not the oldest, 'resolved' is quiet in the newest after firing before,
    'clean' never fired."""
    flags = [bool(s) for s in sets]
    if flags[-1]:
        return "persistent" if flags[0] else "regressed"
    return "resolved" if any(flags) else "clean"
