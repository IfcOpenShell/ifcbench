# This file was generated with the assistance of an AI coding tool.
"""Self-contained HTML report of a corpus against one or more runs.

The newest run is the "live" one whose findings are listed per file; older
runs only contribute their detector sets so each file gets a cross-version
status (clean / fixed / regressed / persistent / mixed). Findings are mapped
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
          severities: tuple[str, ...] = ("error", "warn"), max_findings_per_file: int = 60) -> dict:
    """Collect everything the page needs. `run_ids` oldest first; the last
    one is the live run."""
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
        findings = findings[:max_findings_per_file]
        number = issue_number(file)
        issue = issues.get(str(number)) if number else None
        meta = manifest.get(file, {})
        files.append({
            **entry,
            "meta": {k: meta.get(k) for k in ("source", "license", "notes") if meta.get(k)},
            "tags": sorted(detect.tags_from_name(file) | set(meta.get("tags") or [])),
            "status": detect.classify_row(sets),
            "fired": [sorted(s) for s in sets],
            "error_types": types,
            "primary": types[0] if types else None,
            "n_findings": n_findings,
            "issue": {"number": number, **(issue or {})} if number else None,
            "findings": findings,
        })

    counts = {
        "status": Counter(f["status"] for f in files),
        "primary": Counter(f["primary"] or "clean" for f in files),
        "issue_state": Counter((f["issue"] or {}).get("state") or ("none" if f["issue"] else "n/a") for f in files),
    }
    return {"runs": runs, "files": files, "counts": {k: dict(v) for k, v in counts.items()},
            "error_types": ERROR_TYPES, "severities": list(severities)}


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
  --err:#c62828; --warn:#b26a00; --info:#2a6f97; --ok:#2e7d32; --fixed:#2e7d32; --regressed:#c62828;
  --persistent:#8e24aa; --mixed:#b26a00; --clean:#777; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#15171a; --fg:#e6e6e6; --muted:#9a9a9a;
  --line:#333; --card:#1f2226; --accent:#7fb0ff; --err:#ff6b6b; --warn:#ffb74d; --info:#6fb8e0; --ok:#81c784;
  --fixed:#81c784; --regressed:#ff6b6b; --persistent:#ce93d8; --mixed:#ffb74d; --clean:#888; } }
:root[data-theme="dark"] { --bg:#15171a; --fg:#e6e6e6; --muted:#9a9a9a; --line:#333; --card:#1f2226; --accent:#7fb0ff;
  --err:#ff6b6b; --warn:#ffb74d; --info:#6fb8e0; --ok:#81c784; --fixed:#81c784; --regressed:#ff6b6b;
  --persistent:#ce93d8; --mixed:#ffb74d; --clean:#888; }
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
.s-fixed { color:var(--fixed); } .s-regressed { color:var(--regressed); } .s-persistent { color:var(--persistent); }
.s-mixed { color:var(--mixed); } .s-clean { color:var(--clean); }
.sev-error { color:var(--err); } .sev-warn { color:var(--warn); } .sev-info { color:var(--info); }
.open { color:var(--ok); font-weight:600; } .closed { color:var(--muted); }
.strip span { display:inline-block; min-width:28px; text-align:center; padding:0 4px; border-radius:3px; background:var(--card); margin-right:2px; font-size:12px; }
.strip span.bad { background:var(--err); color:#fff; }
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
<div class="filters">
  <input id="q" placeholder="search file, tag, type…" size="28">
  <select id="status"><option value="">any status</option></select>
  <select id="etype"><option value="">any error type</option></select>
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
let filters = { q:"", status:"", etype:"", issue:"" }, sortKey = "file", sortDir = 1, openRows = new Set();

el("sub").textContent = `${DATA.files.length} files · live run #${live.run_id} (${live.env_label}, ${live.ios_version}) · ` +
  `older runs: ${runs.slice(0,-1).map(r => `#${r.run_id} ${r.ios_version}`).join(", ") || "none"} · severities ${DATA.severities.join("+")}`;
for (const s of ["clean","fixed","regressed","persistent","mixed"]) el("status").add(new Option(s, s));
for (const [k, l] of DATA.error_types) el("etype").add(new Option(l, k));

function cards(container, counter, key, order) {
  const keys = order ? order.filter(k => counter[k]) : Object.keys(counter);
  container.innerHTML = keys.map(k => `<div class="card ${filters[key]===k?"active":""}" data-k="${esc(k)}">` +
    `<b>${counter[k]}</b><span class="${key==="status"?"s-"+k:""}">${esc(LABELS[k] || k)}</span></div>`).join("");
  container.querySelectorAll(".card").forEach(c => c.onclick = () => {
    const k = c.dataset.k; filters[key] = filters[key] === k ? "" : (k === "clean" && key === "etype" ? "clean" : k);
    el(key === "etype" ? "etype" : "status").value = filters[key] === "clean" && key === "etype" ? "" : filters[key]; render(); });
}

function matches(f) {
  if (filters.status && f.status !== filters.status) return false;
  if (filters.etype === "clean" && f.primary) return false;
  if (filters.etype && filters.etype !== "clean" && !f.error_types.includes(filters.etype)) return false;
  if (filters.issue === "none" && f.issue) return false;
  if ((filters.issue === "open" || filters.issue === "closed") && (f.issue?.state || "") !== filters.issue) return false;
  if (filters.q) {
    const hay = [f.file, f.tags.join(" "), f.error_types.map(t => LABELS[t]).join(" "), f.issue?.title, f.schema].join(" ").toLowerCase();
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
  return `<div class="small mono">${esc(f.file)} · ${f.schema||"?"} · ${((f.size_bytes||0)/1e6).toFixed(2)} MB${f.issue?.title ? " · "+esc(f.issue.title) : ""}</div>${meta}${runsTbl}<br>${findTbl}${more}`;
}

function rowHtml(f) {
  const open = openRows.has(f.file);
  return `<tr class="row" data-f="${esc(f.file)}"><td class="mono">${esc(f.file.split("/").pop())}</td>` +
    `<td class="s-${f.status}">${f.status}</td>` +
    `<td>${f.error_types.map(t => `<span class="badge">${esc(LABELS[t]||t)}</span>`).join("")}</td>` +
    `<td class="hide-sm">${f.tags.map(t => `<span class="badge">${esc(t)}</span>`).join("")}</td>` +
    `<td>${issueCell(f)}</td><td>${strip(f)}</td></tr>` +
    (open ? `<tr class="detail"><td colspan="6">${detail(f)}</td></tr>` : "");
}

function table(list) {
  const head = [["file","file"],["status","status"],["error types","primary"],["tags","tags"],["issue","issue"],["versions " + runs.map(r=>String(r.ios_version||"?").split(" ")[0]).join(" → "),""]];
  return `<table><thead><tr>${head.map(([l,k]) => `<th data-k="${k}" class="${k==="tags"?"hide-sm":""}">${esc(l)}${k===sortKey?(sortDir>0?" ▲":" ▼"):""}</th>`).join("")}</tr></thead><tbody>` +
    list.map(rowHtml).join("") + `</tbody></table>`;
}

function render() {
  const list = DATA.files.filter(matches);
  const key = f => sortKey === "primary" ? (f.primary ? DATA.error_types.findIndex(([k]) => k === f.primary) : 99)
    : sortKey === "issue" ? (f.issue?.number || 0) : sortKey === "tags" ? f.tags.join() : f[sortKey] || "";
  list.sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * sortDir);
  cards(el("statusCards"), DATA.counts.status, "status", ["clean","fixed","regressed","persistent","mixed"]);
  cards(el("typeCards"), DATA.counts.primary, "etype", DATA.error_types.map(([k]) => k).concat(["clean"]));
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
el("showInfo").onchange = render; el("group").onchange = render;
render();
</script>
</body>
</html>
"""
