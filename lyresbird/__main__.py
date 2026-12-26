"""Lyresbird recorder — command line.

  python -m lyresbird                         # interactive: list, choose, press Enter to stop
  python -m lyresbird --list [--all]          # list only
  python -m lyresbird --source SERIAL|system [--duration S] [--output-dir DIR] [--json] [--events] [--output NAME]

If the source closes, the recording continues (the gap is silent) and a new stream of the same application is
followed. It is attached automatically when the title is the same and trustworthy; otherwise you are asked:
in interactive mode type y<N> / n<N> + Enter.

Stop with Enter, Ctrl+C or SIGTERM. Recordings go to ~/Music/Lyresbird by default.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import select
import signal
import sys
import threading

from . import sources as src
from .names import FALLBACK_NAME, SYSTEM_NAME, recording_name
from .paths import recordings_dir
from .recorder import MAX_SECONDS, SYSTEM, Recording


def show_list(include_all: bool) -> list[src.Source]:
    items = src.list_sources(playing_only=not include_all)
    print("  0) All system audio")
    for i, s in enumerate(items, 1):
        state = "" if s.playing else f"  [{'paused' if s.paused else s.state}]"
        print(f"  {i}) {s.display_name()}{state}   (serial {s.serial})")
    if not items:
        print("     (no app is playing audio right now)")
    return items


def bar(peak: float, width: int = 20) -> str:
    n = min(width, int(round(peak * width)))
    return "▮" * n + "·" * (width - n)


def parse_answer(line: str, questions: list[dict]) -> tuple[int, bool] | None:
    """'yes 2', 'no 2', 'y2', 'n 2', 'y' (when there is one question) → (no, yes)"""
    s = line.strip().lower().replace(" ", "")
    for prefix, yes in (("yes", True), ("no", False), ("y", True), ("n", False)):
        if s.startswith(prefix):
            rest = s[len(prefix):]
            if rest.isdigit():
                return int(rest), yes
            if not rest and len(questions) == 1:
                return questions[0]["no"], yes
    return None


def name_info(target) -> tuple[str, str]:
    """(app, title) for the file name: from the source's node info; MPRIS title if certain."""
    if target == SYSTEM:
        return SYSTEM_NAME, ""
    try:
        s = next((x for x in src.list_sources(playing_only=False) if x.serial == target), None)
    except Exception:
        s = None
    if s is None:
        return FALLBACK_NAME, ""
    title = s.media or (s.titles[0] if s.titles and s.title_certain else "")
    return s.app or s.binary or FALLBACK_NAME, title


def record(target, folder: Path, duration: float | None, json_output: bool, label: str,
           max_seconds: float = MAX_SECONDS, output: str | None = None, event_json: bool = False,
           follow: bool = True, name_app: str | None = None, name_title: str | None = None) -> int:
    if name_app is None:
        name_app, suggestion = name_info(target)
        name_title = suggestion if name_title is None else name_title
    path = recording_name(folder, name_app, name_title or "")
    rec = Recording(target, folder, path=path, max_seconds=max_seconds, output=output, follow=follow)
    stop = threading.Event()
    # The signal handler only appends to a list: stop.set() takes a lock, and a signal that arrives while this
    # thread holds it (inside stop.wait() or another handler) made the recorder hang forever. The loop below
    # looks at the list at least every 0.2 s.
    signalled: list[int] = []
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda n, _: signalled.append(n))
    write_lock = threading.Lock()

    def say(text: str, end: str = "\n") -> None:
        with write_lock:
            try:
                print(text, end=end, flush=True)
            except (BrokenPipeError, ValueError):  # the reader (UI) has gone away: stop writing
                pass

    try:
        rec.start()
    except (RuntimeError, OSError) as e:
        if event_json or json_output:
            say(json.dumps({"error": str(e)}, ensure_ascii=False))
        else:
            print(f"Could not start recording: {e}", file=sys.stderr)
        return 2
    if event_json:
        say(json.dumps({"started": {"path": str(rec.path), "target": str(target), "name": label,
                                    "t0_monotonic": rec.t0}}, ensure_ascii=False))

    if not json_output:
        say(f"● Recording: {label}\n  → {rec.path}\n  Press Enter (or Ctrl+C) to stop."
            f"{'' if target == SYSTEM else ' If the source closes, the recording continues with silence and a new stream is followed.'}")
    if event_json:  # tests and the UI: "yes N" / "no N" / "stop" on stdin, event lines on stdout
        def read_commands():
            for line in sys.stdin:
                a = parse_answer(line, rec.pending_questions())
                if a:
                    ok = rec.answer(*a)
                    say(json.dumps({"answer": {"no": a[0], "yes": a[1], "applied": ok}}, ensure_ascii=False))
                elif line.strip() == "stop":
                    stop.set()
            # stdin closed: the UI closed or crashed. Finish the recording cleanly.
            if not stop.is_set():
                rec._event("controlling process went away (stdin), finishing the recording")
                stop.set()
        threading.Thread(target=read_commands, daemon=True).start()

    def publish_events():
        while not stop.is_set():
            o = rec.next_event(0.5)
            if o is None:
                continue
            if event_json:
                say(json.dumps({"event": o}, ensure_ascii=False))
            elif not json_output:
                if o.get("type") == "question":
                    say(f"\r  ? Candidate {o['no']}: {o['app']} — {o['title'] or '(untitled)'} ({o['reason']}).\n"
                        f"    Add it to the main recording? Type 'y{o['no']}' or 'n{o['no']}' and press Enter."
                        f" Until you answer it is recorded separately." + " " * 10)
    threading.Thread(target=publish_events, daemon=True).start()

    interactive = sys.stdin.isatty() and duration is None and not event_json
    shown = 0
    while not stop.is_set() and not signalled and not rec.finished.is_set():
        if duration is not None and rec.elapsed >= duration:
            break
        if interactive and select.select([sys.stdin], [], [], 0.2)[0]:
            line = sys.stdin.readline()
            if not line.strip():
                break
            a = parse_answer(line, rec.pending_questions())
            if a:
                ok = rec.answer(*a)
                say(f"  {'Added' if ok and a[1] else 'Deleted' if ok else 'No pending question with this number'}"
                    f" (candidate {a[0]})")
            else:
                say("  Not understood. Enter: stop, y<N>/n<N>: add/delete the candidate")
        if not interactive:
            stop.wait(0.2)
        if not json_output:
            for e in rec.events[shown:]:
                if "QUESTION" not in e:
                    say(f"\r  ! {e}" + " " * 30)
            shown = len(rec.events)
            g = rec.elapsed
            say(f"\r  {int(g // 60):02d}:{g % 60:04.1f}  {bar(rec.peak)}  in file {rec.seconds:6.1f} s", end="")
    stop.set()
    result = rec.stop()
    if json_output:
        d = asdict(result)
        d["path"] = str(result.path)
        say(json.dumps(d, ensure_ascii=False))
    else:
        say(f"\n■ Stopped. {result.seconds:.2f} s of audio written (wall time {result.wall_seconds:.2f} s)."
            f"\n  File: {result.path}  [{'ok' if result.valid_wav else 'PROBLEM: ' + str(result.error)}]")
        for o in result.kept_candidates:
            say(f"  ! Unanswered candidate {o['no']} ({o['title'] or o['app']}) in a separate file: {o.get('file')}")
        for e in result.events[shown:]:
            say(f"  ! {e}")
    return 0 if result.valid_wav else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="lyresbird-record", description="Records a playing source as WAV.")
    ap.add_argument("--list", action="store_true", help="list sources and exit")
    ap.add_argument("--all", action="store_true", help="also show paused/idle streams")
    ap.add_argument("--source", help="source serial number or 'system'")
    ap.add_argument("--duration", type=float, help="stop automatically after this many seconds")
    ap.add_argument("--max-seconds", type=float, default=MAX_SECONDS,
                    help=f"upper length limit in seconds (default {MAX_SECONDS})")
    ap.add_argument("--output-dir", type=Path, default=None, help="recordings folder (default ~/Music/Lyresbird)")
    ap.add_argument("--json", action="store_true", help="print the list/result as JSON")
    ap.add_argument("--events", action="store_true",
                    help="print events as JSON lines, read 'yes N' / 'no N' / 'stop' from stdin")
    ap.add_argument("--output", help="node.name of the output for a 'system' recording (default: default output)")
    ap.add_argument("--name-app", help="app name in the file name (read from the source if not given)")
    ap.add_argument("--name-title", help="title in the file name (empty: app name only)")
    ap.add_argument("--no-follow", action="store_true", help="do not follow a new stream when the source closes")
    a = ap.parse_args()
    folder = a.output_dir or recordings_dir()

    if a.list:
        if a.json:
            print(json.dumps([dict(asdict(s), display_name=s.display_name(), playing=s.playing)
                              for s in src.list_sources(playing_only=not a.all)], ensure_ascii=False))
        else:
            show_list(a.all)
        return 0

    if a.source:
        target = SYSTEM if a.source == SYSTEM else int(a.source)
        label = "All system audio" if target == SYSTEM else f"serial {target}"
        return record(target, folder, a.duration, a.json, label, a.max_seconds, a.output, a.events, not a.no_follow,
                      a.name_app, a.name_title)

    print("Sources playing audio:")
    items = show_list(a.all)
    try:
        choice = input("Number of the source to record (empty = quit): ").strip()
    except (EOFError, KeyboardInterrupt):
        return 1
    if not choice:
        return 0
    if not choice.isdigit() or int(choice) > len(items):
        print("Invalid choice.")
        return 2
    n = int(choice)
    if n == 0:
        return record(SYSTEM, folder, a.duration, False, "All system audio", a.max_seconds, a.output)
    s = items[n - 1]
    return record(s.serial, folder, a.duration, False, s.display_name(), a.max_seconds, follow=not a.no_follow)


if __name__ == "__main__":
    sys.exit(main())
