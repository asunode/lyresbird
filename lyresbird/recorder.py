"""A recording that follows its source.

The audio of a source (an application stream, `object.serial`) or of "All system audio" (the output monitor) is
written to a WAV file. The file's timeline is tied to real time: position = (now − start) × 48000.

FOLLOWING
  * When the source stream closes, the file stays open and the gap is filled with silence.
  * Candidate: a new stream from the same application (application.name + process.binary + process.id) that opens
    while or after the old stream closes. A stream that opens while the old one is still open is an "early"
    candidate: it is recorded to a temporary file right away; if the old stream closes within EARLY_WINDOW s it
    becomes a candidate, otherwise (another tab) it is dropped and its temporary file is deleted. Other streams that
    were open when the recording started are never candidates.
  * If the title is trustworthy (media.name is a real title), equal to the old one and there is a single candidate,
    the stream is attached automatically.
  * If the title changed, is not trustworthy (Chrome: "Playback") or there are several candidates, the user is
    asked. Until an answer arrives the candidate is recorded to a temporary file (at most MAX_CANDIDATES).
      yes → the temporary audio is mixed into the main file at the right time position; the stream keeps writing
            to the main recording
      no  → the temporary file is deleted
      stopped without an answer → the temporary recording is kept as a separate file
            (`<name>_candidate<N>.wav`) and reported in the result
  * New streams are seen through `pw-dump -m` events (graph.py); there is no polling.

PROTECTION
  node.dont-reconnect / node.dont-fallback / node.dont-move: pw-record never links to anything but its target.
  If the recording node gets linked to something else, it is reported as `foreign_links`.
  Candidates come from the same application only; a microphone or another application is never a candidate.

LIMITS
  Audio is written to disk in 0.1 s chunks; temporary candidates go to disk too. Maximum length (3 h by default),
  runaway guard (stop if the file gets 10 % ahead of real time), last 4 KB of stderr, bounded event lists, at most
  1 main + MAX_CANDIDATES candidate pw-record processes at a time.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import datetime as dt
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from .graph import Graph
from .sources import GENERIC_MEDIA_NAMES
from .wav import TimelineWav, WavError

RATE = 48000
CHANNELS = 2
FRAME_BYTES = 4
SYSTEM = "system"
MAX_SECONDS = 3 * 3600
MAX_EVENTS = 200
MAX_CANDIDATES = 3
EARLY_WINDOW = 2.0     # a new stream opened at most this long before the old one closed counts as a candidate
GAP_SECONDS = 0.25     # after this long without data the next small chunk is re-aligned to its arrival time
PAD_MARGIN = 0.5       # padding silence is written this far behind real time
CHUNK = 19200          # 0.1 s
DECISION_AGE = 1.0     # a candidate is decided once it is this old: probe streams (~10 ms) are filtered out and
                       # several candidates that open together are seen together. No audio is lost: a candidate
                       # is written to a temporary file from the start and inserted at the right place on accept.


@dataclass
class RecordingResult:
    path: Path
    frames: int
    seconds: float
    wall_seconds: float
    first_data_delay: float | None
    valid_wav: bool
    error: str | None
    source_closed_at: float | None           # first closing time (from the start of the recording)
    linked_nodes: list[str] = field(default_factory=list)
    foreign_links: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    retries: int = 0
    t0_monotonic: float = 0.0                # time.monotonic() that corresponds to frame 0 of the file
    attachments: list[dict] = field(default_factory=list)   # following: every re-attachment
    closures: list[float] = field(default_factory=list)     # times the followed stream closed (s)
    kept_candidates: list[dict] = field(default_factory=list)
    rejected_candidates: list[dict] = field(default_factory=list)
    max_pw_record: int = 0
    gap_realigns: int = 0                    # re-alignments after a data gap


def default_name(folder: Path, when: dt.datetime | None = None) -> Path:
    """Date-time name suggestion; on a clash `_2`, `_3` … is added when the file is opened atomically."""
    when = when or dt.datetime.now()
    return folder / f"recording_{when:%Y-%m-%d_%H-%M-%S}.wav"


def _open_exclusive(path: Path, cls=TimelineWav):
    stem = path.stem
    for n in range(1, 100):
        candidate = path if n == 1 else path.with_name(f"{stem}_{n}.wav")
        try:
            return candidate, cls(candidate, RATE, CHANNELS)
        except FileExistsError:
            continue
    raise RuntimeError("Could not reserve a recording file name")


def title_trusted(props: dict) -> bool:
    return str(props.get("media.name", "")).strip().lower() not in GENERIC_MEDIA_NAMES


def app_key(props: dict) -> tuple:
    return (props.get("application.name"), props.get("application.process.binary"),
            props.get("application.process.id"))


class Capture:
    """One pw-record process. Passes data chunks on with `recording._data(self, chunk, when)`."""

    def __init__(self, recording: "Recording", target: str, serial: int | None, system: bool, suffix: str):
        self.recording, self.target, self.serial, self.system = recording, target, serial, system
        self.node_name = f"{recording.node_prefix}-{suffix}"
        self.pos: int | None = None     # position of the next frame on the main timeline
        self.realigns = 0
        self.rest = b""                  # bytes left over that do not fill a frame
        self.first_data: float | None = None
        self.last_data: float | None = None
        self.done = threading.Event()
        self._stderr = deque(maxlen=4096)

    def start(self) -> None:
        props = [f"node.name = {self.node_name}", 'node.description = "Lyresbird"',
                 "node.dont-reconnect = true", "node.dont-fallback = true", "node.dont-move = true",
                 "media.role = Production"]
        if self.system:
            props.append("stream.capture.sink = true")
        cmd = ["pw-record", "--raw", "--format", "s16", "--rate", str(RATE), "--channels", str(CHANNELS),
               "--target", self.target, "-P", "{ " + " ".join(props) + " }", "-"]
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read(self) -> None:
        fd = self.p.stdout.fileno()
        while True:
            chunk = os.read(fd, CHUNK)
            if not chunk:
                break
            self.recording._data(self, chunk, time.monotonic())
        self.done.set()

    def _read_stderr(self) -> None:
        fd = self.p.stderr.fileno()
        while chunk := os.read(fd, 1024):
            self._stderr.extend(chunk)

    def stop(self, wait: float = 3.0) -> None:
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGINT)
            try:
                self.p.wait(wait)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.done.wait(wait)

    @property
    def error_text(self) -> str:
        return bytes(self._stderr).decode(errors="replace").strip()


class Candidate:
    def __init__(self, no: int, node: dict, added_at: float, early: bool):
        self.no, self.serial, self.props = no, node["serial"], node["props"]
        self.added_at = added_at
        self.early = early                # opened while the old stream was still open
        self.state = "early" if early else "new"   # early / new / asked / accepted / rejected / kept / dropped
        self.capture: Capture | None = None
        self.temp: TimelineWav | None = None
        self.temp_path: Path | None = None
        self.temp_start: int | None = None   # position of the temp file's frame 0 on the main timeline
        self.closed = False
        self.reason = ""

    @property
    def title(self) -> str:
        return str(self.props.get("media.name", ""))

    def summary(self, t0: float) -> dict:
        return {"no": self.no, "serial": self.serial, "app": self.props.get("application.name"),
                "title": self.title, "trusted": title_trusted(self.props), "reason": self.reason,
                "added_at": round(self.added_at - t0, 3), "state": self.state}


class Recording:
    def __init__(self, target: int | str, folder: Path, path: Path | None = None, max_seconds: float = MAX_SECONDS,
                 output: str | None = None, follow: bool = True):
        """target: the source stream's object.serial or "system". output: the output name for a system recording
        (the default output if not given)."""
        self.target = target
        folder.mkdir(parents=True, exist_ok=True)
        self._wanted_path = path or default_name(folder)
        self.path = self._wanted_path
        self.max_seconds = max_seconds
        self.output = output
        self.follow = follow and target != SYSTEM
        self.node_prefix = f"lyresbird-rec-{os.getpid()}-{int(time.monotonic() * 1000) % 100000}"
        self.peak = 0.0
        self.events: list[str] = []
        self.event_queue: deque = deque(maxlen=MAX_EVENTS)   # structured events for the UI / CLI
        self._event_cond = threading.Condition()
        self.finished = threading.Event()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.retries = 0
        self._closures: list[float] = []
        self._attachments: list[dict] = []
        self._linked: set[str] = set()
        self._foreign: set[str] = set()
        self._candidates: dict[int, Candidate] = {}
        self._candidate_no = 0
        self._ignored: set[int] = set()       # serials that will never be candidates
        self._captures: list[Capture] = []
        self._max_pw = 0
        self._realigns = 0
        self.active: Capture | None = None
        self._first_data = None
        self.t0 = time.monotonic()

    # --- public -------------------------------------------------------------------------------------
    @property
    def seconds(self) -> float:
        return self.wav.frames / RATE

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def start(self) -> None:
        self.graph = Graph().start()
        if self.target == SYSTEM:
            target_name = self.output or self.graph.default_sink()
            if not target_name or not self.graph.by_name(target_name):
                self.graph.stop()
                raise RuntimeError(f"Audio output not found: {target_name}")
            self.followed = {"serial": None, "name": target_name, "props": {}}
            self.app = None
        else:
            serial = int(self.target)
            node = self.graph.by_serial(serial)
            if node is None:  # the event stream may be late: wait briefly
                self.retries += 1
                self.graph.wait_for(lambda: self.graph.by_serial(serial) is not None, 1.0)
                node = self.graph.by_serial(serial)
            if node is None or node["props"].get("media.class") != "Stream/Output/Audio":
                self.graph.stop()
                raise RuntimeError(f"Source not found (serial {serial}); it may have closed")
            self.followed = {"serial": serial, "name": str(serial), "props": node["props"]}
            self.app = app_key(node["props"])
            self._ignored = {n["serial"] for n in self.graph.nodes()
                             if n["props"].get("media.class") == "Stream/Output/Audio"}
        self.path, self.wav = _open_exclusive(self._wanted_path)
        self.t0 = time.monotonic()
        self.graph.listen(self._graph_event)
        c = Capture(self, self.followed["name"], self.followed["serial"], self.target == SYSTEM, "main")
        self.active = c
        self._add_capture(c)
        threading.Thread(target=self._timer, daemon=True).start()

    def answer(self, no: int, yes: bool) -> bool:
        with self._lock:
            c = self._candidates.get(no)
            if c is None or c.state != "asked":
                return False
            if yes:
                self._accept(c, automatic=False, now=time.monotonic())
            else:
                self._reject(c)
            return True

    def pending_questions(self) -> list[dict]:
        with self._lock:
            return [c.summary(self.t0) for c in self._candidates.values() if c.state == "asked"]

    def next_event(self, timeout: float) -> dict | None:
        with self._event_cond:
            if not self.event_queue:
                self._event_cond.wait(timeout)
            return self.event_queue.popleft() if self.event_queue else None

    def stop(self) -> RecordingResult:
        now = time.monotonic()
        wall = now - self.t0
        self._stop.set()
        self.graph.unlisten(self._graph_event)
        with self._lock:
            captures = list(self._captures)
        for c in captures:
            c.stop()
        kept, rejected = [], []
        error, valid = None, False
        with self._lock:
            for c in self._candidates.values():
                if c.state in ("asked", "new") and c.temp is not None:
                    kept.append(self._keep(c))
                elif c.temp is not None:
                    self._delete_temp(c)
                if c.state == "rejected":
                    rejected.append(c.summary(self.t0))
            self.wav.pad(int(round(wall * RATE)))
            try:
                info = self.wav.close()
                valid = info.frames == self.wav.frames and info.sample_rate == RATE and info.channels == CHANNELS
            except WavError as e:
                error = f"{e.code}: {e}"
        for c in captures:
            if c.error_text and "target not found" not in c.error_text:
                self._event(f"pw-record ({c.node_name}): {c.error_text[-300:]}")
        self.graph.stop()
        return RecordingResult(
            self.path, self.wav.frames, self.wav.frames / RATE, wall,
            None if self._first_data is None else self._first_data - self.t0, valid, error,
            self._closures[0] if self._closures else None, sorted(self._linked), sorted(self._foreign),
            list(self.events), self.retries, self.t0, list(self._attachments), list(self._closures),
            kept, rejected, self._max_pw, self._realigns)

    # --- internals ----------------------------------------------------------------------------------
    def _event(self, text: str, **data) -> None:
        if len(self.events) < MAX_EVENTS:
            self.events.append(f"{time.monotonic() - self.t0:.2f} s: {text}")
        if data:
            with self._event_cond:
                self.event_queue.append(data)
                self._event_cond.notify_all()

    def _add_capture(self, c: Capture) -> None:
        with self._lock:
            self._captures = [x for x in self._captures if not x.done.is_set()]
            self._captures.append(c)
            self._max_pw = max(self._max_pw, len(self._captures))
        c.start()

    def _data(self, c: Capture, chunk: bytes, now: float) -> None:
        with self._lock:
            raw_bytes = len(chunk)
            chunk = c.rest + chunk
            whole = len(chunk) - len(chunk) % FRAME_BYTES
            c.rest = chunk[whole:]
            chunk = chunk[:whole]
            if not chunk or self.wav._f.closed:
                return
            n = len(chunk) // FRAME_BYTES
            if c.pos is None:
                c.pos = max(0, int(round((now - self.t0) * RATE)) - n)
                c.first_data = now
            elif (c.last_data is not None and now - c.last_data > GAP_SECONDS and raw_bytes < CHUNK):
                # The stream sent no data for a while (e.g. a paused stream went "idle") and now a small chunk
                # arrived: re-align it on the timeline to its arrival time; the gap stays silent. Data that piled up
                # because of a delay (system load) is read as full CHUNKs and is not re-aligned: the timeline does
                # not shift.
                expected = max(0, int(round((now - self.t0) * RATE)) - n)
                if expected - c.pos > int(GAP_SECONDS * RATE):
                    c.pos = expected
                    c.realigns += 1
                    self._realigns += 1
            c.last_data = now
            cand = next((x for x in self._candidates.values() if x.capture is c), None)
            if cand is not None and cand.state != "accepted":
                if cand.temp is not None:
                    if cand.temp_start is None:
                        cand.temp_start = c.pos
                    cand.temp.mix(c.pos - cand.temp_start, chunk)
            else:
                if self._first_data is None:
                    self._first_data = now
                if self.wav.frames > (now - self.t0 + 2.0) * RATE * 1.1:
                    if not self.finished.is_set():
                        self._event("GUARD: data arrives faster than real time, recording stopped", type="guard")
                        self.finished.set()
                    return
                self.wav.mix(c.pos, chunk)
            c.pos += n
        samples = memoryview(chunk).cast("h")
        if len(samples) and (cand is None or cand.state == "accepted"):
            self.peak = max(max(samples), -min(samples)) / 32768

    def _timer(self) -> None:
        last_header = time.monotonic()
        while not self._stop.wait(0.1):
            now = time.monotonic()
            with self._lock:
                if self._stop.is_set():
                    break
                self.wav.pad(int((now - self.t0 - PAD_MARGIN) * RATE))
                if now - last_header >= 1.0:
                    self.wav.update_header()
                    last_header = now
                for c in list(self._candidates.values()):
                    if c.state == "early" and now - c.added_at > EARLY_WINDOW:  # old stream did not close
                        self._drop(c, "the old stream did not close (another stream)")
                    elif c.state == "new" and now - c.added_at >= DECISION_AGE:
                        self._decide(c, now)
            if now - self.t0 >= self.max_seconds and not self.finished.is_set():
                self._event(f"maximum length ({self.max_seconds:g} s) reached, recording finished", type="limit")
                self.finished.set()

    # --- graph events -------------------------------------------------------------------------------
    def _graph_event(self, event: str, n: dict, now: float) -> None:
        if self._stop.is_set():
            return
        if n["type"] == "PipeWire:Interface:Link":
            if event == "added":
                self._check_link(n)
            return
        if n["type"] != "PipeWire:Interface:Node" or n["props"].get("media.class") != "Stream/Output/Audio":
            return
        with self._lock:
            if event == "removed":
                if self.active is not None and self.active.serial is not None and n["serial"] == self.active.serial:
                    if self.follow:
                        self._followed_closed(now)
                    else:
                        self._closures.append(round(now - self.t0, 3))
                        self._event("source closed", type="closed", at=round(now - self.t0, 3))
                for c in list(self._candidates.values()):
                    if c.serial == n["serial"]:
                        c.closed = True
                        if c.state in ("early", "new"):
                            self._drop(c, f"short-lived stream ({(now - c.added_at) * 1000:.0f} ms)")
                return
            if not self.follow:
                return
            if event == "changed":
                if self.active is not None and n["serial"] == self.active.serial:
                    new = str(n["props"].get("media.name", ""))
                    if new != str(self.followed["props"].get("media.name", "")):
                        self._event(f"the followed stream's title changed: {new}", type="title", title=new)
                    self.followed["props"] = n["props"]
                for c in list(self._candidates.values()):
                    if c.serial == n["serial"]:
                        c.props = n["props"]
                return
            # added
            if n["serial"] in self._ignored or app_key(n["props"]) != self.app:
                return
            if any(c.serial == n["serial"] for c in self._candidates.values()):
                return
            if sum(1 for c in self._candidates.values() if c.state in ("early", "new", "asked")) >= MAX_CANDIDATES:
                self._ignored.add(n["serial"])
                self._event(f"candidate limit reached, serial {n['serial']} ignored", type="candidate_limit",
                            serial=n["serial"])
                return
            self._candidate_no += 1
            early = self.active is not None
            c = Candidate(self._candidate_no, n, now, early=early)
            self._candidates[c.no] = c
            self._record_candidate(c)  # decided DECISION_AGE later (_timer)

    def _check_link(self, link: dict) -> None:
        inp = self.graph.objects.get(link.get("input"))
        out = self.graph.objects.get(link.get("output"))
        if not inp or not str(inp["props"].get("node.name", "")).startswith(self.node_prefix):
            return
        with self._lock:
            c = next((x for x in self._captures if x.node_name == inp["props"].get("node.name")), None)
            if c is None or out is None:
                return
            name = f'{out["props"].get("node.name", "?")} (serial {out["serial"]}, {out["props"].get("media.class")})'
            if len(self._linked) < 50:
                self._linked.add(name)
            foreign = (out["serial"] != c.serial) if c.serial is not None else (out["props"].get("node.name") != c.target)
            if foreign and name not in self._foreign and len(self._foreign) < 50:
                self._foreign.add(name)
                self._event(f"WARNING link to an unexpected node: {name}", type="foreign", node=name)

    def _followed_closed(self, now: float) -> None:
        if len(self._closures) < 10000:
            self._closures.append(round(now - self.t0, 3))
        self._event("the followed stream closed; continuing with silence, waiting for a new stream", type="closed",
                    at=round(now - self.t0, 3), serial=self.active.serial)
        old = self.active
        self.active = None
        threading.Thread(target=old.stop, daemon=True).start()
        for c in list(self._candidates.values()):
            if c.state == "early":
                if now - c.added_at <= EARLY_WINDOW:
                    c.state = "new"
                else:
                    self._drop(c, "opened long before the old stream closed")
        for c in [x for x in self._candidates.values() if x.state == "new"]:
            if c.state == "new" and now - c.added_at >= DECISION_AGE:
                self._decide(c, now)

    def _record_candidate(self, c: Candidate) -> None:
        c.temp_path, c.temp = _open_exclusive(self.path.with_name(f".{self.path.stem}.candidate{c.no}.wav"))
        c.capture = Capture(self, str(c.serial), c.serial, False, f"candidate{c.no}")
        self._add_capture(c.capture)

    def _decide(self, c: Candidate, now: float) -> None:
        """Automatic attachment (single candidate and no stream attached yet):
          1) the title is trustworthy and equal to the old one, or
          2) the application has no other open stream (even if the title changed or is not trustworthy).
        Otherwise the user is asked: several candidates, or a different/untrusted title while another stream of
        the application is open."""
        waiting = [x for x in self._candidates.values() if x is not c and x.state in ("new", "asked")]
        old_props = self.followed["props"]
        trusted = title_trusted(c.props) and title_trusted(old_props)
        same = trusted and c.title == str(old_props.get("media.name", ""))
        others = self._other_open_streams(c)
        if waiting:
            c.reason = "several candidates"
        elif self.active is not None:
            c.reason = "another stream is already attached"
        elif same:
            self._accept(c, automatic=True, now=now, rule="same title, single candidate")
            return
        elif not others:
            self._accept(c, automatic=True, now=now, rule="single candidate, no other open stream of the app")
            return
        else:
            c.reason = ("title not trusted" if not trusted else "title changed") + \
                f"; the app has other open streams ({len(others)})"
        c.state = "asked"
        new_questions = [c]
        for x in waiting:  # several candidates: ask about all of them
            if x.state == "new":
                x.state, x.reason = "asked", "several candidates"
                new_questions.append(x)
        for x in sorted(new_questions, key=lambda x: x.added_at):  # in opening order
            self._announce_question(x)

    def _other_open_streams(self, c: Candidate) -> list[int]:
        """The application's other open playback streams besides the candidate (the closed old stream is gone)."""
        old = self.followed.get("serial")
        return [n["serial"] for n in self.graph.nodes()
                if n["props"].get("media.class") == "Stream/Output/Audio" and n["serial"] not in (c.serial, old)
                and app_key(n["props"]) == self.app]

    def _announce_question(self, c: Candidate) -> None:
        s = c.summary(self.t0)
        self._event(f"QUESTION candidate {c.no}: {s['app']} — {s['title'] or '(untitled)'} ({c.reason})",
                    type="question", **s)

    def _accept(self, c: Candidate, automatic: bool, now: float, rule: str = "user said yes") -> None:
        if c.temp is not None and c.temp_start is not None:
            frames = c.temp.frames
            for i in range(0, frames, TimelineWav.BLOCK):
                k = min(TimelineWav.BLOCK, frames - i)
                self.wav.mix(c.temp_start + i, c.temp.read_region(i, k))
        self._delete_temp(c)
        c.state = "accepted"
        cap = c.capture
        if self.active is None and not c.closed:
            self.active = cap
            self.followed = {"serial": c.serial, "name": str(c.serial), "props": c.props}
        closed_at = self._closures[-1] if self._closures else None
        entry = {"candidate": c.no, "serial": c.serial, "title": c.title, "automatic": automatic, "rule": rule,
                 "early": c.early, "added_at": round(c.added_at - self.t0, 3),
                 "first_data_at": None if cap.first_data is None else round(cap.first_data - self.t0, 3),
                 "first_data_pos": None if c.temp_start is None else round(c.temp_start / RATE, 3),
                 "closed_at": closed_at, "accepted_at": round(now - self.t0, 3)}
        if len(self._attachments) < 10000:
            self._attachments.append(entry)
        self._event(f"{'automatically ' if automatic else ''}attached: serial {c.serial} — {c.title}",
                    type="attached", **entry)

    def _reject(self, c: Candidate) -> None:
        c.state = "rejected"
        self._delete_temp(c)
        if c.capture:
            threading.Thread(target=c.capture.stop, daemon=True).start()
        self._ignored.add(c.serial)
        self._event(f"candidate {c.no} rejected, temporary recording deleted", type="rejected", no=c.no)

    def _drop(self, c: Candidate, reason: str) -> None:
        c.state = "dropped"
        c.reason = reason
        self._delete_temp(c)
        if c.capture:
            threading.Thread(target=c.capture.stop, daemon=True).start()
        self._ignored.add(c.serial)
        self._event(f"serial {c.serial} is not a candidate: {reason}", type="dropped", serial=c.serial)

    def _delete_temp(self, c: Candidate) -> None:
        if c.temp is not None:
            try:
                c.temp._f.close()
            except OSError:
                pass
            c.temp_path.unlink(missing_ok=True)
            c.temp = None

    def _keep(self, c: Candidate) -> dict:
        s = c.summary(self.t0)
        try:
            c.temp.close()
            target, n = self.path.with_name(f"{self.path.stem}_candidate{c.no}.wav"), 2
            while target.exists():
                target, n = self.path.with_name(f"{self.path.stem}_candidate{c.no}_{n}.wav"), n + 1
            os.link(c.temp_path, target)
            c.temp_path.unlink()
            s.update(file=str(target), seconds=round(c.temp.frames / RATE, 3),
                     start_pos=None if c.temp_start is None else round(c.temp_start / RATE, 3))
        except WavError as e:  # no data arrived at all
            c.temp_path.unlink(missing_ok=True)
            s.update(file=None, error=str(e))
        c.temp = None
        c.state = "kept"
        self._event(f"unanswered candidate {c.no} kept as a separate file: {s.get('file')}", type="kept", **s)
        return s
