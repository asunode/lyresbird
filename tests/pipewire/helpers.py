"""Helpers for the PipeWire tests: virtual output, memory guard, process tree, fake browser, recorder and UI drivers.

Virtual output: a support.null-audio-sink node created inside `pw-cli` (object.linger=false). The node exists as
long as the pw-cli process lives; PipeWire removes it when pw-cli exits. With priority.session=0 it never becomes
the default output; the default output is compared before and after. Test apps are routed to it with the
PULSE_SINK environment variable, so nothing is heard on the speakers.

Memory guard: every 0.5 s it reads the RSS of the user's pipewire processes and of this test's process tree. If
pipewire goes above 300 MB or our own tree above 700 MB, it kills our child processes and the test stops.
Run the tests inside a memory-limited scope as well (see the README).
"""
from __future__ import annotations

import json
from collections import deque
import os
from pathlib import Path
import select
import signal
import socket
import shutil
import subprocess
import sys
import threading
import time

from lyresbird import sources as src

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
SYSTEM_PY = "/usr/bin/python3"
SINK = "lyresbird_test_sink"
PW_NAMES = ("pipewire", "pipewire-pulse", "wireplumber")
RUN_ID = str(os.getpid())   # marks this run's processes (inherited through LYRESBIRD_TEST_RUN)


class Stopped(Exception):
    """The memory guard stopped the run."""


# --- virtual output ----------------------------------------------------------------------------------------
class VirtualSink:
    def __init__(self, name: str = SINK, description: str = "Lyresbird test output"):
        self.name = name
        self.description = description
        self.p = None
        self.default_before = self.default_after = None
        self.removed = None

    def _exists(self) -> bool:
        return any(p.get("node.name") == self.name for _, p in src.nodes(src.pw_dump()))

    def __enter__(self):
        self.default_before = src.default_sink()
        if self._exists():
            raise RuntimeError(f"a virtual output named {self.name} already exists (left over from a crashed run?); "
                               "stop its pw-cli process and try again")
        cmd = (f"create-node adapter {{ factory.name=support.null-audio-sink node.name={self.name} "
               f'node.description="{self.description}" media.class=Audio/Sink audio.position=[FL FR] '
               f"object.linger=false priority.session=0 priority.driver=0 }}\n")
        # setpriv: pw-cli (and with it the virtual output) goes away even if the test process crashes
        guard = ["setpriv", "--pdeathsig", "TERM"] if shutil.which("setpriv") else []
        self.p = subprocess.Popen(guard + ["pw-cli"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, text=True)
        self.p.stdin.write(cmd)
        self.p.stdin.flush()
        for _ in range(50):
            if self._exists():
                break
            time.sleep(0.1)
        else:
            self.__exit__()
            raise RuntimeError("the virtual output was not created")
        if src.default_sink() != self.default_before:
            self.__exit__()
            raise RuntimeError("the default output changed")
        return self

    def __exit__(self, *_):
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(3)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.removed = not self._exists()
        self.default_after = src.default_sink()


def sink_env(sink: str = SINK) -> dict:
    e = dict(os.environ)
    e["PULSE_SINK"] = sink
    return e


# --- processes and memory ----------------------------------------------------------------------------------
def rss_mb(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def process_table() -> dict[int, tuple[int, str]]:
    result = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/stat") as f:
                    s = f.read()
                result[int(d)] = (int(s.rsplit(")", 1)[1].split()[1]), s[s.index("(") + 1:s.rindex(")")])
            except (OSError, ValueError):
                pass
    return result


def descendants(root: int, table=None) -> list[int]:
    table = table or process_table()
    children: dict[int, list[int]] = {}
    for pid, (ppid, _) in table.items():
        children.setdefault(ppid, []).append(pid)
    result, stack = [], [root]
    while stack:
        for c in children.get(stack.pop(), []):
            result.append(c)
            stack.append(c)
    return result


def alive(pid) -> bool:
    try:
        return bool(pid) and Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def child_with(root: int, part: str) -> int | None:
    for pid in descendants(root):
        try:
            if part.encode() in Path(f"/proc/{pid}/cmdline").read_bytes():
                return pid
        except OSError:
            pass
    return None


def kill_children() -> None:
    for pid in descendants(os.getpid()):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def leftover_processes() -> list[str]:
    """Processes started from this run's apps that are still alive (anywhere, orphans included)."""
    left = []
    mark = f"LYRESBIRD_TEST_RUN={RUN_ID}".encode() + b"\0"
    for pid in process_table():
        if pid == os.getpid():
            continue
        try:
            if mark not in Path(f"/proc/{pid}/environ").read_bytes() or not alive(pid):
                continue
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if "fake_browser.py" not in cmd:
            left.append(f"{pid}: {cmd[:120]}")
    return left


class MemoryGuard(threading.Thread):
    def __init__(self, pw_limit=300, own_limit=700):
        super().__init__(daemon=True)
        self.pw_limit, self.own_limit = pw_limit, own_limit
        self.stopped = threading.Event()
        self.reason = None
        self.peak: dict[str, float] = {}
        self._end = threading.Event()
        self.uid = os.getuid()

    def snapshot(self) -> dict:
        table = process_table()
        pw = {}
        for pid, (_, name) in table.items():
            if name in PW_NAMES:
                try:
                    if os.stat(f"/proc/{pid}").st_uid != self.uid:
                        continue
                except OSError:
                    continue
                pw[f"{name}[{pid}]"] = round(rss_mb(pid), 1)
        own = {"test": round(rss_mb(os.getpid()), 1)}
        for pid in descendants(os.getpid(), table):
            own[f"{table.get(pid, (0, '?'))[1]}[{pid}]"] = round(rss_mb(pid), 1)
        return {"pipewire": pw, "own": own, "own_total": round(sum(own.values()), 1)}

    def run(self):
        while not self._end.wait(0.5):
            try:
                s = self.snapshot()
            except Exception as e:
                print("memory guard read error:", e, flush=True)
                continue
            for name, mb in {**s["pipewire"], **s["own"]}.items():
                k = name.split("[")[0]
                self.peak[k] = max(self.peak.get(k, 0), mb)
            over = [f"{n} {mb} MB" for n, mb in s["pipewire"].items() if mb > self.pw_limit]
            if s["own_total"] > self.own_limit:
                over.append(f"own process tree {s['own_total']} MB")
            if over:
                self.reason = "memory limit exceeded: " + ", ".join(over)
                print("!!! STOPPING:", self.reason, s, flush=True)
                self.stopped.set()
                kill_children()
                return

    def end(self):
        self._end.set()

    def sleep(self, seconds: float):
        if self.stopped.wait(seconds):
            raise Stopped(self.reason)


GUARD = MemoryGuard()


def pause(seconds: float) -> None:
    GUARD.sleep(max(0.0, seconds))


# --- fake browser ------------------------------------------------------------------------------------------
class FakeBrowser:
    def __init__(self, app="FakeBrowser", max_seconds=900, sink=SINK, icon: str | None = None):
        env = sink_env(sink)
        env["LYRESBIRD_TEST_RUN"] = RUN_ID

        self.p = subprocess.Popen([SYSTEM_PY, "-I", str(Path(__file__).with_name("fake_browser.py")), app,
                                   str(max_seconds)] + ([icon] if icon else []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=env)

    @property
    def pid(self) -> int:
        return self.p.pid

    def cmd(self, c: str) -> float:
        self.p.stdin.write(c + "\n")
        self.p.stdin.flush()
        if not select.select([self.p.stdout], [], [], 3)[0]:
            raise RuntimeError(f"fake browser did not answer '{c}'")
        line = self.p.stdout.readline().split()
        if not line or line[0] != "OK":
            raise RuntimeError(f"fake browser '{c}': {line}")
        return float(line[-1])

    def serial(self, title: str, timeout=3.0) -> int:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for o, p in src.nodes(src.pw_dump()):
                if (p.get("media.class") == "Stream/Output/Audio" and p.get("media.name") == title
                        and str(p.get("application.process.id")) == str(self.p.pid)
                        and o["info"].get("state") == "running"):
                    return int(p["object.serial"])
            pause(0.05)
        raise RuntimeError(f"stream '{title}' did not start running")

    def close(self):
        if self.p.poll() is None:
            try:
                self.p.stdin.write("quit\n")
                self.p.stdin.flush()
                self.p.wait(5)
            except Exception:
                self.p.kill()
                self.p.wait()


# --- recorder CLI driver -----------------------------------------------------------------------------------
BOOT = ("import faulthandler, runpy, signal, sys; faulthandler.register(signal.SIGUSR1, all_threads=True); "
        "sys.argv = ['lyresbird'] + sys.argv[1:]; runpy.run_module('lyresbird', run_name='__main__')")


class Recorder:
    """Drives `python -m lyresbird --json --events`. `policy(event) -> (answer | None, delay_s)`."""

    def __init__(self, target, planned: float, folder: Path, policy=None, system_output: str | None = None):
        # Started like `python -m lyresbird`, with faulthandler on SIGUSR1: if it does not stop, stop() prints the
        # stack of every thread into the error message.
        cmd = [PY, "-c", BOOT, "--source", str(target), "--output-dir", str(folder), "--json",
               "--duration", str(planned + 20), "--max-seconds", str(planned + 40)]
        cmd += ["--output", system_output] if system_output else ["--events"]
        env = dict(os.environ, LYRESBIRD_TEST_RUN=RUN_ID)
        self.p = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=env)
        self.events: list[dict] = []
        self.result = None
        self.policy = policy
        self._lock = threading.Lock()
        self._tail: deque[str] = deque(maxlen=5)   # the last output lines, for the error message
        self._eof = False
        self._reader_error = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.p.stdout:
                with self._lock:
                    self._tail.append(line.rstrip()[:300])
                try:
                    j = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(j, dict):
                    continue
                if "event" in j:
                    e = dict(j["event"], _at=time.monotonic())
                    with self._lock:
                        if len(self.events) < 2000:
                            self.events.append(e)
                    if e.get("type") == "question" and self.policy:
                        answer, delay = self.policy(e)
                        if answer:
                            threading.Timer(delay, self._write, args=(f"{answer} {e['no']}",)).start()
                elif "answer" in j:
                    with self._lock:
                        self.events.append({"type": "answer_applied", **j["answer"], "_at": time.monotonic()})
                elif "path" in j and "frames" in j:
                    self.result = j
            self._eof = True
        except Exception as e:   # reported by stop(): a dead reader must not look like a silent recorder
            self._reader_error = f"{type(e).__name__}: {e}"

    def _write(self, text):
        try:
            self.p.stdin.write(text + "\n")
            self.p.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass

    def of_type(self, kind):
        with self._lock:
            return [e for e in self.events if e.get("type") == kind]

    def stop(self) -> dict:
        t = time.monotonic()
        self.p.send_signal(signal.SIGINT)
        try:
            self.p.wait(20)
        except subprocess.TimeoutExpired:
            self.p.send_signal(signal.SIGUSR1)
            time.sleep(1.5)
            self.p.kill()
            raise RuntimeError("the recorder did not stop; the stacks of its threads:\n" + self.p.stderr.read()[-12000:])
        waited = time.monotonic() - t
        end = time.monotonic() + 3
        while self.result is None and time.monotonic() < end:
            time.sleep(0.05)
        if self.result is None:
            with self._lock:
                tail = list(self._tail)
            raise RuntimeError(
                f"the recorder gave no result (exit code {self.p.returncode}, it stopped {waited:.2f} s after "
                f"SIGINT, output read to the end: {self._eof}, reader error: {self._reader_error}, last output "
                f"lines: {tail}); stderr: {self.p.stderr.read()[-800:]!r}")
        return self.result


def no_policy(unexpected: list):
    def p(e):
        unexpected.append(e)
        return "no", 0.1
    return p


# --- UI driver ---------------------------------------------------------------------------------------------
class App:
    """Runs `python -m lyresbird.ui` as a child process (offscreen unless real=True) and drives it over the
    test channel of its single-instance socket."""

    def __init__(self, name: str, workdir: Path, system_output: str, browser_pid: int, persistent=False,
                 no_tray=True, real=False, extra_args=(), extra_env=None, wait_panel=True, folder: Path | None = None):
        workdir.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.workdir = workdir
        self.socket = str(workdir / f"{name}.sock")
        self.opener = workdir / f"{name}.opener.txt"
        self.folder = folder or workdir / name
        self.settings = workdir / f"{name}.settings.json"
        self.trash = workdir / "data" / "Trash"
        self.opener.unlink(missing_ok=True)
        (workdir / "data").mkdir(exist_ok=True)   # Qt creates the Trash folder, but not its parents
        e = dict(os.environ)
        e.update(LYRESBIRD_TEST_APP_PID=str(browser_pid), LYRESBIRD_TEST_RUN=RUN_ID, LYRESBIRD_SOCKET=self.socket,
                 LYRESBIRD_TEST_CHANNEL="1", LYRESBIRD_SETTINGS=str(self.settings),
                 LYRESBIRD_OPENER_LOG=str(self.opener),
                 # a private Trash: deleted test files never reach the user's Trash
                 XDG_DATA_HOME=str(workdir / "data"),
                 # a private waveform cache; playback goes to the virtual output, never to the speakers
                 XDG_CACHE_HOME=str(workdir / "cache"), LYRESBIRD_PLAYBACK_TARGET=system_output)
        if not real:
            e["QT_QPA_PLATFORM"] = "offscreen"
        if no_tray:
            e["LYRESBIRD_TRAY"] = "none"
        if persistent:
            e["LYRESBIRD_PERSISTENT"] = "1"
        e.update(extra_env or {})
        self.env = e
        self.system_output = system_output
        self.cmd = [PY, "-m", "lyresbird.ui", "--recordings-dir", str(self.folder), "--system-output",
                    system_output, *extra_args]
        self.p = subprocess.Popen(self.cmd, cwd=ROOT, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True)
        if wait_panel:
            self.wait(lambda d: d.get("panel_open"), 15, "the panel did not open")

    def request(self, j: dict, timeout=5.0) -> dict:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(self.socket)
            s.sendall((json.dumps(j) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                part = s.recv(65536)
                if not part:
                    break
                data += part
            return json.loads(data)
        finally:
            s.close()

    def cmd_(self, command: str, **kw) -> dict:
        r = self.request({"command": command, **kw})
        if "error" in r:
            raise RuntimeError(f"{command}: {r['error']}")
        return r

    def status(self) -> dict:
        return self.request({"command": "status"})

    def wait(self, condition, timeout: float, message: str) -> dict:
        end = time.monotonic() + timeout
        d = {}
        while time.monotonic() < end:
            if self.p.poll() is not None:
                raise RuntimeError(f"{message}: the app exited ({self.p.returncode}): {self.output()}")
            try:
                d = self.status()
                if condition(d):
                    return d
            except (OSError, json.JSONDecodeError):
                pass
            pause(0.1)
        raise RuntimeError(f"{message}; last status: {json.dumps(d, ensure_ascii=False)[:1500]}")

    def grab(self, target: str, path: Path) -> dict:
        path.parent.mkdir(parents=True, exist_ok=True)
        r = self.request({"command": "grab", "target": target, "path": str(path)})
        r["path"] = str(path)
        return r

    def in_both_themes(self, target: str, folder: Path, name: str) -> dict:
        result = {}
        for t in ("light", "dark"):
            self.request({"command": "theme", "theme": t})
            time.sleep(0.15)
            result[t] = self.grab(target, folder / f"{name}_{t}.png")
        return result

    def output(self) -> str:
        try:
            out, _ = self.p.communicate(timeout=0.5)
            return (out or "")[-800:]
        except subprocess.TimeoutExpired:
            return ""

    def children(self) -> dict:
        """Processes in the app's tree, by kind."""
        result = {"meter_pw_record": 0, "rec_pw_record": 0, "pw_dump": 0, "recorder": 0, "recorder_pw_dump": 0,
                  "other": []}
        for pid in descendants(self.p.pid):
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                parent = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            if "lyresbird-level" in cmd:
                result["meter_pw_record"] += 1
            elif "pw-record" in cmd:
                result["rec_pw_record"] += 1
            elif "pw-dump" in cmd:
                result["pw_dump" if parent == self.p.pid else "recorder_pw_dump"] += 1
            elif "-m lyresbird " in cmd + " " and "lyresbird.ui" not in cmd:
                result["recorder"] += 1
            else:
                result["other"].append(cmd[:80])
        return result

    def choose(self, key) -> None:
        self.cmd_("choose", key=str(key))

    def record_short(self, browser: FakeBrowser, title: str, seconds: float = 1.5) -> dict:
        serial = browser.serial(title)
        self.wait(lambda d: any(r["key"] == str(serial) for r in d["rows"]), 8, "no row")
        self.choose(serial)
        self.wait(lambda d: d["recording"] and d["recording"]["state"] == "recording", 10, "recording did not start")
        pause(seconds)
        self.cmd_("stop")
        return self.wait(lambda d: d["finish_visible"] and d["finish"], 10, "no finish window")

    def wait_conversion(self, timeout: float = 60) -> dict:
        return self.wait(lambda d: d["finish"] and not d["finish"]["converting"] and d["converter_pid"] == 0
                         and ("path" in d["last_conversion"] or "error" in d["last_conversion"]),
                         timeout, "the conversion did not finish")

    def close_finish(self) -> None:
        self.cmd_("finish_button", button="close")
        self.wait(lambda d: not d["finish_visible"], 5, "the finish window did not close")

    def read_settings(self) -> dict:
        try:
            return json.loads(self.settings.read_text())
        except (OSError, ValueError):
            return {}

    def trash_names(self) -> set[str]:
        try:
            return {f.name for f in (self.trash / "files").iterdir()}
        except OSError:
            return set()

    def exit_code(self, timeout=5.0):
        try:
            self.p.wait(timeout)
            return self.p.returncode
        except subprocess.TimeoutExpired:
            return None

    def quit(self):
        if self.p.poll() is None:
            try:
                self.request({"command": "quit"}, 2)
                self.p.wait(10)
            except Exception:
                self.p.kill()
                self.p.wait()


def app_processes() -> list[int]:
    mark = f"LYRESBIRD_TEST_RUN={RUN_ID}".encode() + b"\0"
    result = []
    for pid in process_table():
        try:
            if (b"lyresbird.ui" in Path(f"/proc/{pid}/cmdline").read_bytes()
                    and mark in Path(f"/proc/{pid}/environ").read_bytes() and alive(pid)):
                result.append(pid)
        except OSError:
            pass
    return result


def write_wav(path: Path, seconds: float) -> None:
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\0" * int(48000 * seconds) * 4)


def sine_wav(path: Path, seconds: float, freq: int = 500) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=f={freq}:d={seconds}:r=48000", "-af", "volume=0.3", "-ac", "2", "-ar", "48000",
                    "-c:a", "pcm_s16le", str(path)], check=True, timeout=900)


def decode_pcm(path) -> dict:
    """Decodes to s16le with ffmpeg: frame count and sha256 (the test's own independent measurement)."""
    import hashlib
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "s16le",
                        "-c:a", "pcm_s16le", "-"], capture_output=True, timeout=600)
    return {"code": r.returncode, "error": r.stderr.decode(errors="replace")[-200:], "frames": len(r.stdout) // 4,
            "sha": hashlib.sha256(r.stdout).hexdigest()}


def probe(path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=codec_name,sample_rate,channels:format=duration,bit_rate", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=30)
    j = json.loads(r.stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    f = j.get("format") or {}
    return {"codec": s.get("codec_name"), "rate": int(s.get("sample_rate") or 0), "channels": s.get("channels"),
            "seconds": round(float(f.get("duration") or 0), 3), "kbps": round(int(f.get("bit_rate") or 0) / 1000)}


def sha256(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def ffmpeg_errors(path) -> str:
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True,
                          text=True, timeout=120).stderr.strip()[-300:]
