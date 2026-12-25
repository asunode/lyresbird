"""Per-user locations (XDG), shared by the recorder and the user interface.

- Recordings: the user's Music folder (XDG_MUSIC_DIR from ``user-dirs.dirs``, else ``~/Music``) / ``Lyresbird``.
- Settings: ``$XDG_CONFIG_HOME/lyresbird/settings.json``.
- Single-instance socket and lock: ``$XDG_RUNTIME_DIR/lyresbird.sock`` and ``lyresbird.sock.lock``.
- Waveform cache: ``$XDG_CACHE_HOME/lyresbird/waveforms`` (size-limited; safe to delete).
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex

from . import APP_ID, APP_NAME


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")


def waveform_cache_dir() -> Path:
    return cache_home() / APP_ID / "waveforms"


def music_dir() -> Path:
    """XDG_MUSIC_DIR as `xdg-user-dirs` stores it; falls back to ~/Music."""
    if os.environ.get("XDG_MUSIC_DIR"):
        return Path(os.environ["XDG_MUSIC_DIR"]).expanduser()
    try:
        text = (config_home() / "user-dirs.dirs").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("XDG_MUSIC_DIR="):
            continue
        try:
            value = shlex.split(line.split("=", 1)[1])[0]
        except (ValueError, IndexError):
            break
        value = value.replace("$HOME", str(Path.home()))
        path = Path(value).expanduser()
        if path.is_absolute() and path != Path.home():
            return path
        break
    return Path.home() / "Music"


def recordings_dir() -> Path:
    return music_dir() / APP_NAME


def settings_file() -> Path:
    return config_home() / APP_ID / "settings.json"


def socket_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/{APP_ID}-{os.getuid()}"
    return os.environ.get("LYRESBIRD_SOCKET") or os.path.join(runtime, f"{APP_ID}.sock")
