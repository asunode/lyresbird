"""Optional GNOME custom keyboard shortcut (user level): check / install / remove / show.

  python -m lyresbird.ui.shortcut check [KEY]     # is the key used by another shortcut?
  python -m lyresbird.ui.shortcut install [KEY]   # default <Super><Shift>r; refuses if the key is taken
  python -m lyresbird.ui.shortcut remove          # removes only this app's shortcut
  python -m lyresbird.ui.shortcut show

The shortcut is added to the `org.gnome.settings-daemon.plugins.media-keys` custom shortcut list under its own path
(/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/lyresbird/). Other custom shortcuts are never
touched. If the key is already used by any shortcut (system, extension or custom), nothing is changed and the
conflict is reported together with free alternatives. Only `gsettings` is used; this module does not import Qt.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM = SCHEMA + ".custom-keybinding"
PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/lyresbird/"
NAME = "Lyresbird"
DEFAULT_KEY = "<Super><Shift>r"
# suggested when the wanted key is taken (only suggested, never chosen automatically)
ALTERNATIVES = ["<Super><Alt>r", "<Control><Super>r", "<Super><Shift>l", "<Super><Alt>l", "<Control><Alt>r"]
ALIASES = {"primary": "control", "ctrl": "control", "control": "control", "shift": "shift", "alt": "alt",
           "mod1": "alt", "super": "super", "mod4": "super", "meta": "meta", "hyper": "hyper"}


class KeyTaken(RuntimeError):
    def __init__(self, key: str, users: list[str], free: list[str]):
        super().__init__(f"{key} is already used by: {', '.join(users)}")
        self.key, self.users, self.free = key, users, free


def command() -> str:
    """The command the shortcut runs: the launcher next to this Python, with --shortcut."""
    launcher = Path(sys.executable).with_name("lyresbird")
    if launcher.exists():
        return f"{shlex.quote(str(launcher))} --shortcut"
    return f"{shlex.quote(sys.executable)} -m lyresbird.ui --shortcut"


def gs(*args, schemadir: str | None = None) -> str:
    cmd = ["gsettings"] + (["--schemadir", schemadir] if schemadir else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}: {r.stderr.strip()}")
    return r.stdout.strip()


def parse_list(text: str) -> list[str]:
    text = text.strip()
    if text.startswith("@as "):
        text = text[4:]
    try:
        v = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return []
    return [x for x in v if isinstance(x, str)] if isinstance(v, (list, tuple)) else [v] if isinstance(v, str) else []


def normalize(accel: str) -> tuple[frozenset, str] | None:
    """'<Shift><Super>R' → ({'shift','super'}, 'r'). None if empty or invalid."""
    m = re.fullmatch(r"((?:<[^>]+>)*)(.+)", accel.strip())
    if not m or not m.group(2):
        return None
    mods = frozenset(ALIASES.get(x.lower(), x.lower()) for x in re.findall(r"<([^>]+)>", m.group(1)))
    return mods, m.group(2).strip().lower()


def custom_paths() -> list[str]:
    return parse_list(gs("get", SCHEMA, "custom-keybindings"))


def all_shortcuts() -> list[tuple[str, str, str]]:
    """(schema, key, accelerator) from system schemas, the user's extension schemas and custom shortcuts."""
    rows = []
    schema_dirs = [None] + [str(p) for p in (Path.home() / ".local/share/gnome-shell/extensions").glob("*/schemas")
                            if (p / "gschemas.compiled").exists()]
    for sd in schema_dirs:
        try:
            out = gs("list-recursively", schemadir=sd)
        except RuntimeError:
            continue
        for s in out.splitlines():
            p = s.split(" ", 2)
            if len(p) == 3 and "<" in p[2]:
                for accel in parse_list(p[2]):
                    rows.append((p[0], p[1], accel))
    for path in custom_paths():
        try:
            accels = parse_list(gs("get", f"{CUSTOM}:{path}", "binding"))
            name = parse_list(gs("get", f"{CUSTOM}:{path}", "name"))
        except RuntimeError:
            continue
        for accel in accels:
            rows.append((f"custom:{path}", (name or [""])[0], accel))
    return rows


def check(key: str) -> list[tuple[str, str, str]]:
    """Shortcuts that use the key (this app's own shortcut excluded)."""
    wanted = normalize(key)
    return [(s, k, a) for s, k, a in all_shortcuts() if normalize(a) == wanted and s != f"custom:{PATH}"]


def free_alternatives(exclude: str = "") -> list[str]:
    return [a for a in ALTERNATIVES if normalize(a) != normalize(exclude) and not check(a)]


def install(key: str = DEFAULT_KEY, cmd: str | None = None) -> dict:
    """Adds (or updates) this app's shortcut. Raises KeyTaken without changing anything if the key is used."""
    if normalize(key) is None:
        raise ValueError(f"invalid key: {key!r}")
    users = check(key)
    if users:
        raise KeyTaken(key, [f"{s} {k}".strip() for s, k, _ in users], free_alternatives(key))
    before = custom_paths()
    gs("set", f"{CUSTOM}:{PATH}", "name", NAME)
    gs("set", f"{CUSTOM}:{PATH}", "command", cmd or command())
    gs("set", f"{CUSTOM}:{PATH}", "binding", key)
    if PATH not in before:
        gs("set", SCHEMA, "custom-keybindings", str(before + [PATH]))
    return {"key": key, "command": cmd or command(), "list_before": before, "list_after": custom_paths()}


def remove() -> dict:
    before = custom_paths()
    rest = [p for p in before if p != PATH]
    if rest == before and not any(parse_list(gs("get", f"{CUSTOM}:{PATH}", "binding"))):
        return {"removed": False, "list_before": before, "list_after": before}   # nothing to do, nothing written
    if rest != before:
        gs("set", SCHEMA, "custom-keybindings", str(rest) if rest else "@as []")
    for k in ("name", "command", "binding"):
        gs("reset", f"{CUSTOM}:{PATH}", k)
    return {"removed": rest != before, "list_before": before, "list_after": custom_paths()}


def show() -> dict:
    return {"list": custom_paths(), "installed": PATH in custom_paths(),
            "name": gs("get", f"{CUSTOM}:{PATH}", "name"), "key": gs("get", f"{CUSTOM}:{PATH}", "binding"),
            "command": gs("get", f"{CUSTOM}:{PATH}", "command")}


def main() -> int:
    a = sys.argv[1:] or ["show"]
    try:
        if a[0] == "check":
            print(json.dumps(check(a[1] if len(a) > 1 else DEFAULT_KEY), ensure_ascii=False))
        elif a[0] == "install":
            print(json.dumps(install(a[1] if len(a) > 1 else DEFAULT_KEY), ensure_ascii=False, indent=1))
        elif a[0] == "remove":
            print(json.dumps(remove(), ensure_ascii=False))
        elif a[0] == "show":
            print(json.dumps(show(), ensure_ascii=False, indent=1))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except KeyTaken as e:
        print(f"The key {e.key} is already in use by: {', '.join(e.users)}.", file=sys.stderr)
        print("No shortcut was added and the existing one was left unchanged.", file=sys.stderr)
        if e.free:
            print(f"Free keys you could use instead: {', '.join(e.free)}", file=sys.stderr)
        return 3
    except FileNotFoundError:
        print("gsettings was not found; the keyboard shortcut needs GNOME (gsettings).", file=sys.stderr)
        return 4
    except (RuntimeError, ValueError) as e:
        print(f"Shortcut error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
