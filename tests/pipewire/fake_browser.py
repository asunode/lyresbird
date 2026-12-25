"""Fake browser: several audio streams ("tabs") in ONE process. Like a browser, all streams show the same
application.name and process.id. Commands on stdin:

  open ID FREQ TITLE...    new stream (pulsesink; TITLE becomes media.name; "Playback" gives an untrusted title
                           like Chrome)
  pause ID / play ID       cork / uncork (the stream stays open)
  close ID                 closes the stream completely (pipeline to NULL)
  quit

After every command it prints "OK <command> <ID> <time.monotonic()>" (after the state change is applied).

  /usr/bin/python3 tests/pipewire/fake_browser.py APP_NAME [MAX_SECONDS [ICON_NAME]]

Needs the system Python with python3-gi and GStreamer (pulsesink). Memory safety: the state change callback runs
once (SOURCE_REMOVE), each pipeline's bus messages are consumed by a watch, it exits after MAX_SECONDS (default
900) and when stdin closes, and it allows at most 8 streams.
"""
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

APP = sys.argv[1] if len(sys.argv) > 1 else "FakeBrowser"
MAX_SECONDS = int(sys.argv[2]) if len(sys.argv) > 2 else 900
MAX_STREAMS = 8
ICON = sys.argv[3] if len(sys.argv) > 3 else ""   # optional application.icon_name for the streams

Gst.init(None)
loop = GLib.MainLoop()
pipelines: dict[str, Gst.Pipeline] = {}


def reply(*parts):
    print("OK", *parts, f"{time.monotonic():.6f}", flush=True)


def bus_message(_bus, message, ident):
    if message.type == Gst.MessageType.ERROR:
        print("ERROR", ident, message.parse_error()[0].message, flush=True)
    return GLib.SOURCE_CONTINUE


def open_stream(ident, freq, title):
    if ident in pipelines or len(pipelines) >= MAX_STREAMS:
        print("ERROR", ident, "already open or too many streams", flush=True)
        return GLib.SOURCE_REMOVE
    title = title.replace('"', "'")
    p = Gst.parse_launch(
        f"audiotestsrc freq={freq} volume=0.3 is-live=true ! audio/x-raw,rate=48000,channels=2 ! "
        f'taginject tags="title=\\"{title}\\"" ! audioconvert ! pulsesink client-name={APP} name=out')
    if ICON:
        props = Gst.Structure.new_empty("props")
        props.set_value("application.icon_name", ICON)
        p.get_by_name("out").set_property("stream-properties", props)
    p.get_bus().add_watch(GLib.PRIORITY_DEFAULT, bus_message, ident)
    p.set_state(Gst.State.PLAYING)
    pipelines[ident] = p
    reply("open", ident)
    return GLib.SOURCE_REMOVE


def set_state(ident, state, name):
    p = pipelines.get(ident)
    if p is not None:
        p.set_state(state)
        if state == Gst.State.NULL:
            p.get_bus().remove_watch()
            del pipelines[ident]
    reply(name, ident)
    return GLib.SOURCE_REMOVE


def commands():
    for line in sys.stdin:
        p = line.split()
        if not p:
            continue
        if p[0] == "quit":
            break
        if p[0] == "open" and len(p) >= 4:
            GLib.idle_add(open_stream, p[1], float(p[2]), " ".join(p[3:]))
        elif p[0] == "pause" and len(p) == 2:
            GLib.idle_add(set_state, p[1], Gst.State.PAUSED, "pause")
        elif p[0] == "play" and len(p) == 2:
            GLib.idle_add(set_state, p[1], Gst.State.PLAYING, "play")
        elif p[0] == "close" and len(p) == 2:
            GLib.idle_add(set_state, p[1], Gst.State.NULL, "close")
        else:
            print("ERROR command", line.strip(), flush=True)
    GLib.idle_add(lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])


GLib.timeout_add_seconds(MAX_SECONDS, lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
threading.Thread(target=commands, daemon=True).start()
loop.run()
for p in list(pipelines.values()):
    p.set_state(Gst.State.NULL)
