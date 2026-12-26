"""UI scenarios: the app runs in its own process (offscreen, so no window appears on the desktop) and is driven
over the test channel of its single-instance socket (LYRESBIRD_TEST_CHANNEL=1): status queries, mouse clicks on
rows (QTest), button clicks, window grabs (QWidget.grab). Sources play on the virtual output."""
from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import subprocess
import time

from lyresbird.wav import WavError, inspect_wav

from . import helpers as h
from .measure import measure, tone_db

NAME_RE = r"_\d{4}-\d\d-\d\d_\d\d-\d\d(_\d+)?\.wav"


def wav_info(path) -> dict:
    try:
        info = inspect_wav(Path(path))
        return {"valid": True, "seconds": round(info.duration_seconds, 3), "rate": info.sample_rate,
                "channels": info.channels}
    except WavError as e:
        return {"valid": False, "error": str(e)}


def test_end_to_end(browser, sink, workdir, report):
    """Open, choose the source, record, pause/resume, the source closes and reopens, stop; measure the file."""
    browser.cmd("open A1 500 Video A")
    serial = browser.serial("Video A")
    t_open = time.monotonic()
    a = h.App("e2e", workdir, sink.name, browser.pid)
    d = a.wait(lambda d: any(r["key"] == str(serial) and (r["dbfs"] or -200) > -30 for r in d["rows"]), 10,
               "no row / level")
    report.update(panel_open_seconds=round(time.monotonic() - t_open, 2), system_row=d["system_row"],
                  meters_with_panel=d["meter_processes"], children_with_panel=a.children())
    t_click = time.monotonic()
    a.choose(serial)
    a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
    report["click_to_recording_seconds"] = round(time.monotonic() - t_click, 2)
    h.pause(0.5)
    d = a.status()
    report.update(panel_open_while_recording=d["panel_open"], meters_while_recording=d["meter_processes"],
                  watcher_while_recording=d["watcher_running"], children_while_recording=a.children())
    h.pause(3.0)
    t_pause = browser.cmd("pause A1")
    h.pause(3.0)
    t_play = browser.cmd("play A1")
    h.pause(3.0)
    t_close = browser.cmd("close A1")
    d = a.wait(lambda d: d["recording"]["state"] == "waiting", 5, "no waiting state")
    report["waiting_text"] = d["recording_window_state"]
    h.pause(max(0.0, 2.0 - (time.monotonic() - t_close)))
    t_open2 = browser.cmd("open A2 500 Video A")
    a.wait(lambda d: d["recording"]["state"] == "recording", 5, "not attached again")
    report["reattach_seconds"] = round(time.monotonic() - t_open2, 2)
    h.pause(3.0)
    t_stop = time.monotonic()
    a.cmd_("stop")
    d = a.wait(lambda d: d["finish_visible"], 10, "no finish window")
    report["stop_to_finish_seconds"] = round(time.monotonic() - t_stop, 2)
    r = d["last_result"]
    a.cmd_("finish_button", button="play")     # plays in the waveform window (on the virtual output)
    v = a.wait(lambda d: (d.get("viewer") or {}).get("playing"), 10, "Play did not play in the viewer")["viewer"]
    report["viewer"] = {"path": v["path"] == r["path"], "playing": v["playing"]}
    a.cmd_("finish_button", button="folder")
    h.pause(0.3)
    opened = a.opener.read_text().splitlines() if a.opener.exists() else []
    a.cmd_("viewer_button", button="close")
    a.cmd_("finish_button", button="close")
    code = a.exit_code()
    browser.cmd("close A2")
    path, t0 = r["path"], r["t0_monotonic"]
    levels = {"before_pause": tone_db(path, 500, 0.5, t_pause - t0 - 0.3),
              "paused_peak": tone_db(path, 500, t_pause - t0 + 0.3, t_play - t0 - 0.3, peak=True),
              "resumed": tone_db(path, 500, t_play - t0 + 0.3, t_close - t0 - 0.3),
              "closed_peak": tone_db(path, 500, t_close - t0 + 0.3, t_open2 - t0 - 0.1, peak=True),
              "reopened": tone_db(path, 500, t_open2 - t0 + 0.5, r["seconds"] - 0.3)}
    wav = wav_info(path)
    report.update(file=Path(path).name, seconds=r["seconds"], wall_seconds=r["wall_seconds"], wav=wav,
                  levels_dbfs=levels, attachments=r["attachments"], opened=opened, exit_code=code,
                  leftover=h.leftover_processes())
    assert report["meters_with_panel"] >= 2 and not report["panel_open_while_recording"]
    assert report["meters_while_recording"] == 0 and not report["watcher_while_recording"]
    assert report["children_while_recording"]["meter_pw_record"] == 0
    assert report["children_while_recording"]["pw_dump"] == 0
    assert wav["valid"] and abs(r["seconds"] - r["wall_seconds"]) < 0.05
    assert levels["before_pause"] > -20 and levels["paused_peak"] < -60 and levels["resumed"] > -20
    assert levels["closed_peak"] < -60 and levels["reopened"] > -20
    assert report["waiting_text"] == "Waiting for the source; still recording"
    assert opened == ["show:" + path] and code == 0 and not report["leftover"]
    assert report["viewer"] == {"path": True, "playing": True}
    assert re.fullmatch(r"Video-A" + NAME_RE, Path(path).name)


def test_panel(browser, sink, workdir, report):
    """Sources appearing and closing while the panel is open, the empty list text, dimmed rows, long titles."""
    a = h.App("panel", workdir, sink.name, browser.pid)
    d = a.status()
    report["empty_text_first"] = d["empty_text_visible"]
    t = browser.cmd("open B 700 Video B")
    sb = browser.serial("Video B")
    a.wait(lambda d: any(r["key"] == str(sb) for r in d["rows"]), 5, "B did not appear")
    d = a.wait(lambda d: any(r["key"] == str(sb) and (r["dbfs"] or -200) > -30 for r in d["rows"]), 5, "no level")
    report["level_seconds"] = round(time.monotonic() - t, 2)
    report["empty_text_with_source"] = d["empty_text_visible"]
    long_title = ("A very long video title: Slow-motion sunset over the harbour with seagulls and ferries, "
                  "a 4K cinematic documentary, episode 12 (full version)")
    browser.cmd(f"open C 900 {long_title}")
    browser.cmd("open P 1100 Playback")
    browser.serial(long_title)
    a.wait(lambda d: len(d["rows"]) >= 3, 5, "C/P did not appear")
    browser.cmd("pause B")
    a.wait(lambda d: any(r["key"] == str(sb) and r["dim"] for r in d["rows"]), 5, "paused B not dimmed")
    browser.cmd("play B")
    d = a.wait(lambda d: any(r["key"] == str(sb) and not r["dim"] for r in d["rows"]), 5, "B not live again")
    report["meters_4_rows"] = d["meter_processes"]
    t = browser.cmd("close B")
    a.wait(lambda d: not any(r["key"] == str(sb) for r in d["rows"]), 5, "B did not go away")
    report["close_gone_seconds"] = round(time.monotonic() - t, 2)
    h.pause(0.6)
    report["meters_after_close"] = a.status()["meter_processes"]
    browser.cmd("close C")
    browser.cmd("close P")
    a.wait(lambda d: not d["rows"] and d["empty_text_visible"], 5, "the empty text did not come back")
    a.cmd_("close_panel")
    report["exit_code_after_panel_close"] = a.exit_code()
    h.pause(0.3)
    report["leftover"] = h.leftover_processes()
    assert report["empty_text_first"] and not report["empty_text_with_source"]
    assert report["level_seconds"] <= 2 and report["close_gone_seconds"] <= 1
    assert report["meters_4_rows"] == 4 and report["meters_after_close"] == 3
    assert report["exit_code_after_panel_close"] == 0 and not report["leftover"]


def test_panel_extras(browser, sink, workdir, report):
    """Recent recordings (newest 3 with length, a click plays it, hidden when none), audible rows on top, rows
    do not move while the mouse is over the list, app icons."""
    a = h.App("extras", workdir, sink.name, browser.pid, extra_args=())
    folder = a.folder
    folder.mkdir(parents=True, exist_ok=True)
    browser.cmd("open S 700 Silent video")
    ss = browser.serial("Silent video")
    browser.cmd("pause S")
    browser.cmd("open C 500 Playing video")
    sc = browser.serial("Playing video")
    d = a.wait(lambda d: len(d["rows"]) == 2 and d["panel_order"][:1] == [str(sc)], 8, "no order")
    report.update(recent_empty=d["recent"], order_first=d["panel_order"], icons=d["panel_icons"])
    a.cmd_("mouse_over_list", value=True)
    browser.cmd("pause C")
    browser.cmd("play S")
    h.pause(2.5)
    report["order_mouse_over"] = a.status()["panel_order"]
    a.cmd_("mouse_over_list", value=None)
    d = a.wait(lambda d: d["panel_order"] == [str(ss), str(sc)], 5, "not re-sorted after the mouse left")
    for i, (name, sec) in enumerate([("old.wav", 1), ("second.wav", 2), ("third.wav", 65), ("newest.wav", 3.4)]):
        h.write_wav(folder / name, sec)
        os.utime(folder / name, (time.time() - 100 + i * 10,) * 2)
    h.write_wav(folder / ".hidden.candidate1.wav", 1)
    d = a.wait(lambda d: len(d["recent"]) == 3, 6, "no recent recordings")
    report["recent"] = d["recent"]
    a.cmd_("recent", index=0)
    v = a.wait(lambda d: (d.get("viewer") or {}).get("playing"), 10, "the row did not play in the viewer")["viewer"]
    report["viewer_path"] = Path(v["path"]).name
    report["opened"] = a.opener.read_text().splitlines() if a.opener.exists() else []
    a.quit()
    browser.cmd("close S")
    browser.cmd("close C")
    code = ("from PySide6.QtWidgets import QApplication;a=QApplication([]);"
            "from lyresbird.ui.app_icons import prepare_theme,IconFinder;prepare_theme();b=IconFinder();import json;"
            "print(json.dumps({n:(lambda s:bool(s and not s.isNull()))(b.find(p)[0]) for n,p in ["
            "('Firefox',{'application.name':'Firefox','application.process.binary':'firefox'}),"
            "('Unknown',{'application.name':'Zzqx','application.process.binary':'zzqx'})]}))")
    r = subprocess.run([h.PY, "-c", code], cwd=h.ROOT, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                       capture_output=True, text=True, timeout=30)
    report["icon_finder"] = r.stdout.strip().splitlines()[-1] if r.returncode == 0 else r.stderr[-300:]
    report["leftover"] = h.leftover_processes()
    assert report["recent_empty"] == [] and report["order_first"] == [str(sc), str(ss)]
    assert report["order_mouse_over"] == [str(sc), str(ss)]
    assert report["recent"] == [["newest.wav", "00:03"], ["third.wav", "01:05"], ["second.wav", "00:02"]]
    assert report["opened"] == [] and report["viewer_path"] == "newest.wav"
    assert '"Unknown": false' in report["icon_finder"] and not report["leftover"]


def test_question(browser, sink, workdir, report):
    """The question window: Add to recording, Don't add, and stopping with no answer (while another stream of
    the app, K, is open)."""
    browser.cmd("open K 1500 Video Other")
    browser.serial("Video Other")
    browser.cmd("pause K")
    browser.cmd("open X 500 Video One")
    serial = browser.serial("Video One")
    a = h.App("question", workdir, sink.name, browser.pid)
    a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 5, "X did not appear")
    a.choose(serial)
    a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
    h.pause(2.0)
    times = {}
    for step, close, open_, freq, answer in (("yes", "X", "Y", 700, True), ("no", "Y", "Z", 900, False),
                                              ("unanswered", None, "W", 1100, None)):
        if close:
            browser.cmd(f"close {close}")
        h.pause(0.5)
        t_open = browser.cmd(f"open {open_} {freq} Video {open_}")
        d = a.wait(lambda d: d["questions"], 6, f"{step}: no question")
        no = d["questions"][0]
        s = {"question_seconds": round(time.monotonic() - t_open, 2), "no": no}
        h.pause(1.0)
        s["meters_with_question"] = a.status()["meter_processes"]
        if answer is not None:
            a.cmd_("answer", no=no, yes=answer)
            d = a.wait(lambda d: not d["questions"], 5, f"{step}: the question window did not close")
            h.pause(0.5)
            s["meters_after"] = a.status()["meter_processes"]
            s["state"] = d["recording"]["state"]
        report[step] = s
        times[step] = t_open
        h.pause(2.0)
    a.cmd_("stop")
    d = a.wait(lambda d: d["finish_visible"], 10, "no finish window")
    report["finish_notes"] = d["finish_notes"]
    r = d["last_result"]
    a.cmd_("finish_button", button="close")
    a.exit_code()
    for k in ("Y", "Z", "W", "K"):
        browser.cmd(f"close {k}")
    path, t0 = r["path"], r["t0_monotonic"]
    main = measure(Path(path), (700.0, 900.0, 1100.0, 1500.0), 0.5)["levels"]["all"]
    report["main_file_dbfs"] = main
    report["after_yes_700"] = tone_db(path, 700, times["yes"] - t0 + 1.5, times["no"] - t0 - 1.0)
    kept = r["kept_candidates"]
    report["kept"] = [{"file": Path(x["file"]).name if x.get("file") else None, "title": x.get("title")} for x in kept]
    if kept and kept[0].get("file"):
        report["candidate_file_1100"] = tone_db(kept[0]["file"], 1100, 0.3, kept[0]["seconds"] - 0.3)
    report["leftover"] = h.leftover_processes()
    assert report["yes"]["state"] == "recording" and report["after_yes_700"] > -20
    assert main["900Hz_dbfs"] < -70 and main["1100Hz_dbfs"] < -70 and main["1500Hz_dbfs"] < -70
    assert len(kept) == 1 and report.get("candidate_file_1100", -200) > -20
    assert any("was saved to a separate file" in n for n in report["finish_notes"])
    assert report["yes"]["meters_with_question"] == 1 and report["yes"]["meters_after"] == 0
    assert not report["leftover"]


def test_crash_during_recording(browser, sink, workdir, report):
    """The UI is killed with SIGKILL while recording: the recorder must close the file cleanly, nothing remains."""
    browser.cmd("open A 500 Video A")
    serial = browser.serial("Video A")
    a = h.App("crash", workdir, sink.name, browser.pid)
    a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 5, "no row")
    a.choose(serial)
    d = a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording" and d["recording"].get("path"),
               10, "no recording")
    path, rec_pid = d["recording"]["path"], d["recording"]["recorder_pid"]
    h.pause(4.0)
    report["children_before"] = a.children()
    t_kill = time.monotonic()
    os.kill(a.p.pid, signal.SIGKILL)
    a.p.wait(5)
    end = time.monotonic() + 10
    while time.monotonic() < end and h.alive(rec_pid):
        time.sleep(0.05)
    report["recorder_exit_seconds"] = round(time.monotonic() - t_kill, 2)
    h.pause(1.0)
    browser.cmd("close A")
    wav = wav_info(path)
    report.update(wav=wav, ffmpeg_errors=h.ffmpeg_errors(path), leftover=h.leftover_processes(),
                  level_500=tone_db(path, 500, 0.5, wav.get("seconds", 1) - 0.3))
    assert wav["valid"] and wav["seconds"] >= 4.0 and not report["ffmpeg_errors"]
    assert report["recorder_exit_seconds"] < 5 and report["level_500"] > -20 and not report["leftover"]


def test_open_close_panel(browser, sink, workdir, report, n=30):
    """The panel is opened and closed 30 times in one instance: meter processes and memory; plus a second
    launch, which brings the open instance to the front and exits."""
    browser.cmd("open A 500 Video A")
    browser.cmd("open B 700 Video B")
    browser.serial("Video A")
    browser.serial("Video B")
    a = h.App("openclose", workdir, sink.name, browser.pid, persistent=True)
    samples = []
    for i in range(n):
        if i:
            a.cmd_("show")
        a.wait(lambda d: d["panel_open"] and d["meter_processes"] == 3, 5, f"{i}: panel / meters")
        open_children = a.children()
        h.pause(0.5)
        a.cmd_("close_panel")
        a.wait(lambda d: not d["panel_open"] and d["meter_processes"] == 0 and not d["watcher_running"], 5,
               f"{i}: metering goes on after closing")
        h.pause(0.3)
        samples.append({"i": i, "rss_mb": round(h.rss_mb(a.p.pid), 1), "open": open_children,
                        "closed": a.children()})
    t = time.monotonic()
    second = subprocess.run([h.PY, "-m", "lyresbird.ui"], cwd=h.ROOT, env=a.env, capture_output=True, text=True,
                            timeout=15)
    d = a.wait(lambda d: d["panel_open"], 5, "the second launch did not bring the panel up")
    report["second_launch"] = {"exit_code": second.returncode, "seconds": round(time.monotonic() - t, 2),
                               "panel_open_count": d["panel_open_count"]}
    a.cmd_("close_panel")
    a.quit()
    browser.cmd("close A")
    browser.cmd("close B")
    rss = [s["rss_mb"] for s in samples]
    report.update(n=n, rss_first=rss[0], rss_5=rss[min(4, n - 1)], rss_last=rss[-1], rss_max=max(rss),
                  closed_children_max=max(s["closed"]["meter_pw_record"] + s["closed"]["pw_dump"] for s in samples),
                  open_meters=sorted({s["open"]["meter_pw_record"] for s in samples}), leftover=h.leftover_processes())
    assert report["closed_children_max"] == 0 and report["open_meters"] == [3]
    assert rss[-1] - rss[min(4, n - 1)] < 5 and second.returncode == 0
    assert report["second_launch"]["panel_open_count"] == n + 1 and not report["leftover"]


def test_error_window(browser, workdir, report):
    """When the recorder fails (here: 'All system audio' with an output that does not exist) a readable message
    is shown, and closing it returns to the panel."""
    a = h.App("error", workdir, "no_such_output_name", browser.pid)
    a.choose("system")
    d = a.wait(lambda d: d["error"], 10, "no error window")
    report["message"] = d["error"]
    a.cmd_("close_error")
    a.wait(lambda d: d["panel_open"], 5, "did not return to the panel")
    a.quit()
    report["leftover"] = h.leftover_processes()
    assert "No audio output was found" in report["message"] and not report["leftover"]


def test_finish_window(browser, sink, workdir, report):
    """The finish window: renaming (accents, too long, empty, existing, slash), Delete + Undo, closing by itself."""
    title = "Famous song: Blue sky / Zürich"
    browser.cmd(f"open A 500 {title}")
    a = h.App("finish", workdir, sink.name, browser.pid, extra_env={"LYRESBIRD_FINISH_MS": "2500"})
    d = a.record_short(browser, title)
    report.update(first_name=Path(d["finish"]["path"]).name, info=d["finish"]["info"],
                  buttons=d["finish"]["buttons"])
    path = Path(d["finish"]["path"])
    first_sha = h.sha256(path)
    steps = {}

    def try_name(name, label):
        a.cmd_("type_name", name=name)
        h.pause(0.2)
        b = a.status()["finish"]
        steps[label] = {"typed": name[:60], "path": Path(b["path"]).name, "message": b["message"]}
        return b
    b = try_name("Blue sky song — Ærøskøbing café", "accents")
    accents_ok = Path(b["path"]).name == "Blue sky song — Ærøskøbing café.wav" and Path(b["path"]).exists()
    b = try_name("Ç" * 200, "too_long")
    long_ok = b["message"] == "The name is too long." and Path(b["path"]).name.startswith("Blue sky song")
    b = try_name("   ", "empty")
    empty_ok = b["message"] == "The name can't be empty." and Path(b["path"]).exists()
    other = path.parent / "Existing recording.wav"
    other.write_bytes(b"other")
    b = try_name("Existing recording", "existing")
    exists_ok = (b["message"] == "A recording with this name already exists." and other.read_bytes() == b"other"
                 and Path(b["path"]).exists())
    b = try_name("Existing recording.wav", "existing_with_extension")
    exists_ok = exists_ok and b["message"] == "A recording with this name already exists."
    b = try_name("a/b", "slash")
    slash_ok = "“/”" in (b["message"] or "")
    b = try_name("Final name", "final")
    path = Path(b["path"])
    final_ok = path.name == "Final name.wav" and h.sha256(path) == first_sha and len(list(path.parent.glob("*.wav"))) == 2
    report["name_steps"] = steps
    # does not close by itself while typing (the timeout was shortened to 2.5 s)
    a.cmd_("type_name", name="Half typ", finish=False)
    h.pause(4.0)
    stayed_open = a.status()["finish_visible"]
    a.cmd_("type_name", name="Final name")
    # Delete → Trash, Undo → same content
    a.cmd_("finish_button", button="delete")
    h.pause(0.3)
    d = a.status()
    trashed = Path(d["last_message"].get("trash", ""))
    info = trashed.parent.parent / "info" / (trashed.name + ".trashinfo")
    delete_ok = (d["finish"]["deleted"] and d["finish"]["strip"] and not path.exists() and trashed.is_file()
                 and info.exists() and str(trashed).startswith(str(a.trash)))
    a.cmd_("finish_button", button="undo")
    h.pause(0.3)
    d = a.status()
    undo_ok = path.exists() and h.sha256(path) == first_sha and not trashed.exists() and not info.exists() \
        and not d["finish"]["deleted"]
    a.cmd_("mouse_leave")
    closed = False
    end = time.monotonic() + 14
    while time.monotonic() < end:
        try:
            if a.p.poll() is not None or not a.status()["finish_visible"]:
                closed = True
                break
        except OSError:
            closed = True
            break
        h.pause(0.5)
    a.quit()
    browser.cmd("close A")
    report.update(accents=accents_ok, too_long=long_ok, empty=empty_ok, existing=exists_ok, slash=slash_ok,
                  final_same_content=final_ok, stayed_open_while_typing=stayed_open, delete=delete_ok,
                  undo_same_content=undo_ok, closed_by_itself=closed, leftover=h.leftover_processes())
    assert re.fullmatch(r"Famous-song-Blue-sky-Zurich" + NAME_RE, report["first_name"])
    assert report["buttons"] == ["Delete", "Open folder", "Play"]
    assert "Length" in report["info"] and " kB" in report["info"]
    assert accents_ok and long_ok and empty_ok and exists_ok and slash_ok and final_ok
    assert stayed_open and delete_ok and undo_ok and closed and not report["leftover"]


def test_names(browser, sink, workdir, report):
    """File names for a very long title and an untitled ("Playback") source; the long name is elided in the
    finish window (full name in the tooltip) and shown whole while editing."""
    very_long = ("A very long video title: Slow-motion sunset over the harbour with seagulls and ferries, "
                 "a 4K cinematic documentary, episode 12")
    a = h.App("names", workdir, sink.name, browser.pid, persistent=True)
    try:
        browser.cmd(f"open L 500 {very_long}")
        d = a.record_short(browser, very_long, 2)
        b = d["finish"]
        report["long"] = {"name": Path(b["path"]).name}
        longer = "A much longer name typed by hand, to see how the finish window shows it " * 2
        a.cmd_("type_name", name=longer.strip())
        h.pause(0.2)
        b = a.status()["finish"]
        report["long"].update(elided=b["name_elided"], tooltip_has_full_name=longer.strip() in b["name_tooltip"])
        a.cmd_("name_focus", value=True)
        h.pause(0.2)
        report["editing_has_focus"] = a.status()["finish"]["closing"]["focus"]
        a.cmd_("name_focus", value=False)
        a.close_finish()
        browser.cmd("close L")
        a.cmd_("show")
        browser.cmd("open P 500 Playback")
        d = a.record_short(browser, "Playback", 2)
        report["untitled"] = Path(d["finish"]["path"]).name
        a.close_finish()
        browser.cmd("close P")
    finally:
        a.quit()
    report["leftover"] = h.leftover_processes()
    assert re.fullmatch(r"A-very-long-video-title-Slow-motion" + NAME_RE, report["long"]["name"])
    assert report["long"]["elided"] and report["long"]["tooltip_has_full_name"] and report["editing_has_focus"]
    assert re.fullmatch(r"FakeBrowser" + NAME_RE, report["untitled"]) and not report["leftover"]


def shortcut_launch(a: h.App, wait=True):
    cmd = [h.PY, "-m", "lyresbird.ui", "--shortcut", "--recordings-dir", str(a.folder), "--system-output",
           a.system_output]
    env = {k: v for k, v in a.env.items() if k not in ("XDG_ACTIVATION_TOKEN", "DESKTOP_STARTUP_ID")}
    t = time.monotonic()
    p = subprocess.Popen(cmd, cwd=h.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not wait:
        return p
    p.wait(20)
    return p.returncode, round(time.monotonic() - t, 3)


def test_shortcut_command(browser, sink, workdir, report):
    """The shortcut command (`--shortcut`): while closed, with the panel open, while recording, pressed quickly
    several times; opening from the menu does not stop a recording."""
    browser.cmd("open A 500 Shortcut test")
    serial = browser.serial("Shortcut test")
    a = h.App("shortcut", workdir, sink.name, browser.pid, persistent=True, extra_args=["--shortcut"])
    d = a.status()
    report["closed"] = {"panel_open": d["panel_open"], "action": d["last_shortcut"].get("action"),
                        "apps": len(h.app_processes())}
    h.pause(1.2)
    code, _ = shortcut_launch(a)
    h.pause(0.2)
    d = a.status()
    report["panel_open"] = {"code": code, "panel_open": d["panel_open"], "action": d["last_shortcut"].get("action"),
                            "apps": len(h.app_processes())}
    a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 8, "no row")
    a.choose(serial)
    a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
    menu = subprocess.run([h.PY, "-m", "lyresbird.ui"], cwd=h.ROOT, env=a.env, capture_output=True, timeout=20)
    h.pause(0.8)
    d = a.status()
    report["menu_while_recording"] = {"code": menu.returncode, "recording": bool(d["recording"]),
                                      "window": d["recording_window_visible"], "finish": d["finish_visible"]}
    h.pause(1.0)
    code, _ = shortcut_launch(a)
    d = a.wait(lambda d: d["finish_visible"], 10, "no finish window")
    report["while_recording"] = {"code": code, "action": d["last_shortcut"].get("action"),
                                 "recording": d["recording"], "valid": d["last_result"]["valid_wav"]}
    code, _ = shortcut_launch(a)
    h.pause(0.3)
    d = a.status()
    report["right_after"] = {"code": code, "action": d["last_shortcut"].get("action"),
                             "finish": d["finish_visible"], "panel": d["panel_open"]}
    a.close_finish()
    h.pause(1.2)
    a.cmd_("show")
    a.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 8, "no row")
    a.choose(serial)
    a.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
    h.pause(1.5)
    ps = []
    for _ in range(3):
        ps.append(shortcut_launch(a, wait=False))
        time.sleep(0.12)
    codes = [p.wait(20) for p in ps]
    a.wait(lambda d: d["finish_visible"], 10, "no finish window")
    h.pause(1.0)
    d = a.status()
    report["three_while_recording"] = {"codes": codes, "finish": d["finish_visible"], "panel": d["panel_open"],
                                       "recording": d["recording"], "recorders": a.children()["recorder"],
                                       "apps": len(h.app_processes()),
                                       "files": sorted(f.name for f in a.folder.glob("*.wav"))}
    a.quit()
    h.pause(0.5)
    ps = [shortcut_launch(a, wait=False) for _ in range(3)]
    end = time.monotonic() + 15
    while time.monotonic() < end and sum(p.poll() is not None for p in ps) < 2:
        h.pause(0.1)
    h.pause(1.0)
    apps = h.app_processes()
    try:
        d = a.status()
    except Exception as e:
        d = {"error": str(e)}
    report["three_while_closed"] = {"exit_codes": [p.poll() for p in ps], "apps": len(apps),
                                    "panel_open": d.get("panel_open"), "panel_open_count": d.get("panel_open_count")}
    try:
        a.request({"command": "quit"}, 2)
    except Exception:
        pass
    for p in ps:
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    browser.cmd("close A")
    h.pause(0.5)
    report["leftover"] = h.leftover_processes()
    c, po, m, r, ra, tw, tc = (report[k] for k in ("closed", "panel_open", "menu_while_recording", "while_recording",
                                                   "right_after", "three_while_recording", "three_while_closed"))
    assert c["panel_open"] and c["action"] == "panel" and c["apps"] == 1
    assert po["code"] == 0 and po["panel_open"] and po["action"] in ("panel", "panel_remapped") and po["apps"] == 1
    assert m["code"] == 0 and m["recording"] and m["window"] and not m["finish"]
    assert r["code"] == 0 and r["action"] == "stop" and r["recording"] is None and r["valid"]
    assert ra["action"] == "ignored" and ra["finish"] and not ra["panel"]
    assert tw["codes"] == [0, 0, 0] and tw["finish"] and not tw["panel"] and tw["recording"] is None
    assert tw["recorders"] == 0 and tw["apps"] == 1 and len(tw["files"]) == 2
    assert tc["apps"] == 1 and tc["panel_open"] and tc["panel_open_count"] == 1
    assert sorted(tc["exit_codes"], key=lambda x: (x is None, x))[:2] == [0, 0]
    assert not report["leftover"]
