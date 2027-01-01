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
UI_ID="io.github.htnameh50959.IdleShutdown"
LAUNCHER="$HOME/.local/share/applications/$UI_ID.desktop"

install -Dm755 src/idle_shutdown.py "$APP_DIR/idle_shutdown.py"
install -Dm755 src/idle_shutdown_ui.py "$APP_DIR/idle_shutdown_ui.py"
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

# The settings window is optional: without GTK 4 and libadwaita 1.4 the rest still works.
if /usr/bin/python3 - 2>/dev/null <<'PY'
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
raise SystemExit((Adw.MAJOR_VERSION, Adw.MINOR_VERSION) < (1, 4))
PY
then
    HAS_UI=1
    mkdir -p "$(dirname "$LAUNCHER")"
    launcher="$(<"data/$UI_ID.desktop")"
    printf '%s\n' "${launcher//@APP_DIR@/"$APP_DIR"}" > "$LAUNCHER"
    ln -sf "$APP_DIR/idle_shutdown_ui.py" "$HOME/.local/bin/idle-shutdown-settings"
else
    HAS_UI=
    rm -f "$LAUNCHER" "$HOME/.local/bin/idle-shutdown-settings"
fi

systemctl --user daemon-reload
systemctl --user enable idle-shutdown.service
systemctl --user restart idle-shutdown.service

echo
echo "Idle Shutdown is running."
if [[ $HAS_UI ]]; then
    echo "  Window   : open \"Idle Shutdown\" from your apps, or run idle-shutdown-settings"
else
    echo "  Window   : not installed; it needs GTK 4 and libadwaita 1.4 or newer for Python"
fi
echo "  Settings : $CONF_DIR/config.ini"
echo "  Locked   : idle-shutdown --lock-minutes 5   (time on the lock screen; 'off' = same)"
echo "  Lid      : idle-shutdown --lid-minutes 5    (time with the lid closed; 'off' = system default)"
echo "  Status   : idle-shutdown --status"
echo "  Log      : journalctl --user -u idle-shutdown -f"
echo "  Pause    : systemctl --user stop idle-shutdown"
echo "  Remove   : $APP_DIR/uninstall.sh"
