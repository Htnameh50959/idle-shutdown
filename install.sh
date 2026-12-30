#!/usr/bin/env bash
# Idle Shutdown - installer.  Installs for the current user only (no sudo needed).
set -euo pipefail
cd "$(dirname "$0")"

if [[ $EUID -eq 0 ]]; then
    echo "Run this as your normal user, not with sudo." >&2
    exit 1
fi

APP_DIR="$HOME/.local/share/idle-shutdown"
CONF_DIR="$HOME/.config/idle-shutdown"
UNIT_DIR="$HOME/.config/systemd/user"

install -Dm755 src/idle_shutdown.py "$APP_DIR/idle_shutdown.py"
install -Dm755 uninstall.sh "$APP_DIR/uninstall.sh"  # so the download folder can be deleted
install -Dm644 data/idle-shutdown.service "$UNIT_DIR/idle-shutdown.service"
# GleamOS never activates graphical-session.target, so the unit alone wouldn't start at login.
install -Dm644 data/idle-shutdown.desktop "$HOME/.config/autostart/idle-shutdown.desktop"
if [[ ! -f "$CONF_DIR/config.ini" ]]; then
    install -Dm644 data/config.ini "$CONF_DIR/config.ini"
else
    echo "Keeping your existing settings in $CONF_DIR/config.ini"
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$APP_DIR/idle_shutdown.py" "$HOME/.local/bin/idle-shutdown"

systemctl --user daemon-reload
systemctl --user enable idle-shutdown.service
systemctl --user restart idle-shutdown.service

echo
echo "Idle Shutdown is running."
echo "  Settings : $CONF_DIR/config.ini"
echo "  Locked   : idle-shutdown --lock-minutes 5   (time on the lock screen; 'off' = same)"
echo "  Lid      : idle-shutdown --lid-minutes 5    (time with the lid closed; 'off' = system default)"
echo "  Status   : idle-shutdown --status"
echo "  Log      : journalctl --user -u idle-shutdown -f"
echo "  Pause    : systemctl --user stop idle-shutdown"
echo "  Remove   : $APP_DIR/uninstall.sh"
