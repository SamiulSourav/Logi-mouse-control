#!/usr/bin/env bash
# Removes Logi Mouse Control. Your settings in ~/.config/logi-mouse-control are kept.
set -uo pipefail

APP=logi-mouse-control
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"

systemctl --user disable --now logi-mouse-scroll.service 2>/dev/null
rm -f "$CONFIG_HOME/systemd/user/logi-mouse-scroll.service"
systemctl --user daemon-reload

rm -rf "$DATA_HOME/$APP"
rm -f "$HOME/.local/bin/$APP" "$DATA_HOME/applications/io.github.LogiMouseControl.desktop"

if [[ -f /etc/udev/rules.d/70-logi-mouse-control.rules ]]; then
  sudo rm -f /etc/udev/rules.d/70-logi-mouse-control.rules
  sudo udevadm control --reload-rules
fi
echo "Removed. To also delete settings: rm -rf $CONFIG_HOME/$APP"
