"""Runs the recorder as a separate process: `python -m lyresbird --source X --events --json`.

The recorder's stdin is connected to this process. If the UI closes or crashes, stdin closes; the recorder closes
the file cleanly and exits (see lyresbird/__main__.py). stdout lines are JSON:
  {"started": {...}}  {"event": {...}}  {"answer": {...}}  {"error": "..."}  and finally the result (path, frames, ...)
"""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, Signal

from ..i18n import tr

ROOT = Path(__file__).resolve().parent.parent.parent


def friendly_error(text: str) -> str:
    m = text or ""
    if "Source not found" in m:
        return tr("error.source_gone")
    if "Audio output not found" in m:
        return tr("error.no_output")
    if ("pw-dump" in m or "pw-record" in m) and ("No such file" in m or "not found" in m):
        return tr("error.no_pipewire_tools")
    if "File exists" in m or "Could not reserve" in m:
        return tr("error.file_exists")
    if "Permission denied" in m or "Read-only" in m:
        return tr("error.not_writable")
    if "No space" in m:
        return tr("error.disk_full")
    return tr("error.recorder_unexpected")


class RecorderProcess(QObject):
    started = Signal(dict)
    event = Signal(dict)
    answered = Signal(dict)
    finished = Signal(dict)       # the recorder's result JSON
    failed = Signal(str, str)     # (readable message, detail)

    def __init__(self, target: str, folder: Path, system_output: str | None = None, parent=None):
        super().__init__(parent)
        self.target = target
        self.folder = folder
        self._buffer = b""
        self._stderr = deque(maxlen=40)
        self.result: dict | None = None
        self.path: str | None = None
        self._error_reported = False
        self.p = QProcess(self)
        self.p.setWorkingDirectory(str(ROOT))
        args = ["-m", "lyresbird", "--source", target, "--output-dir", str(folder), "--events", "--json"]
        if target == "system" and system_output:
            args += ["--output", system_output]
        self.p.setProgram(sys.executable)
        self.p.setArguments(args)
        self.p.readyReadStandardOutput.connect(self._read)
        self.p.readyReadStandardError.connect(self._read_stderr)
        self.p.finished.connect(self._finished)
        self.p.errorOccurred.connect(self._process_error)

    @property
    def pid(self) -> int:
        return int(self.p.processId())

    def start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.p.start()

    def send(self, line: str) -> None:
        if self.p.state() == QProcess.ProcessState.Running:
            self.p.write((line + "\n").encode())

    def answer(self, no: int, yes: bool) -> None:
        self.send(f"{'yes' if yes else 'no'} {no}")

    def stop(self) -> None:
        self.send("stop")

    def running(self) -> bool:
        return self.p.state() != QProcess.ProcessState.NotRunning

    def _read(self) -> None:
        self._buffer += bytes(self.p.readAllStandardOutput())
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "started" in j:
                self.path = j["started"].get("path")
                self.started.emit(j["started"])
            elif "event" in j:
                self.event.emit(j["event"])
            elif "answer" in j:
                self.answered.emit(j["answer"])
            elif "path" in j and "frames" in j:  # the result (it also has an "error": null field)
                self.result = j
            elif j.get("error"):
                self._report(friendly_error(j["error"]), j["error"])

    def _read_stderr(self) -> None:
        for s in bytes(self.p.readAllStandardError()).decode(errors="replace").splitlines():
            if s.strip():
                self._stderr.append(s.strip())

    def _report(self, message: str, detail: str) -> None:
        if not self._error_reported:
            self._error_reported = True
            self.failed.emit(message, detail)

    def _process_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._report(tr("error.recorder_start"), self.p.errorString())

    def _finished(self, code: int, _status) -> None:
        self._read()
        if self.result is not None:
            self.finished.emit(self.result)
            return
        last = " | ".join(list(self._stderr)[-3:])
        message = friendly_error(last) if last else tr("error.recorder_closed")
        if self.path:
            message += "\n" + tr("error.partial", name=Path(self.path).name)
        self._report(message, f"exit code {code}; {last}")
