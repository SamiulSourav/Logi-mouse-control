# Logi Mouse Control

A small GTK4 / libadwaita app for Logitech mice on Ubuntu: battery level, DPI, polling rate, wheel speed, and the usual mouse settings in one window.

It talks to the mouse directly with Logitech's HID++ protocol, so it only shows hardware controls the mouse actually reports. A setting the mouse doesn't have is shown as fixed or left out.

## What it does

| Feature | Where it comes from | Shown when |
|---|---|---|
| Battery level and status | The mouse (HID++), or the Linux driver as a fallback | The mouse reports a battery feature |
| DPI | The mouse (HID++ feature 0x2201) | The mouse has adjustable DPI |
| Polling rate | The mouse (HID++ feature 0x8060) | Mostly gaming mice |
| Wheel speed | A small background service (see below) | Always |
| Pointer speed, acceleration, natural scrolling, left-handed, middle-click paste, double-click delay | GNOME settings | On GNOME (Ubuntu's default desktop) |
| Firmware, HID++ version, product ID, feature list | The mouse | The mouse is awake |

Battery refreshes every minute while the window is open. Press refresh (or F5) any time.

## About the M220

The M220 Silent is a three-button mouse with a fixed-resolution sensor, one AA battery and a Nano receiver. So for this mouse:

- **DPI** shows as *Fixed*. The sensor can't be changed in hardware; use **Pointer speed** instead, which has the same effect on screen.
- **Battery** shows if the M220's firmware reports it over HID++. If it reports a voltage instead of a percentage, the percentage is an estimate for an alkaline AA cell.
- **Wheel speed** works, through the scroll service.

## Install

```bash
git clone https://github.com/SamiulSourav/Logi-mouse-control.git
cd Logi-mouse-control
bash install.sh
```

Run it as your normal user, not with `sudo`; it asks for your password for two things only: installing `python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-evdev`, and adding a udev rule. Everything else goes in your home folder.

Then:

1. Unplug and replug the receiver, so the new permissions apply to it.
2. Open **Logitech Mouse** from your apps (or run `logi-mouse-control`).
3. If wheel speed says it's waiting for permission, log out and back in once.

Works on Ubuntu 22.04 and newer, on both Wayland and X11.

To update later, pull the latest code and run the installer again:

```bash
cd Logi-mouse-control
git pull
bash install.sh
```

## How wheel speed works

Neither GNOME nor the M220 has a wheel-speed setting, so a background service (`logi-mouse-scroll.service`, a systemd user service) does it:

1. It takes exclusive hold of each Logitech mouse's input device.
2. It creates a virtual copy of the mouse with `uinput`.
3. It forwards every event unchanged except wheel events, which it scales.

Smooth-scrolling apps (Firefox, GTK4 apps) get fractional steps; other apps get whole lines. It sits below the display server, so it works on Wayland and X11 alike. When **Custom wheel speed** is off, the service lets go of the mouse completely. If the service stops or crashes, the mouse goes straight back to normal.

The setting applies to every Logitech mouse that's connected.

## Permissions

The udev rule (`/etc/udev/rules.d/70-logi-mouse-control.rules`) uses the `uaccess` tag, so access goes to whoever is logged in at the desktop, not to every account. It covers:

- Logitech receivers and devices over hidraw, for HID++ (the same access Solaar asks for). This channel also carries input from Logitech keyboards paired to the same receiver.
- Logitech mouse input devices, mice only.
- `/dev/uinput`, to create the virtual mouse (the same access Steam asks for).

## Troubleshooting

Run the diagnostics and look at what the app can see:

```bash
logi-mouse-control --info
```

- **"No access" or "needs access to the receiver":** replug the receiver. If that doesn't help, check the rule is in place: `ls /etc/udev/rules.d/70-logi-mouse-control.rules`.
- **"Asleep or switched off":** the M220 sleeps when idle. Move it, then refresh.
- **Wheel speed does nothing:** check the service with `systemctl --user status logi-mouse-scroll` and its log with `journalctl --user -u logi-mouse-scroll -e`.
- **DPI changes reset:** many mice forget DPI when switched off or when the battery is swapped. Set it again in the app.
- **Running Solaar too:** both can run at once. If you change the same setting in both, the last one wins.

## Uninstall

```bash
./uninstall.sh
```

Your settings in `~/.config/logi-mouse-control` are kept; delete that folder to remove them too.

## Project layout

```
logi_mouse/
  hidpp.py          HID++ 2.0 over hidraw: discovery, battery, DPI, polling rate
  scroll_daemon.py  wheel-speed service (evdev + uinput)
  app.py            GTK4 / libadwaita window
  desktop.py        GNOME settings and service helpers
  config.py         settings shared by the window and the service
  cli.py            --info diagnostics
data/               udev rule, systemd user unit, desktop entry
```

## License

MIT
