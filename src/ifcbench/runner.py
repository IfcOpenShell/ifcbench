"""Outer driver. Reads settings.yaml, spawns probes, ingests JSONL into SQLite.

Each (env x setting x model) becomes one subprocess invocation of
`<env>/bin/python -m ifcbench.probe`. Probe is stdlib + ifcopenshell only;
we set PYTHONPATH=<repo>/src so it can import ifcbench.metrics.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import config, db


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


def run_probe(env_label: str, model_path: Path,
              kernel: str, num_threads: int, settings: dict,
              exclude: list[str], include: list[str],
              jsonl_out: Path) -> int:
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
    proc = subprocess.run(cmd, env=env)
    return proc.returncode


def execute_settings(settings_path: Path, envs_path: Path, db_path: Path,
                     setting_filter: list[str] | None,
                     env_filter: list[str] | None,
                     model_filter: str | None,
                     mode: str) -> None:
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
                )
                conn.commit()
                print(f"\n[run #{run_id}] {label}  env={env_label}  kernel={kernel}  "
                      f"threads={num_threads}  ios={ios_version}")

            processed_any = False

            for m in models:
                model_path = MODELS_DIR / m["file"]
                sha = bytes.fromhex(m["sha256"]) if m.get("sha256") else None
                model_id = db.upsert_model(
                    conn, m["file"], sha, m.get("size_bytes"), m.get("schema"),
                )
                conn.commit()

                if reused_run and model_id in existing_model_ids:
                    print(f"  {m['file']} (skip: already in run #{run_id})")
                    continue

                processed_any = True

                stem = f"run{run_id:04d}__{m['file'].replace('/', '_')}.jsonl"
                jsonl_out = RAW_DIR / stem

                print(f"  {m['file']} ({(m.get('size_bytes') or 0) / 1024 / 1024:.1f} MB)")
                rc = run_probe(
                    env_label, model_path, kernel, num_threads,
                    settings, exclude, include, jsonl_out,
                )
                if rc not in (0, 2, 3):
                    print(f"    probe exited {rc} (unexpected)")

                try:
                    summary = db.ingest_jsonl(conn, run_id, model_id, jsonl_out)
                    ec = summary.get("element_count", "?")
                    tt = summary.get("total_time_ns", 0) or 0
                    print(f"    elements={ec}  total={tt/1e9:.2f}s")
                except Exception as e:
                    print(f"    ingest failed: {e}")

            if reused_run and not processed_any:
                print("  no new models to run")
            else:
                db.finish_run(conn, run_id, time.time_ns())
                conn.commit()

    conn.close()
    print(f"\nDone. DB at {db_path}")
