#!/usr/bin/env python3
# This file was generated with the assistance of an AI coding tool.
"""Cache the GitHub state of the IfcOpenShell issues that the test-corpus
file names refer to (``726--reinforcingBar--segfault--5.ifc`` -> #726).

Read-only: uses ``gh api`` to fetch each issue once and writes
results/issues.json, which ``ifcbench report`` links from.

Usage:
    python scripts/fetch_issue_states.py [--model-prefix ifcopenshell-files/]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "models.json"
OUT = REPO / "results" / "issues.json"
GITHUB_REPO = "IfcOpenShell/IfcOpenShell"
ISSUE_RE = re.compile(r"^(\d{3,5})(?:[-_.]|$)")


def issue_number(file: str) -> int | None:
    m = ISSUE_RE.match(Path(file).name)
    return int(m.group(1)) if m else None


def fetch(number: int) -> dict:
    proc = subprocess.run(
        ["gh", "api", f"repos/{GITHUB_REPO}/issues/{number}"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return {"number": number, "error": proc.stderr.strip()[:200]}
    data = json.loads(proc.stdout)
    return {
        "number": number,
        "url": data.get("html_url"),
        "title": data.get("title"),
        "state": data.get("state"),
        "closed_at": data.get("closed_at"),
        "updated_at": data.get("updated_at"),
        "is_pull_request": "pull_request" in data,
        "labels": [lab["name"] for lab in data.get("labels", [])],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model-prefix", default="ifcopenshell-files/")
    args = p.parse_args()

    manifest = json.loads(MANIFEST.read_text())
    numbers = sorted({n for m in manifest["models"]
                      if m["file"].startswith(args.model_prefix)
                      for n in [issue_number(m["file"][len(args.model_prefix):])] if n})
    cache = json.loads(OUT.read_text()) if OUT.exists() else {}
    for i, n in enumerate(numbers, 1):
        if str(n) in cache and "error" not in cache[str(n)]:
            continue
        cache[str(n)] = fetch(n)
        print(f"  [{i}/{len(numbers)}] #{n} {cache[str(n)].get('state', cache[str(n)].get('error'))}", flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(cache, indent=2, sort_keys=True) + "\n")
    print(f"wrote {OUT} ({len(cache)} issues)")


if __name__ == "__main__":
    sys.exit(main())
