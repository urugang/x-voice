#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONFIG_FILE="${1:-${XDG_CONFIG_HOME:-$HOME/.config}/x-voice/config.toml}"
if [[ "$CONFIG_FILE" != /* ]]; then
    CONFIG_FILE="$PWD/$CONFIG_FILE"
fi

if [[ ! -f "$CONFIG_FILE" ]]; then
    mkdir -p "$(dirname "$CONFIG_FILE")"
    if [[ -f "$PROJECT_ROOT/x-voice.toml" ]]; then
        install -m 600 "$PROJECT_ROOT/x-voice.toml" "$CONFIG_FILE"
    else
        install -m 600 "$PROJECT_ROOT/x-voice.example.toml" "$CONFIG_FILE"
    fi
fi

mkdir -p "$SYSTEMD_USER_DIR"

sed -e "s|__PROJECT_ROOT__|$PROJECT_ROOT|g" -e "s|__CONFIG_FILE__|$CONFIG_FILE|g" \
    "$PROJECT_ROOT/systemd/x-voice.service" > "$SYSTEMD_USER_DIR/x-voice.service"
cp "$PROJECT_ROOT/systemd/x-voice.timer" "$SYSTEMD_USER_DIR/x-voice.timer"

systemctl --user daemon-reload
systemctl --user enable --now x-voice.timer

echo "Installed and started x-voice.timer."
echo "Configuration:      $CONFIG_FILE"
echo "Check timer status: systemctl --user list-timers x-voice.timer"
echo "View logs:          journalctl --user -u x-voice.service -f"
