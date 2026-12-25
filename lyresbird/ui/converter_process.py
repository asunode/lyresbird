"""Runs the converter (`python -m lyresbird.convert --events`) in the background as a separate process.

The process's stdin is connected to this process: if the UI closes or dies, stdin closes and the converter gives
up without linking the new file (the nameless temporary file is deleted by the kernel); the source WAV stays.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, Signal

from ..i18n import tr

ROOT = Path(__file__).resolve().parent.parent.parent


class Converter(QObject):
    progress = Signal(float, str)     # ratio 0..1, stage
    finished = Signal(dict)           # success: the converter's result JSON
    failed = Signal(str, str, bool)   # readable message, detail, cancelled?

    def __init__(self, source: Path, target: Path, fmt: str, source_action: str, old: Path | None = None,
                 parent=None):
        super().__init__(parent)
        self.format = fmt
        self.source = source
        self._buffer = b""
        self._stderr = b""
        self.result: dict | None = None
        self._error: dict | None = None
        self.p = QProcess(self)
        self.p.setWorkingDirectory(str(ROOT))
        args = ["-m", "lyresbird.convert", "--source", str(source), "--target", str(target), "--format", fmt,
                "--source-action", source_action, "--events"]
        if old is not None:
            args += ["--old", str(old)]
        self.p.setProgram(sys.executable)
        self.p.setArguments(args)
        self.p.readyReadStandardOutput.connect(self._read)
        self.p.readyReadStandardError.connect(lambda: setattr(self, "_stderr", (self._stderr + bytes(
            self.p.readAllStandardError()))[-2000:]))
        self.p.finished.connect(self._finished)
        self.p.errorOccurred.connect(self._process_error)
        self._reported = False

    @property
    def pid(self) -> int:
        return int(self.p.processId())

    def start(self) -> None:
        self.p.start()

    def running(self) -> bool:
        return self.p.state() != QProcess.ProcessState.NotRunning

    def cancel(self, wait_ms: int = 0) -> None:
        if self.running():
            self.p.write(b"cancel\n")
            self.p.closeWriteChannel()
            if wait_ms:
                self.p.waitForFinished(wait_ms)

    def _read(self) -> None:
        self._buffer += bytes(self.p.readAllStandardOutput())
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            if j.get("ok"):
                self.result = j
            elif "error" in j:
                self._error = j
            elif "progress" in j or "stage" in j:
                self.progress.emit(float(j.get("progress", -1)), j.get("stage") or "")

    def _process_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart and not self._reported:
            self._reported = True
            self.failed.emit(tr("convert.start_failed"), self.p.errorString(), False)

    def _finished(self, code: int, _status) -> None:
        self._read()
        if self._reported:
            return
        self._reported = True
        if self.result is not None:
            self.finished.emit(self.result)
        elif self._error is not None:
            message = self._error.get("message") or tr("convert.unexpected")
            self.failed.emit(message, self._error.get("detail") or "", bool(self._error.get("cancelled")))
        else:
            last = self._stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
            self.failed.emit(tr("convert.closed"), f"exit code {code}; {last[0]}", False)
