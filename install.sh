#!/usr/bin/env bash
# Installs Logi Mouse Control for the current user.
# App files go in your home folder; sudo is only used for system packages
# and the udev permission rule.
set -euo pipefail

APP=logi-mouse-control
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
PREFIX="$DATA_HOME/$APP"
BIN="$HOME/.local/bin/$APP"
UNIT_DIR="$CONFIG_HOME/systemd/user"
RULES=/etc/udev/rules.d/70-logi-mouse-control.rules

if [[ $EUID -eq 0 ]]; then
  echo "Run this as your normal user. It asks for sudo when it needs it." >&2
  exit 1
fi

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }

step "Installing system packages"
sudo apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-evdev

step "Copying the app to $PREFIX"
rm -rf "$PREFIX"
mkdir -p "$PREFIX" "$(dirname "$BIN")"
cp -r "$SRC/logi_mouse" "$SRC/README.md" "$PREFIX/"
cat > "$BIN" <<LAUNCHER
#!/bin/sh
PYTHONPATH="$PREFIX\${PYTHONPATH:+:\$PYTHONPATH}" exec /usr/bin/python3 -m logi_mouse "\$@"
LAUNCHER
chmod +x "$BIN"

sed "s|@BIN@|$BIN|g" "$SRC/data/io.github.LogiMouseControl.desktop" \
  | install -Dm644 /dev/stdin "$DATA_HOME/applications/io.github.LogiMouseControl.desktop"

step "Setting device permissions (udev rule)"
sudo install -Dm644 "$SRC/data/70-logi-mouse-control.rules" "$RULES"
sudo modprobe uinput || true
sudo udevadm control --reload-rules
sudo udevadm trigger --action=change --subsystem-match=hidraw
sudo udevadm trigger --action=change --subsystem-match=input
sudo udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput

step "Starting the scroll speed service"
mkdir -p "$UNIT_DIR"
sed -e "s|@BIN@|$BIN|g" -e "s|@PREFIX@|$PREFIX|g" "$SRC/data/logi-mouse-scroll.service" > "$UNIT_DIR/logi-mouse-scroll.service"
systemctl --user daemon-reload
systemctl --user enable logi-mouse-scroll.service
systemctl --user restart logi-mouse-scroll.service

step "Done"
echo "Open 'Logitech Mouse' from your apps, or run: $APP"
echo "If battery or DPI don't show up, unplug and replug the receiver."
echo "If scroll speed says it's waiting for permission, log out and back in once."
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Note: $HOME/.local/bin isn't on your PATH yet; it will be after you log in again." ;; esac
