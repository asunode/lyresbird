#!/usr/bin/env bash
# Installs Lyresbird for the current user: a Python virtual environment, a menu entry and an icon.
# Nothing is installed system-wide and no system packages are installed; missing ones are only named.
#
#   ./install.sh                 install or update
#   ./install.sh --shortcut      also add the keyboard shortcut Super+Shift+R (GNOME)
#   ./install.sh --shortcut KEY  ... with another key, for example '<Super><Alt>r'
#
# If the key is already in use, the shortcut is not added and the existing one is left unchanged.
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/lyresbird"
VENV="$APP_DIR/venv"
DESKTOP_FILE="$DATA_HOME/applications/lyresbird.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/lyresbird.svg"
PYTHON="${PYTHON:-python3}"

want_shortcut=0
shortcut_key=""
while [ $# -gt 0 ]; do
    case "$1" in
        --shortcut)
            want_shortcut=1
            if [ $# -gt 1 ] && [ "${2#-}" = "$2" ]; then shortcut_key="$2"; shift; fi ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)
            echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

missing=()      # required
optional=()     # the app works without these, with less
note() { printf '  %s\n' "$*"; }

echo "Checking requirements…"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    missing+=("Python 3.10 or newer (Debian/Ubuntu package: python3)")
elif ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    missing+=("Python 3.10 or newer; found $("$PYTHON" -V 2>&1)")
elif ! "$PYTHON" -c 'import venv, ensurepip' 2>/dev/null; then
    missing+=("the Python venv module (Debian/Ubuntu package: python3-venv)")
fi
for tool in pw-record pw-dump; do
    command -v "$tool" >/dev/null 2>&1 || missing+=("$tool from PipeWire (Debian/Ubuntu package: pipewire-bin)")
done
command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1 ||
    optional+=("ffmpeg and ffprobe (package: ffmpeg): needed for MP3 and FLAC; WAV works without them")
command -v pw-cat >/dev/null 2>&1 ||
    optional+=("pw-cat from PipeWire (package: pipewire-bin): needed to listen in the waveform viewer")
command -v gdbus >/dev/null 2>&1 ||
    optional+=("gdbus (package: libglib2.0-bin): needed to show song titles from media players")
/usr/bin/python3 -c 'import gi; gi.require_version("Gio", "2.0"); from gi.repository import Gio' 2>/dev/null ||
    optional+=("python3-gi for /usr/bin/python3 (package: python3-gi): needed for the elapsed time in the top bar")
command -v setpriv >/dev/null 2>&1 ||
    optional+=("setpriv (package: util-linux): stops helper processes if the app crashes")
if [ "$want_shortcut" = 1 ] && ! command -v gsettings >/dev/null 2>&1; then
    optional+=("gsettings (package: libglib2.0-bin): needed for the keyboard shortcut; it will be skipped")
    want_shortcut=0
fi
if command -v pw-dump >/dev/null 2>&1 && ! timeout 5 pw-dump >/dev/null 2>&1; then
    optional+=("a running PipeWire session: pw-dump could not reach PipeWire (is this a desktop session?)")
fi

if [ ${#missing[@]} -gt 0 ]; then
    echo "Lyresbird can't be installed yet. Please install these first:" >&2
    for m in "${missing[@]}"; do note "$m" >&2; done
    exit 1
fi
if [ ${#optional[@]} -gt 0 ]; then
    echo "Optional components that are missing (installation continues):"
    for m in "${optional[@]}"; do note "$m"; done
fi

echo "Creating the virtual environment in $VENV…"
mkdir -p "$APP_DIR"
"$PYTHON" -m venv "$VENV"
echo "Installing Lyresbird and PySide6 into it (this downloads PySide6, about 80 MB)…"
PIP_NO_CACHE_DIR=1 "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --no-cache-dir --upgrade "$SOURCE_DIR"

echo "Checking that the app starts…"
if ! QT_QPA_PLATFORM=offscreen "$VENV/bin/python" -c 'import lyresbird.ui.app' 2>"$APP_DIR/check.log"; then
    echo "The app could not be loaded. Details:" >&2
    cat "$APP_DIR/check.log" >&2
    exit 1
fi
rm -f "$APP_DIR/check.log"

echo "Adding the menu entry and the icon…"
mkdir -p "$(dirname "$DESKTOP_FILE")" "$(dirname "$ICON_FILE")"
install -m 644 "$SOURCE_DIR/lyresbird/data/lyresbird.svg" "$ICON_FILE"
exec_line="\"$VENV/bin/lyresbird\""
sed "s|@EXEC@|${exec_line//|/\\|}|" "$SOURCE_DIR/lyresbird/data/lyresbird.desktop.in" > "$DESKTOP_FILE.tmp"
mv "$DESKTOP_FILE.tmp" "$DESKTOP_FILE"
chmod 644 "$DESKTOP_FILE"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$(dirname "$DESKTOP_FILE")" 2>/dev/null || true
[ -f "$DATA_HOME/icons/hicolor/index.theme" ] && command -v gtk-update-icon-cache >/dev/null 2>&1 &&
    gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" 2>/dev/null || true

if [ "$want_shortcut" = 1 ]; then
    echo "Adding the keyboard shortcut…"
    set +e
    "$VENV/bin/python" -m lyresbird.ui.shortcut install ${shortcut_key:+"$shortcut_key"} >/dev/null
    code=$?
    set -e
    case "$code" in
        0) note "Shortcut added: ${shortcut_key:-<Super><Shift>r}" ;;
        3) note "The shortcut was not added (see above). Run ./install.sh --shortcut KEY with a free key." ;;
        *) note "The shortcut could not be added (exit code $code)." ;;
    esac
fi

echo
echo "Lyresbird is installed. Open it from the app menu, or run:"
note "$VENV/bin/lyresbird"
echo "Recordings are saved in the Music folder, in the Lyresbird subfolder."
echo "To uninstall: $SOURCE_DIR/uninstall.sh (your recordings are kept)."
