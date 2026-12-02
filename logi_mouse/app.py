"""GTK4 / libadwaita window."""

from __future__ import annotations

import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, config, desktop, hidpp  # noqa: E402
from .scroll_daemon import VIRTUAL_SUFFIX  # noqa: E402

APP_ID = "io.github.LogiMouseControl"

CSS = """
.device-card { padding: 20px 22px 22px 22px; }
.device-name { font-size: 20pt; font-weight: 800; }
.battery-figure { font-size: 38pt; font-weight: 300; font-feature-settings: "tnum"; }
levelbar.battery trough, levelbar.battery block { min-height: 12px; border-radius: 6px; }
.device-status { margin-top: 10px; }
"""

COMMON_DPI = (400, 800, 1000, 1200, 1600, 2000, 2400, 3200, 4000, 4800, 6400, 8000, 12000, 16000, 25600)
LEVEL_FRACTION = {"Full": 1.0, "Good": 0.6, "Low": 0.2, "Critical": 0.05}
ACCEL_PROFILES = [("default", "Default"), ("flat", "Flat"), ("adaptive", "Adaptive")]


def dpi_menu(info: hidpp.DpiInfo) -> list[int]:
    """Keep long DPI ranges (some mice offer hundreds of steps) to a usable list."""
    choices = list(info.choices)
    if len(choices) > 24:
        allowed = set(choices)
        choices = [d for d in COMMON_DPI if d in allowed] + [choices[0], choices[-1]]
    if info.current:
        choices.append(info.current)
    return sorted(set(choices))


def probe_all():
    endpoints = hidpp.discover()
    states = [hidpp.probe(ep) for ep in endpoints]
    needs_access = any(not s.access for s in states)
    shown = [s for s in states if (s.online or not s.endpoint.guessed) and s.is_pointer]
    return shown, needs_access


def run_in_thread(work, done):
    """Run work() off the UI thread, then done(result, error) on it."""

    def target():
        try:
            result, error = work(), None
        except Exception as exc:  # reported in the UI
            result, error = None, exc
        GLib.idle_add(lambda: done(result, error) and False)

    threading.Thread(target=target, daemon=True).start()


def suffix_label(text: str = "") -> Gtk.Label:
    return Gtk.Label(label=text, css_classes=["dim-label"], valign=Gtk.Align.CENTER, xalign=1)


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Logitech Mouse")
        self.set_default_size(500, 800)

        self.states: list[hidpp.MouseState] = []
        self.current: hidpp.MouseState | None = None
        self.cfg = config.load()
        self._busy = False
        self._quiet = False
        self._save_source = 0
        self._dpi_values: list[int] = []
        self._rate_values: list[int] = []
        self._feature_rows: list[Gtk.Widget] = []

        self.mouse_settings, self.mouse_keys = desktop.open_settings(desktop.MOUSE)
        self.iface_settings, self.iface_keys = desktop.open_settings(desktop.INTERFACE)

        header = Adw.HeaderBar()
        self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh")
        self.refresh_button.connect("clicked", lambda *_: self.refresh())
        header.pack_start(self.refresh_button)
        self.spinner = Gtk.Spinner()
        header.pack_start(self.spinner)
        menu = Gio.Menu()
        menu.append("About Logitech Mouse", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        for side in ("top", "bottom", "start", "end"):
            getattr(page, f"set_margin_{side}")(18 if side in ("top", "bottom") else 12)
        page.append(self._build_access_notice())
        page.append(self._build_device_card())
        page.append(self._build_empty_state())
        page.append(self._build_sensitivity())
        page.append(self._build_scrolling())
        page.append(self._build_buttons())
        page.append(self._build_details())

        scroller = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
            child=Adw.Clamp(maximum_size=560, child=page),
        )
        self.toasts = Adw.ToastOverlay(child=scroller)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.append(header)
        outer.append(self.toasts)
        self.set_content(outer)

        self._show_state(None)
        self.empty_page.set_visible(False)  # don't flash "no mouse" before the first scan
        self._update_scroll_status()
        self.refresh()
        GLib.timeout_add_seconds(60, self._tick_refresh)
        GLib.timeout_add_seconds(4, self._tick_service)

    # ------------------------------------------------------------------ build

    def _build_access_notice(self):
        self.access_group = Adw.PreferencesGroup(visible=False)
        row = Adw.ActionRow(
            title="Battery and DPI need access to the receiver",
            subtitle="Run install.sh from the app folder, then unplug and replug the receiver.",
        )
        row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.access_group.add(row)
        return self.access_group

    def _build_device_card(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card", "device-card"])

        top = Gtk.Box(spacing=12)
        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self.name_label = Gtk.Label(xalign=0, wrap=True, css_classes=["device-name"])
        self.conn_label = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        names.append(self.name_label)
        names.append(self.conn_label)
        top.append(names)
        self.device_picker = Gtk.DropDown(valign=Gtk.Align.START, visible=False, tooltip_text="Choose a mouse")
        self.device_picker.connect("notify::selected", self._on_pick_device)
        top.append(self.device_picker)
        card.append(top)

        battery = Gtk.Box(spacing=18, margin_top=14)
        self.battery_figure = Gtk.Label(xalign=0, css_classes=["battery-figure"])
        battery.append(self.battery_figure)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER, hexpand=True)
        self.battery_bar = Gtk.LevelBar(min_value=0, max_value=1, hexpand=True, css_classes=["battery"])
        self.battery_bar.add_offset_value("low", 0.2)
        self.battery_bar.add_offset_value("high", 0.5)
        self.battery_bar.add_offset_value("full", 0.95)
        self.battery_note = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        right.append(self.battery_bar)
        right.append(self.battery_note)
        battery.append(right)
        card.append(battery)

        self.status_label = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["device-status", "warning"])
        card.append(self.status_label)

        self.device_card = card
        return card

    def _build_empty_state(self):
        self.empty_page = Adw.StatusPage(
            icon_name="input-mouse-symbolic",
            title="No Logitech mouse found",
            description="Plug in the receiver, move the mouse to wake it, then press refresh.",
        )
        return self.empty_page

    def _scale(self, adjustment: Gtk.Adjustment, digits: int, marks=(), width: int = 190) -> Gtk.Scale:
        scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=adjustment,
            draw_value=False,
            digits=digits,
            valign=Gtk.Align.CENTER,
        )
        scale.set_size_request(width, -1)
        for value, label in marks:
            scale.add_mark(value, Gtk.PositionType.BOTTOM, label)
        return scale

    def _switch_row(self, title: str, subtitle: str, settings, key: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        settings.bind(key, switch, "active", Gio.SettingsBindFlags.DEFAULT)
        row.add_suffix(switch)
        row.set_activatable_widget(switch)
        return row

    def _build_sensitivity(self):
        group = Adw.PreferencesGroup(title="Sensitivity")

        self.dpi_row = Adw.ComboRow(title="DPI", subtitle="Sensor resolution, set in the mouse", model=Gtk.StringList())
        self.dpi_row.connect("notify::selected", self._on_dpi_selected)
        group.add(self.dpi_row)

        self.dpi_fixed_row = Adw.ActionRow(
            title="DPI",
            subtitle="This mouse has a fixed-resolution sensor. Use pointer speed to change sensitivity.",
        )
        self.dpi_fixed_row.add_suffix(suffix_label("Fixed"))
        group.add(self.dpi_fixed_row)

        self.rate_row = Adw.ComboRow(title="Polling rate", subtitle="How often the mouse reports movement", model=Gtk.StringList())
        self.rate_row.connect("notify::selected", self._on_rate_selected)
        group.add(self.rate_row)

        if "speed" in self.mouse_keys:
            row = Adw.ActionRow(title="Pointer speed", subtitle="How far the pointer moves for the same hand movement")
            adj = Gtk.Adjustment(lower=-1, upper=1, step_increment=0.05, page_increment=0.2)
            self.mouse_settings.bind("speed", adj, "value", Gio.SettingsBindFlags.DEFAULT)
            row.add_suffix(self._scale(adj, 2, marks=[(0, None)]))
            group.add(row)

        if "accel-profile" in self.mouse_keys:
            self.accel_row = Adw.ComboRow(
                title="Acceleration",
                subtitle="Flat keeps the pointer 1:1 with your hand",
                model=Gtk.StringList.new([label for _, label in ACCEL_PROFILES]),
            )
            self._sync_accel()
            self.accel_row.connect("notify::selected", self._on_accel_selected)
            self.mouse_settings.connect("changed::accel-profile", lambda *_: self._sync_accel())
            group.add(self.accel_row)
        return group

    def _build_scrolling(self):
        group = Adw.PreferencesGroup(title="Scrolling")

        self.scroll_row = Adw.ActionRow(title="Custom wheel speed")
        self.scroll_switch = Gtk.Switch(valign=Gtk.Align.CENTER, active=self.cfg["scroll"]["enabled"])
        self.scroll_switch.connect("notify::active", self._on_scroll_toggled)
        self.scroll_row.add_suffix(self.scroll_switch)
        self.scroll_row.set_activatable_widget(self.scroll_switch)
        group.add(self.scroll_row)

        self.scroll_speed_row = Adw.ActionRow(title="Wheel speed", subtitle="Lines moved per notch, relative to normal")
        self.scroll_adj = Gtk.Adjustment(
            lower=0.25, upper=5.0, step_increment=0.05, page_increment=0.25,
            value=self.cfg["scroll"]["multiplier"],
        )
        self.scroll_value = Gtk.Label(width_chars=5, xalign=1, css_classes=["numeric"])
        self.scroll_adj.connect("value-changed", self._on_scroll_speed)
        self.scroll_speed_row.add_suffix(
            self._scale(self.scroll_adj, 2, marks=[(1.0, "1×"), (2.0, "2×"), (3.0, "3×"), (4.0, "4×"), (5.0, "5×")])
        )
        self.scroll_speed_row.add_suffix(self.scroll_value)
        self._show_scroll_value()
        group.add(self.scroll_speed_row)

        if "natural-scroll" in self.mouse_keys:
            group.add(self._switch_row(
                "Natural scrolling", "Content moves in the direction you turn the wheel",
                self.mouse_settings, "natural-scroll",
            ))
        return group

    def _build_buttons(self):
        group = Adw.PreferencesGroup(title="Buttons")
        rows = 0
        if "left-handed" in self.mouse_keys:
            rows += 1
            group.add(self._switch_row(
                "Left-handed", "Swap the left and right buttons", self.mouse_settings, "left-handed",
            ))
        if "gtk-enable-primary-paste" in self.iface_keys:
            rows += 1
            group.add(self._switch_row(
                "Middle-click paste", "Paste the last selected text by clicking the wheel",
                self.iface_settings, "gtk-enable-primary-paste",
            ))
        if "double-click" in self.mouse_keys:
            rows += 1
            row = Adw.ActionRow(title="Double-click delay", subtitle="Longest gap between two clicks of a double-click")
            self.dbl_adj = Gtk.Adjustment(lower=100, upper=1000, step_increment=10, page_increment=50)
            self.dbl_value = Gtk.Label(width_chars=7, xalign=1, css_classes=["numeric"])
            self._sync_double_click()
            self.dbl_adj.connect("value-changed", self._on_double_click)
            self.mouse_settings.connect("changed::double-click", lambda *_: self._sync_double_click())
            row.add_suffix(self._scale(self.dbl_adj, 0))
            row.add_suffix(self.dbl_value)
            group.add(row)
        group.set_visible(rows > 0)
        return group

    def _build_details(self):
        self.details_group = Adw.PreferencesGroup(title="About this mouse")
        self.detail_labels = {}
        for key, title in (
            ("connection", "Connection"),
            ("battery", "Battery reading from"),
            ("firmware", "Firmware"),
            ("protocol", "HID++ version"),
            ("product", "Product ID"),
        ):
            row = Adw.ActionRow(title=title)
            label = suffix_label()
            row.add_suffix(label)
            self.details_group.add(row)
            self.detail_labels[key] = (row, label)
        self.features_row = Adw.ExpanderRow(title="Features the mouse reports")
        self.details_group.add(self.features_row)
        return self.details_group

    # ------------------------------------------------------------- refresh

    def refresh(self):
        if self._busy:
            return
        self._busy = True
        self.refresh_button.set_sensitive(False)
        self.spinner.start()
        run_in_thread(probe_all, self._on_probed)

    def _tick_refresh(self):
        if self.get_visible():
            self.refresh()
        return True

    def _on_probed(self, result, error):
        self._busy = False
        self.refresh_button.set_sensitive(True)
        self.spinner.stop()
        if error:
            self.toast(f"Couldn't read devices: {error}")
            result = ([], False)
        states, needs_access = result
        self.access_group.set_visible(needs_access)

        previous = self.current.key if self.current else None
        self.states = states
        selected = next((i for i, s in enumerate(states) if s.key == previous), 0)
        self._quiet = True
        self.device_picker.set_model(Gtk.StringList.new([s.name for s in states]))
        self.device_picker.set_visible(len(states) > 1)
        if states:
            self.device_picker.set_selected(selected)
        self._quiet = False
        self._show_state(states[selected] if states else None)

    def _on_pick_device(self, picker, _pspec):
        if self._quiet:
            return
        idx = picker.get_selected()
        if 0 <= idx < len(self.states):
            self._show_state(self.states[idx])

    # ---------------------------------------------------------------- show

    def _show_state(self, st: hidpp.MouseState | None):
        self.current = st
        has = st is not None
        self.device_card.set_visible(has)
        self.empty_page.set_visible(not has)
        self.details_group.set_visible(has)
        self._quiet = True
        try:
            self._show_dpi(st)
            self._show_rate(st)
        finally:
            self._quiet = False
        if not has:
            return

        self.name_label.set_label(st.name)
        self.conn_label.set_label(st.endpoint.connection)
        if not st.access:
            status = "Showing only what Linux reports. Allow receiver access to see more."
        elif st.error:
            status = f"Couldn't talk to the mouse: {st.error}"
        elif not st.online:
            status = "The mouse is asleep or switched off. Move it, then press refresh."
        else:
            status = ""
        self.status_label.set_label(status)
        self.status_label.set_visible(bool(status))
        self._show_battery(st)
        self._show_details(st)

    def _show_battery(self, st: hidpp.MouseState):
        b = st.battery
        if b is None:
            self.battery_figure.set_label("—")
            self.battery_bar.set_value(0)
            if st.online and st.access:
                note = "This mouse doesn't report its battery level."
            elif not st.access:
                note = "Battery level needs receiver access."
            else:
                note = "Battery level shows up once the mouse is awake."
            self.battery_note.set_label(note)
            return
        if b.percent is not None:
            self.battery_figure.set_label(f"{b.percent}%")
            self.battery_bar.set_value(b.percent / 100)
        else:
            self.battery_figure.set_label(b.level or "?")
            self.battery_bar.set_value(LEVEL_FRACTION.get(b.level, 0))
        parts = [b.status]
        if b.voltage_mv:
            parts.append(f"{b.voltage_mv / 1000:.2f} V")
        if b.estimated:
            parts.append("estimated from voltage")
        if b.stale:
            parts.append("last known reading")
        self.battery_note.set_label(", ".join(parts))

    def _show_dpi(self, st):
        self.dpi_row.set_visible(False)
        self.dpi_fixed_row.set_visible(False)
        if st is None:
            return
        if st.dpi and st.dpi.choices:
            self._dpi_values = dpi_menu(st.dpi)
            self.dpi_row.set_model(Gtk.StringList.new([f"{v} DPI" for v in self._dpi_values]))
            if st.dpi.current in self._dpi_values:
                self.dpi_row.set_selected(self._dpi_values.index(st.dpi.current))
            default = f"Default {st.dpi.default} DPI. " if st.dpi.default else ""
            self.dpi_row.set_subtitle(f"{default}Sensor resolution, set in the mouse")
            self.dpi_row.set_visible(True)
        elif st.online and st.access and st.protocol and not st.protocol.startswith("1."):
            if any(fid == hidpp.F.EXTENDED_DPI for fid, _ in st.features):
                subtitle = "This mouse uses extended DPI control, which this app doesn't support yet."
            else:
                subtitle = "This mouse has a fixed-resolution sensor. Use pointer speed to change sensitivity."
            self.dpi_fixed_row.set_subtitle(subtitle)
            self.dpi_fixed_row.set_visible(True)

    def _show_rate(self, st):
        self.rate_row.set_visible(False)
        if st is None or not st.report_rate or len(st.report_rate.choices_ms) < 2:
            return
        self._rate_values = st.report_rate.choices_ms
        self.rate_row.set_model(Gtk.StringList.new([f"{round(1000 / ms)} Hz" for ms in self._rate_values]))
        if st.report_rate.current_ms in self._rate_values:
            self.rate_row.set_selected(self._rate_values.index(st.report_rate.current_ms))
        self.rate_row.set_visible(True)

    def _show_details(self, st: hidpp.MouseState):
        ep = st.endpoint
        values = {
            "connection": ep.connection,
            "battery": st.battery.source if st.battery else None,
            "firmware": st.firmware,
            "protocol": st.protocol,
            "product": f"{ep.product_id:04X}" if ep.product_id else None,
        }
        for key, value in values.items():
            row, label = self.detail_labels[key]
            row.set_visible(bool(value))
            label.set_label(value or "")

        for row in self._feature_rows:
            self.features_row.remove(row)
        self._feature_rows = []
        visible = [(fid, flags) for fid, flags in st.features if not flags & 0xE0]  # skip hidden/internal
        for fid, _ in visible:
            row = Adw.ActionRow(title=hidpp.feature_label(fid))
            row.add_suffix(suffix_label(f"0x{fid:04X}"))
            self.features_row.add_row(row)
            self._feature_rows.append(row)
        self.features_row.set_subtitle(f"{len(visible)} features" if visible else "")
        self.features_row.set_visible(bool(visible))

    # ------------------------------------------------------------- actions

    def _on_dpi_selected(self, row, _pspec):
        st = self.current
        idx = row.get_selected()
        if self._quiet or not st or not st.dpi or not 0 <= idx < len(self._dpi_values):
            return
        value = self._dpi_values[idx]
        if value == st.dpi.current:
            return
        ep = st.endpoint

        def done(new_value, error):
            if error:
                self.toast(f"Couldn't change DPI: {error}")
                self._quiet = True
                if st.dpi.current in self._dpi_values:
                    row.set_selected(self._dpi_values.index(st.dpi.current))
                self._quiet = False
                return
            st.dpi.current = new_value
            self.toast(f"DPI set to {new_value}")

        run_in_thread(lambda: hidpp.set_dpi(ep, value), done)

    def _on_rate_selected(self, row, _pspec):
        st = self.current
        idx = row.get_selected()
        if self._quiet or not st or not st.report_rate or not 0 <= idx < len(self._rate_values):
            return
        ms = self._rate_values[idx]
        if ms == st.report_rate.current_ms:
            return
        ep = st.endpoint

        def done(new_ms, error):
            if error:
                self.toast(f"Couldn't change polling rate: {error}")
                return
            st.report_rate.current_ms = new_ms
            self.toast(f"Polling rate set to {round(1000 / new_ms)} Hz")

        run_in_thread(lambda: hidpp.set_report_rate(ep, ms), done)

    def _sync_accel(self):
        current = self.mouse_settings.get_string("accel-profile")
        ids = [pid for pid, _ in ACCEL_PROFILES]
        self._quiet = True
        self.accel_row.set_selected(ids.index(current) if current in ids else 0)
        self._quiet = False

    def _on_accel_selected(self, row, _pspec):
        if self._quiet:
            return
        idx = row.get_selected()
        if 0 <= idx < len(ACCEL_PROFILES):
            self.mouse_settings.set_string("accel-profile", ACCEL_PROFILES[idx][0])

    def _sync_double_click(self):
        value = self.mouse_settings.get_int("double-click")
        self.dbl_value.set_label(f"{value} ms")
        if round(self.dbl_adj.get_value()) != value:
            self.dbl_adj.set_value(value)

    def _on_double_click(self, adj):
        value = int(round(adj.get_value() / 10) * 10)
        self.dbl_value.set_label(f"{value} ms")
        if value != self.mouse_settings.get_int("double-click"):
            self.mouse_settings.set_int("double-click", value)

    # -------------------------------------------------------------- scroll

    def _show_scroll_value(self):
        self.scroll_value.set_label(f"{round(self.scroll_adj.get_value(), 2):g}×")

    def _on_scroll_speed(self, _adj):
        self._show_scroll_value()
        if self._save_source:
            GLib.source_remove(self._save_source)
        self._save_source = GLib.timeout_add(250, self._save_scroll)

    def _save_scroll(self):
        self._save_source = 0
        self.cfg["scroll"]["multiplier"] = round(self.scroll_adj.get_value(), 2)
        config.save(self.cfg)
        return False

    def _on_scroll_toggled(self, switch, _pspec):
        self.cfg["scroll"]["enabled"] = switch.get_active()
        self.cfg["scroll"]["multiplier"] = round(self.scroll_adj.get_value(), 2)
        config.save(self.cfg)
        if switch.get_active() and desktop.service_state() in ("inactive", "failed"):
            desktop.start_service()
        self._update_scroll_status()
        GLib.timeout_add(1500, lambda: self._update_scroll_status() and False)

    def _tick_service(self):
        if self.get_visible() and self.scroll_switch.get_active():
            self._update_scroll_status()
        return True

    def _update_scroll_status(self):
        enabled = self.scroll_switch.get_active()
        self.scroll_speed_row.set_sensitive(enabled)
        if not enabled:
            self.scroll_row.set_subtitle("Off. The wheel moves at the desktop's normal speed.")
            return
        state = desktop.service_state()
        status = config.read_status()
        devices = [d.removesuffix(VIRTUAL_SUFFIX) for d in status.get("devices", [])]
        if state == "missing":
            text = "The scroll service isn't installed. Run install.sh."
        elif state == "failed":
            text = "The scroll service stopped. See: journalctl --user -u logi-mouse-scroll"
        elif state != "active":
            text = "Starting the scroll service…"
        elif status.get("error"):
            text = status["error"]
        elif devices:
            text = "Applied to " + ", ".join(devices)
        elif not desktop.uinput_writable():
            text = "Waiting for permission. Log out and back in once after installing."
        else:
            text = "Waiting for a Logitech mouse"
        self.scroll_row.set_subtitle(text)

    # ---------------------------------------------------------------- misc

    def toast(self, text: str):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=3))


class App(Adw.Application):
    def __init__(self):
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags)

    def do_startup(self):
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        if hasattr(provider, "load_from_string"):  # GTK 4.12+
            provider.load_from_string(CSS)
        else:
            provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        for name, callback, accels in (
            ("about", self._about, []),
            ("quit", lambda *_: self.quit(), ["<Ctrl>q"]),
            ("refresh", lambda *_: self.props.active_window and self.props.active_window.refresh(), ["F5", "<Ctrl>r"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

    def do_activate(self):
        window = self.props.active_window or Window(self)
        window.present()

    def _about(self, *_):
        dialog = Gtk.AboutDialog(
            transient_for=self.props.active_window,
            modal=True,
            program_name="Logitech Mouse",
            version=__version__,
            comments="Battery, DPI and scroll speed for Logitech mice on Ubuntu.",
            logo_icon_name="input-mouse",
            license_type=Gtk.License.MIT_X11,
        )
        dialog.present()


def main(argv=None) -> int:
    return App().run(argv if argv is not None else sys.argv)
