"""Recording file names and file operations (rename, Trash).

A new recording is named `Title_YYYY-MM-DD_HH-MM.wav` when the media title is known, otherwise
`App_YYYY-MM-DD_HH-MM.wav`; for example `Video-title_2026-12-25_16-22.wav`, `Google-Chrome_2026-12-25_16-22.wav`.
- Letters are transliterated to ASCII (accents are dropped; ı→i, ß→ss, ø→o …).
- Everything other than letters and digits becomes "-"; runs of "-" collapse into one.
- The title is at most 40 characters and the app name at most 24; both are shortened at a word boundary.
- If the title is unknown only the app name is used.
- Existing files are never overwritten: the recorder opens the file exclusively (O_EXCL) and a clash adds
  `_2`, `_3` …
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import re
import unicodedata

from .i18n import tr

# Latin letters that NFKD does not decompose into an ASCII letter plus a combining mark.
TRANSLIT = str.maketrans({"\u0131": "i", "\u00df": "ss", "\u00e6": "ae", "\u00c6": "AE", "\u00f8": "o",
                          "\u00d8": "O", "\u0142": "l", "\u0141": "L", "\u0111": "d", "\u0110": "D",
                          "\u00fe": "th", "\u00de": "Th", "\u00f0": "d", "\u00d0": "D", "\u0153": "oe",
                          "\u0152": "OE"})
TITLE_LENGTH = 40
APP_LENGTH = 24
SYSTEM_NAME = "System-audio"
FALLBACK_NAME = "Recording"
# not a title but the stream's generic name (e.g. Chrome "Playback")
GENERIC_TITLES = {"playback", "audio stream", "audiostream", "audio", "output", "sound", "simple dsp",
                  "default", "(unknown title)"}
MAX_NAME_BYTES = 255
EXTENSIONS = (".wav", ".mp3", ".flac")


def clean(text: str, length: int) -> str:
    """A file-name-safe part: ASCII letters/digits and "-", shortened at a word boundary."""
    m = (text or "").translate(TRANSLIT)
    m = unicodedata.normalize("NFKD", m).encode("ascii", "ignore").decode()
    m = re.sub(r"[^A-Za-z0-9]+", "-", m).strip("-")
    if len(m) > length:
        cut = m[:length + 1]
        i = cut.rfind("-")
        m = cut[:i] if i >= length // 2 else m[:length]
        m = m.strip("-")
    return m


def recording_name(folder: Path, app: str, title: str = "", when: dt.datetime | None = None) -> Path:
    when = when or dt.datetime.now()
    a = clean(app, APP_LENGTH) or FALLBACK_NAME
    t = "" if (title or "").strip().lower() in GENERIC_TITLES else clean(title, TITLE_LENGTH)
    # do not repeat the app name as the title (e.g. "Firefox")
    if t and t.lower() == a.lower():
        t = ""
    base = f"{t or a}_{when:%Y-%m-%d_%H-%M}"
    # If a WAV, MP3 or FLAC with this name exists, pick the next suffix (so it does not clash with an older converted
    # recording). The recorder still opens the file exclusively; this is only a suggestion.
    for n in range(1, 1000):
        stem = base if n == 1 else f"{base}_{n}"
        if not any((folder / (stem + ext)).exists() for ext in EXTENSIONS):
            return folder / (stem + ".wav")
    return folder / (base + ".wav")


class NameError_(ValueError):
    """A file name the user typed was rejected; `code` is the i18n key, str() is the translated message."""

    def __init__(self, code: str, **values):
        super().__init__(tr(code, **values))
        self.code = code


def check_name(old: Path, new_name: str) -> Path:
    """Validates the name the user typed and returns the target path (the file's extension is kept)."""
    name = (new_name or "").strip()
    ext = old.suffix.lower() or ".wav"
    if name.lower().endswith(ext):
        name = name[:-len(ext)].rstrip()
    if not name:
        raise NameError_("name.empty")
    if "/" in name or "\0" in name:
        raise NameError_("name.slash")
    if name.startswith("."):
        raise NameError_("name.dot")
    target = old.with_name(name + old.suffix)
    if len(target.name.encode("utf-8")) > MAX_NAME_BYTES:
        raise NameError_("name.too_long")
    return target


def rename(old: Path, new_name: str) -> Path:
    """Renames without overwriting an existing file. Does nothing if the name is the same."""
    target = check_name(old, new_name)
    if target == old:
        return old
    if target.exists() or target.is_symlink():
        raise NameError_("name.exists")
    try:
        os.link(old, target)          # FileExistsError if the target exists: never overwrites
    except FileExistsError:
        raise NameError_("name.exists") from None
    except OSError:
        # hard links not supported: the race window is small, existence was checked above
        if target.exists():
            raise NameError_("name.exists") from None
        os.rename(old, target)
        return target
    os.unlink(old)
    return target


def move_to_trash(path: Path) -> Path:
    """Moves the file to the Trash (freedesktop Trash, Qt's QFile.moveToTrash). Returns the path in the Trash."""
    from PySide6.QtCore import QFile
    f = QFile(str(path))
    if not f.moveToTrash():
        raise OSError(tr("name.trash_failed", error=f.errorString()))
    return Path(f.fileName())


def restore_from_trash(trashed: Path, original: Path) -> Path:
    """Puts a trashed file back in its original place (without overwriting) and removes its .trashinfo."""
    if original.exists():
        raise NameError_("name.restore_exists")
    try:
        os.link(trashed, original)
        os.unlink(trashed)
    except OSError:
        if original.exists():
            raise NameError_("name.restore_exists") from None
        os.rename(trashed, original)
    info = trashed.parent.parent / "info" / (trashed.name + ".trashinfo")
    try:
        info.unlink()
    except OSError:
        pass
    return original


def size_text(n: int) -> str:
    """Same as the Files app (GLib g_format_size): decimal units (1 kB = 1000, 1 MB = 1,000,000 bytes),
    one decimal place. E.g. 11590776 → "11.6 MB", 288044 → "288.0 kB"."""
    if n < 1000:
        return tr("size.bytes", n=n)
    value = float(n)
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        value /= 1000
        if value < 1000 or unit == "PB":
            break
    return f"{value:.1f} {unit}".replace(".", tr("size.decimal_point"))
