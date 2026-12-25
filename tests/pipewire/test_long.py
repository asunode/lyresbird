"""Long recording (5 minutes) from the UI: memory and process counts stay flat, no drift. Marked `slow`."""
from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from . import helpers as h
from .measure import measure

pytestmark = pytest.mark.slow


def test_five_minute_recording(browser, sink, workdir, report, seconds=300.0):
    browser.cmd("open A 500 Video A")
    serial = browser.serial("Video A")
    a = h.App("long", workdir, sink.name, browser.pid)
    a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 5, "no row")
    a.choose(serial)
    d = a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "no recording")
    rec_pid = d["recording"]["recorder_pid"]
    t0 = time.monotonic()
    samples = []
    for target in [10.0] + [60.0 * k for k in range(1, int(seconds // 60))] + [seconds - 10.0]:
        h.pause(target - (time.monotonic() - t0))
        snap = h.GUARD.snapshot()
        samples.append({"t": round(time.monotonic() - t0, 1), "ui_mb": round(h.rss_mb(a.p.pid), 1),
                        "recorder_mb": round(h.rss_mb(rec_pid), 1), "children": a.children(),
                        "pipewire": snap["pipewire"], "elapsed": a.status()["recording"]["elapsed"]})
        print(json.dumps(samples[-1], ensure_ascii=False), flush=True)
    h.pause(seconds - (time.monotonic() - t0))
    a.cmd_("stop")
    d = a.wait(lambda d: d["finish_visible"], 20, "no finish window")
    r = d["last_result"]
    a.cmd_("finish_button", button="close")
    if a.exit_code() is None:
        a.quit()
    browser.cmd("close A")
    o = measure(Path(r["path"]), (500.0,), 1.0)
    ui = [s["ui_mb"] for s in samples]
    rec = [s["recorder_mb"] for s in samples]
    counts = sorted({json.dumps({k: v for k, v in s["children"].items() if k != "other"}) for s in samples})
    report.update(file_seconds=o["seconds"], wall_seconds=r["wall_seconds"],
                  drift_seconds=round(o["seconds"] - r["wall_seconds"], 3),
                  level_500_dbfs=o["levels"]["all"]["500Hz_dbfs"], silent_parts=o["silent_parts"][:10],
                  valid_wav=r["valid_wav"], samples=samples, ui_mb_first_last=[ui[0], ui[-1]],
                  recorder_mb_first_last=[rec[0], rec[-1]], child_counts=counts, leftover=h.leftover_processes())
    assert r["valid_wav"] and abs(report["drift_seconds"]) < 0.1 and o["levels"]["all"]["500Hz_dbfs"] > -20
    assert ui[-1] - ui[1] < 5 and rec[-1] - rec[1] < 5 and len(counts) == 1 and not report["leftover"]
