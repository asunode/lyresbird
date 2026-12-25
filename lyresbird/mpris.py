"""Reads the titles of playing media over MPRIS (D-Bus). Only the `gdbus` command is used."""
from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess


@dataclass
class Player:
    name: str
    pid: int
    title: str
    status: str  # Playing / Paused / Stopped


def _gdbus(*args: str, timeout: float = 1.0) -> str:
    return subprocess.run(["gdbus", "call", "--session", *args], capture_output=True, text=True,
                          timeout=timeout, check=True).stdout


def players() -> list[Player]:
    names = re.findall(r"'(org\.mpris\.MediaPlayer2\.[^']+)'",
                       _gdbus("-d", "org.freedesktop.DBus", "-o", "/org/freedesktop/DBus",
                              "-m", "org.freedesktop.DBus.ListNames"))
    result = []
    for name in names:
        try:
            pid = int(re.search(r"uint32 (\d+)", _gdbus("-d", "org.freedesktop.DBus", "-o", "/org/freedesktop/DBus", "-m",
                                               "org.freedesktop.DBus.GetConnectionUnixProcessID", name))[1])
            props = _gdbus("-d", name, "-o", "/org/mpris/MediaPlayer2", "-m", "org.freedesktop.DBus.Properties.GetAll",
                           "org.mpris.MediaPlayer2.Player")
        except Exception:
            continue
        title = re.search(r"'xesam:title': <(['\"])(.*?)\1>", props)
        status = re.search(r"'PlaybackStatus': <'(\w+)'>", props)
        result.append(Player(name, pid, title[2] if title else "", status[1] if status else ""))
    return result


def ancestors(pid: int) -> set[int]:
    """The process itself and all of its ancestors (read from /proc)."""
    result = set()
    while pid > 1 and pid not in result:
        result.add(pid)
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return result
