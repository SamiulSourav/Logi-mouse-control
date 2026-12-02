"""Settings shared between the window and the scroll-speed service."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP = "logi-mouse-control"
MIN_SCROLL, MAX_SCROLL = 0.1, 10.0

DEFAULTS = {"scroll": {"enabled": False, "multiplier": 1.0}}


def config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP / "config.json"


def status_file() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return Path(base) / f"{APP}-scroll.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load() -> dict:
    data = _read_json(config_file())
    scroll = dict(DEFAULTS["scroll"])
    if isinstance(data.get("scroll"), dict):
        scroll.update(data["scroll"])
    try:
        multiplier = float(scroll["multiplier"])
    except (TypeError, ValueError):
        multiplier = 1.0
    return {
        "scroll": {
            "enabled": bool(scroll["enabled"]),
            "multiplier": min(MAX_SCROLL, max(MIN_SCROLL, multiplier)),
        }
    }


def save(cfg: dict):
    _write_json(config_file(), cfg)


def mtime() -> int | None:
    try:
        return config_file().stat().st_mtime_ns
    except OSError:
        return None


def write_status(status: dict):
    try:
        _write_json(status_file(), status)
    except OSError:
        pass


def read_status() -> dict:
    return _read_json(status_file())
