#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

mkdir -p "$SYSTEMD_USER_DIR"

sed "s|__PROJECT_ROOT__|$PROJECT_ROOT|g" \
    "$PROJECT_ROOT/systemd/x-voice.service" > "$SYSTEMD_USER_DIR/x-voice.service"
cp "$PROJECT_ROOT/systemd/x-voice.timer" "$SYSTEMD_USER_DIR/x-voice.timer"

systemctl --user daemon-reload
systemctl --user enable --now x-voice.timer

echo "Installed and started x-voice.timer."
echo "Check timer status: systemctl --user list-timers x-voice.timer"
echo "View logs:          journalctl --user -u x-voice.service -f"
