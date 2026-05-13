"""Materialise IfcOpenShell envs declared in envs.yaml."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import yaml


REPO = Path(__file__).resolve().parents[2]
ENVS_DIR = REPO / "envs"
ENVS_YAML = REPO / "envs.yaml"


def venv_python(env_dir: Path) -> Path:
    return env_dir / "bin" / "python"


def find_site_packages(env_dir: Path) -> Path:
    matches = list((env_dir / "lib").glob("python*/site-packages"))
    if not matches:
        raise RuntimeError(f"No site-packages under {env_dir}")
    return matches[0]


def create_venv(env_dir: Path, python: str) -> None:
    if env_dir.exists():
        return
    print(f"  creating venv with {python}")
    subprocess.run([python, "-m", "venv", str(env_dir)], check=True)
    subprocess.run(
        [str(venv_python(env_dir)), "-m", "pip", "install", "--upgrade", "pip"],
        check=True,
    )


def _looks_like_zip_spec(spec: str) -> bool:
    parsed = urllib.parse.urlparse(spec)
    if parsed.scheme in ("http", "https"):
        return parsed.path.endswith(".zip")
    return spec.endswith(".zip")


def _download_or_resolve(spec: str) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    parsed = urllib.parse.urlparse(spec)
    if parsed.scheme in ("http", "https"):
        tmpdir = tempfile.TemporaryDirectory(prefix="ifcbench-zip-")
        zip_path = Path(tmpdir.name) / "bundle.zip"
        print(f"  downloading zip bundle: {spec}")
        with urllib.request.urlopen(spec) as response, open(zip_path, "wb") as handle:
            shutil.copyfileobj(response, handle)
        return zip_path, tmpdir
    return (REPO / spec).resolve(), None


def install_zip_bundle(env_dir: Path, spec: str) -> None:
    site_packages = find_site_packages(env_dir)
    zip_path, tmpdir = _download_or_resolve(spec)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if not any(name.startswith("ifcopenshell/") for name in names):
                raise RuntimeError(
                    f"{spec} is a zip file but does not contain an ifcopenshell/ package tree"
                )

            top_levels = {
                name.split("/", 1)[0]
                for name in names
                if name and not name.startswith("/")
            }
            for top in sorted(top_levels):
                target = site_packages / top
                if target.exists():
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()

            print(f"  unzip install: {spec}")
            zf.extractall(site_packages)
    finally:
        if tmpdir is not None:
            tmpdir.cleanup()


def pip_install(env_dir: Path, specs: list[str]) -> None:
    for spec in specs:
        if _looks_like_zip_spec(spec):
            install_zip_bundle(env_dir, spec)
            continue
        print(f"  pip install: {spec}")
        subprocess.run(
            [str(venv_python(env_dir)), "-m", "pip", "install", spec],
            check=True,
            cwd=REPO,
        )


def write_pth(env_dir: Path, paths: list[str]) -> None:
    pth_file = find_site_packages(env_dir) / "_ifcbench_paths.pth"
    if not paths:
        if pth_file.exists():
            pth_file.unlink()
        return
    print(f"  writing .pth with {len(paths)} entries")
    pth_file.write_text("\n".join(paths) + "\n")


def sanity_check(env_dir: Path) -> str | None:
    py = str(venv_python(env_dir))
    try:
        out = subprocess.run(
            [py, "-c", "import ifcopenshell; print(ifcopenshell.version)"],
            check=True,
            capture_output=True,
            text=True,
        )
        return out.stdout.strip()
    except subprocess.CalledProcessError as e:
        print(f"  ! import failed: {e.stderr}")
        return None


def build_env(spec: dict, clean: bool) -> bool:
    label = spec["label"]
    python = spec.get("python", "python3")
    install = spec.get("install", {}) or {}
    pip_specs = install.get("pip", []) or []
    paths = install.get("paths", []) or []

    env_dir = ENVS_DIR / label
    print(f"\n[{label}]")

    if clean and env_dir.exists():
        print(f"  removing {env_dir}")
        shutil.rmtree(env_dir)

    create_venv(env_dir, python)
    pip_install(env_dir, pip_specs)
    write_pth(env_dir, paths)

    version = sanity_check(env_dir)
    if version is None:
        return False
    print(f"  ok — ifcopenshell.version = {version}")
    return True


def execute_setup_envs(labels: list[str] | None = None, clean: bool = False) -> int:
    labels = labels or []
    if not ENVS_YAML.exists():
        print(f"missing {ENVS_YAML}", file=sys.stderr)
        return 1

    config = yaml.safe_load(ENVS_YAML.read_text()) or {}
    envs = config.get("envs", []) or []
    if labels:
        envs = [e for e in envs if e["label"] in labels]
        missing = set(labels) - {e["label"] for e in envs}
        if missing:
            print(f"unknown labels: {missing}", file=sys.stderr)
            return 1

    if not envs:
        print("no envs declared in envs.yaml")
        return 0

    ENVS_DIR.mkdir(parents=True, exist_ok=True)
    failures = []
    for spec in envs:
        ok = build_env(spec, clean=clean)
        if not ok:
            failures.append(spec["label"])

    print()
    if failures:
        print(f"FAILED: {failures}", file=sys.stderr)
        return 1
    print(f"All {len(envs)} env(s) ready.")
    return 0
