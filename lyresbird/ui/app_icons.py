"""Application icons: finds the application's own icon from the audio stream's properties.

Order: the stream's `application.icon-name` (PipeWire's key; `application.icon_name` is the PulseAudio
spelling) → a .desktop file match (application id, binary name, StartupWMClass, application name) → None if not found (the panel draws a letter icon).
.desktop files: ~/.local/share/applications, XDG_DATA_DIRS, snap and flatpak exports.
"""
from __future__ import annotations

import configparser
import os
from pathlib import Path
import shlex
import subprocess

from PySide6.QtGui import QIcon


def _data_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    others = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    dirs = [home] + [Path(p) for p in others.split(":") if p]
    for extra in ("/var/lib/snapd/desktop", "/var/lib/flatpak/exports/share",
                  str(Path.home() / ".local/share/flatpak/exports/share")):
        if Path(extra) not in dirs:
            dirs.append(Path(extra))
    return dirs


def prepare_theme() -> None:
    """Sets up Qt's icon theme search paths (they are empty in offscreen mode)."""
    paths = [str(Path.home() / ".icons")] + [str(d / "icons") for d in _data_dirs()]
    current = list(QIcon.themeSearchPaths())
    QIcon.setThemeSearchPaths(current + [p for p in paths if p not in current and Path(p).is_dir()])
    QIcon.setFallbackSearchPaths([p for p in ("/usr/share/pixmaps",) if Path(p).is_dir()])
    if not QIcon.themeName() or QIcon.themeName() == "hicolor":
        name = ""
        try:
            name = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "icon-theme"],
                                  capture_output=True, text=True, timeout=2).stdout.strip().strip("'")
        except (OSError, subprocess.SubprocessError):
            pass
        QIcon.setThemeName(name or "Adwaita")
    if not QIcon.fallbackThemeName():
        QIcon.setFallbackThemeName("hicolor")


class IconFinder:
    def __init__(self):
        self._index: dict[str, str] | None = None
        self._cache: dict[tuple, QIcon | None] = {}

    def _build_index(self) -> dict[str, str]:
        index: dict[str, str] = {}
        for data in _data_dirs():
            d = data / "applications"
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.desktop")):
                c = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    c.read(f, encoding="utf-8")
                    g = c["Desktop Entry"]
                except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
                    continue
                icon = g.get("Icon", "").strip()
                if not icon:
                    continue
                keys = {f.stem.lower(), f.stem.lower().split("_", 1)[-1]}
                if "." in f.stem:
                    keys.add(f.stem.rsplit(".", 1)[-1].lower())
                if g.get("StartupWMClass"):
                    keys.add(g["StartupWMClass"].strip().lower())
                try:
                    exe = shlex.split(g.get("Exec", ""))
                except ValueError:
                    exe = []
                for part in exe[:3]:
                    if part.startswith("%") or part in ("env",) or "=" in part:
                        continue
                    keys.add(Path(part).name.lower())
                    break
                if g.get("Name"):
                    keys.add(g["Name"].strip().lower())
                for k in keys:
                    index.setdefault(k, icon)   # the user's directory comes first, so it wins
        return index

    def find(self, props: dict) -> tuple[QIcon | None, tuple]:
        candidates = []
        for k in ("application.icon-name", "application.icon_name", "pipewire.access.portal.app_id", "application.id",
                  "application.process.binary", "application.name"):
            v = str(props.get(k) or "").strip()
            if v:
                candidates.append((k, v))
        key = tuple(v for _, v in candidates)
        if key in self._cache:
            return self._cache[key], key
        icon = None
        for k, v in candidates:
            if k in ("application.icon-name", "application.icon_name"):
                icon = self._icon(v)
            else:
                if self._index is None:
                    self._index = self._build_index()
                name = self._index.get(v.lower()) or self._index.get(v.lower().rsplit(".", 1)[-1])
                icon = self._icon(name) if name else None
                if icon is None:
                    icon = self._icon(v.lower())
            if icon is not None:
                break
        self._cache[key] = icon
        return icon, key

    @staticmethod
    def _icon(name: str) -> QIcon | None:
        if not name:
            return None
        if name.startswith("/"):
            return QIcon(name) if Path(name).is_file() else None
        if QIcon.hasThemeIcon(name):
            return QIcon.fromTheme(name)
        return None
