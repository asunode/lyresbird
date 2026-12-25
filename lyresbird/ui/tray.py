"""Top bar icon: an item with an elapsed-time label (tray_helper.py), or Qt's tray icon as a fallback.

The labelled item shows the elapsed time next to the icon in Ubuntu's AppIndicator extension and is refreshed every
second. The helper is a separate process (system Python + python3-gi); if it is not ready within 3 s the `failed`
signal fires and the controller falls back to Qt's QSystemTrayIcon (no label) or to the recording window.
"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

HELPER = Path(__file__).with_name("tray_helper.py")
SYSTEM_PYTHON = "/usr/bin/python3"


class LabelledTrayIcon(QObject):
    ready = Signal()
    failed = Signal(str)
    clicked = Signal(int)
    activated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = "off"             # off / starting / ready / done
        self.read_by: str | None = None  # who first read the label (gnome-shell); for tests
        self.label = ""
        self.menu: list[dict] = []
        self._last: dict = {}
        self._buffer = b""
        self.p = QProcess(self)
        self.p.setProgram(SYSTEM_PYTHON)
        self.p.setArguments(["-I", str(HELPER)])
        self.p.readyReadStandardOutput.connect(self._read)
        self.p.finished.connect(self._finished)
        self.p.errorOccurred.connect(self._process_error)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._fail("helper was not ready within 3 s"))

    @property
    def pid(self) -> int:
        return int(self.p.processId())

    def start(self) -> None:
        if not Path(SYSTEM_PYTHON).exists():
            QTimer.singleShot(0, lambda: self._fail("no system Python"))
            return
        self.state = "starting"
        self.p.start()
        self._timer.start(3000)

    def update(self, label: str, tooltip: str, menu: list[dict]) -> None:
        self.label, self.menu = label, menu
        j = {"label": label, "tooltip": tooltip, "menu": menu}
        changed = {k: v for k, v in j.items() if self._last.get(k) != v}
        if changed and self.p.state() == QProcess.ProcessState.Running:
            self.p.write((json.dumps(changed, ensure_ascii=False) + "\n").encode())
            self._last.update(changed)

    def stop(self) -> None:
        self._timer.stop()
        if self.p.state() != QProcess.ProcessState.NotRunning:
            self.state = "done"
            self.p.write(b'{"quit": true}\n')
            self.p.closeWriteChannel()
            if not self.p.waitForFinished(1500):
                self.p.kill()
                self.p.waitForFinished(1000)
        self.state = "off"

    def _read(self) -> None:
        self._buffer += bytes(self.p.readAllStandardOutput())
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            if j.get("ready"):
                self._timer.stop()
                self.state = "ready"
                self._last = {}
                self.update(self.label, "", self.menu)
                self.ready.emit()
            elif "error" in j:
                self._fail(j["error"])
            elif "clicked" in j:
                self.clicked.emit(int(j["clicked"]))
            elif j.get("activate"):
                self.activated.emit()
            elif "read" in j:
                self.read_by = j.get("by")

    def _fail(self, reason: str) -> None:
        if self.state in ("starting", "ready"):
            self.state = "done"
            self._timer.stop()
            if self.p.state() != QProcess.ProcessState.NotRunning:
                self.p.kill()
            self.failed.emit(reason)

    def _process_error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._fail("helper could not be started")

    def _finished(self, *_):
        if self.state in ("starting", "ready"):
            self._fail("helper closed unexpectedly")
