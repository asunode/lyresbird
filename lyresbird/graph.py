"""Follows the PipeWire graph by listening to events (`pw-dump -m`).

pw-dump -m first prints the whole graph, then, on every change, the changed objects as a JSON array.
A removed object arrives as `{"id": N, "info": null}`. This module decodes the stream piece by piece, keeps the
current state of the graph and passes events to listeners:

  listener(event, obj, when)   event: "added" | "changed" | "removed"
                               obj:   {"id", "type", "serial", "props", "state"}
                               when:  time.monotonic() value (the moment the event was read)

There is no polling; the event latency is pw-dump's write latency (milliseconds).

Memory limits: the buffer is at most 8 MB (if exceeded it is reset and an error is recorded); the number of kept
objects is bounded by the size of the graph itself.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time

MAX_BUFFER = 8 * 1024 * 1024
RELEVANT_TYPES = {"PipeWire:Interface:Node", "PipeWire:Interface:Link", "PipeWire:Interface:Metadata"}


class Graph:
    def __init__(self, die_with_parent: bool = False):
        # die_with_parent: pw-dump gets SIGTERM when this process dies (UI; setpriv --pdeathsig). pw-dump only writes
        # on events, so otherwise it would stay orphaned until the next PipeWire event if the parent is SIGKILLed.
        self.die_with_parent = die_with_parent
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.objects: dict[int, dict] = {}
        self.default_metadata: dict[str, object] = {}
        self._listeners = []
        self.ready = threading.Event()
        self.errors: list[str] = []
        self._proc = None

    # --- life cycle ----------------------------------------------------------------------------
    def start(self, timeout: float = 5.0) -> "Graph":
        prefix = ["setpriv", "--pdeathsig", "TERM"] if self.die_with_parent and shutil.which("setpriv") else []
        self._proc = subprocess.Popen([*prefix, "pw-dump", "-m"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
        threading.Thread(target=self._read, daemon=True, name="graph").start()
        if not self.ready.wait(timeout):
            raise RuntimeError("pw-dump -m did not deliver the initial graph")
        return self

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(2)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def listen(self, f) -> None:
        with self._lock:
            self._listeners.append(f)

    def unlisten(self, f) -> None:
        with self._lock:
            if f in self._listeners:
                self._listeners.remove(f)

    # --- queries -------------------------------------------------------------------------------
    def nodes(self) -> list[dict]:
        with self._lock:
            return [dict(n) for n in self.objects.values() if n["type"] == "PipeWire:Interface:Node"]

    def by_serial(self, serial: int) -> dict | None:
        with self._lock:
            for n in self.objects.values():
                if n["type"] == "PipeWire:Interface:Node" and n["serial"] == serial:
                    return dict(n)
        return None

    def by_name(self, node_name: str) -> dict | None:
        with self._lock:
            for n in self.objects.values():
                if n["type"] == "PipeWire:Interface:Node" and n["props"].get("node.name") == node_name:
                    return dict(n)
        return None

    def linked_to_input(self, node_id: int) -> list[dict]:
        """Nodes linked to this node's input."""
        with self._lock:
            result = []
            for n in self.objects.values():
                if n["type"] == "PipeWire:Interface:Link" and n.get("input") == node_id:
                    source = self.objects.get(n.get("output"))
                    if source:
                        result.append(dict(source))
            return result

    def default_sink(self) -> str | None:
        with self._lock:
            v = self.default_metadata.get("default.audio.sink")
            return v.get("name") if isinstance(v, dict) else None

    def wait_for(self, condition, timeout: float) -> bool:
        """Waits until condition() is true (at most `timeout` s); retried on every graph change."""
        end = time.monotonic() + timeout
        with self._cond:
            while not condition():
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
            return True

    # --- reading -------------------------------------------------------------------------------
    def _read(self) -> None:
        fd = self._proc.stdout.fileno()
        decoder = json.JSONDecoder()
        buffer = ""
        pending = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            pending += chunk
            try:
                text = pending.decode("utf-8")
                pending = b""
            except UnicodeDecodeError:  # a multi-byte character was split: wait for the next chunk
                if len(pending) > 16:
                    text = pending[:-4].decode("utf-8", "replace")
                    pending = pending[-4:]
                else:
                    continue
            buffer += text
            if len(buffer) > MAX_BUFFER:
                self.errors.append(f"{time.monotonic():.1f}: buffer overflow, reset")
                buffer = ""
                continue
            if "]" not in text:
                continue
            i = 0
            while True:
                while i < len(buffer) and buffer[i] in " \r\n\t":
                    i += 1
                if i >= len(buffer):
                    break
                try:
                    array, j = decoder.raw_decode(buffer, i)
                except json.JSONDecodeError:
                    break  # the array is not complete yet
                i = j
                self._apply(array, time.monotonic())
            buffer = buffer[i:]

    def _apply(self, array, t) -> None:
        events = []
        with self._cond:
            for o in array if isinstance(array, list) else []:
                oid = o.get("id")
                info = o.get("info")
                old = self.objects.get(oid)
                if info is None and "metadata" not in o:
                    if old is not None:
                        del self.objects[oid]
                        events.append(("removed", old))
                    continue
                kind = o.get("type")
                if kind not in RELEVANT_TYPES:
                    continue
                if kind == "PipeWire:Interface:Metadata":
                    if (o.get("props") or {}).get("metadata.name") == "default":
                        for m in o.get("metadata") or []:
                            if m.get("subject") == 0:
                                self.default_metadata[m.get("key")] = m.get("value")
                    continue
                props = (info or {}).get("props") or (old or {}).get("props") or {}
                serial = props.get("object.serial")
                if old is not None and old.get("serial") is not None and serial is not None and old["serial"] != serial:
                    del self.objects[oid]  # the same id was given to another object
                    events.append(("removed", old))
                    old = None
                new = {"id": oid, "type": kind, "serial": serial, "props": props,
                       "state": (info or {}).get("state", (old or {}).get("state")),
                       "added_at": (old or {}).get("added_at", t)}
                if kind == "PipeWire:Interface:Link":
                    new["output"] = info.get("output-node-id", (old or {}).get("output"))
                    new["input"] = info.get("input-node-id", (old or {}).get("input"))
                self.objects[oid] = new
                events.append(("added" if old is None else "changed", new))
            if not self.ready.is_set():
                # `pw-dump -m` may print removals ([{"id": N, "info": null}]) of objects that went away while it
                # was starting, before the initial dump. Only an array with real objects is the initial dump:
                # until it arrives the graph is empty and must not count as ready.
                if any(isinstance(o, dict) and (o.get("info") is not None or "metadata" in o)
                       for o in (array if isinstance(array, list) else [])):
                    self.ready.set()
                events = []  # the initial dump is not an event
            self._cond.notify_all()
            listeners = list(self._listeners)
        for event, obj in events:
            for f in listeners:
                try:
                    f(event, obj, t)
                except Exception as e:  # a listener error must not stop the graph
                    if len(self.errors) < 50:
                        self.errors.append(f"listener error: {e!r}")
