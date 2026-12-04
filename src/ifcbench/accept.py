# This file was generated with the assistance of an AI coding tool.
"""Per-element accepted findings, authored into the IFC file itself.

An element that is allowed one specific finding carries a property set named
``IfcOpenShellAccepted`` with one property per accepted finding: the property
name is the finding code (see CODES), the value an IfcText with the reason.
The set is attached to the element with IfcRelDefinesByProperties, or to its
type (IfcTypeObject.HasPropertySets), in which case it covers every occurrence
related through IfcRelDefinesByType.

The detectors do not run in an interpreter with ifcopenshell, so the sets are
read straight from the STEP text. IfcOpenShell writes one entity per line,
which is all this reader handles.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

PSET_NAME = "IfcOpenShellAccepted"

# finding code -> report error type(s) it accepts
CODES = {
    "NonManifold": {"non-manifold"},
    "OpenMesh": {"open-mesh", "volume-undefined"},
    "InvertedWinding": {"inverted"},
    "FlippedEdges": {"winding"},
    "NoGeometry": {"no-geometry"},
    "VolumeMismatch": {"volume-mismatch"},
    "AreaMismatch": {"area-mismatch"},
    "MissingSubtraction": {"missing-subtraction"},
    "ElementError": {"element-error"},
}
TYPE_TO_CODE = {t: code for code, types in CODES.items() for t in types}

ACCEPTED = "accepted"  # severity of an accepted finding and of a stale acceptance notice

_ENTITY = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*)\)\s*;\s*$")


def error_type(finding: dict) -> str:
    """The report's coarse type of a finding (also the key of CODES' values)."""
    detector = finding["detector"]
    detail = (finding.get("detail") or "").lower()
    if detector == "crash":
        for key in ("segfault", "abort", "timeout"):
            if f"exit_kind={key}" in detail:
                return key
        if "exit_kind=killed" in detail:
            return "out-of-memory"
        if "unsupported schema" in detail or "not currently supported" in detail:
            return "unsupported-input"
        if "stage=open_ifc" in detail:
            return "parse-failure"
        if "stage=create_iterator" in detail:
            return "iterator-failure"
        return "crash"
    if detector == "no_geometry":
        return "no-geometry"
    if detector == "mesh_invariant":
        if "winding" in detail and "negative" not in detail:
            return "winding"
        if "negative volume" in detail:
            return "inverted"
        if "bbox" in detail:
            return "huge-bbox"
        if "zero surface" in detail:
            return "zero-area"
        if "non-manifold" in detail:
            return "non-manifold"
        return "open-mesh"
    if detector == "missing_subtraction":
        return "missing-subtraction"
    if detector == "quantity_mismatch":
        if "not closed" in detail:
            return "volume-undefined"
        return "area-mismatch" if "area" in detail else "volume-mismatch"
    if detector == "acceptance":
        return "stale-acceptance"
    return "element-error"


# ------------------------------------------------------------ STEP reading


def _split_args(s: str) -> list:
    """Parse a STEP attribute list into nested Python values: strings, ints for
    #refs, None for $ and *, lists, and ('TYPE', value) for typed values."""
    out, i, n = [], 0, len(s)

    def value(i: int):
        while i < n and s[i] == " ":
            i += 1
        if i >= n:
            return None, i
        c = s[i]
        if c == "'":
            j = i + 1
            buf = []
            while j < n:
                if s[j] == "'":
                    if j + 1 < n and s[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(s[j])
                j += 1
            return "".join(buf), j + 1
        if c == "(":
            items, j = [], i + 1
            while j < n and s[j] != ")":
                v, j = value(j)
                items.append(v)
                while j < n and s[j] in " ,":
                    j += 1
            return items, j + 1
        if c == "#":
            j = i + 1
            while j < n and s[j].isdigit():
                j += 1
            return int(s[i + 1 : j]), j
        if c in "$*":
            return None, i + 1
        j = i
        while j < n and s[j] not in ",)":
            j += 1
        tok = s[i:j].strip()
        if "(" in tok:  # typed value IFCTEXT('x')
            k = s.index("(", i)
            inner, j = value(k + 1)
            while j < n and s[j] == " ":
                j += 1
            return (s[i:k].strip(), inner), j + (1 if j < n and s[j] == ")" else 0)
        return tok, j

    while i < n:
        v, i = value(i)
        out.append(v)
        while i < n and s[i] in " ,":
            i += 1
    return out


def _plain(v):
    """Unwrap a typed value such as ('IFCTEXT', 'reason')."""
    return v[1] if isinstance(v, tuple) else v


def read_acceptances(path: Path) -> dict[int, dict[str, str]]:
    """express_id -> {code: reason} for every element covered by an
    IfcOpenShellAccepted set, directly or through its type."""
    psets: dict[int, list[int]] = {}
    props: dict[int, tuple[str, str]] = {}
    by_props: list[tuple[list[int], int]] = []
    by_type: list[tuple[list[int], int]] = []
    typed: dict[int, list[int]] = {}  # type object id -> HasPropertySets
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    for line in text.splitlines():
        m = _ENTITY.match(line)
        if not m:
            continue
        eid, kind, body = int(m.group(1)), m.group(2), m.group(3)
        if kind == "IFCPROPERTYSINGLEVALUE":
            a = _split_args(body)
            if len(a) >= 3 and isinstance(a[0], str):
                props[eid] = (a[0], str(_plain(a[2]) or ""))
        elif kind == "IFCPROPERTYSET":
            a = _split_args(body)
            if len(a) >= 5 and a[2] == PSET_NAME and isinstance(a[4], list):
                psets[eid] = [p for p in a[4] if isinstance(p, int)]
        elif kind == "IFCRELDEFINESBYPROPERTIES":
            a = _split_args(body)
            if len(a) >= 6 and isinstance(a[4], list) and isinstance(a[5], int):
                by_props.append(([x for x in a[4] if isinstance(x, int)], a[5]))
        elif kind == "IFCRELDEFINESBYTYPE":
            a = _split_args(body)
            if len(a) >= 6 and isinstance(a[4], list) and isinstance(a[5], int):
                by_type.append(([x for x in a[4] if isinstance(x, int)], a[5]))
        elif kind.endswith("TYPE") or kind.endswith("STYLE"):
            a = _split_args(body)
            if len(a) >= 6 and isinstance(a[5], list):
                typed[eid] = [x for x in a[5] if isinstance(x, int)]
    if not psets:
        return {}

    def codes_of(pset_id: int) -> dict[str, str]:
        out = {}
        for pid in psets.get(pset_id, []):
            if pid in props and props[pid][0] in CODES:
                out[props[pid][0]] = props[pid][1]
        return out

    result: dict[int, dict[str, str]] = defaultdict(dict)
    for related, pset_id in by_props:
        if pset_id in psets:
            for eid in related:
                result[eid].update(codes_of(pset_id))
    type_codes: dict[int, dict[str, str]] = {}
    for tid, sets in typed.items():
        codes = {}
        for pset_id in sets:
            if pset_id in psets:
                codes.update(codes_of(pset_id))
        if codes:
            type_codes[tid] = codes
    for related, tid in by_type:
        if tid in type_codes:
            for eid in related:
                result[eid].update(type_codes[tid])
    return dict(result)


# ------------------------------------------------------------ application


def apply(rows: list[tuple], model_files: dict[int, Path]) -> tuple[list[tuple], int, int]:
    """Rewrite detector rows (model_id, express_id, ifc_type, detector, severity,
    measured, expected, detail): a finding whose code is accepted on its element
    gets severity ACCEPTED and the reason in its detail; an acceptance with no
    matching finding is added as a stale-acceptance notice. Returns the new rows
    and the counts of accepted findings and stale acceptances."""
    cache: dict[int, dict[int, dict[str, str]]] = {}
    used: set[tuple[int, int, str]] = set()
    out = []
    for row in rows:
        model_id, eid, ifc_type, detector, severity, measured, expected, detail = row
        if model_id not in cache:
            path = model_files.get(model_id)
            cache[model_id] = read_acceptances(path) if path else {}
        codes = cache[model_id].get(eid) if eid is not None else None
        if codes:
            code = TYPE_TO_CODE.get(error_type({"detector": detector, "detail": detail}))
            if code in codes:
                used.add((model_id, eid, code))
                out.append(
                    (
                        model_id,
                        eid,
                        ifc_type,
                        detector,
                        ACCEPTED,
                        measured,
                        expected,
                        f"accepted {code} ({codes[code]}): {detail}",
                    )
                )
                continue
        out.append(row)
    stale = 0
    for model_id, per_element in cache.items():
        for eid, codes in per_element.items():
            for code, reason in codes.items():
                if (model_id, eid, code) not in used:
                    stale += 1
                    out.append(
                        (
                            model_id,
                            eid,
                            None,
                            "acceptance",
                            ACCEPTED,
                            None,
                            None,
                            f"stale acceptance {code} ({reason}): no such finding in this run",
                        )
                    )
    return out, len(used), stale
