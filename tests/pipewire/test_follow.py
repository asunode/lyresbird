"""Source following with the recorder CLI (on the virtual output; nothing is heard).

The streams come from fake_browser.py in one process (like browser tabs: same app and pid). Where the time lost
around a reconnection is measured, the virtual output's monitor is recorded next to the followed recording as a
reference: missing time = 10 ms windows where the reference has the tone (≥ −30 dBFS) and the followed recording
does not. The two recordings are aligned by their time.monotonic() starts (t0_monotonic).
"""
from __future__ import annotations

from pathlib import Path

from . import helpers as h
from .measure import absent_db, measure, missing_time, tone_db

ABSENT = -80.0            # a tone in silence: 10 ms windows (tone_db)
ABSENT_BESIDE = -45.0     # a tone next to a present one: absent_db (see there; no trace ≈ −60, 10 ms of it ≈ −32)


def leftover_temp(folder: Path) -> list[str]:
    return [p.name for p in folder.glob(".*.candidate*.wav")]


def test_same_title_reopens(browser, sink, workdir, report):
    """A source that closes and reopens with the same title is attached again automatically, losing ≤ 0.3 s."""
    browser.cmd("open A1 440 Video A")
    serial = browser.serial("Video A")
    ref = h.Recorder("system", 40, workdir, system_output=sink.name)
    questions = []
    fol = h.Recorder(serial, 40, workdir, policy=h.no_policy(questions))
    h.pause(2.0)
    cycles = []
    no = 1
    for gap in (1.0, 0.3, 3.0, -0.2, -0.5):   # negative: the new stream opens BEFORE the old one closes
        old, new = f"A{no}", f"A{no + 1}"
        if gap >= 0:
            t_close = browser.cmd(f"close {old}")
            h.pause(gap)
            t_open = browser.cmd(f"open {new} 440 Video A")
        else:
            t_open = browser.cmd(f"open {new} 440 Video A")
            h.pause(-gap)
            t_close = browser.cmd(f"close {old}")
        cycles.append({"gap": gap, "t_close": t_close, "t_open": t_open})
        no += 1
        h.pause(3.0)
    r_ref, r_fol = ref.stop(), fol.stop()
    browser.cmd(f"close A{no}")
    for c in cycles:
        c.update(missing_time(r_fol, r_ref, 440, min(c["t_close"], c["t_open"]) - 0.3,
                              max(c["t_close"], c["t_open"]) + 2.0))
    attached = fol.of_type("attached")
    report.update(cycles=[{k: v for k, v in c.items() if not k.startswith("t_")} for c in cycles],
                  attached=len(attached), questions=len(questions), foreign=r_fol["foreign_links"],
                  seconds=r_fol["seconds"], wall_seconds=r_fol["wall_seconds"])
    assert len(attached) == 5 and all(a["automatic"] for a in attached)
    assert not questions and not r_fol["foreign_links"] and r_fol["valid_wav"]
    assert max(c["missing_seconds"] for c in cycles) <= 0.3


def test_title_change(browser, sink, workdir, report):
    """A stream with a new title: attached without asking when the app has no other open stream; asked when it
    has (yes / no / no answer)."""
    for case, freq in (("automatic", 600), ("yes", 660), ("no", 700), ("unanswered", 740)):
        folder = workdir / case
        if case != "automatic":
            browser.cmd("open K 1500 Video Other")
            browser.serial("Video Other")
            browser.cmd("pause K")
        browser.cmd("open X 440 Video One")
        serial = browser.serial("Video One")
        ref = h.Recorder("system", 20, folder, system_output=sink.name)
        fol = h.Recorder(serial, 20, folder, policy=lambda e, c=case: ((c if c != "unanswered" else None), 2.0))
        h.pause(2.0)
        t_close = browser.cmd("close X")
        h.pause(0.5)
        t_open = browser.cmd(f"open Y {freq} Video Two")
        h.pause(5.0)
        r_ref, r_fol = ref.stop(), fol.stop()
        browser.cmd("close Y")
        if case != "automatic":
            browser.cmd("close K")
        questions = fol.of_type("question")
        start = t_open - r_fol["t0_monotonic"]
        level = tone_db(r_fol["path"], freq, start + 0.5, r_fol["seconds"] - 0.3, peak=(case != "yes"))
        d = {"questions": len(questions), "reason": questions[0]["reason"] if questions else None,
             "attached": len(fol.of_type("attached")), "new_tone_in_main_dbfs": level,
             "kept": r_fol["kept_candidates"], "rejected": len(r_fol["rejected_candidates"]),
             "leftover_temp": leftover_temp(folder)}
        if case in ("automatic", "yes"):
            d.update(missing_time(r_fol, r_ref, freq, t_close - 0.3, t_open + 4.0))
        report[case] = d
        if case == "automatic":
            assert d["questions"] == 0 and d["attached"] == 1 and level > -20 and d["missing_seconds"] <= 0.3
        elif case == "yes":
            assert d["questions"] == 1 and d["reason"].startswith("title changed")
            assert d["attached"] == 1 and level > -20 and d["missing_seconds"] <= 0.3
        elif case == "no":
            assert d["questions"] == 1 and d["attached"] == 0 and level < ABSENT and d["rejected"] == 1
            assert not d["leftover_temp"]
        else:
            kept = r_fol["kept_candidates"]
            assert d["questions"] == 1 and d["attached"] == 0 and level < ABSENT and len(kept) == 1
            assert kept[0].get("file") and tone_db(kept[0]["file"], freq, 0.3, kept[0]["seconds"] - 0.3) > -20
            assert not d["leftover_temp"]
        h.pause(0.5)


def test_untrusted_title_and_several_candidates(browser, workdir, report):
    """An untrusted title (like Chrome's "Playback") and several candidates at once."""
    for case, other_open in (("untrusted_single_stream", False), ("untrusted_other_stream_open", True)):
        if other_open:
            browser.cmd("open K 1500 Playback")
            h.pause(0.6)
            browser.cmd("pause K")
        browser.cmd("open P1 440 Playback")
        h.pause(0.6)
        serial = max(int(p["object.serial"]) for o, p in h.src.nodes(h.src.pw_dump())
                     if p.get("media.name") == "Playback" and str(p.get("application.process.id")) == str(browser.pid)
                     and o["info"].get("state") == "running")
        fol = h.Recorder(serial, 15, workdir / case, policy=lambda e: ("yes", 0.5))
        h.pause(2.0)
        browser.cmd("close P1")
        h.pause(0.5)
        t_open = browser.cmd("open P2 440 Playback")
        h.pause(3.0)
        r = fol.stop()
        browser.cmd("close P2")
        if other_open:
            browser.cmd("close K")
        questions = fol.of_type("question")
        d = {"questions": len(questions), "reason": questions[0]["reason"] if questions else None,
             "attached": len(fol.of_type("attached")),
             "after_440_dbfs": tone_db(r["path"], 440, t_open - r["t0_monotonic"] + 0.5, r["seconds"] - 0.3)}
        report[case] = d
        if other_open:
            assert d["questions"] == 1 and d["reason"].startswith("title not trusted")
        else:
            assert d["questions"] == 0
        assert d["attached"] == 1 and d["after_440_dbfs"] > -20
        h.pause(0.5)
    # several candidates: after the close two streams with the same title; yes to the first, no to the second
    browser.cmd("open X 440 Video One")
    serial = browser.serial("Video One")
    given = {}

    def policy(e):
        answer = "yes" if not given else "no"
        given[e["serial"]] = answer
        return answer, 1.0
    folder = workdir / "several"
    fol = h.Recorder(serial, 15, folder, policy=policy)
    h.pause(2.0)
    browser.cmd("close X")
    h.pause(0.5)
    t_open = browser.cmd("open Y 660 Video One")
    h.pause(0.3)
    browser.cmd("open Z 990 Video One")
    h.pause(3.5)
    r = fol.stop()
    browser.cmd("close Y")
    browser.cmd("close Z")
    questions = fol.of_type("question")
    start = t_open - r["t0_monotonic"] + 1.0
    d = {"questions": len(questions), "reasons": [q["reason"] for q in questions], "answers": given,
         "attached": [(a["serial"], a["automatic"]) for a in fol.of_type("attached")],
         "660_dbfs": tone_db(r["path"], 660, start, r["seconds"] - 0.3),
         "990_dbfs": absent_db(r["path"], 990.0),
         "leftover_temp": leftover_temp(folder)}
    report["several_candidates"] = d
    first_yes = [k for k, v in given.items() if v == "yes"]
    assert d["questions"] == 2 and all(x == "several candidates" for x in d["reasons"])
    assert len(d["attached"]) == 1 and d["attached"][0][0] in first_yes
    assert d["660_dbfs"] > -20 and d["990_dbfs"] < ABSENT_BESIDE and not d["leftover_temp"]


def test_other_streams_stay_out(browser, workdir, report):
    """A stream of the same app that was already open, and one opened during the recording, never get in."""
    browser.cmd("open A1 440 Video A")
    browser.cmd("open C 880 Video C")
    serial = browser.serial("Video A")
    serial_c = browser.serial("Video C")
    questions = []
    fol = h.Recorder(serial, 30, workdir, policy=h.no_policy(questions))
    h.pause(2.0)
    browser.cmd("pause C")
    h.pause(1.0)
    browser.cmd("play C")              # a stream that was already open: corked → running (not a candidate)
    h.pause(1.0)
    browser.cmd("close A1")            # the followed stream closes; C keeps playing
    h.pause(1.0)
    browser.cmd("open A2 440 Video A")  # same title, single candidate → attached automatically
    h.pause(2.0)
    browser.cmd("open D 1320 Video D")  # a new tab while the followed one is open: early candidate, dropped
    h.pause(4.0)
    r = fol.stop()
    for k in ("A2", "D", "C"):
        browser.cmd(f"close {k}")
    o = {f"{f:g}Hz_dbfs": absent_db(r["path"], f) for f in (880.0, 1320.0)}
    dropped = [e.get("serial") for e in fol.of_type("dropped")]
    # The followed tone comes from two streams (A1, then A2) whose phases are unrelated, and the source itself
    # has phase jumps when other streams change state (they are in the output's monitor too). A single DFT over
    # the whole file adds these parts with their phases and can show anything from −12 to −35 dBFS for a tone
    # that is at −10.5 dBFS throughout, so the present tone is measured in 10 ms windows (median), like the
    # other following tests. The absent tones: their loudest moment anywhere in the file (absent_db).
    o["440Hz_dbfs"] = tone_db(r["path"], 440, 0.5, r["seconds"] - 0.3)
    report.update(levels=o, attached=[(a["serial"], a["title"]) for a in fol.of_type("attached")],
                  questions=[(q["title"], q["reason"]) for q in questions], dropped=dropped,
                  foreign=r["foreign_links"])
    assert o["880Hz_dbfs"] < ABSENT_BESIDE and o["1320Hz_dbfs"] < ABSENT_BESIDE and o["440Hz_dbfs"] > -20
    assert not any(q["serial"] == serial_c for q in questions) and serial_c not in dropped
    assert len(report["attached"]) == 1 and report["attached"][0][1] == "Video A" and not r["foreign_links"]


def test_source_never_returns(browser, workdir, report):
    """The source does not come back: silence goes on and the file stays intact."""
    browser.cmd("open A 440 Video A")
    serial = browser.serial("Video A")
    questions = []
    fol = h.Recorder(serial, 15, workdir, policy=h.no_policy(questions))
    h.pause(2.0)
    t_close = browser.cmd("close A")
    h.pause(10.0)
    r = fol.stop()
    t = t_close - r["t0_monotonic"]
    o = measure(Path(r["path"]), (440.0,), 0.5, {"before": (0.3, t - 0.2), "after": (t + 0.3, 1e9)})
    trailing = [s for s in o["silent_parts"] if s[0] + s[1] >= o["seconds"] - 0.02]
    errors = h.ffmpeg_errors(r["path"])
    report.update(file_seconds=o["seconds"], wall_seconds=r["wall_seconds"], closed_at=round(t, 3),
                  trailing_silence=trailing, before_440_dbfs=o["levels"]["before"]["440Hz_dbfs"],
                  ffmpeg_errors=errors, questions=len(questions))
    assert r["valid_wav"] and not errors and abs(r["wall_seconds"] - o["seconds"]) < 0.05
    assert trailing and trailing[0][1] >= (o["seconds"] - t) - 0.5 and not r["foreign_links"]
    assert o["levels"]["before"]["440Hz_dbfs"] > -20
