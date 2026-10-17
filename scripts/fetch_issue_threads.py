# This file was generated with the assistance of an AI coding tool.
"""Cache the full thread (body + comments) of every GitHub issue referenced by a
file name in the IfcOpenShell/files corpus, read-only via `gh api`.

    python3 scripts/fetch_issue_threads.py --issues results/issues.json --out results/issue_threads.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = "IfcOpenShell/IfcOpenShell"


def gh_json(path: str):
    out = subprocess.run(["gh", "api", "--paginate", path], capture_output=True, text=True, check=True).stdout
    # --paginate concatenates JSON arrays; wrap them back into one list.
    chunks = out.replace("][", ",")
    return json.loads(chunks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--issues", default="results/issues.json")
    ap.add_argument("--out", default="results/issue_threads.json")
    args = ap.parse_args()
    numbers = sorted(int(k) for k in json.load(open(args.issues)))
    out_path = Path(args.out)
    threads = json.load(open(out_path)) if out_path.exists() else {}
    for i, n in enumerate(numbers, 1):
        if str(n) in threads:
            continue
        issue = gh_json(f"repos/{REPO}/issues/{n}")
        comments = gh_json(f"repos/{REPO}/issues/{n}/comments")
        threads[str(n)] = {
            "number": n, "title": issue.get("title"), "state": issue.get("state"),
            "user": (issue.get("user") or {}).get("login"), "created_at": issue.get("created_at"),
            "closed_at": issue.get("closed_at"), "labels": [l["name"] for l in issue.get("labels") or []],
            "body": issue.get("body") or "",
            "comments": [{"user": (c.get("user") or {}).get("login"), "created_at": c.get("created_at"),
                          "body": c.get("body") or ""} for c in comments],
        }
        print(f"[{i}/{len(numbers)}] #{n} {len(comments)} comment(s)", file=sys.stderr)
        out_path.write_text(json.dumps(threads, indent=1, sort_keys=True))
    print(f"{len(threads)} thread(s) in {out_path}")


if __name__ == "__main__":
    main()
