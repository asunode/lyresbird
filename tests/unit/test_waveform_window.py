"""The waveform viewer offscreen (no sound is played): opening, header text, errors, zoom, recording lock, and
the buttons that open it from the panel and the finish window."""
from pathlib import Path
import time
import wave

import numpy as np
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from lyresbird.ui import theme, windows as w  # noqa: E402
from lyresbird.ui.waveform_window import WaveformWindow, clock_fine, nice_step  # noqa: E402

RATE = 48_000


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a, False)
    yield a


@pytest.fixture(autouse=True)
def no_windows_left(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    yield
    a = QApplication.instance()
    if a is None:
        return
    for top in a.topLevelWidgets():
        top.close()
        top.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    a.processEvents()


def wav(path: Path, seconds: float) -> Path:
    t = np.arange(int(seconds * RATE)) / RATE
    x = (0.5 * np.sin(2 * np.pi * 440 * t) * (t % 2 < 1)).astype(np.float32)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(np.repeat((x * 32767).astype("<i2"), 2).tobytes())
    return path


def wait(app, cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    raise AssertionError("condition not met")


def test_opens_and_shows_name_length_and_format(app, tmp_path):
    v = WaveformWindow()
    v.show()
    v.open(wav(tmp_path / "Morning_Show_2026-12-25_08-00.wav", 12))
    wait(app, lambda: v.status_dict()["done"])
    d = v.status_dict()
    assert d["name"] == "Morning_Show_2026-12-25_08-00.wav" and d["error"] is None
    assert d["info"] == "12 s  ·  WAV  ·  48 kHz  ·  stereo"
    assert d["duration"] == 12.0 and d["position_text"] == "00:00 / 00:12" and d["play_enabled"]
    assert d["status"] == "" and d["wave_message"] == ""


def test_zoom_pan_and_show_all(app, tmp_path):
    v = WaveformWindow()
    v.show()
    v.open(wav(tmp_path / "z.wav", 60))
    wait(app, lambda: v.status_dict()["done"])
    view = v.view
    x = view.width() * 0.25
    t_before = view.time_at(x)
    pos = QPointF(x, 30)
    for _ in range(3):
        QApplication.sendEvent(view, QWheelEvent(pos, view.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                                                 Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                                 Qt.ScrollPhase.NoScrollPhase, False))
    d = v.status_dict()
    assert d["zoomed"] and d["scrollbar"] and d["show_all_enabled"]
    assert abs(view.span - 60 * 0.8 ** 3) < 0.01
    assert abs(view.time_at(x) - t_before) < 0.05      # the point under the pointer stays put
    start = view.start
    QApplication.sendEvent(view, QWheelEvent(pos, view.mapToGlobal(pos), QPoint(), QPoint(0, -120),
                                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier,
                                             Qt.ScrollPhase.NoScrollPhase, False))
    assert view.start > start                              # Shift+wheel moves to the right
    QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
    d = v.status_dict()
    assert not d["zoomed"] and not d["scrollbar"] and not d["show_all_enabled"] and d["view"] == [0.0, 0.0]
    v.resize(520, 300)                                     # a resize keeps "show all"
    app.processEvents()
    assert not v.status_dict()["zoomed"]


def test_recording_turns_playback_off(app, tmp_path):
    v = WaveformWindow()
    v.show()
    v.open(wav(tmp_path / "r.wav", 3))
    wait(app, lambda: v.status_dict()["done"])
    v.set_recording(True)
    d = v.status_dict()
    assert not d["play_enabled"] and d["message"] == "Playback is off while a recording is running."
    v.set_recording(False)
    d = v.status_dict()
    assert d["play_enabled"] and d["message"] is None


@pytest.mark.parametrize("content,expected", [
    (b"", "The file is empty; there is no audio to show."),
    (b"RIFF\x00\x00\x00\x00WAVEjunk" + bytes(64), "Couldn't read this file. It may be damaged or not an audio file."),
])
def test_bad_files_show_a_message(app, tmp_path, content, expected):
    f = tmp_path / "bad.wav"
    f.write_bytes(content)
    v = WaveformWindow()
    v.show()
    v.open(f)
    wait(app, lambda: v.status_dict()["error"] is not None)
    d = v.status_dict()
    assert d["wave_message"] == expected and not d["play_enabled"]


def test_missing_file(app, tmp_path):
    v = WaveformWindow()
    v.show()
    v.open(tmp_path / "gone.wav")
    wait(app, lambda: v.status_dict()["error"] == "missing")
    assert v.status_dict()["wave_message"] == "The file is no longer there."


def test_removed_while_open(app, tmp_path):
    f = wav(tmp_path / "soon_gone.wav", 2)
    v = WaveformWindow()
    v.show()
    v.open(f)
    wait(app, lambda: v.status_dict()["done"])
    f.unlink()
    wait(app, lambda: v.status_dict()["removed"], 3)
    d = v.status_dict()
    assert d["message"] == "The file was moved or deleted." and not d["play_enabled"] and d["duration"] == 2.0


def test_ruler_labels():
    assert nice_step(100) == 1 and nice_step(10) == 10 and nice_step(1000) == 0.1
    assert clock_fine(65, 5) == "01:05" and clock_fine(1.5, 0.5) == "00:01.5" and clock_fine(3725, 60) == "1:02:05"


def test_open_buttons(app, tmp_path):
    p = w.SourcePanel(tmp_path)
    f = wav(tmp_path / "x.wav", 1)
    p.set_recent([(f, 1.0)])
    row = p.recent_rows[0]
    played, viewed = [], []
    p.recent_chosen.connect(played.append)
    p.recent_view.connect(viewed.append)
    p.show()
    QTest.mouseClick(row.view_button, Qt.MouseButton.LeftButton)
    assert viewed == [str(f)] and played == []            # the small button opens the viewer only
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(40, row.height() // 2))
    assert played == [str(f)] and viewed == [str(f)]      # the row still plays with one click
    fin = w.FinishWindow({"path": str(f), "seconds": 1.0, "valid_wav": True}, "1 kB")
    opened = []
    fin.view.connect(lambda: opened.append(True))
    fin.view_button.click()
    assert opened == [True] and fin.view_button.text() == "Waveform"
