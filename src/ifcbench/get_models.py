"""Model catalog import/download helpers."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

import yaml


REPO = Path(__file__).resolve().parent.parent.parent
MODELS_DIR = REPO / "models"
MANIFEST = REPO / "models.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def normalise_model_path(path: str) -> str | None:
    """Normalise a catalog/model path into a safe relative POSIX path."""
    candidate = path.replace("\\", "/")
    pure = PurePosixPath(candidate)
    parts = pure.parts
    if pure.is_absolute() or not parts:
        return None
    if any(part in ("", ".", "..") for part in parts):
        return None
    return PurePosixPath(*parts).as_posix()


def fetch_catalog(catalog_url: str) -> list[dict]:
    """Download catalog and normalise to entries shaped like models.json rows."""
    print(f"  catalog {catalog_url}")
    with urllib.request.urlopen(catalog_url) as r:
        ctype = r.headers.get("Content-Type", "")
        data = r.read()
    text = data.decode("utf-8")

    is_yaml = catalog_url.endswith((".yaml", ".yml")) or "yaml" in ctype
    parsed = yaml.safe_load(text) if is_yaml else json.loads(text)

    if isinstance(parsed, dict):
        parsed = parsed.get("models", []) or []
    if not isinstance(parsed, list):
        print(f"  ! unrecognised catalog shape: {type(parsed).__name__}",
              file=sys.stderr)
        return []

    seen: dict[str, str] = {}
    out: list[dict] = []
    for entry in parsed:
        path = entry.get("path") or entry.get("url") or entry.get("file")
        if not path:
            continue
        file = normalise_model_path(path)
        if not file:
            print(f"  ! invalid model path: {path!r} — skipping", file=sys.stderr)
            continue
        if file in seen:
            print(f"  ! duplicate model path: {file} from {path} (already had {seen[file]}) — skipping",
                  file=sys.stderr)
            continue
        seen[file] = path
        quoted = urllib.parse.quote(path, safe="/")
        out.append({
            "file": file,
            "source": urllib.parse.urljoin(catalog_url, quoted),
            "sha256": entry.get("sha256"),
            "size_bytes": entry.get("size_bytes"),
            "schema": entry.get("schema"),
            "tags": entry.get("tags", []) or [],
            "notes": entry.get("notes"),
        })
    return out


def load_manifest() -> dict:
    if not MANIFEST.exists():
        return {"models": []}
    data = json.loads(MANIFEST.read_text()) or {}
    if "models" not in data:
        data["models"] = []
    return data


def save_manifest(data: dict) -> None:
    data["models"].sort(key=lambda m: m["file"])
    MANIFEST.write_text(json.dumps(data, indent=2) + "\n")


def merge_catalog(catalog_models: list[dict]) -> int:
    """Add/update models.json entries from the catalog. Returns count changed."""
    manifest = load_manifest()
    by_file = {m["file"]: m for m in manifest["models"]}
    changed = 0

    for cm in catalog_models:
        f = cm.get("file")
        if not f:
            continue
        if f in by_file:
            existing = by_file[f]
            for key in ("sha256", "size_bytes", "schema", "source"):
                if cm.get(key) is not None:
                    existing[key] = cm[key]
            for key in ("tags", "notes"):
                if cm.get(key) and not existing.get(key):
                    existing[key] = cm[key]
            existing["visibility"] = "public"
        else:
            manifest["models"].append({
                "file": f,
                "sha256": cm.get("sha256"),
                "size_bytes": cm.get("size_bytes"),
                "schema": cm.get("schema"),
                "visibility": "public",
                "source": cm.get("source"),
                "tags": cm.get("tags", []) or [],
                "notes": cm.get("notes"),
            })
        changed += 1

    save_manifest(manifest)
    return changed


def _safe_url(url: str) -> str:
    """Re-quote URL path/query while preserving any existing percent-encoding."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((
        parts.scheme,
        parts.netloc,
        urllib.parse.quote(parts.path, safe="/%"),
        urllib.parse.quote(parts.query, safe="=&%"),
        parts.fragment,
    ))


def fetch_one(entry: dict) -> bool:
    dest = MODELS_DIR / entry["file"]
    expected = entry.get("sha256")
    url = entry.get("source")
    if not url:
        print(f"  skip  {entry['file']} (no source URL)")
        return True

    if dest.exists() and expected and sha256(dest) == expected:
        print(f"  ok    {entry['file']}")
        return True

    url = _safe_url(url)
    print(f"  fetch {entry['file']}  <- {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url) as r, tmp.open("wb") as f:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)

    if expected:
        actual = sha256(tmp)
        if actual != expected:
            print(f"    sha256 mismatch! expected {expected}, got {actual}",
                  file=sys.stderr)
            tmp.unlink(missing_ok=True)
            return False
    tmp.replace(dest)
    return True


def execute_get_models(catalog_url: str | None, index_only: bool) -> int:
    MODELS_DIR.mkdir(exist_ok=True)

    if catalog_url:
        catalog_models = fetch_catalog(catalog_url)
        n = merge_catalog(catalog_models)
        print(f"  merged {n} entries into models.json")
        if index_only:
            return 0

    if not MANIFEST.exists():
        print("no models.json — run scripts/index_models.py first", file=sys.stderr)
        return 1

    data = json.loads(MANIFEST.read_text()) or {}
    public = [m for m in data.get("models", [])
              if m.get("visibility") == "public" and m.get("source")]

    if not public:
        print("no public models declared (use --url to import some)")
        return 0

    failed = []
    for entry in public:
        if not fetch_one(entry):
            failed.append(entry["file"])

    if failed:
        print(f"\nFAILED: {failed}", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--catalog", help="URL to a remote catalog (JSON or YAML)")
    p.add_argument("--index-only", action="store_true",
                   help="Only update models.json from --catalog; don't download")
    args = p.parse_args(argv)
    return execute_get_models(args.catalog, args.index_only)


if __name__ == "__main__":
    raise SystemExit(main())
