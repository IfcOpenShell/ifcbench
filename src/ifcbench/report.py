# This file was generated with the assistance of an AI coding tool.
"""Self-contained HTML report of a corpus against one or more runs.

The newest run is the "live" one whose findings are listed per file; older
runs only contribute their detector sets so each file gets a cross-version
status (resolved / regressed / persistent) describing the newest run. Findings are mapped
to a small set of error types so files can be grouped by root cause, and
file names that start with an issue number are linked to the cached GitHub
state in results/issues.json (see scripts/fetch_issue_states.py).
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import config, db, detect
from .geometry_entities import GEOMETRY_ENTITIES

ISSUE_RE = re.compile(r"^(\d{3,5})(?:[-_.]|$)")

# Order = priority when a file has several; first match wins as "primary".
ERROR_TYPES = [
    ("segfault", "segfault"),
    ("abort", "abort"),
    ("out-of-memory", "out of memory"),
    ("timeout", "timeout"),
    ("parse-failure", "parse failure"),
    ("crash", "other crash"),
    ("no-geometry", "no geometry"),
    ("winding", "inconsistent winding"),
    ("inverted", "inverted solid"),
    ("huge-bbox", "bbox not finite / huge"),
    ("zero-area", "zero area"),
    ("missing-subtraction", "missing subtraction"),
    ("volume-mismatch", "volume mismatch"),
    ("area-mismatch", "area mismatch"),
    ("volume-undefined", "authored volume, open mesh"),
    ("non-manifold", "non-manifold"),
    ("element-error", "element error"),
    ("open-mesh", "open mesh"),
    ("iterator-failure", "iterator setup failed"),
    ("unsupported-input", "unsupported input (schema / format)"),
]
ERROR_PRIORITY = {key: i for i, (key, _) in enumerate(ERROR_TYPES)}

# Kernel log codes (see src/ifcparse/logger.h, logged with detailed logging
# on) whose presence is evidence that the INPUT breaks the IFC schema or its
# informal propositions, as opposed to codes that report the kernel's own
# failures or progress. Keyed by code, value = short reason.
INVALID_INPUT_CODES = {
    "SYN001": "unable to parse file", "SYN002": "lowercase hex in encoded string", "SYN123": "syntax error",
    "VAL012": "enumeration literal not valid for type", "VAL013": "enumeration literal at wrong attribute",
    "VAL014": "inconsistent aggregate valuation", "VAL015": "aggregate size", "VAL016": "aggregate size",
    "GEO040": "empty sweep domain", "GEO041": "mismatching number of loft face boundaries",
    "GEO043": "mismatching closed property on loft loops", "GEO044": "mismatching availability tags on loops",
    "GEO045": "duplicate tag on loft profile", "GEO046": "duplicate tag on loft profile",
    "GEO047": "no matching tags on loft profiles", "GEO048": "no matching tags on loft profiles",
    "GEO082": "loop not closed", "GEO083": "not enough edges for loop", "GEO085": "self-intersecting loop",
    "GEO089": "non-positive extrusion height", "GEO101": "holes are not disjoint",
    "GEO103": "polygonal boundary not simple", "GEO105": "self-intersecting triangulated facet",
    "GEO115": "multiple components in IfcConnectedFaceSet", "GEO116": "loose faces in IfcConnectedFaceSet",
    "GEO161": "self-intersecting face boundary",
    "GEO162": "face with no boundaries", "GEO169": "duplicate faces in face set",
    "GEO170": "self-intersections in face set", "GEO188": "non-manifold first boolean operand",
    "GEO189": "non-manifold first boolean operand", "GEO191": "non-manifold first boolean operand",
    "GEO204": "self-intersecting directrix", "GEO208": "gap in wire closed with extra segment",
    "GEO329": "revolution axis intersects swept area",
    "GEO211": "gap in wire closed with extra segment", "GEO213": "non-manifold curve segments",
    "GEO214": "curve segments do not join", "GEO215": "degenerate face boundary",
    "GEO226": "wire not closed", "GEO227": "self-intersecting wire", "GEO229": "self-intersecting wire",
    "GEO231": "self-intersection loop ignored", "GEO232": "placement with invalid location",
    "GEO233": "placement with invalid location", "GEO234": "placement with invalid location",
    "GEO235": "Axis and RefDirection not specified together", "GEO238": "infinite IfcLine used as segment",
    "GEO239": "segment length below tolerance", "GEO242": "IfcCurveSegment in several composite curves",
    "GEO243": "IfcCurveSegment in several composite curves", "GEO252": "polynomial CoefficientsZ on alignment",
    "GEO262": "gradient curve domain mismatch", "GEO270": "offset curve without offsets",
    "GEO272": "offset before start of curve", "GEO273": "offset out of bounds",
    "GEO275": "Widths and Slopes length mismatch", "GEO277": "polyline with too few points",
    "GEO286": "CrossSections and positions length mismatch", "GEO287": "fewer than two cross sections",
    "GEO289": "CrossSections and positions length mismatch", "GEO290": "fewer than two cross sections",
    "GEO292": "segmented reference curve domain mismatch", "GEO302": "missing ForLayerSet",
    "GEO303": "missing ForProfileSet", "GEO308": "no project or context in file",
    "GEO309": "unable to detect unit information", "GEO310": "no unit information",
    "GEO312": "no length unit", "GEO313": "no plane angle unit", "GEO402": "inner boundary intersects face boundary",
}
MAX_EVIDENCE_BADGES = 6
# Validator errors on these attributes of geometry entities are bookkeeping,
# not geometry (a product with a missing OwnerHistory still has a valid shape).
NON_GEOMETRIC_ATTRIBUTES = {"OwnerHistory", "CompositionType", "GlobalId", "Name", "Description", "ObjectType",
                            "Tag", "LongName", "PredefinedType", "Phase", "BuildingAddress", "SiteAddress",
                            "ElevationOfRefHeight", "ElevationOfTerrain", "RefLatitude", "RefLongitude",
                            "RefElevation", "LandTitleNumber", "Elevation", "Identification", "Category",
                            # inverse cardinalities of orphans: an unused placement, layer or styled item
                            # does not change any shape
                            "PlacesObject", "ToMaterialLayerSet", "StyledByItem", "HasPropertySets",
                            "LayerAssignments", "LayerAssignment", "RepresentationMap"}


def validator_is_geometric(st: dict) -> bool:
    """Does a validator statement concern geometry, placement, representation
    or a product's shape-relevant attributes/rules?"""
    attribute = st.get("attribute") or ""
    instance = st.get("instance") or ""
    # The attribute carries the entity whose attribute failed (it may be a
    # nested instance); the logger's instance is only the product being walked.
    if "." in attribute and attribute.startswith("Ifc"):
        entity = attribute.split(".", 1)[0]
    else:
        entity = instance.split("=", 1)[1] if "=" in instance else ""
    if entity not in GEOMETRY_ENTITIES:
        return False
    return attribute.rsplit(".", 1)[-1] not in NON_GEOMETRIC_ATTRIBUTES


def accepts_errors(file: str) -> bool:
    """`338--buildingElementProxy--segfault--accept-errors.ifc`: the file is known to be
    invalid and whatever the kernel makes of it, short of crashing, is accepted."""
    return "accept-errors" in file.rsplit("/", 1)[-1].lower()


def file_status(file: str, sets: list[set[str]], live_findings: list[dict]) -> str:
    """classify_row(), except that an accept-errors file counts as resolved unless
    the newest run crashed on it."""
    status = detect.classify_row(sets)
    if status == "clean":
        return "resolved"
    if accepts_errors(file) and not any(f["detector"] == "crash" for f in live_findings):
        return "resolved"
    return status


def invalid_evidence(ev: dict | None, claim: dict | None) -> dict:
    """Combine the kernel log, the validator statements and the issue-thread
    verdict for one file into what the 'Is Invalid?' column shows."""
    log = (ev or {}).get("log") or {}
    val = (ev or {}).get("validate") or {}
    kernel = [{"code": code, "n": n, "level": (log.get("codes", {}).get(code) or {}).get("level"),
               "message": (log.get("codes", {}).get(code) or {}).get("message"),
               "reason": INVALID_INPUT_CODES.get(code), "evidence": code in INVALID_INPUT_CODES}
              for code, n in sorted((log.get("by_code") or {}).items())]
    validator = Counter()
    examples = {}
    geometric = set()
    for st in val.get("statements") or []:
        if st.get("level") != "error":
            continue
        key = (st.get("type") or "schema", st.get("attribute") or (st.get("message") or "")[:40].replace("\n", " "))
        validator[key] += 1
        examples.setdefault(key, (st.get("message") or "").strip().splitlines()[0][:160])
        if validator_is_geometric(st):
            geometric.add(key)
    validator_rows = [{"type": t, "id": a, "n": n, "example": examples[(t, a)], "geometric": (t, a) in geometric}
                      for (t, a), n in validator.most_common()]
    evidence = [k["code"] for k in kernel if k["evidence"]] + [r["id"] for r in validator_rows if r["geometric"]]
    other = [r["id"] for r in validator_rows if not r["geometric"]]
    claimed = bool(claim and claim.get("verdict") == "invalid")
    state = "evidence" if evidence else ("no-log" if claimed else ("schema-only" if other else "none"))
    return {"state": state, "claimed": claimed, "evidence": evidence, "other": other, "kernel": kernel,
            "validator": validator_rows,
            "validator_n": val.get("n"), "validator_error": val.get("error"),
            "stages": {"log": log.get("exit_kind"), "validate": val.get("exit_kind")}, "claim": claim,
            "collected": ev is not None}


def error_type(finding: dict) -> str:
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
    return "element-error"


def issue_number(file: str) -> int | None:
    m = ISSUE_RE.match(Path(file).name)
    return int(m.group(1)) if m else None


def build(conn, run_ids: list[int], issues_path: Path | None = None,
          severities: tuple[str, ...] = ("error", "warn"), max_findings_per_file: int = 60,
          evidence_path: Path | None = None, claims_path: Path | None = None,
          previews_dir: Path | None = None) -> dict:
    """Collect everything the page needs. `run_ids` oldest first; the last
    one is the live run. `evidence_path` is scripts/collect_evidence.py output
    (kernel log + validator per file), `claims_path` the per-issue verdicts
    read out of the GitHub threads."""
    runs = []
    for run_id in run_ids:
        info = db.get_run_info(conn, run_id)
        if info is None:
            raise ValueError(f"run {run_id} not found")
        runs.append({"run_id": run_id, "env_label": info["env_label"], "ios_version": info.get("ios_version"),
                     "label": info["label"]})

    issues = {}
    if issues_path and Path(issues_path).exists():
        issues = json.loads(Path(issues_path).read_text())
    evidence = json.loads(Path(evidence_path).read_text()) if evidence_path and Path(evidence_path).exists() else {}
    claims = json.loads(Path(claims_path).read_text()) if claims_path and Path(claims_path).exists() else {}
    previews = {}
    if previews_dir and (Path(previews_dir) / "previews.json").exists():
        previews = json.loads((Path(previews_dir) / "previews.json").read_text())
    manifest_path = Path(__file__).resolve().parent.parent.parent / "models.json"
    manifest = config.load_models(manifest_path) if manifest_path.exists() else {}

    per_file: dict[str, dict] = {}
    fired: dict[str, list[set[str]]] = defaultdict(lambda: [set() for _ in run_ids])
    live_findings: dict[str, list[dict]] = defaultdict(list)
    for i, run_id in enumerate(run_ids):
        for row in conn.execute(
            "SELECT m.file, m.size_bytes, m.schema, mr.exit_kind, mr.element_count, mr.failure_count, mr.wall_ns "
            "FROM model_runs mr JOIN models m ON m.model_id = mr.model_id WHERE mr.run_id = ?", (run_id,)):
            file, size, schema, exit_kind, n_el, n_fail, wall_ns = row
            entry = per_file.setdefault(file, {"file": file, "size_bytes": size, "schema": schema, "runs": {}})
            entry["runs"][str(run_id)] = {"exit_kind": exit_kind, "elements": n_el, "failures": n_fail,
                                          "wall_s": round((wall_ns or 0) / 1e9, 2)}
        for f in db.findings_for_run(conn, run_id):
            if f["severity"] not in severities and i != len(run_ids) - 1:
                continue
            if f["severity"] in severities:
                fired[f["file"]][i].add(f["detector"])
            if i == len(run_ids) - 1:
                live_findings[f["file"]].append({
                    "detector": f["detector"], "severity": f["severity"], "type": error_type(f),
                    "ifc_type": f.get("ifc_type"), "express_id": f.get("express_id"),
                    "measured": f.get("measured"), "expected": f.get("expected"), "detail": f.get("detail"),
                })

    files = []
    for file, entry in sorted(per_file.items()):
        sets = fired.get(file, [set() for _ in run_ids])
        findings = sorted(live_findings.get(file, []),
                          key=lambda f: (ERROR_PRIORITY[f["type"]], f["severity"] != "error", f["express_id"] or 0))
        types = []
        for f in findings:
            if f["severity"] in severities and f["type"] not in types:
                types.append(f["type"])
        types.sort(key=lambda t: ERROR_PRIORITY[t])
        n_findings = len(findings)
        status = file_status(file, sets, findings)
        findings = findings[:max_findings_per_file]
        number = issue_number(file)
        issue = issues.get(str(number)) if number else None
        meta = manifest.get(file, {})
        files.append({
            **entry,
            "meta": {k: meta.get(k) for k in ("source", "license", "notes") if meta.get(k)},
            "tags": sorted(detect.tags_from_name(file) | set(meta.get("tags") or [])),
            # the page does not separate files that never fired from files that stopped firing
            "status": status,
            "fired": [sorted(s) for s in sets],
            "error_types": types,
            "primary": types[0] if types else None,
            "n_findings": n_findings,
            "issue": {"number": number, **(issue or {})} if number else None,
            "findings": findings,
            "invalid": invalid_evidence(evidence.get(file), claims.get(str(number)) if number else None),
            "preview": previews.get(file),
        })

    counts = {
        "status": Counter(f["status"] for f in files),
        "primary": Counter(f["primary"] or "clean" for f in files),
        "issue_state": Counter((f["issue"] or {}).get("state") or ("none" if f["issue"] else "n/a") for f in files),
        "invalid": Counter(f["invalid"]["state"] for f in files) + Counter("claimed" for f in files if f["invalid"]["claimed"]),
    }
    return {"runs": runs, "files": files, "counts": {k: dict(v) for k, v in counts.items()},
            "error_types": ERROR_TYPES, "severities": list(severities), "has_evidence": bool(evidence),
            "previews_dir": Path(previews_dir).name if previews else None,
            "invalid_codes": INVALID_INPUT_CODES, "max_evidence_badges": MAX_EVIDENCE_BADGES}


def render_html(data: dict, title: str) -> str:
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    return TEMPLATE.replace("__TITLE__", html.escape(title)).replace("__DATA__", payload)


TEMPLATE = r"""<!doctype html>
<!-- This file was generated with the assistance of an AI coding tool. -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg:#fff; --fg:#1b1b1b; --muted:#666; --line:#ddd; --card:#f5f5f7; --accent:#2457a8;
  --err:#c62828; --warn:#b26a00; --info:#2a6f97; --ok:#2e7d32; --resolved:#2e7d32; --regressed:#c62828;
  --persistent:#8e24aa; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#15171a; --fg:#e6e6e6; --muted:#9a9a9a;
  --line:#333; --card:#1f2226; --accent:#7fb0ff; --err:#ff6b6b; --warn:#ffb74d; --info:#6fb8e0; --ok:#81c784;
  --resolved:#81c784; --regressed:#ff6b6b; --persistent:#ce93d8; } }
:root[data-theme="dark"] { --bg:#15171a; --fg:#e6e6e6; --muted:#9a9a9a; --line:#333; --card:#1f2226; --accent:#7fb0ff;
  --err:#ff6b6b; --warn:#ffb74d; --info:#6fb8e0; --ok:#81c784; --resolved:#81c784; --regressed:#ff6b6b;
  --persistent:#ce93d8; }
* { box-sizing: border-box; }
body { margin:0; padding:16px; background:var(--bg); color:var(--fg); font:14px/1.45 system-ui, sans-serif; }
h1 { font-size:20px; margin:0 0 4px; } h2 { font-size:16px; margin:24px 0 8px; }
.sub { color:var(--muted); margin-bottom:12px; }
.cards { display:flex; flex-wrap:wrap; gap:8px; margin:8px 0 16px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:8px 12px; cursor:pointer; min-width:90px; }
.card.active { outline:2px solid var(--accent); }
.card b { font-size:18px; display:block; }
.filters { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:12px; }
.filters input, .filters select { font:inherit; padding:4px 6px; background:var(--bg); color:var(--fg); border:1px solid var(--line); border-radius:4px; }
table { border-collapse:collapse; width:100%; }
th, td { text-align:left; padding:4px 6px; border-bottom:1px solid var(--line); vertical-align:top; }
th { position:sticky; top:0; background:var(--bg); cursor:pointer; }
tr.row { cursor:pointer; } tr.row:hover { background:var(--card); }
.badge { display:inline-block; padding:0 6px; border-radius:10px; font-size:12px; border:1px solid var(--line); margin:1px 2px 1px 0; white-space:nowrap; }
.s-resolved { color:var(--resolved); } .s-regressed { color:var(--regressed); } .s-persistent { color:var(--persistent); }
.sev-error { color:var(--err); } .sev-warn { color:var(--warn); } .sev-info { color:var(--info); }
.open { color:var(--ok); font-weight:600; } .closed { color:var(--muted); }
.strip span { display:inline-block; min-width:28px; text-align:center; padding:0 4px; border-radius:3px; background:var(--card); margin-right:2px; font-size:12px; }
.strip span.bad { background:var(--err); color:#fff; }
.thumb { width:120px; height:auto; display:block; background:#f3efe3; border:1px solid var(--line); border-radius:3px; }
.sheet { max-width:100%; height:auto; display:block; margin:8px 0; border:1px solid var(--line); }
.badge.ev { border-color:var(--err); color:var(--err); } .badge.val { border-color:var(--warn); color:var(--warn); }
.badge.claim { border-color:var(--info); color:var(--info); } .nolog { color:var(--err); font-weight:600; }
.detail { background:var(--card); }
.detail table { font-size:13px; } .detail th { position:static; }
.mono { font-family:ui-monospace, monospace; font-size:12px; }
.small { font-size:12px; color:var(--muted); }
a { color:var(--accent); }
@media (max-width:700px) { .hide-sm { display:none; } body { padding:16px 16px; } }
</style>
</head>
<body>
<h1>__TITLE__</h1>
<div class="sub" id="sub"></div>
<div class="cards" id="statusCards"></div>
<div class="cards" id="typeCards"></div>
<div class="cards" id="invalidCards"></div>
<div class="filters">
  <input id="q" placeholder="search file, tag, type, code…" size="28">
  <select id="status"><option value="">any status</option></select>
  <select id="etype"><option value="">any error type</option></select>
  <select id="invalid"><option value="">any validity</option><option value="evidence">invalid: has evidence</option><option value="no-log">No Log (claimed, no evidence)</option><option value="claimed">issue says invalid</option><option value="schema-only">only non-geometric schema errors</option><option value="none">no claim, no evidence</option></select>
  <select id="issue"><option value="">any issue state</option><option>open</option><option>closed</option><option value="none">no issue</option></select>
  <label><input type="checkbox" id="showInfo"> show info findings</label>
  <label><input type="checkbox" id="group"> group by error type</label>
  <span id="count" class="small"></span>
</div>
<div id="out"></div>
<script>
const DATA = __DATA__;
const LABELS = Object.fromEntries(DATA.error_types);
const runs = DATA.runs, live = runs[runs.length - 1];
const el = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let filters = { q:"", status:"", etype:"", issue:"", invalid:"" }, sortKey = "file", sortDir = 1, openRows = new Set();
const INVALID_LABELS = { "evidence": "invalid: geometry evidence", "no-log": "No Log", "claimed": "issue says invalid", "schema-only": "only non-geometric schema errors", "none": "no claim, no evidence" };

el("sub").textContent = `${DATA.files.length} files · live run #${live.run_id} (${live.env_label}, ${live.ios_version}) · ` +
  `older runs: ${runs.slice(0,-1).map(r => `#${r.run_id} ${r.ios_version}`).join(", ") || "none"} · severities ${DATA.severities.join("+")}`;
for (const s of ["resolved","regressed","persistent"]) el("status").add(new Option(s, s));
for (const [k, l] of DATA.error_types) el("etype").add(new Option(l, k));

function cards(container, counter, key, order) {
  const keys = order ? order.filter(k => counter[k]) : Object.keys(counter);
  container.innerHTML = keys.map(k => `<div class="card ${filters[key]===k?"active":""}" data-k="${esc(k)}">` +
    `<b>${counter[k]}</b><span class="${key==="status"?"s-"+k:""}">${esc(key==="invalid" ? INVALID_LABELS[k] || k : LABELS[k] || k)}</span></div>`).join("");
  container.querySelectorAll(".card").forEach(c => c.onclick = () => {
    const k = c.dataset.k; filters[key] = filters[key] === k ? "" : (k === "clean" && key === "etype" ? "clean" : k);
    el(key === "etype" ? "etype" : key === "invalid" ? "invalid" : "status").value = filters[key] === "clean" && key === "etype" ? "" : filters[key]; render(); });
}

function invalidMatches(f, want) {
  if (!want) return true;
  if (want === "claimed") return f.invalid.claimed;
  return f.invalid.state === want;
}

function invalidCell(f) {
  const inv = f.invalid, max = DATA.max_evidence_badges;
  const kernel = inv.kernel.filter(k => k.evidence).map(k => `<span class="badge ev" title="${esc(k.level)} ×${k.n}: ${esc(k.message||"")} (${esc(k.reason||"")})">${esc(k.code)}</span>`);
  const val = inv.validator.filter(v => v.geometric).map(v => `<span class="badge val" title="validator ${esc(v.type)} ×${v.n}: ${esc(v.example)}">${esc(v.id)}</span>`);
  const all = kernel.concat(val);
  let out = all.slice(0, max).join("") + (all.length > max ? `<span class="small">+${all.length - max}</span>` : "");
  if (!all.length && inv.claimed) out = `<span class="nolog" title="the issue thread says the file is invalid but neither the kernel log nor the validator gives geometry-related evidence">No Log</span>`;
  if (inv.other.length) out += ` <span class="small" title="${esc(inv.other.join(", "))}">${inv.other.length} non-geometric schema error${inv.other.length>1?"s":""}</span>`;
  if (inv.claimed) out += ` <span class="badge claim" title="${esc(inv.claim.evidence || inv.claim.note || "")}">issue: invalid${inv.claim.by ? " ("+esc(inv.claim.by)+")" : ""}</span>`;
  if (!inv.collected) out += `<span class="small">not collected</span>`;
  return out;
}

function invalidDetail(f) {
  const inv = f.invalid;
  if (!inv.collected) return `<div class="small">no evidence collected for this file</div>`;
  const c = inv.claim;
  const claim = c ? `<div class="small"><b>issue thread</b>: ${esc(c.verdict)}${c.by ? " (by "+esc(c.by)+")" : ""}${c.fixed_in_code ? ", fixed in code" : ""}` +
    `${c.evidence ? ` · <i>“${esc(c.evidence)}”</i>` : ""}${c.note ? " · "+esc(c.note) : ""}</div>` : `<div class="small"><b>issue thread</b>: no verdict</div>`;
  const stages = `<div class="small"><b>stages</b>: kernel log ${esc(inv.stages.log||"?")} · validator ${esc(inv.stages.validate||"?")}${inv.validator_error ? " · validator error: "+esc(inv.validator_error) : ""}${inv.validator_n != null ? " · "+inv.validator_n+" statement(s)" : ""}</div>`;
  const kernel = inv.kernel.length ? `<table><tr><th>code</th><th>level</th><th>count</th><th>message</th><th>input evidence</th></tr>` +
    inv.kernel.map(k => `<tr><td class="mono ${k.evidence?"sev-error":""}">${esc(k.code)}</td><td class="sev-${k.level==="warning"?"warn":k.level==="error"?"error":"info"}">${esc(k.level||"")}</td><td>${k.n}</td><td>${esc(k.message||"")}</td><td>${k.evidence ? esc(k.reason) : ""}</td></tr>`).join("") + `</table>` : `<div class="small">kernel log: no notices, warnings or errors</div>`;
  const val = inv.validator.length ? `<table><tr><th>validator</th><th>id</th><th>count</th><th>geometry</th><th>example</th></tr>` +
    inv.validator.map(v => `<tr><td>${esc(v.type)}</td><td class="mono ${v.geometric?"sev-warn":""}">${esc(v.id)}</td><td>${v.n}</td><td>${v.geometric?"yes":""}</td><td>${esc(v.example)}</td></tr>`).join("") + `</table>` : `<div class="small">validator: no errors</div>`;
  return `<h3 class="small" style="margin:10px 0 4px">Is it invalid?</h3>${claim}${stages}${kernel}${val}`;
}

function matches(f) {
  if (filters.status && f.status !== filters.status) return false;
  if (filters.etype === "clean" && f.primary) return false;
  if (filters.etype && filters.etype !== "clean" && !f.error_types.includes(filters.etype)) return false;
  if (filters.issue === "none" && f.issue) return false;
  if (!invalidMatches(f, filters.invalid)) return false;
  if ((filters.issue === "open" || filters.issue === "closed") && (f.issue?.state || "") !== filters.issue) return false;
  if (filters.q) {
    const hay = [f.file, f.tags.join(" "), f.error_types.map(t => LABELS[t]).join(" "), f.issue?.title, f.schema, f.invalid.evidence.join(" ")].join(" ").toLowerCase();
    if (!hay.includes(filters.q.toLowerCase())) return false;
  }
  return true;
}

function issueCell(f) {
  if (!f.issue) return "";
  const st = f.issue.state || "?";
  const t = f.issue.title ? ` title="${esc(f.issue.title)}"` : "";
  return `<a href="${esc(f.issue.url || "#")}" target="_blank"${t}>#${f.issue.number}</a> <span class="${st}">${st}${f.issue.is_pull_request?" (PR)":""}</span>`;
}

function strip(f) {
  return `<span class="strip">` + runs.map(r => {
    const rr = f.runs[r.run_id] || {}, fired = f.fired[runs.indexOf(r)] || [];
    const code = rr.exit_kind && rr.exit_kind !== "ok" ? rr.exit_kind : (fired.length ? fired.map(d => d.split("_").map(w => w[0]).join("")).join(",") : "·");
    const bad = (rr.exit_kind && rr.exit_kind !== "ok") || fired.length;
    return `<span class="${bad?"bad":""}" title="#${r.run_id} ${r.ios_version}: exit=${rr.exit_kind||"?"} elements=${rr.elements??"?"} ${fired.join(", ")}">${esc(code)}</span>`;
  }).join("") + `</span>`;
}

function detail(f) {
  const showInfo = el("showInfo").checked;
  const rows = f.findings.filter(x => showInfo || x.severity !== "info");
  const fmt = v => v == null ? "" : (Math.abs(v) >= 1000 || (Math.abs(v) < 0.001 && v !== 0) ? Number(v).toExponential(3) : Number(v).toPrecision(4));
  const runsTbl = `<table><tr><th>run</th><th>version</th><th>exit</th><th>elements</th><th>failures</th><th>wall s</th><th>fired</th></tr>` +
    runs.map((r, i) => { const rr = f.runs[r.run_id] || {}; return `<tr><td>#${r.run_id}</td><td>${esc(r.ios_version)}</td><td>${esc(rr.exit_kind??"")}</td>` +
      `<td>${rr.elements??""}</td><td>${rr.failures??""}</td><td>${rr.wall_s??""}</td><td>${f.fired[i].join(", ")}</td></tr>`; }).join("") + `</table>`;
  const findTbl = rows.length ? `<table><tr><th>severity</th><th>type</th><th>element</th><th>measured</th><th>expected</th><th>detail</th></tr>` +
    rows.map(x => `<tr><td class="sev-${x.severity}">${x.severity}</td><td>${esc(LABELS[x.type]||x.type)}</td>` +
      `<td class="mono">${esc(x.ifc_type||"")} ${x.express_id?"#"+x.express_id:""}</td><td class="mono">${fmt(x.measured)}</td>` +
      `<td class="mono">${fmt(x.expected)}</td><td>${esc(x.detail)}</td></tr>`).join("") + `</table>` : `<div class="small">no findings on the live run</div>`;
  const more = f.n_findings > f.findings.length ? `<div class="small">showing the first ${f.findings.length} of ${f.n_findings} findings</div>` : "";
  const meta = Object.entries(f.meta || {}).map(([k, v]) => `<div class="small"><b>${esc(k)}</b>: ${/^https?:/.test(v) ? `<a href="${esc(v)}" target="_blank">${esc(v)}</a>` : esc(v)}</div>`).join("");
  return `<div class="small mono">${esc(f.file)} · ${f.schema||"?"} · ${((f.size_bytes||0)/1e6).toFixed(2)} MB${f.issue?.title ? " · "+esc(f.issue.title) : ""}</div>${meta}${sheet(f)}${runsTbl}<br>${findTbl}${more}${DATA.has_evidence ? invalidDetail(f) : ""}`;
}

function previewSrc(f) { return f.preview?.svg ? `${DATA.previews_dir}/${f.preview.svg}` : null; }
function thumbCell(f) {
  const src = previewSrc(f);
  if (src) return `<td><img class="thumb" loading="lazy" src="${esc(src)}" alt="" title="products=${f.preview.products} highlighted=${(f.preview.highlighted||[]).length}"></td>`;
  return `<td class="small">${f.preview?.error ? "preview " + esc(f.preview.error) : ""}</td>`;
}
function sheet(f) {
  const src = previewSrc(f);
  return src ? `<a href="${esc(src)}" target="_blank"><img class="sheet" loading="lazy" src="${esc(src)}" alt=""></a>` : "";
}

function rowHtml(f) {
  const open = openRows.has(f.file);
  return `<tr class="row" data-f="${esc(f.file)}">` + (DATA.previews_dir ? thumbCell(f) : "") + `<td class="mono">${esc(f.file.split("/").pop())}</td>` +
    `<td class="s-${f.status}">${f.status}</td>` +
    `<td>${f.error_types.map(t => `<span class="badge">${esc(LABELS[t]||t)}</span>`).join("")}</td>` +
    `<td class="hide-sm">${f.tags.map(t => `<span class="badge">${esc(t)}</span>`).join("")}</td>` +
    `<td>${issueCell(f)}</td>` + (DATA.has_evidence ? `<td>${invalidCell(f)}</td>` : "") + `<td>${strip(f)}</td></tr>` +
    (open ? `<tr class="detail"><td colspan="${6 + (DATA.has_evidence ? 1 : 0) + (DATA.previews_dir ? 1 : 0)}">${detail(f)}</td></tr>` : "");
}

function table(list) {
  const head = (DATA.previews_dir ? [["preview",""]] : []).concat([["file","file"],["status","status"],["error types","primary"],["file name tags","tags"],["issue","issue"]])
    .concat(DATA.has_evidence ? [["Is Invalid?","invalid"]] : [])
    .concat([["versions " + runs.map(r=>String(r.ios_version||"?").split(" ")[0]).join(" → "),""]]);
  return `<table><thead><tr>${head.map(([l,k]) => `<th data-k="${k}" class="${k==="tags"?"hide-sm":""}">${esc(l)}${k===sortKey?(sortDir>0?" ▲":" ▼"):""}</th>`).join("")}</tr></thead><tbody>` +
    list.map(rowHtml).join("") + `</tbody></table>`;
}

function render() {
  const list = DATA.files.filter(matches);
  const key = f => sortKey === "primary" ? (f.primary ? DATA.error_types.findIndex(([k]) => k === f.primary) : 99)
    : sortKey === "issue" ? (f.issue?.number || 0) : sortKey === "tags" ? f.tags.join()
    : sortKey === "invalid" ? ({"evidence": 0, "no-log": 1, "schema-only": 2, "none": 3}[f.invalid.state] * 1000 - f.invalid.evidence.length) : f[sortKey] || "";
  list.sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * sortDir);
  cards(el("statusCards"), DATA.counts.status, "status", ["resolved","regressed","persistent"]);
  cards(el("typeCards"), DATA.counts.primary, "etype", DATA.error_types.map(([k]) => k).concat(["clean"]));
  if (DATA.has_evidence) cards(el("invalidCards"), DATA.counts.invalid, "invalid", ["evidence","no-log","claimed","schema-only","none"]);
  el("count").textContent = `${list.length} shown`;
  if (el("group").checked) {
    const groups = new Map();
    for (const f of list) for (const t of (f.error_types.length ? f.error_types : ["clean"])) (groups.get(t) || groups.set(t, []).get(t)).push(f);
    const order = DATA.error_types.map(([k]) => k).concat(["clean"]);
    el("out").innerHTML = order.filter(k => groups.has(k)).map(k => `<h2>${esc(LABELS[k]||k)} <span class="small">${groups.get(k).length} files</span></h2>${table(groups.get(k))}`).join("");
  } else {
    el("out").innerHTML = table(list);
  }
  el("out").querySelectorAll("tr.row").forEach(tr => tr.onclick = () => { const k = tr.dataset.f; openRows.has(k) ? openRows.delete(k) : openRows.add(k); render(); });
  el("out").querySelectorAll("th[data-k]").forEach(th => th.onclick = () => { const k = th.dataset.k; if (!k) return; sortDir = k === sortKey ? -sortDir : 1; sortKey = k; render(); });
}

el("q").oninput = e => { filters.q = e.target.value; render(); };
el("status").onchange = e => { filters.status = e.target.value; render(); };
el("etype").onchange = e => { filters.etype = e.target.value; render(); };
el("issue").onchange = e => { filters.issue = e.target.value; render(); };
el("invalid").onchange = e => { filters.invalid = e.target.value; render(); };
el("showInfo").onchange = render; el("group").onchange = render;
render();
</script>
</body>
</html>
"""
