"""Runs the player (`python -m lyresbird.player`) as a separate process and passes its events on as signals.

If the UI closes or dies, the player's stdin closes (and its parent-death signal fires): it stops playing and
exits, taking pw-cat and ffmpeg with it.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from PySide6.QtCore import QObject, QProcess, Signal

ROOT = Path(__file__).resolve().parent.parent.parent


class PlayerProcess(QObject):
    opened = Signal(float, str)    # duration, format
    state = Signal(bool, float)    # playing, position (s)
    ended = Signal(float)
    error = Signal(str, str)       # code, detail

    def __init__(self, parent=None):
        super().__init__(parent)
        self.p = QProcess(self)
        self.p.setWorkingDirectory(str(ROOT))
        self.p.setProgram(sys.executable)
        self.p.setArguments(["-m", "lyresbird.player"])
        self.p.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.p.readyReadStandardOutput.connect(self._read)
        self.p.readyReadStandardError.connect(lambda: self.p.readAllStandardError())
        self.p.finished.connect(self._finished)
        self._buffer = b""
        self.playing = False
        self.position = 0.0
        self._at = time.monotonic()   # when `position` was reported (for smooth extrapolation)
        self._closing = False
        self.p.start()

    @property
    def pid(self) -> int:
        return int(self.p.processId())

    def running(self) -> bool:
        return self.p.state() != QProcess.ProcessState.NotRunning

    def send(self, **j) -> None:
        if self.running():
            self.p.write((json.dumps(j) + "\n").encode())

    def open(self, path: Path) -> None:
        self.playing, self.position = False, 0.0
        self.send(cmd="open", path=str(path))

    def play(self, pos: float | None = None) -> None:
        if pos is not None:
            self.position, self._at = pos, time.monotonic()
        self.send(cmd="play", pos=pos)

    def pause(self) -> None:
        self.send(cmd="pause")

    def seek(self, pos: float) -> None:
        self.position, self._at = pos, time.monotonic()
        self.send(cmd="seek", pos=pos)

    def now(self) -> float:
        """Position now: the last reported one, moved on by the time since (while playing)."""
        if self.playing:
            return self.position + min(time.monotonic() - self._at, 0.25)
        return self.position

    def stop_now(self, wait_ms: int = 1000) -> None:
        """Stop the sound before returning (a recording is about to start)."""
        if self.running():
            self.send(cmd="pause")
            self.p.waitForBytesWritten(200)
            deadline = time.monotonic() + wait_ms / 1000
            while self.playing and time.monotonic() < deadline:
                if not self.p.waitForReadyRead(50):
                    continue
                self._read()
        self.playing = False

    def close(self, wait_ms: int = 2000) -> None:
        self._closing = True
        if self.running():
            self.send(cmd="quit")
            self.p.closeWriteChannel()
            if not self.p.waitForFinished(wait_ms):
                self.p.kill()
                self.p.waitForFinished(1000)

    def _read(self) -> None:
        self._buffer += bytes(self.p.readAllStandardOutput())
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            e = j.get("event")
            if e == "state":
                self.playing = bool(j.get("playing"))
                self.position, self._at = float(j.get("pos", 0.0)), time.monotonic()
                self.state.emit(self.playing, self.position)
            elif e == "opened":
                self.opened.emit(float(j.get("duration") or 0.0), str(j.get("format") or ""))
            elif e == "ended":
                self.playing = False
                self.position = float(j.get("pos", 0.0))
                self.ended.emit(self.position)
            elif e == "error":
                self.playing = False
                self.error.emit(str(j.get("code") or "player"), str(j.get("detail") or ""))

    def _finished(self, code: int, _status) -> None:
        self._read()
        was_playing = self.playing
        self.playing = False
        if not self._closing:
            self.error.emit("player", f"exit code {code}")
        elif was_playing:
            self.state.emit(False, self.position)
