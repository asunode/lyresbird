"""Persistent user settings (for now only the recording format).

Location: $LYRESBIRD_SETTINGS (tests) or $XDG_CONFIG_HOME/lyresbird/settings.json (~/.config/lyresbird/settings.json).
If the file is missing or broken the defaults are used; writes go to a temporary file followed by a rename.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import paths

DEFAULTS = {"format": "wav"}
FORMATS = ("wav", "mp3", "flac")


def path() -> Path:
    if os.environ.get("LYRESBIRD_SETTINGS"):
        return Path(os.environ["LYRESBIRD_SETTINGS"])
    return paths.settings_file()


def load() -> dict:
    d = dict(DEFAULTS)
    try:
        j = json.loads(path().read_text(encoding="utf-8"))
        if isinstance(j, dict):
            d.update(j)
    except (OSError, ValueError):
        pass
    if d.get("format") not in FORMATS:
        d["format"] = "wav"
    return d


def save(d: dict) -> None:
    p = path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass
