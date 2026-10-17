# This file was generated with the assistance of an AI coding tool.
"""Collect evidence of whether an IFC file is valid input: the kernel's coded
log messages (detailed logging, JSON format) from parsing and converting the
file, and the Python validator's schema + EXPRESS-rule statements.

Runs inside an env venv:

    envs/<label>/bin/python -m ifcbench.evidence_worker --model foo.ifc --out foo.json

Detailed logging writes to the C++ std::cout, so stdout is redirected to a
temporary file around the conversion and parsed back. Debug-level lines are
dropped; everything else is kept (capped) with per-code counts.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time

MAX_LOG_MESSAGES = 400
MAX_VALIDATE_STATEMENTS = 400
RULE_RE = re.compile(r"\b(Ifc[A-Za-z0-9]+\.WR\d+|Ifc[A-Za-z0-9]+\.[A-Za-z0-9]+|WR\d+)\b")


def _instance_str(x) -> str | None:
    if x is None:
        return None
    try:
        return f"#{x.id()}={x.is_a()}"
    except Exception:
        return str(x)[:120]


def run_validate(path: str) -> dict:
    import ifcopenshell
    import ifcopenshell.validate as v

    t0 = time.time()
    out = {"ok": False, "error": None, "n": 0, "by_level": {}, "statements": [], "wall_s": None}
    try:
        f = ifcopenshell.open(path)
        logger = v.json_logger()
        v.validate(f, logger, express_rules=True)
        statements = []
        for st in logger.statements:
            msg = str(st.get("message") or "")
            rule = RULE_RE.search(msg)
            statements.append({
                "level": st.get("level"), "message": msg[:300], "rule": rule.group(0) if rule else None,
                "type": st.get("type"), "attribute": st.get("attribute"),
                "instance": _instance_str(st.get("instance")),
            })
        by_level = {}
        for st in statements:
            by_level[st["level"]] = by_level.get(st["level"], 0) + 1
        out.update(ok=True, n=len(statements), by_level=by_level, statements=statements[:MAX_VALIDATE_STATEMENTS])
        del f
    except Exception as e:  # validator itself failing is evidence too
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    out["wall_s"] = round(time.time() - t0, 2)
    return out


def parse_log_file(path: str) -> dict:
    """Aggregate the JSON lines detailed logging wrote; usable on a partial
    file left behind by a worker that timed out or crashed."""
    out = {"n": 0, "by_code": {}, "codes": {}, "messages": []}
    by_code, codes, messages = out["by_code"], out["codes"], out["messages"]
    with open(path, errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            level = str(d.get("level", "")).lower()
            if level in ("debug", "perf"):
                continue
            code = d.get("code") or ""
            out["n"] += 1
            by_code[code] = by_code.get(code, 0) + 1
            codes.setdefault(code, {"level": level, "message": str(d.get("message", ""))[:200]})
            if len(messages) < MAX_LOG_MESSAGES:
                messages.append({"level": level, "code": code, "message": str(d.get("message", ""))[:300],
                                 "product": str(d.get("product", ""))[:80] or None,
                                 "instance": str(d.get("instance", ""))[:80] or None})
    return out


def run_geometry_log(path: str, log_file: str | None = None) -> dict:
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.ifcopenshell_wrapper as w

    t0 = time.time()
    out = {"ok": False, "error": None, "elements": 0, "n": 0, "by_code": {}, "codes": {}, "messages": [], "wall_s": None}
    tmp = open(log_file, "w+") if log_file else tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False)
    saved = os.dup(1)
    sys.stdout.flush()
    os.dup2(tmp.fileno(), 1)
    try:
        w.turn_on_detailed_logging()
        w.set_log_format_json()
        try:
            f = ifcopenshell.open(path)
            settings = ifcopenshell.geom.settings()
            it = ifcopenshell.geom.iterator(settings, f, 1)
            n = 0
            if it.initialize():
                while True:
                    n += 1
                    if not it.next():
                        break
            out["elements"] = n
            out["ok"] = True
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            w.turn_off_detailed_logging()
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)
    tmp.close()
    out.update(parse_log_file(tmp.name), wall_s=round(time.time() - t0, 2))
    if not log_file:
        os.unlink(tmp.name)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--stage", choices=["all", "validate", "log"], default="all")
    ap.add_argument("--log-file", default=None, help="keep the raw detailed log here (survives a timeout)")
    args = ap.parse_args()
    result = {"model": args.model}
    if args.stage in ("all", "log"):
        result["log"] = run_geometry_log(args.model, args.log_file)
    if args.stage in ("all", "validate"):
        result["validate"] = run_validate(args.model)
    with open(args.out, "w") as fh:
        json.dump(result, fh)
    print(json.dumps({k: (v.get("n"), v.get("error")) for k, v in result.items() if isinstance(v, dict)}))


if __name__ == "__main__":
    sys.exit(main())
