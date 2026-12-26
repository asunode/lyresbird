"""The GNOME keyboard shortcut with real key presses. Marked `desktop`: it needs a GNOME session, gsettings and
write access to /dev/uinput.

A free, temporary key combination is used (never the default key), and the shortcut points to a small wrapper
that starts the app with test settings (offscreen, private socket, recordings in the test folder), so no window
appears on the desktop. It is installed under a test path of its own (never the path of the user's own Lyresbird
shortcut) and removed at the end; the user's shortcut and other custom shortcuts are checked to be unchanged.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import time

import pytest

from lyresbird.ui import shortcut as ks

from . import helpers as h
from .virtual_keyboard import VirtualKeyboard, available

pytestmark = [pytest.mark.desktop,
              pytest.mark.skipif(not shutil.which("gsettings") or not available(),
                                 reason="needs gsettings and write access to /dev/uinput")]

CANDIDATES = [("<Super><Shift><Alt>F9", ("super", "shift", "alt", "f9")),
              ("<Super><Shift><Alt>F10", ("super", "shift", "alt", "f10")),
              ("<Super><Shift><Alt>F11", ("super", "shift", "alt", "f11")),
              ("<Super><Shift><Alt>F12", ("super", "shift", "alt", "f12"))]


class ExternalApp(h.App):
    """An app instance started by GNOME (not by the test), reached over its test socket."""

    def __init__(self, workdir: Path, env: dict, system_output: str):
        self.name, self.workdir, self.env, self.system_output = "desktop", workdir, env, system_output
        self.socket = env["LYRESBIRD_SOCKET"]
        self.opener = Path(env["LYRESBIRD_OPENER_LOG"])
        self.settings = Path(env["LYRESBIRD_SETTINGS"])
        self.folder = workdir / "recordings"
        self.trash = workdir / "data" / "Trash"

        class _P:
            pid = 0

            def poll(self):
                return None
        self.p = _P()

    def children(self):
        self.p.pid = self.status()["pid"]
        return super().children()


def user_shortcut() -> dict:
    """The installed app's own shortcut (the real path), as the user set it up."""
    return {k: ks.gs("get", f"{ks.CUSTOM}:{REAL_PATH}", k) for k in ("name", "command", "binding")}


REAL_PATH = ks.PATH


def test_shortcut_with_real_key_presses(browser, sink, workdir, report, monkeypatch):
    # The test installs and removes its temporary shortcut under a path of its own: the app's real path
    # (custom-keybindings/lyresbird/) may hold the user's own Lyresbird shortcut, which must stay as it is.
    monkeypatch.setattr(ks, "PATH", REAL_PATH.rstrip("/") + "-test/")
    real_before, real_listed = user_shortcut(), REAL_PATH in ks.custom_paths()
    key, keys = next(((k, ks_) for k, ks_ in CANDIDATES if not ks.check(k)), (None, None))
    if key is None:
        pytest.skip("no free temporary key combination")
    paths_before = ks.custom_paths()
    report.update(key=key, custom_paths_before=paths_before,
                  default_key_users=[f"{s} {k}" for s, k, _ in ks.check(ks.DEFAULT_KEY)])
    # the default key: if it is taken, install refuses and changes nothing
    if report["default_key_users"]:
        with pytest.raises(ks.KeyTaken):
            ks.install(ks.DEFAULT_KEY)
        assert ks.custom_paths() == paths_before
    log = workdir / "launches.txt"
    env = {"LYRESBIRD_SOCKET": str(workdir / "desktop.sock"), "LYRESBIRD_TEST_CHANNEL": "1",
           "LYRESBIRD_SETTINGS": str(workdir / "desktop.settings.json"), "LYRESBIRD_TEST_RUN": h.RUN_ID,
           "LYRESBIRD_OPENER_LOG": str(workdir / "desktop.opener.txt"), "LYRESBIRD_PERSISTENT": "1",
           "LYRESBIRD_TEST_APP_PID": str(browser.pid), "LYRESBIRD_TRAY": "none", "QT_QPA_PLATFORM": "offscreen",
           "XDG_DATA_HOME": str(workdir / "data")}
    scope = "systemd-run --user --scope -q -p MemoryMax=1G -p MemorySwapMax=0 " if shutil.which("systemd-run") else ""
    (workdir / "data").mkdir(exist_ok=True)
    wrapper = workdir / "shortcut-wrapper.sh"
    wrapper.write_text("#!/bin/sh\n"
                       f'date +%s.%N >> {shlex.quote(str(log))}\n'
                       + "".join(f"export {k}={shlex.quote(v)}\n" for k, v in env.items())
                       + f"cd {shlex.quote(str(h.ROOT))}\n"
                       + f"exec {scope}{shlex.quote(h.PY)} -m lyresbird.ui --shortcut --recordings-dir "
                         f"{shlex.quote(str(workdir / 'recordings'))} --system-output {shlex.quote(sink.name)}\n")
    wrapper.chmod(0o755)
    a = ExternalApp(workdir, env, sink.name)
    browser.cmd("open A 500 Desktop shortcut")
    serial = browser.serial("Desktop shortcut")

    def socket_ready(timeout=12.0):
        t = time.monotonic()
        while time.monotonic() - t < timeout:
            try:
                a.status()
                return round(time.monotonic() - t, 2)
            except (OSError, ValueError):
                h.pause(0.05)
        return None

    try:
        report["install"] = ks.install(key, cmd=str(wrapper))
        h.pause(1.5)
        with VirtualKeyboard() as kb:
            # 1) the app is closed: the key starts it and opens the panel
            kb.press(*keys)
            ready = socket_ready()
            d = a.wait(lambda d: d["panel_open"], 8, "the panel did not open") if ready is not None else {}
            report["closed"] = {"socket_seconds": ready, "panel_open": d.get("panel_open"),
                                "action": (d.get("last_shortcut") or {}).get("action")}
            # 2) while recording: the key stops it and the finish window opens
            a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 8, "no row")
            a.choose(serial)
            a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "no recording")
            h.pause(1.5)
            t = time.monotonic()
            kb.press(*keys)
            d = a.wait(lambda d: d["finish_visible"], 10, "no finish window")
            report["while_recording"] = {"finish_seconds": round(time.monotonic() - t, 2),
                                         "action": d["last_shortcut"].get("action"), "recording": d["recording"],
                                         "valid": d["last_result"]["valid_wav"]}
            a.close_finish()
            # 3) two quick presses while recording: one stop, no new recording
            h.pause(1.2)
            a.cmd_("show")
            a.wait(lambda d: d["panel_open"] and any(r["key"] == str(serial) for r in d["rows"]), 8, "panel")
            a.choose(serial)
            a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "no recording")
            h.pause(1.5)
            kb.press(*keys)
            time.sleep(0.15)
            kb.press(*keys)
            a.wait(lambda d: d["finish_visible"], 10, "no finish window")
            h.pause(1.5)
            d = a.status()
            report["two_quick_presses"] = {"finish": d["finish_visible"], "panel": d["panel_open"],
                                           "recording": d["recording"], "recorders": a.children()["recorder"],
                                           "apps": len(h.app_processes()),
                                           "files": sorted(f.name for f in a.folder.glob("*.wav"))}
            a.request({"command": "quit"}, 2)
            end = time.monotonic() + 10
            while h.app_processes() and time.monotonic() < end:
                h.pause(0.1)
    finally:
        end = time.monotonic() + 10
        while h.app_processes() and time.monotonic() < end:
            try:
                a.request({"command": "quit"}, 1)
            except Exception:
                pass
            h.pause(0.3)
        for pid in h.app_processes():
            os.kill(pid, signal.SIGTERM)
        report["remove"] = ks.remove()
        report["custom_paths_after"] = ks.custom_paths()
        report["key_free_after"] = not ks.check(key)
        browser.cmd("close A")
    report["launches"] = len(log.read_text().splitlines()) if log.exists() else 0
    report["leftover"] = h.leftover_processes()
    c, r, q = report["closed"], report["while_recording"], report["two_quick_presses"]
    assert c["socket_seconds"] is not None and c["panel_open"] and c["action"] == "panel"
    assert r["action"] == "stop" and r["recording"] is None and r["valid"]
    assert q["finish"] and not q["panel"] and q["recording"] is None and q["recorders"] == 0
    assert q["apps"] == 1 and len(q["files"]) == 2
    assert report["custom_paths_after"] == paths_before and report["key_free_after"]
    assert user_shortcut() == real_before and (REAL_PATH in ks.custom_paths()) == real_listed
    assert not report["leftover"]
