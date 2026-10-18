# This file was generated with the assistance of an AI coding tool.
"""Render a preview sheet for every model of a run, highlighting the elements
with findings, and write <out_dir>/previews.json for the report."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import db, runner

WORKER_TIMEOUT_S = 300


def _stem(file: str) -> str:
    return Path(file).name


def render_run(conn, run_id: int, env_label: str, out_dir: Path, jobs: int = 4, prefix: str | None = None,
               timeout_s: int = WORKER_TIMEOUT_S, log=print) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = conn.execute(
        "SELECT m.file FROM model_runs mr JOIN models m ON m.model_id = mr.model_id WHERE mr.run_id = ? ORDER BY m.file",
        (run_id,)).fetchall()
    files = [r[0] for r in rows if not prefix or r[0].startswith(prefix)]
    highlight: dict[str, dict[str, set[int]]] = defaultdict(lambda: {"error": set(), "warn": set()})
    for f in db.findings_for_run(conn, run_id):
        if f["express_id"] and f["severity"] in ("error", "warn"):
            highlight[f["file"]][f["severity"]].add(int(f["express_id"]))
    py = runner.env_python(env_label)
    pythonpath = str(Path(__file__).resolve().parents[1])

    def work(file):
        model = runner.MODELS_DIR / file
        svg = out_dir / (_stem(file) + ".svg")
        cmd = [str(py), "-m", "ifcbench.preview_worker", "--model", str(model), "--out", str(svg),
               "--error", ",".join(map(str, sorted(highlight[file]["error"]))),
               "--warn", ",".join(map(str, sorted(highlight[file]["warn"] - highlight[file]["error"])))]
        t0 = time.time()
        entry = {"svg": svg.name, "run_id": run_id}
        try:
            proc = subprocess.run(cmd, cwd=runner.REPO, env={**os.environ, "PYTHONPATH": pythonpath},
                                  capture_output=True, text=True, timeout=timeout_s, preexec_fn=runner._limit_memory(8))
            if proc.returncode == 0:
                entry.update(json.loads(proc.stdout.strip().splitlines()[-1]))
            else:
                entry["error"] = runner.classify_exit(proc.returncode, False)
                entry["stderr"] = proc.stderr.strip().splitlines()[-1][:200] if proc.stderr.strip() else ""
        except subprocess.TimeoutExpired:
            entry["error"] = "timeout"
        entry["wall_s"] = round(time.time() - t0, 1)
        if entry.get("error"):
            svg.unlink(missing_ok=True)
            entry.pop("svg", None)
        return file, entry

    manifest_path = out_dir / "previews.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(work, f) for f in files]
        for i, fut in enumerate(as_completed(futures), 1):
            file, entry = fut.result()
            manifest[file] = entry
            log(f"[{i}/{len(files)}] {_stem(file)[:60]:60s} {entry.get('error') or 'ok':8s} "
                f"products={entry.get('products', '?')} highlighted={len(entry.get('highlighted', []))} {entry['wall_s']}s")
            if i % 10 == 0 or i == len(files):
                manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    return manifest
