# This file was generated with the assistance of an AI coding tool.
"""Run ifcbench.evidence_worker over a corpus prefix in parallel and merge the
per-file results into one JSON keyed by models.json file path.

    python3 scripts/collect_evidence.py --env ios-dm-local --prefix ifcopenshell-files/ \
        --out results/evidence.json --jobs 6

Each stage (geometry log, validator) runs in its own subprocess with a wall
clock timeout and an address-space limit, so crashes and hangs are recorded
per stage instead of taking the collector down. Existing entries are kept
unless --redo is given.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
from ifcbench.evidence_worker import parse_log_file  # noqa: E402


def classify_exit(rc: int | None, timed_out: bool) -> str:
    if timed_out:
        return "timeout"
    if rc == 0:
        return "ok"
    if rc is not None and rc < 0:
        return {-11: "segfault", -6: "abort", -9: "killed"}.get(rc, f"signal{-rc}")
    return f"exit{rc}"


def run_stage(env: str, model: Path, stage: str, timeout_s: int, memory_gb: float) -> dict:
    py = REPO / "envs" / env / "bin" / "python"
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        out_path = tmp.name
    log_path = out_path + ".log"
    limit = int(memory_gb * 1024 ** 3)

    def preexec():
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    t0 = time.time()
    timed_out = False
    try:
        proc = subprocess.run(
            [str(py), "-m", "ifcbench.evidence_worker", "--model", str(model), "--out", out_path, "--stage", stage,
             "--log-file", log_path],
            cwd=REPO, env={**os.environ, "PYTHONPATH": str(REPO / "src")},
            capture_output=True, text=True, timeout=timeout_s, preexec_fn=preexec)
        rc, stderr = proc.returncode, proc.stderr
    except subprocess.TimeoutExpired as e:
        timed_out, rc, stderr = True, None, (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    result = {"exit_kind": classify_exit(rc, timed_out), "wall_s": round(time.time() - t0, 1)}
    try:
        data = json.loads(Path(out_path).read_text())
        result.update(data.get(stage) or {})
    except (OSError, ValueError):
        tail = "\n".join(l for l in stderr.splitlines() if "spawn:" not in l and "lark" not in l)[-600:]
        result["error"] = result.get("error") or tail or f"worker {result['exit_kind']}"
        if stage == "log" and Path(log_path).exists():
            result.update(parse_log_file(log_path), partial=True)
    finally:
        Path(out_path).unlink(missing_ok=True)
        Path(log_path).unlink(missing_ok=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    ap.add_argument("--prefix", default="ifcopenshell-files/")
    ap.add_argument("--out", default="results/evidence.json")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=600, help="seconds per stage")
    ap.add_argument("--memory-gb", type=float, default=8)
    ap.add_argument("--redo", action="store_true", help="recollect files that already have an entry")
    ap.add_argument("--only", action="append", default=[], help="substring filter on the file path (repeatable)")
    args = ap.parse_args()

    models = json.loads((REPO / "models.json").read_text())["models"]
    files = [m["file"] for m in models if m["file"].startswith(args.prefix)]
    if args.only:
        files = [f for f in files if any(o in f for o in args.only)]
    out_path = REPO / args.out
    results = json.loads(out_path.read_text()) if out_path.exists() else {}
    todo = [f for f in files if args.redo or f not in results]
    print(f"{len(files)} file(s), {len(todo)} to do, {args.jobs} job(s)", flush=True)

    def work(file):
        model = REPO / "models" / file
        entry = {"env": args.env, "size_bytes": model.stat().st_size}
        for stage in ("log", "validate"):
            entry[stage] = run_stage(args.env, model, stage, args.timeout, args.memory_gb)
        return file, entry

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(work, f) for f in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            file, entry = fut.result()
            results[file] = entry
            lg, va = entry["log"], entry["validate"]
            print(f"[{i}/{len(todo)}] {file.split('/')[-1][:60]:60s} log={lg['exit_kind']} n={lg.get('n')} "
                  f"validate={va['exit_kind']} n={va.get('n')}", flush=True)
            if i % 10 == 0 or i == len(todo):
                out_path.write_text(json.dumps(results, indent=1, sort_keys=True))
    out_path.write_text(json.dumps(results, indent=1, sort_keys=True))
    print(f"wrote {out_path}: {len(results)} file(s)")


if __name__ == "__main__":
    sys.exit(main())
