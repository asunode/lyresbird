#!/usr/bin/env bash
# Removes Lyresbird for the current user: the virtual environment, the menu entry, the icon, the settings, the
# waveform cache and this app's keyboard shortcut (if it was added). Recordings are never touched.
set -euo pipefail

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
APP_DIR="$DATA_HOME/lyresbird"
VENV="$APP_DIR/venv"
DESKTOP_FILE="$DATA_HOME/applications/lyresbird.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/lyresbird.svg"
SETTINGS_DIR="$CONFIG_HOME/lyresbird"
CACHE_DIR="$CACHE_HOME/lyresbird"
SHORTCUT_PATH="/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/lyresbird/"

case "${1:-}" in
    -h|--help) sed -n '2,3p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    "") ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

if pgrep -u "$(id -u)" -f -- "$VENV/bin/" >/dev/null 2>&1; then
    echo "Lyresbird is still running. Please stop any recording, close its windows and run this again." >&2
    exit 1
fi

# The keyboard shortcut: only this app's own entry is removed; other shortcuts stay as they are.
if command -v gsettings >/dev/null 2>&1; then
    if [ -x "$VENV/bin/python" ]; then
        "$VENV/bin/python" -m lyresbird.ui.shortcut remove >/dev/null || echo "Couldn't remove the keyboard shortcut." >&2
    elif gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings 2>/dev/null |
            grep -qF "$SHORTCUT_PATH"; then
        echo "The keyboard shortcut is still set, but the app files are already gone." >&2
        echo "Remove the 'Lyresbird' entry in Settings → Keyboard → Custom Shortcuts." >&2
    fi
fi

removed=()
for f in "$DESKTOP_FILE" "$ICON_FILE"; do
    if [ -e "$f" ]; then rm -f "$f"; removed+=("$f"); fi
done
for d in "$APP_DIR" "$SETTINGS_DIR" "$CACHE_DIR"; do
    if [ -e "$d" ]; then rm -rf "$d"; removed+=("$d"); fi
done
# Icon folders that only held our icon (empty now); folders with other files stay.
d="$(dirname "$ICON_FILE")"
for _ in 1 2 3 4; do
    rmdir "$d" 2>/dev/null || break
    d="$(dirname "$d")"
done
runtime="${XDG_RUNTIME_DIR:-}"
[ -n "$runtime" ] && rm -f "$runtime/lyresbird.sock" "$runtime/lyresbird.sock.lock"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$(dirname "$DESKTOP_FILE")" 2>/dev/null || true

if [ ${#removed[@]} -eq 0 ]; then
    echo "Lyresbird was not installed for this user; nothing was removed."
else
    echo "Removed:"
    for r in "${removed[@]}"; do printf '  %s\n' "$r"; done
fi
echo "Your recordings were not touched (by default they are in the Music folder, in the Lyresbird subfolder)."
