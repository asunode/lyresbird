"""Formats in the finish window (WAV / MP3 / FLAC) and conversion crashes. Needs ffmpeg."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import time

import pytest

from . import helpers as h
from .measure import tone_db

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")


def level(path: Path, start: float, end: float, work: Path) -> float:
    """Tone level (dBFS); decoded to WAV first if needed."""
    if path.suffix.lower() == ".wav":
        return tone_db(path, 500, start, end)
    tmp = work / "_decoded" / (path.stem + ".wav")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    h.subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-c:a", "pcm_s16le", str(tmp)],
                     check=True, timeout=300)
    try:
        return tone_db(tmp, 500, start, end)
    finally:
        tmp.unlink(missing_ok=True)


def file_check(path: Path, seconds: float, work: Path) -> dict:
    p = h.decode_pcm(path)
    return {"name": path.name, "size": path.stat().st_size, "probe": h.probe(path),
            "decoded_seconds": round(p["frames"] / 48000, 3), "recorded_seconds": round(seconds, 3),
            "readable": p["code"] == 0 and not p["error"], "level_dbfs": level(path, 0.5, seconds - 0.5, work),
            "sha": p["sha"]}


def good(x: dict, codec: str) -> bool:
    return (x["readable"] and x["probe"]["codec"] == codec and x["probe"]["rate"] == 48000
            and abs(x["decoded_seconds"] - x["recorded_seconds"]) < 0.06
            and abs(x["probe"]["seconds"] - x["recorded_seconds"]) < 0.1 and x["level_dbfs"] > -20)


def test_formats(browser, sink, workdir, report):
    """Recording in all three formats (length, level, readability; FLAC samples identical), the choice is
    remembered and applied to the next recording, round trips between formats, recent list with all three."""
    ref = workdir / "ref"
    ref.mkdir()
    browser.cmd("open A 500 Format test")
    a = h.App("formats", workdir, sink.name, browser.pid, persistent=True)
    report["settings_first"] = a.read_settings()
    try:
        # 1) WAV (default, no settings file)
        d = a.record_short(browser, "Format test", 4)
        wav = Path(d["finish"]["path"])
        report["wav"] = dict(file_check(wav, d["last_result"]["seconds"], workdir), format=d["finish"]["format"],
                             converter_ran=bool(d["converter_pid"] or d["last_conversion"]))
        a.close_finish()
        # 2) FLAC (clicked): samples identical to the WAV, the WAV is deleted
        a.cmd_("show")
        d = a.record_short(browser, "Format test", 4)
        wav2 = Path(d["finish"]["path"])
        seconds2 = d["last_result"]["seconds"]
        shutil.copy2(wav2, ref / "flac_ref.wav")
        ref_pcm = h.decode_pcm(ref / "flac_ref.wav")
        a.cmd_("choose_format", format="flac")
        d = a.wait_conversion()
        flac = Path(d["finish"]["path"])
        report["flac"] = dict(file_check(flac, seconds2, workdir), wav_left=wav2.exists(),
                              conversion=d["last_conversion"], extension=d["finish"]["extension"],
                              settings=a.read_settings())
        report["flac"]["samples_identical"] = report["flac"]["sha"] == ref_pcm["sha"]
        # 2b) FLAC → MP3 (FLAC to Trash) → WAV (from the FLAC in Trash, identical; the MP3 goes to Trash)
        a.cmd_("choose_format", format="mp3")
        d = a.wait_conversion()
        mp3_mid = Path(d["finish"]["path"])
        rt = {"mp3": mp3_mid.name, "flac_in_place": flac.exists(), "lossless_trash": d["lossless_trash"],
              "source": d["last_conversion"].get("source")}
        a.cmd_("choose_format", format="wav")
        d = a.wait_conversion()
        back = Path(d["finish"]["path"])
        rt.update(back=back.name, back_identical=h.decode_pcm(back)["sha"] == ref_pcm["sha"],
                  mp3_in_place=mp3_mid.exists(),
                  trash_flac_left=bool(rt["lossless_trash"]) and Path(rt["lossless_trash"]).exists(),
                  conversion=d["last_conversion"])
        report["round_trip"] = rt
        a.close_finish()
        # 3) MP3 (clicked; the setting is now wav): the WAV goes to Trash
        a.cmd_("show")
        d = a.record_short(browser, "Format test", 4)
        report["format_before_mp3"] = d["finish"]["format"]
        wav3 = Path(d["finish"]["path"])
        seconds3 = d["last_result"]["seconds"]
        a.cmd_("choose_format", format="mp3")
        d = a.wait_conversion()
        mp3 = Path(d["finish"]["path"])
        trash_wav = Path((d["last_conversion"].get("source") or "trash:")[len("trash:"):])
        report["mp3"] = dict(file_check(mp3, seconds3, workdir), wav_left=wav3.exists(),
                             wav_in_trash=trash_wav.is_file() and str(trash_wav).startswith(str(a.trash)),
                             trashinfo=(a.trash / "info" / (trash_wav.name + ".trashinfo")).exists(),
                             conversion=d["last_conversion"], settings=a.read_settings())
        a.close_finish()
        # 4) automatic MP3 (last choice remembered); then back to WAV (from Trash, same content)
        a.cmd_("show")
        d = a.record_short(browser, "Format test", 3)
        auto = {"format_when_opened": d["finish"]["format"]}
        d = a.wait_conversion()
        auto.update(path=Path(d["finish"]["path"]).name, source=d["last_conversion"].get("source"))
        trash4 = Path(d["lossless_trash"] or "")
        sha_before = h.sha256(trash4) if trash4.is_file() else None
        a.cmd_("choose_format", format="wav")
        d = a.wait_conversion()
        back = Path(d["finish"]["path"])
        auto.update(back=back.name, back_same=sha_before is not None and h.sha256(back) == sha_before,
                    method=d["last_conversion"].get("method"), mp3_in_trash=bool(d["last_conversion"].get("old")))
        a.cmd_("choose_format", format="flac")   # so that the recent list has all three formats
        d = a.wait_conversion()
        auto["last_flac"] = Path(d["finish"]["path"]).name
        report["automatic"] = auto
        a.close_finish()
        a.cmd_("show")
        d = a.wait(lambda d: len(d["recent"]) == 3, 8, "recent recordings")
        report["recent"] = d["recent"]
        report["files"] = sorted(f.name for f in a.folder.iterdir())
    finally:
        a.quit()
        browser.cmd("close A")
    report["leftover"] = h.leftover_processes()
    w, f, m, rt, o = (report[k] for k in ("wav", "flac", "mp3", "round_trip", "automatic"))
    assert report["settings_first"] == {}
    assert good(w, "pcm_s16le") and w["format"] == "wav" and not w["converter_ran"]
    assert good(f, "flac") and f["samples_identical"] and not f["wav_left"] and f["extension"] == ".flac"
    assert f["conversion"].get("source") == "deleted" and f["settings"].get("format") == "flac"
    assert rt["mp3"].endswith(".mp3") and not rt["flac_in_place"] and rt["lossless_trash"]
    assert rt["back"].endswith(".wav") and rt["back_identical"] and not rt["mp3_in_place"]
    assert not rt["trash_flac_left"]
    assert report["format_before_mp3"] == "wav" and good(m, "mp3") and m["probe"]["kbps"] in range(185, 200)
    assert not m["wav_left"] and m["wav_in_trash"] and m["trashinfo"] and m["settings"].get("format") == "mp3"
    assert o["format_when_opened"] == "mp3" and o["path"].endswith(".mp3") and o["back"].endswith(".wav")
    assert o["back_same"] and o["method"] == "from_trash" and o["mp3_in_trash"]
    assert {Path(x[0]).suffix for x in report["recent"]} == {".wav", ".mp3", ".flac"}
    assert all(x[1] for x in report["recent"])
    assert not [x for x in report["files"] if x.startswith(".")] and not report["leftover"]


def test_conversion_crashes(browser, sink, workdir, report):
    """ffmpeg, the converter process or the UI dies during a conversion: the WAV stays intact, no partial file,
    nothing lands in Trash, no process is left."""
    folder = workdir / "crash"
    folder.mkdir()
    wav = folder / "Crash-test_2026-12-25_18-00.wav"
    h.sine_wav(wav, 600)
    sha = h.sha256(wav)
    a = None
    cases = {}
    for target in ("ffmpeg", "converter", "ui"):
        if a is None or a.p.poll() is not None:
            a = h.App("conv", workdir, sink.name, browser.pid, persistent=True)
        trash_before = a.trash_names()
        a.cmd_("finish_file", path=str(wav), seconds=600)
        a.wait(lambda d: d["finish_visible"], 5, "no finish window")
        a.cmd_("choose_format", format="mp3")
        d = a.wait(lambda d: d["converter_pid"] and h.child_with(d["converter_pid"], "libmp3lame"), 10, "no ffmpeg")
        worker = d["converter_pid"]
        ff = h.child_with(worker, "libmp3lame")
        h.pause(1.0)
        d = a.status()
        s = {"progress_text": d["finish"]["conversion_text"], "close_enabled": d["finish"]["close_enabled"]}
        if target == "ffmpeg":
            a.cmd_("finish_button", button="close")   # the window does not close during a conversion
            h.pause(0.3)
            s["visible_after_close_attempt"] = a.status()["finish_visible"]
        os.kill({"ffmpeg": ff, "converter": worker, "ui": a.p.pid}[target], signal.SIGKILL)
        t = time.monotonic()
        if target == "ui":
            a.p.wait(5)
            end = time.monotonic() + 10
            while time.monotonic() < end and (h.alive(worker) or h.alive(ff)):
                h.pause(0.1)
            s["shutdown_seconds"] = round(time.monotonic() - t, 2)
        else:
            d = a.wait(lambda d: d["finish"] and not d["finish"]["converting"] and d["converter_pid"] == 0, 10,
                       "no error")
            s.update(message=d["finish"]["message"], format=d["finish"]["format"], path=Path(d["finish"]["path"]).name,
                     close_enabled_after=d["finish"]["close_enabled"])
            h.pause(0.5)
        s.update(worker_alive=h.alive(worker), ffmpeg_alive=h.alive(ff),
                 files=sorted(f.name for f in folder.iterdir()), wav_same=wav.exists() and h.sha256(wav) == sha,
                 new_in_trash=sorted(a.trash_names() - trash_before))
        if target != "ui":
            a.close_finish()
        cases[target] = s
    a.quit()
    report["cases"] = cases
    report["leftover"] = h.leftover_processes()
    for s in cases.values():
        assert s["wav_same"] and s["files"] == [wav.name] and not s["new_in_trash"]
        assert not s["worker_alive"] and not s["ffmpeg_alive"] and not s["close_enabled"]
    assert cases["ffmpeg"]["visible_after_close_attempt"]
    assert "is still in place" in (cases["ffmpeg"].get("message") or "")
    assert "is still in place" in (cases["converter"].get("message") or "")
    assert cases["ffmpeg"]["format"] == "wav" and not report["leftover"]
