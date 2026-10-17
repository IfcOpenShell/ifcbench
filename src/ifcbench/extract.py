# This file was generated with the assistance of an AI coding tool.
"""Turn findings into single-element repro files and check they reproduce.

For every error-level finding of a run (crashes, missing geometry, mesh
defects by default) the offending product is copied into a minimal IFC by
`extract_worker` (run inside the run's env, so the copy is made by the same
IfcOpenShell), then that file is probed again with the same settings and
the detectors are run on the result. The manifest records whether the same
error type shows up on the extracted element.

Crashes have no element to point at, so the products that carry a shape
representation are bisected: a half that still crashes on its own is
narrowed further until one product remains. If neither half crashes alone
the crash needs a combination of products and the file is kept whole.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from . import config, db, detect, report, runner

DEFAULT_DETECTORS = ("crash", "no_geometry", "mesh_invariant")
WORKER_TIMEOUT_S = 600
MAX_BISECT_PROBES = 40


def _stem(file: str) -> str:
    name = Path(file).name
    name = re.sub(r"\.(ifc_?|ifczip|ifcxml)$", "", name, flags=re.IGNORECASE)
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)[:80]


def select_jobs(conn, run_id: int, detectors=DEFAULT_DETECTORS, severities=("error",),
                per_file: int | None = None) -> list[dict]:
    """One job per (file, element) with the error types found there, plus one
    job per crashed file. Parse/iterator failures are file-level and not
    extractable, so they are returned with kind "skip". With `per_file`, only
    that many elements per (file, error type, IFC class) are kept: a file
    with thousands of identical failures only needs a couple of repros."""
    jobs: dict[tuple, dict] = {}
    for f in db.findings_for_run(conn, run_id):
        if f["detector"] not in detectors or f["severity"] not in severities:
            continue
        etype = report.error_type(f)
        if etype == "unsupported-input":
            continue  # schema or format this build does not read: nothing to reproduce
        if f["detector"] == "crash":
            kind = "skip" if "stage=" in (f.get("detail") or "") else "crash"
            key = (f["file"], None)
            job = jobs.setdefault(key, {"kind": kind, "file": f["file"], "express_id": None, "ifc_type": None,
                                        "guid": None, "error_types": [], "details": []})
        else:
            key = (f["file"], f["express_id"])
            job = jobs.setdefault(key, {"kind": "element", "file": f["file"], "express_id": f["express_id"],
                                        "ifc_type": f.get("ifc_type"), "guid": None, "error_types": [],
                                        "details": []})
        if etype not in job["error_types"]:
            job["error_types"].append(etype)
        job["details"].append(f.get("detail"))
    # guids + the products that carry shapes, for element jobs and bisection
    for job in jobs.values():
        rows = conn.execute(
            "SELECT p.express_id, p.guid, p.ifc_type, p.rep_identifiers FROM products p JOIN models m "
            "ON m.model_id = p.model_id WHERE p.run_id = ? AND m.file = ?", (run_id, job["file"])).fetchall()
        job["products"] = [{"express_id": r[0], "guid": r[1], "ifc_type": r[2]} for r in rows
                           if detect.has_body({"ifc_type": r[2], "rep_identifiers": json.loads(r[3]) if r[3] else []})]
        if job["express_id"] is not None:
            for r in rows:
                if r[0] == job["express_id"]:
                    job["guid"] = r[1]
                    job["ifc_type"] = job["ifc_type"] or r[2]
    ordered = sorted(jobs.values(), key=lambda j: (j["kind"] != "crash", j["file"], j["express_id"] or 0))
    if per_file is None:
        return ordered
    seen: dict[tuple, int] = defaultdict(int)
    kept = []
    for job in ordered:
        key = (job["file"], job["error_types"][0], job["ifc_type"])
        if job["kind"] == "element" and seen[key] >= per_file:
            continue
        seen[key] += 1
        kept.append(job)
    return kept


def run_worker(env_label: str, model_path: Path, ids: list[int], out_path: Path,
               extra_pythonpath: list[str]) -> dict:
    py = runner.env_python(env_label)
    pythonpath = os.pathsep.join([str(runner.REPO / "src"), *extra_pythonpath,
                                  *filter(None, [os.environ.get("PYTHONPATH")])])
    cmd = [str(py), "-m", "ifcbench.extract_worker", "--model", str(model_path),
           "--ids", ",".join(str(i) for i in ids), "--out", str(out_path)]
    proc = subprocess.run(cmd, env={**os.environ, "PYTHONPATH": pythonpath}, capture_output=True, text=True,
                          timeout=WORKER_TIMEOUT_S, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"extract_worker failed (rc={proc.returncode}): {proc.stderr.strip()[-400:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class Verifier:
    """Probe a file with the run's settings and run the detectors on it,
    in a scratch database."""

    def __init__(self, env_label: str, setting: dict, workdir: Path):
        self.env_label = env_label
        self.setting = setting
        self.workdir = workdir
        self.conn = db.connect(workdir / "verify.sqlite")
        self.run_id = db.insert_run(self.conn, label="verify", env_label=env_label, kernel=setting["kernel"],
                                    settings=setting.get("settings", {}) or {}, num_threads=1,
                                    ios_version=None, host="", started_at_ns=time.time_ns(), exclude=[])
        self.conn.commit()
        self.n = 0

    def probe(self, path: Path) -> dict:
        """-> {"exit_kind", "findings": [...], "products": {guid: express_id}}"""
        self.n += 1
        jsonl = self.workdir / f"verify-{self.n}.jsonl"
        exit_info = runner.run_probe(
            self.env_label, path, self.setting["kernel"], 1, self.setting.get("settings", {}) or {},
            self.setting.get("exclude", []) or [], self.setting.get("include", []) or [], jsonl,
            timeout_s=self.setting.get("timeout", runner.DEFAULT_TIMEOUT_S),
            memory_limit_gb=self.setting.get("memory_limit_gb", runner.DEFAULT_MEMORY_LIMIT_GB))
        model_id = db.upsert_model(self.conn, f"verify/{self.n}/{path.name}", None, path.stat().st_size, None)
        db.ingest_jsonl(self.conn, self.run_id, model_id, jsonl, exit_info)
        self.conn.commit()
        detect.run_detectors(self.conn, self.run_id)
        findings = [f for f in db.findings_for_run(self.conn, self.run_id) if f["file"] == f"verify/{self.n}/{path.name}"]
        products = {guid: eid for eid, guid in self.conn.execute(
            "SELECT express_id, guid FROM products WHERE run_id = ? AND model_id = ?", (self.run_id, model_id))}
        return {"exit_kind": exit_info["exit_kind"], "findings": findings, "products": products}


def isolate_crash(job: dict, model_path: Path, env_label: str, verifier: Verifier, extra_pythonpath: list[str],
                  tmpdir: Path, log) -> tuple[list[int] | None, int]:
    """Bisect the shape-carrying products down to one that crashes alone.
    Returns (ids or None if not isolable, probes used)."""
    ids = [p["express_id"] for p in job["products"]]
    probes = 0

    def crashes(subset: list[int]) -> bool:
        nonlocal probes
        probes += 1
        out = tmpdir / f"bisect-{probes}.ifc"
        try:
            run_worker(env_label, model_path, subset, out, extra_pythonpath)
        except RuntimeError as e:
            log(f"      worker failed on {len(subset)} ids: {e}")
            raise
        kind = verifier.probe(out)["exit_kind"]
        log(f"      {len(subset):5d} products -> {kind}")
        return kind in detect.CRASH_KINDS

    if not ids or not crashes(ids):
        return None, probes
    while len(ids) > 1 and probes < MAX_BISECT_PROBES:
        half = len(ids) // 2
        a, b = ids[:half], ids[half:]
        if crashes(a):
            ids = a
        elif crashes(b):
            ids = b
        else:
            return None, probes
    return ids, probes


def extract_run(conn, run_id: int, setting: dict, out_dir: Path, models_prefix: str,
                extra_pythonpath: list[str], detectors=DEFAULT_DETECTORS, limit: int | None = None,
                per_file: int | None = None, log=print) -> list[dict]:
    info = db.get_run_info(conn, run_id)
    env_label = info["env_label"]
    manifest_path = out_dir / "MANIFEST.json"
    manifest: list[dict] = json.loads(manifest_path.read_text()) if manifest_path.exists() else []
    done = {_job_key(m) for m in manifest}
    models = config.load_models(runner.REPO / "models.json")

    jobs = select_jobs(conn, run_id, detectors, per_file=per_file)
    log(f"{len(jobs)} job(s) from run #{run_id} ({env_label}); {len(done)} already in {manifest_path}")
    with tempfile.TemporaryDirectory(prefix="ifcbench-extract-") as tmp:
        tmpdir = Path(tmp)
        verifier = Verifier(env_label, setting, tmpdir)
        n_new = 0
        for job in jobs:
            if _job_key(job) in done:
                continue
            if job["kind"] != "skip":
                if limit is not None and n_new >= limit:
                    break
                n_new += 1
            source = models.get(job["file"], {})
            entry = {
                "source_file": job["file"], "source_sha256": source.get("sha256"),
                "source_license": source.get("license"), "source_url": source.get("source"),
                "schema": source.get("schema"), "express_id": job["express_id"], "guid": job["guid"],
                "ifc_type": job["ifc_type"], "error_types": job["error_types"], "details": job["details"][:3],
                "kind": job["kind"], "extract": None, "items": None, "reproduced": None, "extract_exit_kind": None,
                "extract_error_types": [], "note": None,
            }
            if job["kind"] == "skip":
                entry["note"] = "file-level failure (parse / iterator setup), nothing to extract"
                manifest.append(entry)
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
                continue
            log(f"  [{n_new}] {job['file']}  {job['ifc_type'] or ''} #{job['express_id'] or '-'}  {job['error_types']}")
            model_path = runner.MODELS_DIR / job["file"]
            primary = job["error_types"][0]
            target_dir = out_dir / primary
            ids: list[int] | None = [job["express_id"]] if job["kind"] == "element" else None
            whole_file = False
            if job["kind"] == "crash":
                if not job["products"]:
                    entry["note"] = "crashed before the product inventory (open / parse): whole file is the repro"
                else:
                    try:
                        ids, probes = isolate_crash(job, model_path, env_label, verifier, extra_pythonpath, tmpdir,
                                                    log)
                    except RuntimeError as e:
                        entry["note"] = f"extraction failed: {e}"
                        manifest.append(entry)
                        continue
                    entry["note"] = f"bisection used {probes} probe(s)"
                    if ids is None:
                        entry["note"] += "; no single product crashes alone: whole file is the repro"
                whole_file = ids is None
            worker = None
            copied: dict = {}
            if ids:
                target_dir.mkdir(parents=True, exist_ok=True)
                out_path = target_dir / f"{_stem(job['file'])}--{ids[0]}.ifc"
                try:
                    worker = run_worker(env_label, model_path, ids, out_path, extra_pythonpath)
                except RuntimeError as e:
                    entry["note"] = str(e)
                    manifest.append(entry)
                    continue
                copied = worker["products"].get(str(ids[0]), {})
                entry.update({"items": copied.get("items"), "guid": entry["guid"] or copied.get("guid"),
                              "express_id": ids[0], "ifc_type": entry["ifc_type"] or copied.get("ifc_type")})
            elif whole_file:
                target_dir.mkdir(parents=True, exist_ok=True)
                out_path = target_dir / f"{_stem(job['file'])}--whole.ifc"
                shutil.copyfile(model_path, out_path)
            if ids or whole_file:
                entry["extract"] = str(out_path.relative_to(out_dir))
                result = verifier.probe(out_path)
                new_eid = result["products"].get(entry["guid"])
                types = sorted({report.error_type(f) for f in result["findings"]
                                if f["severity"] == "error" and (f["detector"] == "crash" or f["express_id"] == new_eid)})
                entry["extract_exit_kind"] = result["exit_kind"]
                entry["extract_error_types"] = types
                entry["reproduced"] = bool(set(types) & set(job["error_types"]))
                log(f"      -> {out_path.name}: exit={result['exit_kind']} types={types} "
                    f"{'REPRODUCED' if entry['reproduced'] else 'not reproduced'}")
                model_file = f"{models_prefix}/{entry['extract']}"
                models[model_file] = {
                    "file": model_file, "sha256": _sha256(out_path), "size_bytes": out_path.stat().st_size,
                    "schema": worker.get("schema") if worker else source.get("schema"), "visibility": "private",
                    "tags": ["whole-file" if whole_file else "extract", *job["error_types"],
                             "reproduced" if entry["reproduced"] else "not-reproduced"],
                    "source": f"{job['file']}" + (f" #{ids[0]}" if ids else ""), "license": source.get("license"),
                    "notes": ("items: " + ", ".join(copied.get("items") or [])) if ids else (entry["note"] or ""),
                }
            manifest.append(entry)
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        _save_models(models)
    return manifest


def _job_key(job_or_entry: dict) -> tuple:
    """Crash jobs are per file; the element the bisection lands on is not
    part of their identity."""
    file = job_or_entry.get("source_file") or job_or_entry.get("file")
    if job_or_entry.get("kind") in ("crash", "skip"):
        return (file, None)
    return (file, job_or_entry.get("express_id"))


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _save_models(models: dict[str, dict]) -> None:
    path = runner.REPO / "models.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    data["models"] = sorted(models.values(), key=lambda m: m["file"])
    path.write_text(json.dumps(data, indent=2) + "\n")
