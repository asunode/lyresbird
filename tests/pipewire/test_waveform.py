"""The waveform viewer in the real app, with sound on the virtual output.

- What is heard after a click / an arrow key is where it was clicked (the file is a chirp: the pitch heard says the
  position), and the play line follows what is heard.
- A recording stops the playback first; the viewer's own stream is not a source and is not in "All system audio".
- Closing the viewer or killing the app leaves no player, pw-cat or ffmpeg behind.
- Damaged, empty, very short and vanishing files give a message and no crash.
- Without ffmpeg a WAV still opens and plays; an MP3 says ffmpeg is needed.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

import numpy as np
import pytest

from . import helpers as h
from .playback import Capture, chirp_positions, chirp_wav, heard_start

TARGET = 0.1   # s: largest allowed difference between the clicked and the heard position


def viewer_app(workdir: Path, sink, name="v", files=(), env=None, wait_panel=False, persistent=True, **kw):
    e = {"LYRESBIRD_PLAYBACK_TARGET": sink.name, "XDG_CACHE_HOME": str(workdir / "cache")}
    e.update(env or {})
    return h.App(name, workdir, sink.name, 999_999, persistent=persistent, extra_env=e, wait_panel=wait_panel,
                 extra_args=[str(f) for f in files], **kw)


def wait_done(a: h.App, timeout=30) -> dict:
    return a.wait(lambda d: d.get("viewer") and (d["viewer"]["done"] or d["viewer"]["error"]), timeout,
                  "the viewer did not finish reading")["viewer"]


def encoded(src: Path, fmt: str) -> Path:
    if fmt == "wav":
        return src
    out = src.with_suffix("." + fmt)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src)] + (["-b:a", "192k"] if fmt == "mp3" else [])
                   + [str(out)], check=True)
    return out


def blocked_in(pid: int) -> dict:
    """Where each thread of a process waits (kernel wait channel and system call number), and its pipes."""
    out = {}
    try:
        for t in sorted(Path(f"/proc/{pid}/task").iterdir()):
            row = []
            for f in ("comm", "wchan", "syscall"):   # syscall may be unreadable (ptrace restrictions)
                try:
                    row.append(t.joinpath(f).read_text().split()[0] if f == "syscall" else
                               t.joinpath(f).read_text().strip())
                except (OSError, IndexError):
                    row.append("?")
            out[t.name] = row
        out["fds"] = {}
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                out["fds"][fd.name] = os.readlink(fd)
            except OSError:
                pass
    except OSError as e:
        out["error"] = str(e)
    return out


def player_tree(a: h.App) -> dict:
    d = a.status()["viewer"] or {}
    pid = d.get("player_pid") or 0
    kids = h.descendants(pid) if pid else []
    names = {}
    for k in kids:
        try:
            names[k] = Path(f"/proc/{k}/cmdline").read_bytes().split(b"\0")
        except OSError:
            pass
    return {"player": pid, "pw_cat": [k for k, c in names.items() if any(b"pw-cat" in x for x in c)],
            "ffmpeg": [k for k, c in names.items() if any(x.endswith(b"ffmpeg") for x in c)]}


# --- 1. clicked position = heard position ------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["wav", "mp3", "flac"])
def test_click_is_heard(sink, workdir, report, fmt):
    if fmt != "wav" and not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    f = encoded(chirp_wav(workdir / "chirp.wav", 24), fmt)
    cap = Capture(sink.name)
    a = viewer_app(workdir, sink, files=[f])
    try:
        d = wait_done(a)
        assert d["error"] is None and abs(d["duration"] - 24) < 0.1
        actions = []
        samples = []   # (time, reported play position)

        def act(kind, **kw):
            t = time.monotonic()
            r = a.cmd_(kind, **kw)
            actions.append((kind, t, r.get("time"), kw.get("key")))
            end = time.monotonic() + 1.2
            while time.monotonic() < end:
                t0 = time.monotonic()
                s = a.status()["viewer"]
                t1 = time.monotonic()
                if s["playing"]:
                    samples.append(((t0 + t1) / 2, s["player_position"]))
                time.sleep(0.04)
        act("viewer_click", seconds=4.0)       # paused: starts playing from there
        act("viewer_click", seconds=12.0)      # playing: jumps
        act("viewer_key", key="right")         # +5 s
        act("viewer_key", key="left")          # −5 s
        act("viewer_click", seconds=2.5)
        act("viewer_key", key="space")         # pause
        time.sleep(0.3)
        x = cap.stop()
    finally:
        a.cmd_("quit")
        a.p.wait(10)
    centres, pos = chirp_positions(x)
    times = cap.offset + centres / 48_000
    results = []
    for i, (kind, t, clicked, key) in enumerate(actions[:-1]):
        nxt = actions[i + 1][1]
        if kind == "viewer_click":
            expected = clicked
        else:   # arrow: 5 s from what was being heard when the key was pressed
            k = np.flatnonzero((times < t) & ~np.isnan(pos))
            heard_before = float(pos[k[-1]] + (t - times[k[-1]]))
            expected = heard_before + (5 if key == "right" else -5)
        hs = heard_start(times, pos, t, nxt, expected)
        assert hs is not None, f"{kind} to {expected:.2f}: nothing heard near it"
        t_first, start_pos = hs
        results.append({"action": kind, "expected": round(expected, 3), "heard_from": round(start_pos, 3),
                        "error": round(start_pos - expected, 3), "delay_until_heard": round(t_first - t, 3)})
    # the play line against what is heard
    sync = []
    action_times = np.array([t for _, t, _, _ in actions])
    for t, p in samples:
        if ((t - action_times > -0.02) & (t - action_times < 0.25)).any():
            continue   # just after a jump the line is already there while the new audio is still on its way
        k = int(np.argmin(np.abs(times - t)))
        if abs(times[k] - t) < 0.02 and not np.isnan(pos[k]):
            sync.append(p - pos[k])
    sync = np.array(sync)
    report.update(format=fmt, results=results, sync_samples=len(sync),
                  max_delay_until_heard=max(r["delay_until_heard"] for r in results),
                  sync_median=round(float(np.median(sync)), 3), sync_max=round(float(np.max(np.abs(sync))), 3))
    for r in results:
        assert abs(r["error"]) <= TARGET, r
    assert len(sync) > 40 and np.abs(sync).max() <= TARGET
    assert report["max_delay_until_heard"] < 0.4


# --- 2. recording stops playback; own audio is neither a source nor recorded ---------------------------------
def test_recording_stops_play(sink, workdir, report):
    f = chirp_wav(workdir / "loud.wav", 30, amp=0.6)
    a = viewer_app(workdir, sink, wait_panel=True)
    try:
        a.cmd_("view", path=str(f))
        wait_done(a)
        a.cmd_("viewer_button", button="play")
        a.wait(lambda d: d["viewer"]["playing"], 5, "playback did not start")
        time.sleep(0.5)
        # The player's stream exists in the graph, but the source list (without the test filter) leaves it out.
        from lyresbird import sources as src
        from lyresbird.ui.watcher import SourceWatcher
        nodes = [p for _, p in src.nodes(src.pw_dump())]
        ours = [p for p in nodes if str(p.get("node.name", "")).startswith("lyresbird-player-")]
        w = SourceWatcher(sink.name)
        w.start()
        try:
            time.sleep(1.0)
            rows = w.rows()
        finally:
            w.stop()
        report["player_nodes"] = [p.get("node.name") for p in ours]
        report["rows"] = len(rows)   # only counts: other apps' titles are the user's business
        report["own_rows"] = sum(r.app == "Lyresbird" or r.key in {str(p.get("object.serial")) for p in ours}
                                 for r in rows)
        assert ours and ours[0].get("media.class") == "Stream/Output/Audio"
        assert report["own_rows"] == 0
        # "All system audio" records the virtual output: our playback stops before the recorder starts
        t0 = time.monotonic()
        a.choose("system")
        d = a.status()
        report["stopped_after_choose_s"] = round(time.monotonic() - t0, 3)
        assert not d["viewer"]["playing"] and not d["viewer"]["play_enabled"] and d["viewer"]["recording"]
        a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
        a.cmd_("viewer_button", button="play")     # disabled: nothing happens
        a.cmd_("viewer_key", key="space")
        h.pause(2.0)
        assert not a.status()["viewer"]["playing"]
        a.cmd_("stop")
        d = a.wait(lambda d: d["finish_visible"] and d["finish"], 10, "no finish window")
        rec = Path(d["finish"]["path"])
        import wave
        with wave.open(str(rec)) as wf_:
            seconds = wf_.getnframes() / wf_.getframerate()
            x = np.frombuffer(wf_.readframes(wf_.getnframes()), "<i2")
        peak = float(np.abs(x.astype(np.int32)).max()) / 32768 if len(x) else 0.0
        peak_db = 20 * np.log10(max(peak, 1e-9))
        report["recording"] = {"seconds": round(seconds, 2), "peak_dbfs": round(peak_db, 1)}
        assert seconds > 1.5 and peak_db < -50
        d = a.wait(lambda d: d["viewer"]["play_enabled"] and not d["viewer"]["recording"], 5, "playback stays off")
        assert d["viewer"]["message"] is None
    finally:
        a.cmd_("quit")
        a.p.wait(10)


# --- 3. no process left behind --------------------------------------------------------------------------------
def test_no_process_left(sink, workdir, report):
    wav = chirp_wav(workdir / "c.wav", 20)
    files = [wav] + ([encoded(wav, "mp3")] if shutil.which("ffmpeg") else [])
    a = viewer_app(workdir, sink, files=[wav])
    tree = None
    try:
        wait_done(a)
        a.cmd_("viewer_button", button="play")
        a.wait(lambda d: d["viewer"]["playing"], 5, "no playback")
        tree = player_tree(a)
        report["playing_tree"] = tree
        assert tree["player"] and len(tree["pw_cat"]) == 1
        a.cmd_("viewer_button", button="close")
        a.wait(lambda d: d["viewer"] is None, 5, "the viewer did not close")
        h.pause(1.0)
        assert not h.alive(tree["player"]) and not any(h.alive(p) for p in tree["pw_cat"])
        # open again (MP3 if possible: ffmpeg feeds the player), play, then kill the UI hard
        a.cmd_("view", path=str(files[-1]))
        wait_done(a)
        a.cmd_("viewer_click", seconds=5.0)
        a.wait(lambda d: d["viewer"]["playing"], 5, "no playback")
        h.pause(0.5)
        tree = player_tree(a)
        report["killed_tree"] = tree
        os.kill(a.p.pid, signal.SIGKILL)
        a.p.wait(5)
        h.pause(1.5)
        left = [p for p in [tree["player"], *tree["pw_cat"], *tree["ffmpeg"]] if h.alive(p)]
        report["left_after_kill"] = left
        if left:
            report["left_where"] = {p: blocked_in(p) for p in left}
        assert not left, (left, report.get("left_where"))
        assert not h.leftover_processes()
    finally:
        if a.p.poll() is None:
            a.cmd_("quit")
            a.p.wait(10)
        for p in [*(tree or {}).get("pw_cat", []), *(tree or {}).get("ffmpeg", []), (tree or {}).get("player")]:
            if p and h.alive(p):   # never leave a player behind: without the virtual output it would play aloud
                os.kill(p, signal.SIGKILL)


# --- 4. damaged, empty, very short and vanishing files ------------------------------------------------------
def test_bad_files(sink, workdir, report):
    bad = workdir / "damaged.wav"
    bad.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + os.urandom(3000))
    empty = workdir / "empty.flac"
    empty.write_bytes(b"")
    short = workdir / "short.wav"
    chirp_wav(short, 0.02)
    long = chirp_wav(workdir / "going.wav", 20)
    a = viewer_app(workdir, sink, files=[bad])
    seen = {}
    try:
        d = wait_done(a)
        seen["damaged"] = d["wave_message"]
        assert d["error"] and not d["play_enabled"]
        a.cmd_("view", path=str(empty))
        d = wait_done(a)
        seen["empty"] = d["wave_message"]
        assert d["error"] == "empty"
        a.cmd_("view", path=str(workdir / "not_there.mp3"))
        d = wait_done(a)
        seen["missing"] = d["wave_message"]
        assert d["error"] == "missing"
        a.cmd_("view", path=str(short))
        d = wait_done(a)
        assert d["error"] is None and d["duration"] == 0.02
        a.cmd_("viewer_button", button="play")
        d = a.wait(lambda d: not d["viewer"]["playing"] and d["viewer"]["position"] >= 0.019, 5, "short file")
        seen["short"] = d["viewer"]["position_text"]
        a.cmd_("view", path=str(long))
        wait_done(a)
        a.cmd_("viewer_click", seconds=3.0)
        a.wait(lambda d: d["viewer"]["playing"], 5, "no playback")
        long.unlink()
        d = a.wait(lambda d: d["viewer"]["removed"], 5, "removal not noticed")
        seen["removed"] = d["viewer"]["message"]
        d = a.wait(lambda d: not d["viewer"]["playing"], 3, "still playing a removed file")
        assert not d["viewer"]["play_enabled"]
        assert a.status()["pid"] == a.p.pid   # still answering
    finally:
        report["messages"] = seen
        a.cmd_("quit")
        a.p.wait(10)
    assert a.p.returncode == 0


# --- 5. without ffmpeg ---------------------------------------------------------------------------------------
def test_no_ffmpeg(sink, workdir, report):
    wav = chirp_wav(workdir / "plain.wav", 6)
    mp3 = workdir / "song.mp3"
    if shutil.which("ffmpeg"):
        encoded(wav, "mp3").rename(mp3)
    else:
        mp3.write_bytes(b"ID3" + bytes(1000))
    bindir = workdir / "bin"
    bindir.mkdir()
    for name in os.listdir("/usr/bin"):
        if name not in ("ffmpeg", "ffprobe"):
            try:
                (bindir / name).symlink_to(Path("/usr/bin") / name)
            except OSError:
                pass
    path = os.pathsep.join([str(Path(h.PY).parent), str(bindir)])
    a = viewer_app(workdir, sink, files=[wav], env={"PATH": path})
    try:
        d = wait_done(a)
        assert d["error"] is None and d["duration"] == 6.0
        a.cmd_("viewer_button", button="play")
        a.wait(lambda d: d["viewer"]["playing"] and d["viewer"]["player_position"] > 0.5, 5, "no playback")
        a.cmd_("view", path=str(mp3))
        d = wait_done(a)
        report["mp3_message"] = d["wave_message"]
        assert d["error"] == "no_ffmpeg" and d["wave_message"] == "Showing MP3 files needs ffmpeg. WAV files open without it."
    finally:
        a.cmd_("quit")
        a.p.wait(10)
