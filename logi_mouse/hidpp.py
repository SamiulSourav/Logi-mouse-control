"""Talk to Logitech mice with HID++ 2.0 over Linux hidraw.

Covers what this app needs: finding devices behind a Unifying, Bolt, Nano
or Lightspeed receiver (or plugged in directly over USB or Bluetooth),
feature lookup, name, firmware, battery, adjustable DPI and polling rate.

Every Logitech device implements its own subset of HID++ features, so
every query here is allowed to fail and callers treat a failure as
"this mouse doesn't do that".
"""

from __future__ import annotations

import glob
import os
import random
import re
import select
import struct
import threading
import time
from dataclasses import dataclass, field

SYSFS = "/sys"
DEVFS = "/dev"

LOGITECH = 0x046D
BUS_USB = 0x0003
BUS_BLUETOOTH = 0x0005

REPORT_SHORT = 0x10  # 7 bytes
REPORT_LONG = 0x11  # 20 bytes
DIRECT = 0xFF  # device index for devices that aren't behind a receiver


class F:
    """HID++ 2.0 feature ids this app uses."""

    ROOT = 0x0000
    FEATURE_SET = 0x0001
    FIRMWARE = 0x0003
    NAME = 0x0005
    BATTERY_STATUS = 0x1000
    BATTERY_VOLTAGE = 0x1001
    UNIFIED_BATTERY = 0x1004
    ADJUSTABLE_DPI = 0x2201
    EXTENDED_DPI = 0x2202
    REPORT_RATE = 0x8060


FEATURE_NAMES = {
    0x0000: "Root",
    0x0001: "Feature set",
    0x0002: "Feature info",
    0x0003: "Firmware info",
    0x0004: "Unit ID",
    0x0005: "Device name",
    0x0006: "Device groups",
    0x0007: "Friendly name",
    0x0008: "Keep alive",
    0x0020: "Configuration change",
    0x0021: "Unique random ID",
    0x0080: "Wireless signal strength",
    0x00C0: "Firmware update (legacy)",
    0x00C1: "Firmware update",
    0x00C2: "Firmware update (signed)",
    0x00D0: "Firmware update (DFU)",
    0x1000: "Battery level",
    0x1001: "Battery voltage",
    0x1004: "Battery (unified)",
    0x1814: "Change host",
    0x1815: "Host info",
    0x1981: "Backlight",
    0x1B00: "Button remapping",
    0x1B04: "Button remapping v4",
    0x1D4B: "Wireless status",
    0x2001: "Left/right swap",
    0x2005: "Button swap cancel",
    0x2006: "Pointer axis orientation",
    0x2100: "Vertical scrolling",
    0x2110: "SmartShift",
    0x2111: "SmartShift (enhanced)",
    0x2120: "High-resolution scrolling",
    0x2121: "High-resolution wheel",
    0x2130: "Low-resolution wheel",
    0x2150: "Thumb wheel",
    0x2200: "Mouse pointer",
    0x2201: "Adjustable DPI",
    0x2202: "Adjustable DPI (extended)",
    0x2205: "Pointer speed",
    0x2230: "Angle snapping",
    0x2240: "Surface tuning",
    0x2250: "Movement statistics",
    0x2251: "Wheel statistics",
    0x2400: "Hybrid tracking",
    0x40A0: "Fn inversion",
    0x4100: "Encryption",
    0x8060: "Polling rate",
    0x8061: "Polling rate (extended)",
    0x8070: "RGB lighting",
    0x8100: "Onboard profiles",
    0x8110: "Button spy",
}

DEVICE_KINDS = {
    0: "Keyboard",
    1: "Remote control",
    2: "Numpad",
    3: "Mouse",
    4: "Touchpad",
    5: "Trackball",
    6: "Presenter",
    7: "Receiver",
}
POINTER_KINDS = {"Mouse", "Touchpad", "Trackball"}

RECEIVERS = {
    0xC52B: "Unifying receiver",
    0xC532: "Unifying receiver",
    0xC548: "Bolt receiver",
    0xC52F: "Nano receiver",
    0xC534: "Nano receiver",
    0xC539: "Lightspeed receiver",
    0xC53A: "Lightspeed receiver",
    0xC53F: "Lightspeed receiver",
    0xC547: "Lightspeed receiver",
}

HIDPP2_ERRORS = {
    1: "unknown error",
    2: "invalid argument",
    3: "value out of range",
    4: "hardware error",
    5: "internal error",
    6: "invalid feature index",
    7: "invalid function",
    8: "device busy",
    9: "not supported",
}
HIDPP1_ERRORS = {
    1: "invalid sub-id",
    2: "invalid address",
    3: "invalid value",
    4: "connection failed",
    5: "too many devices",
    6: "already exists",
    7: "busy",
    8: "unknown device",
    9: "device unreachable",
    10: "request unavailable",
    11: "invalid parameter",
    12: "wrong PIN",
}


class HidppError(Exception):
    def __init__(self, code: int, v1: bool = False):
        self.code = code
        self.v1 = v1
        names = HIDPP1_ERRORS if v1 else HIDPP2_ERRORS
        super().__init__(names.get(code, f"error 0x{code:02x}"))


class NoReply(Exception):
    pass


class Unsupported(Exception):
    pass


# --------------------------------------------------------------------------
# Transport


class Channel:
    """An open hidraw node that speaks HID++."""

    def __init__(self, devnode: str, short_ok: bool = True, long_ok: bool = True, fd: int | None = None):
        self.devnode = devnode
        self.short_ok = short_ok
        self.long_ok = long_ok or not short_ok
        if fd is None:
            fd = os.open(devnode, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        self.fd = fd
        self._lock = threading.Lock()
        self._swid = 0x0A

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _next_swid(self) -> int:
        # Software ids 0x0A-0x0F; the kernel driver uses 0x01, so replies
        # meant for it never match ours.
        self._swid = 0x0A + ((self._swid - 0x0A + 1) % 6)
        return self._swid

    def _drain(self):
        while select.select([self.fd], [], [], 0)[0]:
            try:
                os.read(self.fd, 64)
            except BlockingIOError:
                return

    def request(self, index: int, sub_id: int, function: int, params: bytes = b"", timeout: float = 1.0) -> bytes:
        params = bytes(params)
        with self._lock:
            fn = ((function & 0x0F) << 4) | self._next_swid()
            if len(params) <= 3 and self.short_ok:
                packet = bytes((REPORT_SHORT, index, sub_id, fn)) + params.ljust(3, b"\x00")
            else:
                packet = bytes((REPORT_LONG, index, sub_id, fn)) + params[:16].ljust(16, b"\x00")
            self._drain()
            os.write(self.fd, packet)

            # Directly connected devices may answer with index 0x00 or 0xFF.
            accept = {DIRECT, 0x00} if index == DIRECT else {index}
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NoReply(f"no reply from device {index}")
                if not select.select([self.fd], [], [], remaining)[0]:
                    continue
                try:
                    data = os.read(self.fd, 64)
                except BlockingIOError:
                    continue
                if len(data) < 5 or data[0] not in (REPORT_SHORT, REPORT_LONG) or data[1] not in accept:
                    continue
                if data[2] in (0x8F, 0xFF) and data[3] == sub_id and data[4] == fn:
                    raise HidppError(data[5] if len(data) > 5 else 0, v1=data[2] == 0x8F)
                if data[2] == sub_id and data[3] == fn:
                    return bytes(data[4:])


# --------------------------------------------------------------------------
# Data passed to the UI


@dataclass
class Battery:
    percent: int | None
    level: str | None  # Full, Good, Low, Critical
    status: str
    voltage_mv: int | None = None
    estimated: bool = False
    source: str = ""
    stale: bool = False


@dataclass
class DpiInfo:
    current: int
    default: int | None
    choices: list[int]


@dataclass
class ReportRate:
    current_ms: int
    choices_ms: list[int]


@dataclass
class Endpoint:
    """Where a device can be reached."""

    devnode: str
    index: int
    short_ok: bool
    long_ok: bool
    connection: str
    kernel_name: str = ""
    hid_path: str | None = None  # sysfs dir of the device's own HID node
    product_id: int | None = None
    pointer: bool | None = None  # from sysfs; None means unknown
    guessed: bool = False  # receiver slot found by scanning, not by the kernel


@dataclass
class MouseState:
    endpoint: Endpoint
    name: str
    online: bool = False
    access: bool = True
    protocol: str | None = None
    kind: str | None = None
    firmware: str | None = None
    battery: Battery | None = None
    dpi: DpiInfo | None = None
    dpi_adjustable: bool = False
    report_rate: ReportRate | None = None
    features: list[tuple[int, int]] = field(default_factory=list)
    error: str | None = None

    @property
    def is_pointer(self) -> bool:
        if self.kind is not None:
            return self.kind in POINTER_KINDS
        return self.endpoint.pointer is not False

    @property
    def key(self) -> tuple[str, str]:
        return (self.name, self.endpoint.connection)


# --------------------------------------------------------------------------
# Device


class Device:
    def __init__(self, channel: Channel, index: int):
        self.ch = channel
        self.index = index
        self._index_of: dict[int, int | None] = {F.ROOT: 0}

    def ping(self, timeout: float = 1.0) -> tuple[int, int] | None:
        """Return the HID++ protocol version, or None if the device doesn't answer."""
        mark = random.randrange(1, 256)
        try:
            reply = self.ch.request(self.index, 0x00, 0x1, bytes((0, 0, mark)), timeout)
        except HidppError as err:
            if err.v1 and err.code == 0x01:  # HID++ 1.0 device: ping is an unknown sub-id
                return (1, 0)
            return None
        except NoReply:
            return None
        return (reply[0], reply[1])

    def feature_index(self, fid: int) -> int | None:
        if fid not in self._index_of:
            reply = self.ch.request(self.index, 0x00, 0x0, struct.pack(">H", fid))
            self._index_of[fid] = reply[0] or None
        return self._index_of[fid]

    def has(self, fid: int) -> bool:
        try:
            return self.feature_index(fid) is not None
        except (HidppError, NoReply):
            return False

    def call(self, fid: int, function: int, params: bytes = b"", timeout: float = 1.0) -> bytes:
        idx = self.feature_index(fid)
        if idx is None:
            raise Unsupported(f"feature 0x{fid:04x}")
        reply = self.ch.request(self.index, idx, function, params, timeout)
        return reply.ljust(16, b"\x00")

    def features(self) -> list[tuple[int, int]]:
        count = self.call(F.FEATURE_SET, 0)[0]
        found = []
        for i in range(1, count + 1):
            r = self.call(F.FEATURE_SET, 1, bytes((i,)))
            fid = (r[0] << 8) | r[1]
            self._index_of.setdefault(fid, i)
            found.append((fid, r[2]))
        return found

    def name(self) -> str:
        length = self.call(F.NAME, 0)[0]
        raw = b""
        while len(raw) < length:
            chunk = self.ch.request(self.index, self.feature_index(F.NAME), 1, bytes((len(raw),)))
            chunk = chunk[: length - len(raw)]
            if not chunk:
                break
            raw += chunk
        return raw.rstrip(b"\x00").decode("utf-8", "replace").strip()

    def kind(self) -> str | None:
        return DEVICE_KINDS.get(self.call(F.NAME, 2)[0])

    def firmware(self) -> str | None:
        count = self.call(F.FIRMWARE, 0)[0]
        for i in range(count):
            r = self.call(F.FIRMWARE, 1, bytes((i,)))
            if r[0] & 0x0F == 0:  # main application firmware
                prefix = r[1:4].decode("ascii", "replace").strip("\x00 ")
                build = (r[6] << 8) | r[7]
                return f"{prefix} {r[4]:02X}.{r[5]:02X}.B{build:04X}".strip()
        return None

    def battery(self) -> Battery | None:
        if self.has(F.UNIFIED_BATTERY):
            caps = self.call(F.UNIFIED_BATTERY, 0)
            r = self.call(F.UNIFIED_BATTERY, 1)
            bits = r[1]
            level = (
                "Full" if bits & 0x08 else
                "Good" if bits & 0x04 else
                "Low" if bits & 0x02 else
                "Critical" if bits & 0x01 else None
            )
            status = {0: "Discharging", 1: "Charging", 2: "Charging slowly", 3: "Full", 4: "Charging error"}
            return Battery(
                percent=r[0] if caps[1] & 0x02 else None,
                level=level,
                status=status.get(r[2], "Unknown"),
                source="the mouse (HID++ unified battery)",
            )
        if self.has(F.BATTERY_STATUS):
            r = self.call(F.BATTERY_STATUS, 0)
            status = {
                0: "Discharging", 1: "Charging", 2: "Almost full", 3: "Full",
                4: "Charging slowly", 5: "Wrong battery type", 6: "Too hot to charge",
            }
            return Battery(
                percent=r[0] or None,
                level=None,
                status=status.get(r[2], "Unknown"),
                source="the mouse (HID++ battery level)",
            )
        if self.has(F.BATTERY_VOLTAGE):
            r = self.call(F.BATTERY_VOLTAGE, 0)
            mv = (r[0] << 8) | r[1]
            flags = r[2]
            status = "Discharging"
            if flags & 0x80:
                status = {0: "Charging", 1: "Full", 2: "Not charging", 7: "Charging error"}.get(flags & 0x07, "Charging")
            return Battery(
                percent=estimate_percent(mv),
                level="Critical" if flags & 0x20 else None,
                status=status,
                voltage_mv=mv,
                estimated=True,
                source="the mouse (HID++ battery voltage)",
            )
        return None

    def dpi(self) -> DpiInfo | None:
        if not self.has(F.ADJUSTABLE_DPI):
            return None
        r = self.call(F.ADJUSTABLE_DPI, 1, b"\x00")
        values = struct.unpack(">7H", r[1:15])
        choices: list[int] = []
        step = None
        for v in values:
            if v == 0:
                break
            if v >> 13 == 0b111:  # "range with this step" marker between two values
                step = v & 0x1FFF
                continue
            if step and choices:
                choices.extend(range(choices[-1] + step, v + 1, step))
                if choices[-1] != v:
                    choices.append(v)
                step = None
            else:
                choices.append(v)
        cur = self.call(F.ADJUSTABLE_DPI, 2, b"\x00")
        current = (cur[1] << 8) | cur[2]
        default = (cur[3] << 8) | cur[4]
        return DpiInfo(current=current, default=default or None, choices=sorted(set(choices)))

    def set_dpi(self, value: int) -> int:
        self.call(F.ADJUSTABLE_DPI, 3, struct.pack(">BH", 0, value))
        cur = self.call(F.ADJUSTABLE_DPI, 2, b"\x00")
        return (cur[1] << 8) | cur[2]

    def report_rate(self) -> ReportRate | None:
        if not self.has(F.REPORT_RATE):
            return None
        mask = self.call(F.REPORT_RATE, 0)[0]
        current = self.call(F.REPORT_RATE, 1)[0]
        choices = [i + 1 for i in range(8) if mask & (1 << i)]
        return ReportRate(current_ms=current, choices_ms=choices)

    def set_report_rate(self, ms: int) -> int:
        self.call(F.REPORT_RATE, 2, bytes((ms,)))
        return self.call(F.REPORT_RATE, 1)[0]


# --------------------------------------------------------------------------
# Battery helpers

_LI_ION = [
    (4186, 100), (4067, 90), (3989, 80), (3922, 70), (3859, 60), (3811, 50),
    (3778, 40), (3751, 30), (3717, 20), (3671, 10), (3646, 5), (3579, 2), (3500, 0),
]
_ALKALINE_AA = [(1550, 100), (1450, 80), (1350, 55), (1250, 30), (1150, 10), (1050, 0)]


def estimate_percent(mv: int) -> int:
    """Rough charge from voltage: Li-ion cells above 2.5 V, a single AA below."""
    table = _LI_ION if mv > 2500 else _ALKALINE_AA
    if mv >= table[0][0]:
        return 100
    if mv <= table[-1][0]:
        return 0
    for (v_hi, p_hi), (v_lo, p_lo) in zip(table, table[1:]):
        if v_lo <= mv <= v_hi:
            return round(p_lo + (p_hi - p_lo) * (mv - v_lo) / (v_hi - v_lo))
    return 0


def kernel_battery(hid_path: str) -> Battery | None:
    """Battery as reported by the kernel's hid-logitech-hidpp driver (no special access needed)."""
    target = os.path.realpath(hid_path)
    for ps in glob.glob(os.path.join(SYSFS, "class/power_supply/hidpp_battery_*")):
        if os.path.realpath(os.path.join(ps, "device")) != target:
            continue
        capacity = _read_int(ps, "capacity")
        level = {"Full": "Full", "High": "Good", "Normal": "Good", "Low": "Low", "Critical": "Critical"}.get(
            _read(ps, "capacity_level") or ""
        )
        microvolts = _read_int(ps, "voltage_now")
        if capacity is None and level is None and microvolts is None:
            return None
        mv = microvolts // 1000 if microvolts else None
        estimated = capacity is None and mv is not None
        return Battery(
            percent=capacity if capacity is not None else (estimate_percent(mv) if mv else None),
            level=level,
            status=_read(ps, "status") or "Unknown",
            voltage_mv=mv,
            estimated=estimated,
            source="Linux (hid-logitech-hidpp driver)",
            stale=_read(ps, "online") == "0",
        )
    return None


# --------------------------------------------------------------------------
# Discovery (sysfs only, so it works without hidraw access)

_HID_DIR = re.compile(r"^[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}$")


def _read(directory: str, name: str) -> str | None:
    try:
        with open(os.path.join(directory, name), encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _read_int(directory: str, name: str) -> int | None:
    text = _read(directory, name)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _uevent(directory: str) -> dict[str, str]:
    text = _read(directory, "uevent") or ""
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _hid_id(value: str) -> tuple[int, int, int]:
    try:
        bus, vid, pid = (int(part, 16) for part in value.split(":"))
        return bus, vid, pid
    except ValueError:
        return 0, 0, 0


def _hidpp_reports(descriptor: bytes) -> tuple[bool, bool]:
    """Does this HID interface carry HID++ short/long reports?"""
    vendor_page = b"\x06\x00\xff" in descriptor or b"\x06\x43\xff" in descriptor
    if not vendor_page:
        return False, False
    return b"\x85\x10" in descriptor, b"\x85\x11" in descriptor


def _is_pointer(hid_dir: str) -> bool | None:
    inputs = glob.glob(os.path.join(hid_dir, "input", "input*"))
    if not inputs:
        return None
    return any(glob.glob(os.path.join(i, "mouse*")) for i in inputs)


def _children(hid_dir: str) -> list[str]:
    try:
        names = sorted(os.listdir(hid_dir))
    except OSError:
        return []
    return [os.path.join(hid_dir, n) for n in names if _HID_DIR.match(n) and os.path.isdir(os.path.join(hid_dir, n))]


def _natural(path: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path)]


def discover() -> list[Endpoint]:
    found: list[Endpoint] = []
    for node in sorted(glob.glob(os.path.join(SYSFS, "class/hidraw/hidraw*")), key=_natural):
        hid_dir = os.path.realpath(os.path.join(node, "device"))
        info = _uevent(hid_dir)
        bus, vid, pid = _hid_id(info.get("HID_ID", ""))
        if vid != LOGITECH:
            continue
        if _HID_DIR.match(os.path.basename(os.path.dirname(hid_dir))):
            continue  # a device the kernel split off a receiver; we reach it through the receiver
        try:
            with open(os.path.join(hid_dir, "report_descriptor"), "rb") as fh:
                descriptor = fh.read()
        except OSError:
            continue
        short_ok, long_ok = _hidpp_reports(descriptor)
        if not (short_ok or long_ok):
            continue
        devnode = os.path.join(DEVFS, os.path.basename(node))

        if bus == BUS_USB and pid >> 8 == 0xC5:
            receiver = RECEIVERS.get(pid, "USB receiver")
            slots = []
            for child in _children(hid_dir):
                cinfo = _uevent(child)
                match = re.search(r":(\d+)$", cinfo.get("HID_PHYS", ""))
                if not match:
                    continue
                idx = int(match.group(1))
                slots.append(Endpoint(
                    devnode, idx, short_ok, long_ok, f"{receiver}, slot {idx}",
                    kernel_name=cinfo.get("HID_NAME", ""),
                    hid_path=child,
                    product_id=_hid_id(cinfo.get("HID_ID", ""))[2],
                    pointer=_is_pointer(child),
                ))
            if not slots:  # kernel hasn't created child devices: ask every slot
                slots = [
                    Endpoint(devnode, idx, short_ok, long_ok, f"{receiver}, slot {idx}", guessed=True)
                    for idx in range(1, 7)
                ]
            found.extend(slots)
        else:
            found.append(Endpoint(
                devnode, DIRECT, short_ok, long_ok,
                "Bluetooth" if bus == BUS_BLUETOOTH else "USB cable",
                kernel_name=info.get("HID_NAME", ""),
                hid_path=hid_dir,
                product_id=pid,
                pointer=_is_pointer(hid_dir),
            ))
    return found


# --------------------------------------------------------------------------
# High-level operations used by the UI and CLI

_EXPECTED = (HidppError, NoReply, Unsupported, struct.error, IndexError)


def _try(fn):
    try:
        return fn()
    except _EXPECTED:
        return None


def _display_name(name: str) -> str:
    name = name.strip()
    if not name:
        return ""
    return name if name.lower().startswith("logitech") else f"Logitech {name}"


def probe(ep: Endpoint, timeout: float = 1.0) -> MouseState:
    state = MouseState(endpoint=ep, name=_display_name(ep.kernel_name) or "Logitech device")
    if ep.hid_path:
        state.battery = kernel_battery(ep.hid_path)
    try:
        channel = Channel(ep.devnode, ep.short_ok, ep.long_ok)
    except PermissionError:
        state.access = False
        return state
    except OSError as exc:
        state.error = exc.strerror or str(exc)
        return state

    try:
        with channel:
            dev = Device(channel, ep.index)
            version = dev.ping(timeout)
            if version is None:
                return state
            state.online = True
            state.protocol = f"{version[0]}.{version[1]}"
            if version[0] < 2:
                return state
            state.name = _display_name(_try(dev.name) or "") or state.name
            state.kind = _try(dev.kind)
            state.features = _try(dev.features) or []
            state.firmware = _try(dev.firmware)
            state.battery = _try(dev.battery) or state.battery
            state.dpi_adjustable = dev.has(F.ADJUSTABLE_DPI)
            state.dpi = _try(dev.dpi)
            state.report_rate = _try(dev.report_rate)
    except OSError as exc:  # unplugged mid-probe
        state.online = False
        state.error = exc.strerror or str(exc)
    return state


def set_dpi(ep: Endpoint, value: int) -> int:
    with Channel(ep.devnode, ep.short_ok, ep.long_ok) as channel:
        return Device(channel, ep.index).set_dpi(value)


def set_report_rate(ep: Endpoint, ms: int) -> int:
    with Channel(ep.devnode, ep.short_ok, ep.long_ok) as channel:
        return Device(channel, ep.index).set_report_rate(ms)


def feature_label(fid: int) -> str:
    return FEATURE_NAMES.get(fid, f"Feature 0x{fid:04X}")
