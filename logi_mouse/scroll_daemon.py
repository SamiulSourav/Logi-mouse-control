"""Scroll-speed service.

GNOME (and libinput in general) has no wheel-speed setting, and the M220
has no hardware one either. So this service takes each Logitech mouse's
input device exclusively, then re-emits every event through a virtual copy
of the mouse made with uinput. Only wheel events are changed. It sits below
the display server, so it works the same on Wayland and X11.

If the service stops or crashes, the kernel releases the mouse and it goes
straight back to normal.
"""

from __future__ import annotations

import os
import select
import signal
import sys
import time

from . import config
from .hidpp import LOGITECH

VIRTUAL_SUFFIX = " (scroll speed)"
SCAN_INTERVAL = 3.0

# Kernel input codes, so the scaler can be tested without python3-evdev.
EV_REL = 0x02
REL_X = 0x00
REL_HWHEEL = 0x06
REL_WHEEL = 0x08
REL_WHEEL_HI_RES = 0x0B
REL_HWHEEL_HI_RES = 0x0C


class AxisScaler:
    """Scales one wheel axis and keeps hi-res and notch events consistent.

    Since Linux 5.0 every wheel reports REL_WHEEL_HI_RES (120 per notch)
    next to the classic REL_WHEEL. Smooth-scrolling apps read the hi-res
    stream and everything else reads notches, so the notch stream is
    rebuilt from the scaled hi-res one rather than scaled separately.
    """

    NOTCH = 120

    def __init__(self, hires: bool):
        self.hires = hires
        self.frac = 0.0
        self.pending = 0

    def reset(self):
        self.frac = 0.0
        self.pending = 0

    def feed_hires(self, value: int, factor: float) -> tuple[int, int]:
        """Return (hi-res, notches) to emit; either can be 0."""
        if value * self.pending < 0 or value * self.frac < 0:
            self.reset()  # direction changed: drop leftovers from the other way
        scaled = value * factor + self.frac
        out = int(scaled)
        self.frac = scaled - out
        self.pending += out
        notches = int(self.pending / self.NOTCH)
        self.pending -= notches * self.NOTCH
        return out, notches

    def feed_notches(self, value: int, factor: float) -> int:
        """For wheels without hi-res reporting."""
        if value * self.frac < 0:
            self.reset()
        scaled = value * factor + self.frac
        out = int(scaled)
        self.frac = scaled - out
        return out


class Forwarder:
    def __init__(self, device, factor: float):
        from evdev import UInput

        self.device = device
        self.factor = factor
        rel = device.capabilities().get(EV_REL, [])
        self.vertical = AxisScaler(REL_WHEEL_HI_RES in rel)
        self.horizontal = AxisScaler(REL_HWHEEL_HI_RES in rel)
        info = device.info
        # Same ids as the real mouse so libinput applies the same model quirks.
        self.ui = UInput.from_device(
            device,
            name=device.name + VIRTUAL_SUFFIX,
            vendor=info.vendor,
            product=info.product,
            version=info.version,
            bustype=info.bustype,
            phys="logi-mouse-control",
        )
        try:
            device.grab()
        except OSError:
            self.ui.close()
            raise

    @property
    def name(self) -> str:
        return self.device.name

    def set_factor(self, factor: float):
        self.factor = factor
        self.vertical.reset()
        self.horizontal.reset()

    def forward(self, events):
        write = self.ui.write
        for ev in events:
            if ev.type == EV_REL and ev.code in (REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL, REL_HWHEEL_HI_RES):
                vertical = ev.code in (REL_WHEEL, REL_WHEEL_HI_RES)
                axis = self.vertical if vertical else self.horizontal
                lo = REL_WHEEL if vertical else REL_HWHEEL
                hi = REL_WHEEL_HI_RES if vertical else REL_HWHEEL_HI_RES
                if ev.code == hi:
                    hi_value, notches = axis.feed_hires(ev.value, self.factor)
                    if hi_value:
                        write(EV_REL, hi, hi_value)
                    if notches:
                        write(EV_REL, lo, notches)
                elif not axis.hires:
                    notches = axis.feed_notches(ev.value, self.factor)
                    if notches:
                        write(EV_REL, lo, notches)
                # else: a notch event from a hi-res wheel; rebuilt above, so drop it
                continue
            write(ev.type, ev.code, ev.value)

    def close(self):
        for action in (self.device.ungrab, self.ui.close, self.device.close):
            try:
                action()
            except OSError:
                pass


def _is_logitech_mouse(dev) -> bool:
    if dev.info.vendor != LOGITECH or dev.name.endswith(VIRTUAL_SUFFIX):
        return False
    rel = dev.capabilities().get(EV_REL, [])
    return REL_X in rel and REL_WHEEL in rel


def _explain(exc: Exception) -> str:
    text = str(exc)
    if "uinput" in text.lower():
        return "No access to /dev/uinput yet. Log out and back in once after installing."
    if isinstance(exc, OSError) and exc.errno == 16:
        return "Another program has taken over the mouse, so the speed can't be applied."
    if isinstance(exc, PermissionError):
        return "No access to the mouse's input device. Run install.sh, then log out and back in."
    return text


def run() -> int:
    try:
        import evdev
    except ImportError:
        print("python3-evdev is missing: sudo apt install python3-evdev", file=sys.stderr)
        return 1

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    forwarders: dict[str, Forwarder] = {}
    ignored: set[str] = set()
    cfg = config.load()
    cfg_stamp = config.mtime()
    last_scan = 0.0
    last_error: str | None = None

    def publish(running: bool = True):
        config.write_status({
            "pid": os.getpid(),
            "running": running,
            "enabled": cfg["scroll"]["enabled"],
            "multiplier": cfg["scroll"]["multiplier"],
            "devices": sorted(fw.name for fw in forwarders.values()),
            "error": last_error,
            "updated": time.time(),
        })

    def release_all():
        for fw in forwarders.values():
            fw.close()
        forwarders.clear()
        ignored.clear()

    publish()
    print(f"scroll service started, multiplier {cfg['scroll']['multiplier']}", flush=True)

    while not stopping:
        stamp = config.mtime()
        if stamp != cfg_stamp:
            cfg_stamp = stamp
            cfg = config.load()
            if cfg["scroll"]["enabled"]:
                for fw in forwarders.values():
                    fw.set_factor(cfg["scroll"]["multiplier"])
            else:
                release_all()
                last_error = None
            last_scan = 0.0
            publish()

        enabled = cfg["scroll"]["enabled"]
        now = time.monotonic()
        if enabled and now - last_scan >= SCAN_INTERVAL:
            last_scan = now
            paths = set(evdev.list_devices())
            ignored &= paths
            changed = False
            for path in sorted(paths - set(forwarders) - ignored):
                try:
                    dev = evdev.InputDevice(path)
                except OSError:
                    ignored.add(path)
                    continue
                if not _is_logitech_mouse(dev):
                    dev.close()
                    ignored.add(path)
                    continue
                try:
                    forwarders[path] = Forwarder(dev, cfg["scroll"]["multiplier"])
                    print(f"applying scroll speed to {dev.name} ({path})", flush=True)
                    last_error = None
                except Exception as exc:  # retried on the next scan
                    dev.close()
                    message = _explain(exc)
                    if message != last_error:
                        print(f"{path}: {exc}", file=sys.stderr, flush=True)
                    last_error = message
                changed = True
            if changed:
                publish()

        if not forwarders:
            time.sleep(1.0)
            continue

        by_fd = {fw.device.fd: path for path, fw in forwarders.items()}
        try:
            ready = select.select(list(by_fd), [], [], 1.0)[0]
        except InterruptedError:
            continue
        for fd in ready:
            path = by_fd[fd]
            fw = forwarders[path]
            try:
                fw.forward(fw.device.read())
            except BlockingIOError:
                pass
            except OSError:  # unplugged or receiver reset
                print(f"{fw.name} went away", flush=True)
                fw.close()
                del forwarders[path]
                publish()

    release_all()
    publish(running=False)
    return 0
