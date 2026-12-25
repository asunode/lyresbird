"""Reads the sources that are playing audio from the PipeWire graph.

Source = a PipeWire node of class `Stream/Output/Audio` (an application's playback stream).
Information comes from the `pw-dump` JSON output; PulseAudio tools (pactl) are not needed.
The media title is often empty in PipeWire ("Playback"); when available it is added from MPRIS (see mpris.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import subprocess

from . import mpris

# Generic names that applications give their streams; they carry no title.
GENERIC_MEDIA_NAMES = {"", "playback", "playback stream", "audio stream", "audiostream", "audio",
                       "output", "simple dsp", "audiotest wave"}


@dataclass
class Source:
    serial: int               # object.serial: never reused; passed to pw-record --target
    node_id: int              # object.id (can be reused; informational only)
    app: str
    media: str                # media.name (empty if generic)
    binary: str               # application.process.binary
    pid: int | None
    state: str                # running / idle / suspended ...
    paused: bool              # pulse.corked
    titles: list[str] = field(default_factory=list)  # MPRIS titles (from the same process tree)
    title_certain: bool = False

    @property
    def playing(self) -> bool:
        return self.state == "running" and not self.paused

    def display_name(self) -> str:
        name = self.app or self.binary or f"Stream {self.serial}"
        extra = self.media
        if not extra and self.titles:
            extra = self.titles[0] if self.title_certain else " | ".join(self.titles) + " (?)"
        return f"{name} — {extra}" if extra else name


def pw_dump() -> list[dict]:
    return json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, check=True).stdout)


def nodes(dump):
    for o in dump:
        if o.get("type") == "PipeWire:Interface:Node":
            yield o, o["info"].get("props", {})


def default_sink(dump: list[dict] | None = None) -> str | None:
    """node.name of the default audio output (sink)."""
    dump = dump if dump is not None else pw_dump()
    for o in dump:
        if o.get("type") == "PipeWire:Interface:Metadata" and o.get("props", {}).get("metadata.name") == "default":
            for m in o.get("metadata", []):
                if m.get("key") == "default.audio.sink":
                    v = m.get("value")
                    return v.get("name") if isinstance(v, dict) else None
    for _, p in nodes(dump):
        if p.get("media.class") == "Audio/Sink":
            return p.get("node.name")
    return None


def list_sources(playing_only: bool = True, titles: bool = True,
                 dump: list[dict] | None = None) -> list[Source]:
    dump = dump if dump is not None else pw_dump()
    result = []
    for o, p in nodes(dump):
        if p.get("media.class") != "Stream/Output/Audio":
            continue
        media = str(p.get("media.name", ""))
        pid = p.get("application.process.id")
        s = Source(
            serial=int(p.get("object.serial", o["id"])), node_id=o["id"],
            app=str(p.get("application.name", "")), binary=str(p.get("application.process.binary", "")),
            media="" if media.strip().lower() in GENERIC_MEDIA_NAMES else media,
            pid=int(pid) if pid not in (None, "") else None,
            state=str(o["info"].get("state", "")),
            paused=str(p.get("pulse.corked", "false")).lower() == "true",
        )
        if playing_only and not s.playing:
            continue
        result.append(s)
    if titles and result:
        add_titles(result)
    result.sort(key=lambda s: (s.app.lower(), s.serial))
    return result


def add_titles(sources: list[Source]) -> None:
    """Matches an MPRIS player with the stream's process or one of its ancestors.

    Browsers publish one MPRIS player per process; when the same browser has several streams it cannot be
    known which stream a title belongs to. In that case the title is marked as "not certain".
    """
    try:
        players = mpris.players()
    except Exception:
        return
    for s in sources:
        if s.pid is None:
            continue
        ancestors = mpris.ancestors(s.pid)
        matching = [p for p in players if p.pid in ancestors and p.title]
        playing = [p for p in matching if p.status == "Playing"] or matching
        s.titles = [p.title for p in playing]
    for s in sources:
        if not s.titles:
            continue
        same = [d for d in sources if d.titles and d.titles == s.titles]
        s.title_certain = len(same) == 1 and len(s.titles) == 1
