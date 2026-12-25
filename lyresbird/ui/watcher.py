"""Source watcher: while the panel is open it follows the playing streams with `pw-dump -m` (Graph).

The list is updated from events (no polling); the panel takes a snapshot every 0.25 s. The title comes from
`media.name`; if it is a generic name ("Playback") it is looked up over MPRIS. MPRIS queries can be slow, so they run
in a separate thread at most once every 2 s.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import threading
import time

from .. import sources as src
from ..graph import Graph
from ..i18n import tr


@dataclass
class Row:
    key: str              # "system" or the serial
    target: str           # pw-record --target
    system: bool
    app: str
    title: str
    paused: bool = False
    props: dict = field(default_factory=dict)   # stream properties, for finding the app icon


class SourceWatcher:
    def __init__(self, system_output: str | None = None):
        self.system_output = system_output
        self.graph: Graph | None = None
        self._mpris: dict[int, tuple[list[str], bool]] = {}
        self._mpris_lock = threading.Lock()
        self._mpris_last = 0.0
        self._mpris_running = False

    @property
    def running(self) -> bool:
        return self.graph is not None and self.graph.running

    def start(self) -> None:
        if not self.running:
            self.graph = Graph(die_with_parent=True).start()

    def stop(self) -> None:
        if self.graph is not None:
            self.graph.stop()
            self.graph = None

    def system_row(self) -> Row:
        name = self.system_output or (self.graph.default_sink() if self.graph else None) or ""
        description = ""
        if self.graph and name:
            d = self.graph.by_name(name)
            if d:
                description = str(d["props"].get("node.description") or d["props"].get("node.nick") or "")
        return Row("system", name, True, tr("common.system_audio"), description or name)

    def rows(self) -> list[Row]:
        if not self.graph:
            return []
        items = []
        props_by_serial = {}
        # tests: filter the list to one application (so the user's own playing apps do not disturb the test)
        only = os.environ.get("LYRESBIRD_TEST_APP_PID") if os.environ.get("LYRESBIRD_TEST_CHANNEL") == "1" else None
        for n in self.graph.nodes():
            p = n["props"]
            if p.get("media.class") != "Stream/Output/Audio":
                continue
            if str(p.get("node.name", "")).startswith("lyresbird-"):
                continue   # our own playback (waveform viewer) is not a source
            corked = str(p.get("pulse.corked", "false")).lower() == "true"
            # playing streams + paused (corked) streams; the latter are shown dimmed
            if n.get("state") != "running" and not corked:
                continue
            if only and str(p.get("application.process.id")) != only:
                continue
            props_by_serial[n["serial"]] = p
            media = str(p.get("media.name", ""))
            pid = p.get("application.process.id")
            items.append(src.Source(
                serial=n["serial"], node_id=n["id"], app=str(p.get("application.name", "")),
                media="" if media.strip().lower() in src.GENERIC_MEDIA_NAMES else media,
                binary=str(p.get("application.process.binary", "")),
                pid=int(pid) if str(pid).isdigit() else None, state=n["state"],
                paused=str(p.get("pulse.corked", "false")).lower() == "true"))
        self._refresh_mpris(items)
        result = []
        with self._mpris_lock:
            for s in sorted(items, key=lambda s: (s.app.lower(), s.serial)):
                titles, certain = self._mpris.get(s.serial, ([], False))
                title = s.media
                if not title and titles:
                    title = titles[0] if certain else titles[0] + " (?)"
                result.append(Row(str(s.serial), str(s.serial), False,
                                  s.app or s.binary or tr("common.stream", serial=s.serial),
                                  title, s.paused, props_by_serial.get(s.serial, {})))
        return result

    def _refresh_mpris(self, items: list[src.Source]) -> None:
        needed = [s for s in items if not s.media and s.pid]
        if not needed or self._mpris_running or time.monotonic() - self._mpris_last < 2.0:
            return
        self._mpris_running = True
        copies = [src.Source(**{f: getattr(s, f) for f in ("serial", "node_id", "app", "media", "binary",
                                                          "pid", "state", "paused")}) for s in needed]

        def work():
            try:
                src.add_titles(copies)
                with self._mpris_lock:
                    self._mpris = {s.serial: (s.titles, s.title_certain) for s in copies}
            except Exception:
                pass
            finally:
                self._mpris_last = time.monotonic()
                self._mpris_running = False
        threading.Thread(target=work, daemon=True, name="mpris").start()
