"""Desktop-side settings (GNOME) and the scroll-speed service."""

from __future__ import annotations

import os
import subprocess

from gi.repository import Gio

MOUSE = "org.gnome.desktop.peripherals.mouse"
INTERFACE = "org.gnome.desktop.interface"
UNIT = "logi-mouse-scroll.service"


def open_settings(schema_id: str) -> tuple[Gio.Settings | None, set[str]]:
    """Gio.Settings for a schema plus its keys, or (None, empty) if it isn't installed."""
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(schema_id, True) if source else None
    if schema is None:
        return None, set()
    return Gio.Settings.new_full(schema, None, None), set(schema.list_keys())


def _systemctl(*args: str) -> str:
    try:
        result = subprocess.run(
            ["systemctl", "--user", *args], capture_output=True, text=True, timeout=3
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def service_state() -> str:
    """'active', 'inactive', 'failed', 'missing' or 'unknown'."""
    state = _systemctl("is-active", UNIT)
    if state in ("active", "activating", "reloading"):
        return "active"
    if _systemctl("show", "-p", "LoadState", "--value", UNIT) == "not-found":
        return "missing"
    return state or "unknown"


def start_service():
    try:
        subprocess.Popen(
            ["systemctl", "--user", "start", UNIT],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def uinput_writable() -> bool:
    return os.access("/dev/uinput", os.W_OK)
