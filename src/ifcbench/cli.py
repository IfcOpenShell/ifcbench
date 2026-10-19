"""ifcbench CLI."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config, db, detect, runner
from .get_models import execute_get_models
from .setup_envs import execute_setup_envs


ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
ANSI_CYAN = "\033[36m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_RED = "\033[31m"


def _supports_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _paint(text: str, *codes: str) -> str:
    if not _supports_color():
        return text
    return f"{''.join(codes)}{text}{ANSI_RESET}"


def _header(text: str) -> str:
    return _paint(text, ANSI_BOLD, ANSI_CYAN)


def _traffic(value: int, text: str | None = None) -> str:
    text = str(value) if text is None else text
    if value == 0:
        return _paint(text, ANSI_GREEN)
    if value < 5:
        return _paint(text, ANSI_YELLOW)
    return _paint(text, ANSI_RED)


def _print_compare_model_table(rows: list[dict]) -> None:
    columns = [
        ("file", "Model"),
        ("total_changes", "Total"),
        ("missing_in_subject", "Missing"),
        ("new_in_subject", "New"),
        ("no_verts_changed", "NoVerts"),
        ("error_changed", "Errors"),
        ("hash_changed", "Hash"),
        ("bbox_changed", "BBox"),
        ("centroid_changed", "Centroid"),
        ("totals_changed", "Totals"),
        ("volume_changed", "Volume"),
        ("surface_area_changed", "Area"),
        ("features_changed", "Features"),
    ]

    widths = {}
    for key, label in columns:
        if key == "file":
            widths[key] = max(len(label), *(len(row[key]) for row in rows))
        else:
            widths[key] = max(len(label), *(len(str(row[key])) for row in rows))

    header_cells = []
    divider_cells = []
    for key, label in columns:
        align = "<" if key == "file" else ">"
        header_cells.append(f"{label:{align}{widths[key]}}")
        divider_cells.append("-" * widths[key])

    print(_header("  " + "  ".join(header_cells)))
    print("  " + "  ".join(divider_cells))

    for row in rows:
        cells = []
        for key, _label in columns:
            if key == "file":
                cells.append(f"{row[key]:<{widths[key]}}")
            else:
                padded = f"{row[key]:>{widths[key]}}"
                cells.append(_traffic(row[key], padded))
        print("  " + "  ".join(cells))


def cmd_run(args):
    runner.execute_settings(
        settings_path=Path(args.settings_file),
        envs_path=Path(args.envs_file),
        db_path=Path(args.db),
        setting_filter=args.setting or None,
        env_filter=args.env or None,
        model_filter=args.model,
        mode=args.mode,
        jobs=args.jobs,
    )


def cmd_report(args):
    from . import report

    conn = db.connect(Path(args.db))
    data = report.build(conn, args.run_id, Path(args.issues) if args.issues else None,
                        evidence_path=Path(args.evidence) if args.evidence else None,
                        claims_path=Path(args.claims) if args.claims else None,
                        previews_dir=Path(args.previews) if args.previews else None)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.render_html(data, args.title))
    print(f"wrote {out}: {len(data['files'])} files")
    for key in ("status", "primary", "invalid"):
        if data["counts"].get(key):
            print(f"  {key}: " + ", ".join(f"{k}={v}" for k, v in sorted(data["counts"][key].items(), key=lambda kv: -kv[1])))


def cmd_preview(args):
    from . import preview

    conn = db.connect(Path(args.db))
    manifest = preview.render_run(conn, args.run_id, args.env, Path(args.out_dir), jobs=args.jobs,
                                  prefix=args.prefix, timeout_s=args.timeout)
    ok = sum(1 for e in manifest.values() if not e.get("error"))
    print(f"{ok}/{len(manifest)} preview(s) in {args.out_dir}")


def cmd_extract(args):
    from . import extract

    conn = db.connect(Path(args.db))
    rows = [r for r in config.load_settings(Path(args.settings_file)) if r["label"] == args.setting]
    if not rows:
        print(f"unknown setting {args.setting!r}", file=sys.stderr)
        sys.exit(1)
    manifest = extract.extract_run(
        conn, args.run_id, rows[0], Path(args.out_dir).expanduser(), args.models_prefix,
        [os.path.expanduser(p) for p in args.pythonpath], detectors=tuple(args.detector) or extract.DEFAULT_DETECTORS,
        limit=args.limit, per_file=args.per_file,
    )
    n = sum(1 for m in manifest if m["extract"])
    print(f"\n{len(manifest)} job(s) in manifest, {n} extract(s), "
          f"{sum(1 for m in manifest if m['reproduced'])} reproduced")


def cmd_status(args):
    import sqlite3
    conn = sqlite3.connect(args.db)
    print("\nRuns:")
    cur = conn.execute(
        """SELECT run_id, label, env_label, kernel, num_threads,
                  ios_version, started_at_ns, finished_at_ns
           FROM runs ORDER BY run_id DESC LIMIT 50"""
    )
    for row in cur:
        rid, label, env, kernel, nt, ios, sa, fa = row
        dur = (fa - sa) / 1e9 if fa and sa else None
        print(f"  #{rid:>4}  {label:<28}  env={env}  kernel={kernel}  "
              f"threads={nt}  ios={ios}  dur={dur:.1f}s" if dur is not None
              else f"  #{rid:>4}  {label:<28}  (incomplete)")
    print("\nElements per run:")
    cur = conn.execute(
        """SELECT r.run_id, r.label, COUNT(*) AS n,
                  SUM(CASE WHEN e.error IS NULL THEN 0 ELSE 1 END) AS errs
           FROM elements e JOIN runs r USING (run_id)
           GROUP BY r.run_id ORDER BY r.run_id DESC LIMIT 50"""
    )
    for rid, label, n, errs in cur:
        print(f"  #{rid:>4}  {label:<28}  n={n}  errors={errs}")


def cmd_delete_run(args):
    conn = db.connect(Path(args.db))
    deleted = db.delete_run(conn, args.run_id)
    conn.close()
    if not deleted:
        print(f"run_id {args.run_id} not found", file=sys.stderr)
        sys.exit(1)
    print(f"deleted run_id {args.run_id}")


def cmd_failures(args):
    conn = db.connect(Path(args.db))
    if not db.run_exists(conn, args.run_id):
        conn.close()
        print(f"run_id {args.run_id} not found", file=sys.stderr)
        sys.exit(1)

    summary = db.failure_summary(conn, args.run_id, limit=args.limit)
    conn.close()

    print(f"\nFailure summary for run_id {args.run_id}")

    print("\nFatal model failures:")
    fatal_rows = summary["fatal_rows"]
    if not fatal_rows:
        print("  none")
    else:
        for file, stage, msg in fatal_rows:
            print(f"  {file}: stage={stage}  msg={msg}")

    print("\nError counts:")
    error_counts = summary["error_counts"]
    if not error_counts:
        print("  none")
    else:
        for error, count in error_counts:
            print(f"  {error:<32} {count}")

    print(f"\nWorst models (top {args.limit}):")
    worst_models = summary["worst_models"]
    if not worst_models:
        print("  none")
    else:
        for file, failures in worst_models:
            print(f"  {failures:>6}  {file}")

    print(f"\nSample failing elements (top {args.limit}):")
    sample_elements = summary["sample_elements"]
    if not sample_elements:
        print("  none")
    else:
        for file, express_id, ifc_type, guid, error in sample_elements:
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"guid={guid}  error={error}"
            )


def cmd_get_models(args):
    rc = execute_get_models(args.url, args.index_only)
    if rc:
        sys.exit(rc)


def cmd_setup_envs(args):
    rc = execute_setup_envs(labels=args.labels, clean=args.clean)
    if rc:
        sys.exit(rc)


def cmd_execute_py(args):
    py = runner.env_python(args.env_label)
    script = str(Path(args.script).resolve())
    script_args = list(args.script_args or [])
    if script_args and script_args[0] == "--":
        script_args = script_args[1:]

    pythonpath = str(Path(__file__).resolve().parents[2] / "src")
    existing = os.environ.get("PYTHONPATH")
    if existing:
        pythonpath = pythonpath + os.pathsep + existing

    cmd = [str(py), script, *script_args]
    env = {**os.environ, "PYTHONPATH": pythonpath}
    rc = os.spawnve(os.P_WAIT, str(py), cmd, env)
    if rc:
        sys.exit(rc)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "item"


def _resolve_setting(label: str, settings_path: Path) -> dict:
    rows = config.load_settings(settings_path)
    matches = [row for row in rows if row["label"] == label]
    if not matches:
        print(f"unknown setting label: {label}", file=sys.stderr)
        sys.exit(1)
    if len(matches) > 1:
        print(f"duplicate setting label: {label}", file=sys.stderr)
        sys.exit(1)
    return matches[0]


def cmd_inspect_shape(args):
    py = runner.env_python(args.env)
    setting = _resolve_setting(args.setting, Path(args.settings_file))
    model_label, model_path = runner.resolve_model_path(args.model)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out_dir) if args.out_dir else (
        Path("results") / "inspect" /
        f"{timestamp}__{_slug(args.env)}__{_slug(args.setting)}__{_slug(model_label)}__id{args.id}"
    )
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    pythonpath = str(Path(__file__).resolve().parents[2] / "src")
    existing = os.environ.get("PYTHONPATH")
    if existing:
        pythonpath = pythonpath + os.pathsep + existing

    settings = setting.get("settings", {}) or {}
    exclude = setting.get("exclude", []) or []
    include = setting.get("include", []) or []
    num_threads = args.num_threads if args.num_threads is not None else 1

    request = {
        "env": args.env,
        "setting": args.setting,
        "model": model_label,
        "model_path": str(model_path),
        "express_id": args.id,
        "kernel": setting["kernel"],
        "num_threads": num_threads,
        "settings": settings,
        "exclude": exclude,
        "include": include,
        "python": str(py),
    }
    (out_dir / "request.json").write_text(json.dumps(request, indent=2) + "\n")

    cmd = [
        str(py), "-m", "ifcbench.inspect_shape",
        "--model", str(model_path),
        "--id", str(args.id),
        "--kernel", setting["kernel"],
        "--num-threads", str(num_threads),
        "--settings", json.dumps(settings),
        "--exclude", ",".join(exclude),
        "--include", ",".join(include),
        "--out-dir", str(out_dir),
    ]
    env = {**os.environ, "PYTHONPATH": pythonpath}
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    (out_dir / "stdout.log").write_text(proc.stdout)
    (out_dir / "stderr.log").write_text(proc.stderr)
    result = {
        "returncode": proc.returncode,
        "command": cmd,
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    rc = proc.returncode
    if rc:
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        print(f"inspect-shape failed; see {out_dir}", file=sys.stderr)
        sys.exit(rc)
    print(out_dir)


def cmd_compare(args):
    conn = db.connect(Path(args.db))
    if not db.run_exists(conn, args.run_baseline):
        conn.close()
        print(f"baseline run_id {args.run_baseline} not found", file=sys.stderr)
        sys.exit(1)
    if not db.run_exists(conn, args.run_subject):
        conn.close()
        print(f"subject run_id {args.run_subject} not found", file=sys.stderr)
        sys.exit(1)

    if args.model:
        baseline_info = db.get_run_info(conn, args.run_baseline)
        subject_info = db.get_run_info(conn, args.run_subject)
        summary = db.compare_runs(
            conn,
            args.run_baseline,
            args.run_subject,
            limit=args.limit,
            model_filter=args.model,
            bbox_tol=args.bbox_tol,
            centroid_tol=args.centroid_tol,
            area_tol=args.area_tol,
            volume_tol=args.volume_tol,
        )
    else:
        summary = db.compare_run_model_summary(
            conn,
            args.run_baseline,
            args.run_subject,
            limit=args.limit,
            bbox_tol=args.bbox_tol,
            centroid_tol=args.centroid_tol,
            area_tol=args.area_tol,
            volume_tol=args.volume_tol,
        )
    conn.close()

    print(f"\nCompare baseline={args.run_baseline} subject={args.run_subject}")
    if args.model:
        print(f"Model filter={args.model}")
        if baseline_info and subject_info:
            print("\nRun summary:")
            print(
                f"  baseline: env={baseline_info['env_label']}  "
                f"setting={baseline_info['label']}  kernel={baseline_info['kernel']}  "
                f"threads={baseline_info['num_threads']}  ios={baseline_info['ios_version']}  "
                f"settings={baseline_info['settings_json']}"
            )
            print(
                f"  subject:  env={subject_info['env_label']}  "
                f"setting={subject_info['label']}  kernel={subject_info['kernel']}  "
                f"threads={subject_info['num_threads']}  ios={subject_info['ios_version']}  "
                f"settings={subject_info['settings_json']}"
            )
    print(
        f"Tolerances: bbox={args.bbox_tol}  centroid={args.centroid_tol}  "
        f"surface_area={args.area_tol}  volume={args.volume_tol}"
    )

    if not args.model:
        print(f"\n{_header(f'Model summary (top {args.limit}):')}")
        if not summary:
            print("  none")
        else:
            _print_compare_model_table(summary)
        return

    print(f"\nMissing in subject (top {args.limit}):")
    if not summary["missing_in_subject"]:
        print("  none")
    else:
        for file, express_id, ifc_type in summary["missing_in_subject"]:
            print(f"  {file}  express_id={express_id}  ifc_type={ifc_type}")

    print(f"\nNew in subject (top {args.limit}):")
    if not summary["new_in_subject"]:
        print("  none")
    else:
        for file, express_id, ifc_type in summary["new_in_subject"]:
            print(f"  {file}  express_id={express_id}  ifc_type={ifc_type}")

    print(f"\nNo verts changed (top {args.limit}):")
    if not summary["no_verts_changed"]:
        print("  none")
    else:
        for file, express_id, ifc_type, baseline_error, subject_error in summary["no_verts_changed"]:
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_error={baseline_error}  subject_error={subject_error}"
            )

    print(f"\nError changed (top {args.limit}):")
    if not summary["error_changed"]:
        print("  none")
    else:
        for file, express_id, ifc_type, baseline_error, subject_error in summary["error_changed"]:
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_error={baseline_error}  subject_error={subject_error}"
            )

    print(f"\nGeometry hash changed (top {args.limit}):")
    if not summary["hash_changed"]:
        print("  none")
    else:
        for file, express_id, ifc_type, baseline_hash, subject_hash, baseline_v, subject_v, baseline_t, subject_t in summary["hash_changed"]:
            bh = baseline_hash.hex() if baseline_hash is not None else None
            sh = subject_hash.hex() if subject_hash is not None else None
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_hash={bh}  subject_hash={sh}  "
                f"baseline_verts={baseline_v}  subject_verts={subject_v}  "
                f"baseline_tris={baseline_t}  subject_tris={subject_t}"
            )

    print(f"\nBounding box changed (top {args.limit}):")
    if not summary["bbox_changed"]:
        print("  none")
    else:
        for row in summary["bbox_changed"]:
            file, express_id, ifc_type = row[:3]
            baseline_min = tuple(row[3:6])
            baseline_max = tuple(row[6:9])
            subject_min = tuple(row[9:12])
            subject_max = tuple(row[12:15])
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_bbox=({baseline_min}, {baseline_max})  "
                f"subject_bbox=({subject_min}, {subject_max})"
            )

    print(f"\nCentroid changed (top {args.limit}):")
    if not summary["centroid_changed"]:
        print("  none")
    else:
        for row in summary["centroid_changed"]:
            file, express_id, ifc_type = row[:3]
            baseline_mean = tuple(row[3:6])
            baseline_area = tuple(row[6:9])
            subject_mean = tuple(row[9:12])
            subject_area = tuple(row[12:15])
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_centroid_mean={baseline_mean}  "
                f"subject_centroid_mean={subject_mean}  "
                f"baseline_centroid_area={baseline_area}  "
                f"subject_centroid_area={subject_area}"
            )

    print(f"\nTotals changed (top {args.limit}):")
    if not summary["totals_changed"]:
        print("  none")
    else:
        for row in summary["totals_changed"]:
            file, express_id, ifc_type = row[:3]
            baseline = row[3:7]
            subject = row[7:11]
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline=(verts={baseline[0]}, tris={baseline[1]}, edges={baseline[2]}, meshes={baseline[3]})  "
                f"subject=(verts={subject[0]}, tris={subject[1]}, edges={subject[2]}, meshes={subject[3]})"
            )

    print(f"\nVolume changed (top {args.limit}):")
    if not summary["volume_changed"]:
        print("  none")
    else:
        for file, express_id, ifc_type, baseline_volume, subject_volume in summary["volume_changed"]:
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_volume={baseline_volume}  subject_volume={subject_volume}"
            )

    print(f"\nSurface area changed (top {args.limit}):")
    if not summary["surface_area_changed"]:
        print("  none")
    else:
        for file, express_id, ifc_type, baseline_area, subject_area in summary["surface_area_changed"]:
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline_surface_area={baseline_area}  subject_surface_area={subject_area}"
            )

    print(f"\nGeometric features changed (top {args.limit}):")
    if not summary["features_changed"]:
        print("  none")
    else:
        for row in summary["features_changed"]:
            file, express_id, ifc_type = row[:3]
            baseline = row[3:7]
            subject = row[7:11]
            print(
                f"  {file}  express_id={express_id}  ifc_type={ifc_type}  "
                f"baseline=(closed={baseline[0]}, manifold={baseline[1]}, euler={baseline[2]}, genus={baseline[3]})  "
                f"subject=(closed={subject[0]}, manifold={subject[1]}, euler={subject[2]}, genus={subject[3]})"
            )



def cmd_detect(args):
    conn = db.connect(Path(args.db))
    for run_id in (args.run_id, args.nosub_run_id):
        if run_id and not db.run_exists(conn, run_id):
            conn.close()
            print(f"run_id {run_id} not found", file=sys.stderr)
            sys.exit(1)
    counts = detect.run_detectors(conn, args.run_id, args.nosub_run_id)
    conn.close()
    print(f"\nFindings for run_id {args.run_id}" +
          (f" (subtraction pair: run {args.nosub_run_id})" if args.nosub_run_id else ""))
    if not counts:
        print("  none")
    for key, n in counts.items():
        print(f"  {key:<32} {n}")


def cmd_findings(args):
    conn = db.connect(Path(args.db))
    rows = db.findings_for_run(conn, args.run_id, args.detector)
    conn.close()
    if args.severity:
        rows = [r for r in rows if r["severity"] in args.severity]
    if args.model:
        rows = [r for r in rows if args.model in r["file"]]
    if not rows:
        print("no findings")
        return
    current = None
    for r in rows:
        if r["file"] != current:
            current = r["file"]
            print(f"\n{_header(current)}")
        where = f"#{r['express_id']} {r['ifc_type']}" if r["express_id"] else "(file)"
        colour = {"error": ANSI_RED, "warn": ANSI_YELLOW}.get(r["severity"], ANSI_CYAN)
        measured = "" if r["measured"] is None else f" measured={r['measured']:.6g}"
        expected = "" if r["expected"] is None else f" expected={r['expected']:.6g}"
        print(f"  {_paint(r['severity'], colour):<14} {r['detector']:<20} {where:<28}{measured}{expected}")
        print(f"      {r['detail']}")


def cmd_evaluate(args):
    conn = db.connect(Path(args.db))
    if not db.run_exists(conn, args.run_id):
        conn.close()
        print(f"run_id {args.run_id} not found", file=sys.stderr)
        sys.exit(1)
    report = detect.evaluate(conn, args.run_id)
    conn.close()

    print(f"\nRecall against file-name tags for run_id {args.run_id}")
    print(f"  {'tag':<24} {'tagged':>7} {'detected':>9} {'recall':>7}")
    for tag, c in report["per_tag"].items():
        recall = c["detected"] / c["tagged"] if c["tagged"] else 0.0
        print(f"  {tag:<24} {c['tagged']:>7} {c['detected']:>9} {recall:>6.0%}")

    missed = [f for f in report["per_file"] if f["tags"] and not all(f["hits"].values())]
    print(f"\nTagged files with a missed tag ({len(missed)}):")
    for f in missed:
        misses = ",".join(t for t, ok in f["hits"].items() if not ok)
        print(f"  {f['file']:<60} missed={misses:<22} fired={','.join(f['fired']) or '-'}")

    if args.untagged:
        untagged = [f for f in report["per_file"] if not f["tags"] and f["fired"]]
        print(f"\nUntagged files with findings ({len(untagged)}):")
        for f in untagged:
            fired = ",".join(f"{d}/{f['severities'].get(d, '?')}" for d in f["fired"])
            print(f"  {f['file']:<60} {fired}")



def cmd_matrix(args):
    conn = db.connect(Path(args.db))
    report = detect.matrix(conn, args.run_id, set(args.severity) or None)
    conn.close()
    short = {"crash": "CRASH", "no_geometry": "nogeo", "element_error": "err", "mesh_invariant": "mesh",
             "quantity_mismatch": "qto", "missing_subtraction": "nosub"}
    print("\nRuns (oldest first):")
    for r in report["runs"]:
        print(f"  run {r['run_id']:<4} {r['env_label']}  ios={r['ios_version']}")
    counts = {}
    rows = []
    for f in report["files"]:
        kind = detect.classify_row(f["fired"])
        counts[kind] = counts.get(kind, 0) + 1
        if kind in ("resolved", "clean") and not args.all:
            continue
        cells = ["+".join(short.get(d, d) for d in sorted(s)) or "-" for s in f["fired"]]
        rows.append((kind, f["file"], f["tags"], cells))
    print("\nSummary: " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    width = max((len(r[1]) for r in rows), default=20)
    for kind in ("regressed", "persistent", "resolved"):
        group = [r for r in rows if r[0] == kind]
        if not group:
            continue
        print(f"\n{_header(kind)} ({len(group)})")
        for _kind, file, tags, cells in group:
            tag = ",".join(tags)
            print(f"  {file:<{width}}  {tag:<20}  " + "  ".join(f"{c:<14}" for c in cells))


def main():
    p = argparse.ArgumentParser(prog="ifcbench")
    sub = p.add_subparsers(required=True)

    sp = sub.add_parser("run", help="execute settings across selected envs")
    sp.add_argument("--settings-file", default="settings.yaml")
    sp.add_argument("--envs-file", default="envs.yaml")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--setting", action="append", default=[],
                    help="filter to specific setting label(s); repeat to select multiple")
    sp.add_argument("--env", action="append", default=[],
                    help="filter to specific env label(s); repeat to select multiple")
    sp.add_argument("--model", default=None,
                    help="filter to models containing substring; a leading ^ anchors it to the start of the path")
    sp.add_argument("--mode", choices=["append", "replace", "new"], default="append",
                    help="append: reuse latest matching run and only add new models; replace: delete matching runs and rerun; new: always create a new run")
    sp.add_argument("--jobs", type=int, default=1,
                    help="number of probes to run concurrently (use with num_threads: 1 settings)")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("extract", help="copy failing elements into single-element repro files and re-verify")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--settings-file", default="settings.yaml")
    sp.add_argument("--run-id", type=int, required=True, help="run whose error findings to extract")
    sp.add_argument("--setting", required=True, help="settings.yaml label used to re-probe the extracts")
    sp.add_argument("--out-dir", required=True, help="where the extracts and MANIFEST.json go")
    sp.add_argument("--models-prefix", required=True,
                    help="models.json path prefix under which the extracts are registered (symlink models/<prefix>)")
    sp.add_argument("--pythonpath", action="append", default=[],
                    help="extra PYTHONPATH entries for the worker (ifcpatch checkout); repeatable")
    sp.add_argument("--detector", action="append", default=[], help="detectors to extract (default: crash, no_geometry, mesh_invariant)")
    sp.add_argument("--limit", type=int, default=None, help="stop after this many new jobs")
    sp.add_argument("--per-file", type=int, default=None,
                    help="keep at most this many elements per (file, error type, IFC class)")
    sp.set_defaults(func=cmd_extract)

    sp = sub.add_parser("report", help="write a self-contained HTML report of a corpus across runs")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, action="append", required=True,
                    help="runs oldest first; the last one is the live run whose findings are listed")
    sp.add_argument("--issues", default="results/issues.json", help="issue cache from scripts/fetch_issue_states.py")
    sp.add_argument("--evidence", default=None, help="kernel log + validator output from scripts/collect_evidence.py")
    sp.add_argument("--claims", default=None, help="per-issue validity verdicts read from the GitHub threads")
    sp.add_argument("--previews", default=None, help="directory written by `ifcbench preview` (previews.json + svg)")
    sp.add_argument("--title", default="ifcbench corpus report")
    sp.add_argument("--out", required=True)
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("preview", help="render an SVG sheet per model of a run, findings highlighted")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.add_argument("--env", required=True)
    sp.add_argument("--out-dir", default="results/reports/previews")
    sp.add_argument("--prefix", default=None, help="only models whose file starts with this")
    sp.add_argument("--jobs", type=int, default=4)
    sp.add_argument("--timeout", type=int, default=300)
    sp.set_defaults(func=cmd_preview)

    sp = sub.add_parser("status", help="summarise DB contents")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("delete-run", help="delete one run by run_id")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.set_defaults(func=cmd_delete_run)

    sp = sub.add_parser("failures", help="summarise failures for one run")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=cmd_failures)

    sp = sub.add_parser("get-models", help="import/download models from a catalog")
    sp.add_argument("--url", default=None,
                    help="URL to a remote catalog (JSON or YAML)")
    sp.add_argument("--index-only", action="store_true",
                    help="Only update models.json from --url; don't download")
    sp.set_defaults(func=cmd_get_models)

    sp = sub.add_parser("setup-envs", help="build IfcOpenShell envs from envs.yaml")
    sp.add_argument("labels", nargs="*", help="specific env labels (default: all)")
    sp.add_argument("--clean", action="store_true",
                    help="remove env dir before rebuilding")
    sp.set_defaults(func=cmd_setup_envs)

    sp = sub.add_parser("execute-py", help="run a Python script inside a built benchmark env")
    sp.add_argument("env_label", help="env label from envs.yaml")
    sp.add_argument("script", help="path to Python script to execute")
    sp.add_argument("script_args", nargs=argparse.REMAINDER,
                    help="arguments passed through to the script")
    sp.set_defaults(func=cmd_execute_py)

    sp = sub.add_parser("inspect-shape", help="export one element's geometry artifacts from a selected env/setting")
    sp.add_argument("--env", required=True, help="env label from envs.yaml")
    sp.add_argument("--setting", required=True, help="setting label from settings.yaml")
    sp.add_argument("--model", required=True, help="model path or unique substring")
    sp.add_argument("--id", required=True, type=int, help="STEP/express ID to inspect")
    sp.add_argument("--settings-file", default="settings.yaml")
    sp.add_argument("--num-threads", type=int, default=None,
                    help="override iterator thread count (default: 1 for inspect-shape)")
    sp.add_argument("--out-dir", default=None, help="artifact output directory")
    sp.set_defaults(func=cmd_inspect_shape)

    sp = sub.add_parser("compare", help="compare a baseline run against a subject run")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("run_baseline", type=int)
    sp.add_argument("run_subject", type=int)
    sp.add_argument("--model", default=None,
                    help="filter to models containing substring; a leading ^ anchors it to the start of the path")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--bbox-tol", type=float, default=1e-4)
    sp.add_argument("--centroid-tol", type=float, default=2e-4)
    sp.add_argument("--area-tol", type=float, default=1e-3)
    sp.add_argument("--volume-tol", type=float, default=1e-4)
    sp.set_defaults(func=cmd_compare)

    sp = sub.add_parser("detect", help="run geometry-issue detectors over one run and store findings")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.add_argument("--nosub-run-id", type=int, default=None,
                    help="run of the same env/model set made with disable-opening-subtractions, "
                         "enables the missing_subtraction detector")
    sp.set_defaults(func=cmd_detect)

    sp = sub.add_parser("findings", help="list stored findings for one run")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.add_argument("--detector", default=None)
    sp.add_argument("--severity", action="append", default=[], choices=["error", "warn", "info"])
    sp.add_argument("--model", default=None, help="substring filter on the model file")
    sp.set_defaults(func=cmd_findings)

    sp = sub.add_parser("evaluate", help="score findings against IfcOpenShell/files name tags")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, required=True)
    sp.add_argument("--untagged", action="store_true", help="also list untagged files that fired")
    sp.set_defaults(func=cmd_evaluate)

    sp = sub.add_parser("matrix", help="detector matrix across runs, oldest first: regressed / persistent / resolved")
    sp.add_argument("--db", default="results/results.sqlite")
    sp.add_argument("--run-id", type=int, action="append", required=True, help="repeat, oldest IfcOpenShell first")
    sp.add_argument("--severity", action="append", default=[], choices=["error", "warn", "info"],
                    help="only count findings of these severities (default: all)")
    sp.add_argument("--all", action="store_true", help="also list resolved files")
    sp.set_defaults(func=cmd_matrix)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
