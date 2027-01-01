#!/usr/bin/env bash
# Idle Shutdown - uninstaller.  Add --purge to also delete your settings.
set -uo pipefail

systemctl --user disable --now idle-shutdown.service 2>/dev/null
rm -f "$HOME/.config/systemd/user/idle-shutdown.service"
rm -f "$HOME/.config/autostart/idle-shutdown.desktop"
systemctl --user daemon-reload
rm -f "$HOME/.local/bin/idle-shutdown" "$HOME/.local/bin/idle-shutdown-settings"
rm -f "$HOME/.local/share/applications/io.github.htnameh50959.IdleShutdown.desktop"
rm -rf "$HOME/.local/share/idle-shutdown"

if [[ "${1:-}" == "--purge" ]]; then
    rm -rf "$HOME/.config/idle-shutdown"
    echo "Settings removed."
fi
echo "Idle Shutdown has been uninstalled."
