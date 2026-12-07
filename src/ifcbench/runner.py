"""Outer driver. Reads settings.yaml, spawns probes, ingests JSONL into SQLite.

Each (env x setting x model) becomes one subprocess invocation of
`<env>/bin/python -m ifcbench.probe`. Probe is stdlib + ifcopenshell only;
we set PYTHONPATH=<repo>/src so it can import ifcbench.metrics.
"""

from __future__ import annotations

import json
import os
import resource
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config, detect, db

REPO = Path(__file__).resolve().parent.parent.parent
ENVS_DIR = REPO / "envs"
MODELS_DIR = REPO / "models"
RESULTS_DIR = REPO / "results"
RAW_DIR = RESULTS_DIR / "raw"
DEFAULT_DB = RESULTS_DIR / "results.sqlite"


def env_python(env_label: str) -> Path:
    py = ENVS_DIR / env_label / "bin" / "python"
    if not py.exists():
        raise FileNotFoundError(
            f"env '{env_label}' not built — run 'ifcbench setup-envs {env_label}'"
        )
    return py


def resolve_models(model_filter: str | None) -> list[dict]:
    """Return list of manifest entries to run against."""
    manifest = config.load_models(REPO / "models.json")
    if not manifest:
        print("models.json is empty — run scripts/index_models.py", file=sys.stderr)
        sys.exit(1)
    items = list(manifest.values())
    if model_filter:
        if model_filter.startswith("^"):
            items = [m for m in items if m["file"].startswith(model_filter[1:])]
        else:
            items = [m for m in items if model_filter in m["file"]]
    items = [m for m in items if (MODELS_DIR / m["file"]).exists()]
    return sorted(items, key=lambda m: m.get("size_bytes") or 0)


def resolve_model_path(model_ref: str) -> tuple[str, Path]:
    """Resolve a model argument to a unique on-disk file."""
    candidate = Path(model_ref)
    if candidate.exists():
        resolved = candidate.resolve()
        try:
            rel = resolved.relative_to(MODELS_DIR.resolve()).as_posix()
        except ValueError:
            rel = resolved.name
        return rel, resolved

    matches = resolve_models(model_ref)
    if not matches:
        raise FileNotFoundError(f"no model matched {model_ref!r}")
    if len(matches) > 1:
        files = ", ".join(m["file"] for m in matches[:5])
        extra = "" if len(matches) <= 5 else f", ... ({len(matches)} matches)"
        raise ValueError(f"model {model_ref!r} matched multiple files: {files}{extra}")

    file = matches[0]["file"]
    return file, MODELS_DIR / file


def get_ios_version(env_label: str) -> str | None:
    py = env_python(env_label)
    try:
        out = subprocess.run(
            [str(py), "-c", "import ifcopenshell; print(ifcopenshell.version)"],
            check=True, capture_output=True, text=True, timeout=30,
        )
        return out.stdout.strip()
    except Exception:
        return None


DEFAULT_TIMEOUT_S = 600
DEFAULT_MEMORY_LIMIT_GB = 24


def classify_exit(rc: int | None, timed_out: bool) -> str:
    """Map a probe's exit status to a crash kind the detectors understand."""
    if timed_out:
        return "timeout"
    if rc == 0:
        return "ok"
    if rc in (2, 3):
        return "fatal"
    if rc is not None and rc < 0:
        sig = -rc
    elif rc is not None and rc > 128:
        sig = rc - 128
    else:
        return f"exit{rc}"
    if sig == signal.SIGSEGV:
        return "segfault"
    if sig == signal.SIGABRT:
        return "abort"
    if sig == signal.SIGKILL:
        return "killed"
    try:
        return signal.Signals(sig).name.lower()
    except ValueError:
        return f"signal{sig}"


def _limit_memory(limit_gb: float):
    def preexec():
        limit = int(limit_gb * 1024 ** 3)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    return preexec


def run_probe(env_label: str, model_path: Path,
              kernel: str, num_threads: int, settings: dict,
              exclude: list[str], include: list[str],
              jsonl_out: Path, timeout_s: float | None = None,
              memory_limit_gb: float | None = None) -> dict:
    """Spawn one probe. Returns {"rc", "exit_kind", "exit_code", "wall_ns"}."""
    py = env_python(env_label)
    pythonpath = str(REPO / "src")
    existing = os.environ.get("PYTHONPATH")
    if existing:
        pythonpath = pythonpath + os.pathsep + existing

    cmd = [
        str(py), "-m", "ifcbench.probe",
        "--model", str(model_path),
        "--kernel", kernel,
        "--num-threads", str(num_threads),
        "--settings", json.dumps(settings),
        "--exclude", ",".join(exclude),
        "--include", ",".join(include),
        "--out", str(jsonl_out),
    ]
    env = {**os.environ, "PYTHONPATH": pythonpath}
    print(f"    spawn: {env_label} -> {jsonl_out.name}")
    preexec = _limit_memory(memory_limit_gb) if memory_limit_gb else None
    t0 = time.perf_counter_ns()
    timed_out = False
    try:
        proc = subprocess.run(cmd, env=env, timeout=timeout_s, preexec_fn=preexec, check=False)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        rc = None
    wall_ns = time.perf_counter_ns() - t0
    kind = classify_exit(rc, timed_out)
    if kind != "ok":
        print(f"    probe {kind} (rc={rc}, {wall_ns / 1e9:.1f}s)")
    return {"rc": rc, "exit_kind": kind, "exit_code": rc, "wall_ns": wall_ns}


def _probe_model(run_id, env_label, kernel, num_threads, settings, exclude, include,
                 timeout_s, memory_limit_gb, m, model_id):
    stem = f"run{run_id:04d}__{m['file'].replace('/', '_')}.jsonl"
    jsonl_out = RAW_DIR / stem
    # A file name suffix or the model entry may carry settings of their own, e.g.
    # reorient-shells for a file whose face sets are wound inconsistently on purpose.
    settings = {**settings, **detect.settings_from_name(m["file"]), **(m.get("settings") or {})}
    exit_info = run_probe(
        env_label, MODELS_DIR / m["file"], kernel, num_threads,
        settings, exclude, include, jsonl_out,
        timeout_s=timeout_s, memory_limit_gb=memory_limit_gb,
    )
    return m, model_id, jsonl_out, exit_info


def execute_settings(settings_path: Path, envs_path: Path, db_path: Path,
                     setting_filter: list[str] | None,
                     env_filter: list[str] | None,
                     model_filter: str | None,
                     mode: str, jobs: int = 1) -> None:
    settings_rows = config.load_settings(settings_path)
    if setting_filter:
        settings_rows = [r for r in settings_rows if r["label"] in setting_filter]
    if not settings_rows:
        print("no settings selected", file=sys.stderr)
        sys.exit(1)

    envs = config.load_envs(envs_path)
    env_labels = list(envs.keys())
    if env_filter:
        env_labels = [label for label in env_labels if label in set(env_filter)]
        missing = set(env_filter) - set(env_labels)
        if missing:
            print(f"unknown env labels: {sorted(missing)}", file=sys.stderr)
            sys.exit(1)
    if not env_labels:
        print("no envs selected", file=sys.stderr)
        sys.exit(1)

    models = resolve_models(model_filter)
    if not models:
        print("no models matched", file=sys.stderr)
        sys.exit(1)

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    conn = db.connect(db_path)

    host = socket.gethostname()

    print(f"\n{len(env_labels)} env(s) x {len(settings_rows)} setting(s) x {len(models)} model(s) -> {db_path}")

    for env_label in env_labels:
        for row in settings_rows:
            label = row["label"]
            kernel = row["kernel"]
            settings = row.get("settings", {}) or {}
            num_threads = row.get("num_threads", 1)
            if num_threads in ("cpu_count", "all"):
                num_threads = os.cpu_count() or 1
            exclude = row.get("exclude", []) or []
            include = row.get("include", []) or []
            timeout_s = row.get("timeout", DEFAULT_TIMEOUT_S)
            memory_limit_gb = row.get("memory_limit_gb", DEFAULT_MEMORY_LIMIT_GB)
            matching_run_ids = db.find_matching_runs(
                conn,
                label=label,
                env_label=env_label,
                kernel=kernel,
                settings=settings,
                num_threads=num_threads,
            )
            if mode == "replace" and matching_run_ids:
                print(f"\n[{env_label} / {label}] deleting {len(matching_run_ids)} existing matching run(s)")
                for existing_run_id in matching_run_ids:
                    db.delete_run(conn, existing_run_id)
                conn.commit()
                matching_run_ids = []

            reused_run = False
            existing_model_ids: set[int] = set()
            ios_version = get_ios_version(env_label)
            if mode == "append" and matching_run_ids:
                run_id = matching_run_ids[0]
                reused_run = True
                existing_model_ids = db.run_model_ids(conn, run_id)
                print(f"\n[run #{run_id}] {label}  env={env_label}  kernel={kernel}  "
                      f"threads={num_threads}  ios={ios_version}  reuse=append-new-models")
            else:
                started = time.time_ns()
                run_id = db.insert_run(
                    conn,
                    label=label, env_label=env_label, kernel=kernel,
                    settings=settings, num_threads=num_threads,
                    ios_version=ios_version, host=host, started_at_ns=started,
                    exclude=exclude,
                )
                conn.commit()
                print(f"\n[run #{run_id}] {label}  env={env_label}  kernel={kernel}  "
                      f"threads={num_threads}  ios={ios_version}")

            todo = []
            for m in models:
                sha = bytes.fromhex(m["sha256"]) if m.get("sha256") else None
                model_id = db.upsert_model(
                    conn, m["file"], sha, m.get("size_bytes"), m.get("schema"),
                )
                if reused_run and model_id in existing_model_ids:
                    print(f"  {m['file']} (skip: already in run #{run_id})")
                    continue
                todo.append((m, model_id))
            conn.commit()

            # Probes run in parallel; the SQLite ingest stays on this thread.
            with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
                futures = [
                    pool.submit(_probe_model, run_id, env_label, kernel, num_threads, settings,
                                exclude, include, timeout_s, memory_limit_gb, m, model_id)
                    for m, model_id in todo
                ]
                for i, fut in enumerate(as_completed(futures), 1):
                    m, model_id, jsonl_out, exit_info = fut.result()
                    try:
                        summary = db.ingest_jsonl(conn, run_id, model_id, jsonl_out, exit_info)
                        ec = summary.get("element_count", "?")
                        tt = summary.get("total_time_ns", 0) or 0
                        print(f"  [{i}/{len(todo)}] {m['file']} ({(m.get('size_bytes') or 0) / 1024 / 1024:.1f} MB)"
                              f"  elements={ec}  total={tt/1e9:.2f}s  {exit_info['exit_kind']}")
                    except Exception as e:
                        print(f"  [{i}/{len(todo)}] {m['file']} ingest failed: {e}")

            processed_any = bool(todo)
            if reused_run and not processed_any:
                print("  no new models to run")
            else:
                db.finish_run(conn, run_id, time.time_ns())
                conn.commit()

    conn.close()
    print(f"\nDone. DB at {db_path}")
