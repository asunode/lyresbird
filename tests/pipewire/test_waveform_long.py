"""One-hour recordings in the waveform viewer (slow: makes a 690 MB WAV and an 86 MB MP3).

Measured for WAV and MP3: time to the first visible wave, time to read the whole file, the UI's answer time while
it reads (the window must not freeze), the highest memory of the UI and the player, zoom and scroll drawing times,
a jump to the middle of the file, and opening again from the cache.
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time

import numpy as np
import pytest

from . import helpers as h
from .playback import music_wav
from .test_waveform import viewer_app

pytestmark = pytest.mark.slow
HOUR = 3600


class RssSampler(threading.Thread):
    def __init__(self, a: h.App):
        super().__init__(daemon=True)
        self.a = a
        self.peak = {"ui": 0.0, "player": 0.0}
        self.stop_ = threading.Event()

    def run(self):
        while not self.stop_.wait(0.05):
            self.peak["ui"] = max(self.peak["ui"], h.rss_mb(self.a.p.pid))
            for pid in h.descendants(self.a.p.pid):
                try:
                    cmd = open(f"/proc/{pid}/cmdline", "rb").read()
                except OSError:
                    continue
                if b"lyresbird.player" in cmd:
                    self.peak["player"] = max(self.peak["player"], h.rss_mb(pid))


@pytest.fixture(scope="module")
def hour_files(workroot):
    d = workroot / "hour"
    d.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    wav = music_wav(d / "Long_Session_2026-12-25_21-00.wav", HOUR)
    made = {"wav_s": round(time.monotonic() - t0, 1)}
    files = {"wav": wav}
    if shutil.which("ffmpeg"):
        t0 = time.monotonic()
        mp3 = wav.with_suffix(".mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-b:a", "192k", str(mp3)], check=True)
        made["mp3_s"] = round(time.monotonic() - t0, 1)
        files["mp3"] = mp3
    yield files, made
    shutil.rmtree(d, ignore_errors=True)


@pytest.mark.parametrize("fmt", ["wav", "mp3"])
def test_one_hour(sink, workdir, report, hour_files, fmt):
    files, made = hour_files
    if fmt not in files:
        pytest.skip("ffmpeg is not installed")
    f = files[fmt]
    report.update(format=fmt, file_mb=round(f.stat().st_size / 1e6, 1), made=made)
    a = viewer_app(workdir, sink, files=[f])
    rss = RssSampler(a)
    rss.start()
    try:
        # while reading: the UI keeps answering, the wave grows
        answer_ms, growth = [], []
        a.wait(lambda d: d.get("viewer") is not None, 20, "the viewer did not open")
        t_open = time.monotonic()
        while True:
            t0 = time.monotonic()
            d = a.status().get("viewer")
            answer_ms.append((time.monotonic() - t0) * 1000)
            if d:
                growth.append((round(time.monotonic() - t_open, 2), d["blocks"]))
                if (d["done"] and d["analysis_s"] is not None) or d["error"]:
                    break
            assert time.monotonic() - t_open < 300, "reading took too long"
            time.sleep(0.1)
        assert d["error"] is None and abs(d["duration"] - HOUR) < 1.0
        report.update(first_wave_s=d["first_wave_s"], analysis_s=d["analysis_s"],
                      answer_ms_max=round(max(answer_ms), 1), answer_ms_median=round(float(np.median(answer_ms)), 1),
                      growth=growth[:: max(1, len(growth) // 12)])
        assert d["first_wave_s"] < 2.0
        assert max(answer_ms) < 500   # never frozen for half a second
        # zoom in at a point, move, zoom out: drawing times per step
        a.cmd_("viewer_resize", width=1300, height=520)
        a.cmd_("viewer_render_times")
        steps = []
        for _ in range(16):
            steps.append(a.cmd_("viewer_wheel", fraction=0.37, steps=1)["ms"])
        zoom_in = list(steps)
        steps = []
        for _ in range(20):
            steps.append(a.cmd_("viewer_wheel", fraction=0.5, steps=-1, shift=True)["ms"])
        pan = list(steps)
        steps = []
        for _ in range(16):
            steps.append(a.cmd_("viewer_wheel", fraction=0.6, steps=-1)["ms"])
        zoom_out = list(steps)
        renders = a.cmd_("viewer_render_times")["times"]
        report.update(zoom_in_ms=[min(zoom_in), round(float(np.median(zoom_in)), 1), max(zoom_in)],
                      pan_ms=[min(pan), round(float(np.median(pan)), 1), max(pan)],
                      zoom_out_ms=[min(zoom_out), round(float(np.median(zoom_out)), 1), max(zoom_out)],
                      render_ms_max=round(max(renders), 1), render_ms_median=round(float(np.median(renders)), 1))
        assert max(zoom_in + pan + zoom_out) < 150
        # jump to the middle and play
        t0 = time.monotonic()
        a.cmd_("viewer_click", fraction=0.5)
        d = a.wait(lambda d: d["viewer"]["playing"] and d["viewer"]["player_position"] > 1795, 10, "no playback")
        report["jump_to_middle_playing_s"] = round(time.monotonic() - t0, 3)
        h.pause(1.0)
        a.cmd_("viewer_key", key="space")
        # open again: from the cache
        a.cmd_("viewer_button", button="close")
        a.wait(lambda d: d["viewer"] is None, 5, "viewer did not close")
        a.cmd_("view", path=str(f))
        d = a.wait(lambda d: d["viewer"] and d["viewer"]["analysis_s"] is not None, 30, "no second open")["viewer"]
        report.update(cached_open_s=d["analysis_s"], from_cache=d["from_cache"])
        assert d["from_cache"]
        cache = list((workdir / "cache" / "lyresbird" / "waveforms").glob("*.npz"))
        report["cache_kb"] = [round(c.stat().st_size / 1024) for c in cache]
    finally:
        rss.stop_.set()
        rss.join(1)
        report["peak_rss_mb_app"] = {k: round(v, 1) for k, v in rss.peak.items()}
        a.cmd_("quit")
        a.p.wait(10)
    assert rss.peak["ui"] < 400 and rss.peak["player"] < 100
