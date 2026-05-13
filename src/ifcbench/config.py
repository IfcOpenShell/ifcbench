"""Config loaders for envs.yaml, models.json, and settings.yaml."""

from __future__ import annotations

import json
from pathlib import Path

import yaml


def load_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(path)
    return yaml.safe_load(path.read_text()) or {}


def load_envs(path: Path) -> dict[str, dict]:
    """label -> spec dict"""
    data = load_yaml(path)
    return {e["label"]: e for e in data.get("envs", []) or []}


def load_models(path: Path) -> dict[str, dict]:
    """file -> manifest entry"""
    if not path.exists():
        raise FileNotFoundError(path)
    data = json.loads(path.read_text()) or {}
    return {m["file"]: m for m in data.get("models", []) or []}


def load_settings(path: Path) -> list[dict]:
    data = load_yaml(path)
    return data.get("settings", []) or []
