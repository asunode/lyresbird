"""Takes the screenshots used in the README and saves them in docs/screenshots.

    python tools/screenshots.py [--all] [OUTPUT_DIR]

Every window is drawn in the light and the dark theme; only the images the README uses are kept (README_IMAGES).
With --all every image is kept, for checking all windows and both themes.

Needs a PipeWire session (the sources play on a virtual output, nothing is heard) and the system Python with
python3-gi and GStreamer for the fake player. The app runs offscreen and the images come from QWidget.grab, so no
window appears on the desktop. App and song names are made up. Prints the texts that had to be shortened.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.pipewire import helpers as h  # noqa: E402
from tests.pipewire.playback import music_wav  # noqa: E402

ARGS = [a for a in sys.argv[1:] if a != "--all"]
KEEP_ALL = "--all" in sys.argv[1:]
OUT = Path(ARGS[0]).resolve() if ARGS else ROOT / "docs" / "screenshots"
# The images README.md shows (keep the two in step).
README_IMAGES = {"panel_light", "panel_dark", "recording_dark", "finish_light", "viewer_dark"}
WORK = ROOT / "tests" / "results" / "screenshots-work"


def main() -> int:
    shutil.rmtree(WORK, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    h.GUARD.start()
    shots: dict = {}

    def both(a, target, name):
        r = a.in_both_themes(target, OUT, name)
        shots[name] = {t: {"size": v.get("size"), "elided": v.get("elided_texts")} for t, v in r.items()}

    # A made-up home folder, so the panel shows "~/Music/Lyresbird" and no real path.
    home = WORK / "home"
    (home / "Music" / "Lyresbird").mkdir(parents=True)
    with h.VirtualSink(description="Built-in Audio Analog Stereo") as sink:
        player = h.FakeBrowser(app="Tunebox", max_seconds=600, icon="multimedia-audio-player")
        try:
            player.cmd("open A 500 Morning Tide — Harbor Lights")
            player.cmd("open B 700 Paper Planets — Quiet Orbit")
            player.cmd("open C 900 Lo-fi Study Mix, Vol. 3")
            player.serial("Morning Tide — Harbor Lights")
            player.cmd("pause C")
            a = h.App("shots", WORK, sink.name, player.pid, persistent=True, folder=home / "Music" / "Lyresbird",
                      extra_env={"LYRESBIRD_FINISH_MS": "600000", "HOME": str(home),
                                 "XDG_CACHE_HOME": str(home / ".cache"), "LYRESBIRD_PLAYBACK_TARGET": sink.name})
            a.folder.mkdir(parents=True, exist_ok=True)
            for i, (name, sec) in enumerate([("Evening-Rain_2026-12-24_21-10.flac", 95),
                                             ("Paper-Planets_2026-12-25_09-02.mp3", 252),
                                             ("Morning-Tide_2026-12-25_10-15.wav", 214)]):
                h.subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                                  f"anullsrc=r=48000:cl=stereo:d={sec}", str(a.folder / name)], check=True, timeout=120)
                h.subprocess.run(["touch", "-d", f"-{(3 - i) * 10} minutes", str(a.folder / name)], check=True)
            a.wait(lambda d: len(d["rows"]) == 3 and len(d["recent"]) == 3, 10, "panel rows")
            h.pause(1.5)
            both(a, "panel", "panel")
            serial = player.serial("Morning Tide — Harbor Lights")
            a.choose(serial)
            a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording")
            a.cmd_("recording_window")
            h.pause(2.2)
            both(a, "recording", "recording")
            both(a, "menu", "tray_menu")
            player.cmd("close A")
            a.wait(lambda d: d["recording"]["state"] == "waiting", 5, "waiting")
            both(a, "recording", "recording_waiting")
            player.cmd("open D 1100 Morning Tide — Harbor Lights (live)")
            a.wait(lambda d: d["questions"], 8, "question")
            h.pause(0.8)
            both(a, "question", "question")
            a.cmd_("answer", no=a.status()["questions"][0], yes=True)
            h.pause(1.5)
            a.cmd_("stop")
            a.wait(lambda d: d["finish_visible"], 10, "finish")
            h.pause(0.3)
            both(a, "finish", "finish")
            a.cmd_("type_name", name="Morning Tide (live at the harbor)")
            h.pause(0.3)
            both(a, "finish", "finish_renamed")
            a.cmd_("type_name", name="a/b")
            h.pause(0.3)
            both(a, "finish", "finish_name_error")
            a.cmd_("type_name", name="Morning Tide (live at the harbor)")
            a.cmd_("choose_format", format="flac")
            a.wait_conversion()
            both(a, "finish", "finish_flac")
            a.cmd_("finish_button", button="delete")
            h.pause(0.3)
            both(a, "finish", "finish_deleted")
            a.cmd_("finish_button", button="undo")
            a.close_finish()
            # a conversion in progress, on a longer file (the remembered format, FLAC, starts by itself)
            long_wav = a.folder / "Lo-fi-Study-Mix_2026-12-25_11-00.wav"
            h.sine_wav(long_wav, 3600)
            a.cmd_("finish_file", path=str(long_wav), seconds=3600)
            a.wait(lambda d: d["finish_visible"] and d["finish"]["converting"], 5, "converting")
            h.pause(1.0)
            both(a, "finish", "finish_converting")
            a.wait_conversion(300)
            a.close_finish()
            # the waveform viewer: a made-up song with quiet, bright and silent parts; the play line in the middle
            song = music_wav(a.folder / "Night-Drive_2026-12-25_20-10.wav", 75)
            a.cmd_("view", path=str(song))
            a.wait(lambda d: d["viewer"] and d["viewer"]["done"], 20, "viewer")
            a.cmd_("viewer_click", seconds=27.4)
            h.pause(0.6)
            a.cmd_("viewer_key", key="space")
            a.wait(lambda d: not d["viewer"]["playing"], 5, "pause")
            a.cmd_("viewer_hover", fraction=0.71)
            both(a, "viewer", "viewer")
            a.cmd_("viewer_resize", width=580, height=320)
            both(a, "viewer", "viewer_small")
            a.cmd_("viewer_resize", width=1280, height=540)
            a.cmd_("viewer_wheel", fraction=0.36, steps=5)
            a.cmd_("viewer_hover", fraction=0.55)
            both(a, "viewer", "viewer_large_zoomed")
            # quiet and loud recordings: both fill the area (the info line gives the real peak)
            for name, gain in (("viewer_quiet", 0.05), ("viewer_loud", 2.5)):
                f = music_wav(a.folder / f"{'Quiet-Room' if gain < 1 else 'Loud-Stage'}_2026-12-25_21-00.wav", 40,
                              seed=3, gain=gain)
                a.cmd_("view", path=str(f))
                a.wait(lambda d: d["viewer"] and d["viewer"]["done"] and d["viewer"]["path"] == str(f), 20, "viewer")
                a.cmd_("viewer_resize", width=860, height=400)
                both(a, "viewer", name)
            a.cmd_("viewer_button", button="close")
            a.quit()
            e = h.App("shots-error", WORK, "no_such_output", player.pid, persistent=True,
                      folder=home / "Music" / "Lyresbird", extra_env={"HOME": str(home)})
            e.choose("system")
            e.wait(lambda d: d["error"], 10, "error")
            both(e, "error", "error")
            e.quit()
        finally:
            player.close()
            h.GUARD.end()
    shutil.rmtree(WORK, ignore_errors=True)
    if not KEEP_ALL:
        for name in shots:
            for theme in ("light", "dark"):
                if f"{name}_{theme}" not in README_IMAGES:
                    (OUT / f"{name}_{theme}.png").unlink(missing_ok=True)
    print(json.dumps(shots, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
