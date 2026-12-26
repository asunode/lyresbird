"""Audio player for the waveform viewer, run as its own process: ``python -m lyresbird.player``.

Playback stays out of the UI process (Qt's audio output has crashed inside the PipeWire client library before).
This process produces 16-bit PCM itself (WAV straight from the file, other formats decoded by ffmpeg) and writes it
into a small pipe read by ``pw-cat --playback --raw``. It also keeps the pipe's read end, so on a seek it empties
the pipe itself and the new position is heard within a few tens of milliseconds.

Position: frames written − frames still in the pipe (FIONREAD) − OUTPUT_LATENCY. The pipe holds PIPE_BYTES only,
so writing blocks at the speed audio is played. On pause pw-cat is closed (the stream leaves the graph); on play
a new one starts. Its node name starts with ``lyresbird-player-`` so the UI does not list it as a source.

Commands (stdin, one JSON object per line):
  {"cmd": "open", "path": P}     {"cmd": "play", "pos": S?}     {"cmd": "pause"}
  {"cmd": "seek", "pos": S}      {"cmd": "quit"}
Events (stdout, JSON lines):
  {"event": "opened", "duration": S, "format": F}    {"event": "state", "playing": B, "pos": S}  (about 25/s)
  {"event": "ended", "pos": S}    {"event": "error", "code": C, "detail": D}
The process ends when stdin closes or its parent dies.

Environment: LYRESBIRD_PLAYBACK_TARGET (pw-cat --target; tests send audio to a virtual output).
"""
from __future__ import annotations

import array
import ctypes
import fcntl
import json
import os
import queue
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time

from .waveform import WaveformError, probe

RATE = 48_000
PIPE_BYTES = 8192
CHUNK_FRAMES = 480               # 10 ms; at most 1920 bytes (stereo), below PIPE_BUF: writes are all-or-nothing
OUTPUT_LATENCY = 0.04            # s: from pw-cat reading a sample to it being heard (measured, --latency 20ms)
STATE_INTERVAL = 0.04
PADDING = 0.25                   # s of silence written after the end of the file
F_SETPIPE_SZ = 1031


def _die_with_parent() -> None:
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def _guard() -> list[str]:
    return ["setpriv", "--pdeathsig", "KILL"] if shutil.which("setpriv") else []


def emit(**j) -> None:
    try:
        sys.stdout.write(json.dumps(j) + "\n")
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        os._exit(0)


class Source:
    """Interleaved s16 PCM from a position: WAV read directly, others through ffmpeg (48 kHz stereo)."""

    def __init__(self, path: str):
        self.info = probe(path)
        if self.info.kind == "wav":
            self.rate, self.channels = self.info.rate, self.info.channels
        else:
            self.rate, self.channels = RATE, 2
        self.frame_bytes = 2 * self.channels
        self.f = None
        self.ffmpeg: subprocess.Popen | None = None
        self.pos = 0   # frame index of the next frame read

    @property
    def duration(self) -> float:
        return self.info.duration or 0.0

    def seek(self, seconds: float) -> None:
        self.close()
        frame = max(0, int(round(seconds * self.rate)))
        if self.info.frames is not None and self.info.kind == "wav":
            frame = min(frame, self.info.frames)
        self.pos = frame
        if self.info.kind == "wav":
            self.f = open(self.info.path, "rb")
            self.f.seek(self.info.data_offset + frame * self.frame_bytes)
        else:
            self.ffmpeg = subprocess.Popen(
                _guard() + ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-ss", f"{frame / self.rate:.4f}",
                            "-i", str(self.info.path), "-map", "0:a:0", "-ac", "2", "-ar", str(RATE),
                            "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read(self, frames: int) -> bytes:
        want = frames * self.frame_bytes
        if self.f is not None:
            if self.info.frames is not None:
                want = min(want, max(0, self.info.frames - self.pos) * self.frame_bytes)
            data = self.f.read(want) if want else b""
        elif self.ffmpeg is not None:
            data = b""
            while len(data) < want:
                part = self.ffmpeg.stdout.read(want - len(data))
                if not part:
                    break
                data += part
        else:
            data = b""
        data = data[:len(data) - len(data) % self.frame_bytes]
        self.pos += len(data) // self.frame_bytes
        return data

    def close(self) -> None:
        if self.f is not None:
            self.f.close()
            self.f = None
        if self.ffmpeg is not None:
            if self.ffmpeg.poll() is None:
                self.ffmpeg.kill()
            self.ffmpeg.wait()
            self.ffmpeg = None


class Output:
    """One pw-cat process fed through a pipe whose read end we also hold."""

    def __init__(self, rate: int, channels: int):
        self.rate, self.channels = rate, channels
        self.frame_bytes = 2 * channels
        r, self.w = os.pipe()
        try:
            fcntl.fcntl(self.w, F_SETPIPE_SZ, PIPE_BYTES)
        except OSError:
            pass
        os.set_blocking(self.w, False)
        # Our own read end, opened again so it has its own (non-blocking) file status; pw-cat gets `r` (blocking).
        self.r = os.open(f"/proc/self/fd/{r}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        props = (f"{{ node.name = lyresbird-player-{os.getppid()} node.description = \"Lyresbird player\" "
                 f"application.name = Lyresbird media.name = \"Lyresbird player\" }}")
        cmd = _guard() + ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(rate),
                          "--channels", str(channels), "--latency", "20ms", "--media-role", "Music", "-P", props]
        target = os.environ.get("LYRESBIRD_PLAYBACK_TARGET")
        if target:
            cmd += ["--target", target]
        self.p = subprocess.Popen(cmd + ["-"], stdin=r, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        os.close(r)
        self.written = 0   # frames written since the last flush

    def pending(self) -> int:
        b = array.array("i", [0])
        try:
            fcntl.ioctl(self.w, termios.FIONREAD, b)
        except OSError:
            return 0
        return b[0] // self.frame_bytes

    def consumed(self) -> int:
        return self.written - self.pending()

    def write(self, data: bytes, timeout: float) -> bool:
        """Writes the whole chunk or nothing (it is below PIPE_BUF); False if the pipe stayed full."""
        _, ready, _ = select.select([], [self.w], [], timeout)
        if not ready:
            return False
        try:
            os.write(self.w, data)
        except BlockingIOError:
            return False
        self.written += len(data) // self.frame_bytes
        return True

    def flush(self) -> None:
        """Throws away what is still in the pipe (we hold the read end too)."""
        while True:
            try:
                if not os.read(self.r, 65536):
                    break
            except BlockingIOError:
                break
        self.written = 0

    def alive(self) -> bool:
        return self.p.poll() is None

    def error_text(self) -> str:
        try:
            return (self.p.stderr.read() or b"").decode(errors="replace").strip()[-300:]
        except (OSError, ValueError):
            return ""

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(1)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        for fd in (self.w, self.r):
            try:
                os.close(fd)
            except OSError:
                pass


class Player:
    def __init__(self):
        # SimpleQueue: its put() is reentrant, so the SIGTERM handler may call it even when the signal arrives
        # while this thread is inside put() or get() (with queue.Queue the handler waited for a lock held by its own
        # thread, forever: the player and its pw-cat/ffmpeg stayed behind after the UI died).
        self.commands: queue.SimpleQueue = queue.SimpleQueue()
        self.source: Source | None = None
        self.out: Output | None = None
        self.playing = False
        self.base = 0.0           # seconds: the position the current output started from
        self.paused_pos = 0.0
        self.chunk = b""
        self.eof = False
        self.real_end = 0        # frames written (this output) when the source ran out
        self.padding = 0         # frames of silence still to write after the end
        self.last_state = 0.0

    # position heard now
    def position(self) -> float:
        if self.out is None or self.source is None:
            return self.paused_pos
        heard = self.out.consumed() / self.source.rate - OUTPUT_LATENCY
        return self.base + max(0.0, heard)

    def _stop_output(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None

    def _start(self, pos: float) -> None:
        dur = self.source.duration
        if dur and pos >= dur - 0.01:
            pos = 0.0
        self.source.seek(pos)
        self.base = pos
        self.chunk, self.eof, self.real_end, self.padding = b"", False, 0, 0
        if self.out is None:
            if not shutil.which("pw-cat"):
                raise WaveformError("no_pw_cat", "pw-cat")
            self.out = Output(self.source.rate, self.source.channels)
        else:
            self.out.flush()
        self.playing = True
        self._state(force=True)

    def _state(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self.last_state >= STATE_INTERVAL:
            self.last_state = now
            pos = self.position() if self.playing else self.paused_pos
            emit(event="state", playing=self.playing, pos=round(pos, 4))

    def handle(self, c: dict) -> bool:
        k = c.get("cmd")
        try:
            if k == "quit":
                return False
            if k == "open":
                self._stop_output()
                if self.source:
                    self.source.close()
                self.playing, self.paused_pos = False, 0.0
                self.source = Source(c["path"])
                emit(event="opened", duration=self.source.duration, format=self.source.info.format_name)
                self._state(force=True)
            elif self.source is None:
                emit(event="error", code="not_open", detail="")
            elif k == "play":
                self._start(float(c["pos"]) if c.get("pos") is not None else
                            (self.position() if self.playing else self.paused_pos))
            elif k == "pause":
                if self.playing:
                    self.paused_pos = self.position()
                self.playing = False
                self._stop_output()
                self.source.close()
                self._state(force=True)
            elif k == "seek":
                pos = max(0.0, float(c["pos"]))
                if self.playing:
                    self._start(pos)
                else:
                    self.paused_pos = min(pos, self.source.duration or pos)
                    self._state(force=True)
        except WaveformError as e:
            self.playing = False
            self._stop_output()
            emit(event="error", code=e.code, detail=e.detail)
        except (OSError, ValueError, KeyError) as e:
            self.playing = False
            self._stop_output()
            emit(event="error", code="unreadable", detail=f"{type(e).__name__}: {e}")
        return True

    def _end(self) -> None:
        self.playing = False
        self.paused_pos = self.source.duration or self.position()
        self._stop_output()
        self.source.close()
        emit(event="ended", pos=round(self.paused_pos, 4))
        self._state(force=True)

    def loop(self) -> None:
        while True:
            try:
                c = self.commands.get(timeout=0.0 if self.playing else 0.2)
            except queue.Empty:
                c = None
            if c is not None and not self.handle(c):
                break
            if not self.playing:
                continue
            if not self.out.alive():
                detail = self.out.error_text()
                self.playing = False
                self.paused_pos = self.position()
                self._stop_output()
                emit(event="error", code="output_closed", detail=detail)
                self._state(force=True)
                continue
            if not self.chunk and not self.eof:
                self.chunk = self.source.read(CHUNK_FRAMES)
                if not self.chunk:
                    # All audio is written. pw-cat reads whole periods, so a little silence follows to push the
                    # last samples out; the end is reported once the last real sample has been heard.
                    self.eof = True
                    self.real_end = self.out.written
                    self.padding = int(PADDING * self.source.rate)
            if not self.chunk and self.eof and self.padding > 0:
                n = min(CHUNK_FRAMES, self.padding)
                self.chunk = bytes(n * self.source.frame_bytes)
                self.padding -= n
            if self.chunk:
                if self.out.write(self.chunk, 0.01):
                    self.chunk = b""
            if self.eof and self.position() >= self.base + self.real_end / self.source.rate - 0.001:
                self._end()
                continue
            if self.eof and not self.chunk:
                time.sleep(0.005)
            if self.playing:
                self._state()
        self._stop_output()
        if self.source:
            self.source.close()


def main() -> int:
    _die_with_parent()
    if os.getppid() == 1:
        return 0
    player = Player()
    signal.signal(signal.SIGTERM, lambda *_: player.commands.put({"cmd": "quit"}))

    def read_stdin():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                player.commands.put(json.loads(line))
            except ValueError:
                emit(event="error", code="bad_command", detail=line[:100])
        player.commands.put({"cmd": "quit"})   # stdin closed: the UI went away

    threading.Thread(target=read_stdin, daemon=True).start()
    player.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
