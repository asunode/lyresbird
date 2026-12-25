"""Live level metering: one `pw-record` per target (8 kHz, mono, s16), only while the source panel or a question
window is open. No audio is written to disk; only the peak of each chunk is kept.

The processes are children of this process (QProcess). `stop_all()` is called when the UI closes; if the UI is
killed, the reading end closes and pw-record exits on its next write (EPIPE).
"""
from __future__ import annotations

from array import array
import math
import os
import sys

from PySide6.QtCore import QObject, QProcess

RATE = 8000


class Meter(QObject):
    def __init__(self, parent: "LevelMeter", key: str, target: str, system: bool):
        super().__init__(parent)
        self.key = key
        self.peak = 0.0          # 0..1, decays slowly
        self.last_data = 0.0
        self._rest = b""
        name = f"lyresbird-level-{os.getpid()}-{key}"
        props = [f"node.name = {name}", "node.dont-reconnect = true", "node.dont-fallback = true",
                 "node.dont-move = true", "media.role = Production", 'node.description = "Lyresbird level"']
        if system:
            props.append("stream.capture.sink = true")
        self.p = QProcess(self)
        self.p.setProgram("pw-record")
        self.p.setArguments(["--raw", "--format", "s16", "--rate", str(RATE), "--channels", "1",
                             "--target", target, "-P", "{ " + " ".join(props) + " }", "-"])
        self.p.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.p.setStandardErrorFile(QProcess.nullDevice())
        self.p.readyReadStandardOutput.connect(self._read)
        self.p.start()

    def _read(self) -> None:
        data = self._rest + bytes(self.p.readAllStandardOutput())
        whole = len(data) - len(data) % 2
        self._rest = data[whole:]
        if not whole:
            return
        a = array("h", data[:whole])
        if sys.byteorder == "big":
            a.byteswap()
        t = max(max(a), -min(a)) / 32768
        self.peak = max(t, self.peak)

    def dbfs(self) -> float:
        return 20 * math.log10(self.peak) if self.peak > 1e-6 else -120.0

    def decay(self, factor: float = 0.8) -> None:
        self.peak *= factor

    def stop(self) -> None:
        if self.p.state() != QProcess.ProcessState.NotRunning:
            self.p.terminate()
            if not self.p.waitForFinished(500):
                self.p.kill()
                self.p.waitForFinished(500)
        self.deleteLater()


class LevelMeter(QObject):
    """key → Meter. `sync(dict key → (target, system))` makes the running set match."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.meters: dict[str, Meter] = {}

    def sync(self, wanted: dict[str, tuple[str, bool]]) -> None:
        for k in list(self.meters):
            if k not in wanted:
                self.meters.pop(k).stop()
        for k, (target, system) in wanted.items():
            if k not in self.meters:
                self.meters[k] = Meter(self, k, target, system)

    def dbfs(self, key: str) -> float | None:
        m = self.meters.get(key)
        return None if m is None else m.dbfs()

    def decay(self) -> None:
        for m in self.meters.values():
            m.decay()

    def stop_all(self) -> None:
        self.sync({})

    @property
    def process_count(self) -> int:
        return sum(1 for m in self.meters.values() if m.p.state() != QProcess.ProcessState.NotRunning)
