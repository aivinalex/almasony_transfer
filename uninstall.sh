#!/usr/bin/env bash
# Uninstall Sony Wireless Importer for the current user.
set -euo pipefail

APP_ID="sony-wireless-importer"
SHARE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
DATA_DIR="$SHARE_DIR/$APP_ID"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/$APP_ID"
BIN="$HOME/.local/bin/$APP_ID"
DESKTOP="$SHARE_DIR/applications/$APP_ID.desktop"
ICON="$SHARE_DIR/icons/hicolor/scalable/apps/$APP_ID.svg"

rm -f "$BIN" "$DESKTOP" "$ICON"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$SHARE_DIR/applications" >/dev/null 2>&1 || true
fi

if [ "${1:-}" = "--purge" ]; then
    rm -rf "$DATA_DIR" "$CONFIG_DIR"
    echo "Removed launcher, desktop entry, icon, virtualenv, settings and logs."
else
    rm -rf "$DATA_DIR/venv"
    echo "Removed launcher, desktop entry, icon and virtualenv."
    echo "Kept settings and logs in:"
    echo "  $CONFIG_DIR"
    echo "  $DATA_DIR/logs"
    echo "Run with --purge to remove them as well."
fi
echo "Note: NetworkManager camera profiles and keyring entries are left untouched."
