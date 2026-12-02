"""`logi-mouse-control --info`: plain-text report for troubleshooting."""

from __future__ import annotations

import os

from . import config, hidpp


def _battery(b: hidpp.Battery | None) -> str:
    if b is None:
        return "not reported"
    figure = f"{b.percent}%" if b.percent is not None else (b.level or "unknown")
    extra = [b.status.lower()]
    if b.voltage_mv:
        extra.append(f"{b.voltage_mv / 1000:.2f} V")
    if b.estimated:
        extra.append("estimated")
    if b.stale:
        extra.append("last known")
    return f"{figure} ({', '.join(extra)}), from {b.source}"


def print_info() -> int:
    endpoints = hidpp.discover()
    if not endpoints:
        print("No Logitech receiver or HID++ device found.")
    shown = 0
    for ep in endpoints:
        st = hidpp.probe(ep)
        if ep.guessed and not st.online:
            continue
        shown += 1
        print(st.name)
        print(f"  Connection:   {ep.connection} ({ep.devnode}, index 0x{ep.index:02X})")
        if not st.access:
            print(f"  Access:       no permission on {ep.devnode}; run install.sh and replug the receiver")
        elif st.error:
            print(f"  Error:        {st.error}")
        elif not st.online:
            print("  Status:       asleep or off (move the mouse and run again)")
        else:
            print(f"  Status:       awake, HID++ {st.protocol}" + (f", {st.kind.lower()}" if st.kind else ""))
        print(f"  Battery:      {_battery(st.battery)}")
        if st.dpi:
            print(f"  DPI:          {st.dpi.current} (choices: {', '.join(map(str, st.dpi.choices[:30]))}"
                  + (" …" if len(st.dpi.choices) > 30 else "") + ")")
        elif st.online:
            print("  DPI:          not adjustable")
        if st.report_rate:
            rates = ", ".join(f"{round(1000 / ms)} Hz" for ms in st.report_rate.choices_ms)
            print(f"  Polling rate: {round(1000 / st.report_rate.current_ms)} Hz (choices: {rates})")
        if st.firmware:
            print(f"  Firmware:     {st.firmware}")
        if st.features:
            print("  Features:")
            for fid, flags in st.features:
                tag = " (internal)" if flags & 0xE0 else ""
                print(f"    0x{fid:04X}  {hidpp.feature_label(fid)}{tag}")
        print()
    if endpoints and not shown:
        print("Found a receiver, but no device answered. Move the mouse to wake it and run again.")

    status = config.read_status()
    cfg = config.load()["scroll"]
    print(f"Scroll speed: {'on' if cfg['enabled'] else 'off'}, {cfg['multiplier']:g}×")
    if status:
        devices = ", ".join(status.get("devices", [])) or "none"
        print(f"  Service:      {'running' if status.get('running') else 'stopped'}, applied to: {devices}")
        if status.get("error"):
            print(f"  Problem:      {status['error']}")
    print(f"  /dev/uinput:  {'writable' if os.access('/dev/uinput', os.W_OK) else 'no access'}")
    return 0
