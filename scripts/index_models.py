#!/usr/bin/env python3
"""Scan models/ and update models.json manifest.

For each .ifc (or .ifc_, the IfcOpenShell/files timeout-prone suffix) file:
  - compute sha256
  - read schema header (IFC2X3 / IFC4 / IFC4X3 / ...)
  - record size

Existing manifest entries are preserved (visibility, tags, source, notes)
and only the auto-derived fields (sha256, size_bytes, schema) are refreshed.
New files are added with visibility=private by default.

Usage:
    python scripts/index_models.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MODELS_DIR = REPO / "models"
MANIFEST = REPO / "models.json"

SCHEMA_RE = re.compile(rb"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.I)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_schema(path: Path) -> str | None:
    """Read up to ~32KB of the IFC header looking for FILE_SCHEMA."""
    with path.open("rb") as f:
        head = f.read(32 * 1024)
    m = SCHEMA_RE.search(head)
    return m.group(1).decode("ascii", errors="replace") if m else None


def load_manifest() -> dict:
    if not MANIFEST.exists():
        return {"models": []}
    data = json.loads(MANIFEST.read_text()) or {}
    if "models" not in data:
        data["models"] = []
    return data


def save_manifest(data: dict) -> None:
    MANIFEST.write_text(json.dumps(data, indent=2) + "\n")


def main():
    if not MODELS_DIR.exists():
        print(f"missing {MODELS_DIR}", file=sys.stderr)
        sys.exit(1)

    files = sorted(
        Path(root) / name
        for root, _dirs, names in os.walk(MODELS_DIR, followlinks=True)
        for name in names
        if name.lower().endswith((".ifc", ".ifc_"))
    )
    if not files:
        print("no .ifc files in models/")
        sys.exit(0)

    manifest = load_manifest()
    by_file = {m["file"]: m for m in manifest["models"]}

    for path in files:
        name = path.relative_to(MODELS_DIR).as_posix()
        size = path.stat().st_size
        print(f"  {name} ({size / 1024 / 1024:.1f} MB)", flush=True)
        digest = sha256(path)
        schema = detect_schema(path)

        existing = by_file.get(name)
        if existing:
            existing["sha256"] = digest
            existing["size_bytes"] = size
            existing["schema"] = schema
        else:
            entry = {
                "file": name,
                "sha256": digest,
                "size_bytes": size,
                "schema": schema,
                "visibility": "private",   # default safe
                "tags": [],
            }
            manifest["models"].append(entry)
            by_file[name] = entry

    on_disk = {p.relative_to(MODELS_DIR).as_posix() for p in files}
    missing = [m["file"] for m in manifest["models"] if m["file"] not in on_disk]
    if missing:
        print("\n  ! manifest entries with no file on disk:")
        for f in missing:
            print(f"    - {f}")

    manifest["models"].sort(key=lambda m: m["file"])
    save_manifest(manifest)
    print(f"\nWrote {MANIFEST} ({len(manifest['models'])} entries)")


if __name__ == "__main__":
    main()
