"""The waveform viewer offscreen (no sound is played): opening, header text, errors, zoom, recording lock, and
playing from the panel and the finish window, and following renames, conversions, Delete and Undo."""
from pathlib import Path
import time
import wave

import numpy as np
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal  # noqa: E402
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
    assert d["info"] == "12 s  ·  WAV  ·  48 kHz  ·  stereo  ·  peak -6.0 dBFS" and d["peak_dbfs"] == -6.02
    assert abs(d["gain"] - 0.85 / 0.5) < 0.01   # drawn to 85 % of the height (the file peaks at 0.5)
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


class FakePlayer(QObject):
    """Stands in for the player process: records the commands, plays nothing."""
    opened = Signal(float, str)
    state = Signal(bool, float)
    ended = Signal(float)
    error = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.log, self.playing, self.position, self.path = [], False, 0.0, None

    pid = 0

    def running(self):
        return True

    def open(self, path):
        self.log.append(("open", Path(path).name))
        self.path, self.playing, self.position = Path(path), False, 0.0

    def play(self, pos=None):
        self.log.append(("play", None if pos is None else round(pos, 2)))
        self.playing, self.position = True, (self.position if pos is None else pos)

    def pause(self):
        self.log.append(("pause",))
        self.playing = False

    def seek(self, pos):
        self.log.append(("seek", round(pos, 2)))
        self.position = pos

    def now(self):
        return self.position

    def stop_now(self, wait_ms=1000):
        self.playing = False

    def close(self, wait_ms=2000):
        pass


@pytest.fixture()
def fake_player(monkeypatch):
    import lyresbird.ui.waveform_window as ww
    monkeypatch.setattr(ww, "PlayerProcess", FakePlayer)


def test_recent_row_and_play_go_to_the_viewer(app, tmp_path):
    p = w.SourcePanel(tmp_path)
    f = wav(tmp_path / "x.wav", 1)
    p.set_recent([(f, 1.0)])
    row = p.recent_rows[0]
    played = []
    p.recent_chosen.connect(played.append)
    p.show()
    assert not hasattr(row, "view_button")                 # no separate waveform button any more
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(40, row.height() // 2))
    assert played == [str(f)]
    fin = w.FinishWindow({"path": str(f), "seconds": 1.0, "valid_wav": True}, "1 kB")
    assert not hasattr(fin, "view_button")
    assert [b.text() for b in (fin.delete_button, fin.folder_button, fin.play_button)] == \
        ["Delete", "Open folder", "Play"] and fin.width() == 400


def test_play_file_plays_and_keeps_place(app, tmp_path, fake_player):
    v = WaveformWindow()
    v.show()
    a, b = wav(tmp_path / "a.wav", 6), wav(tmp_path / "b.wav", 4)
    v.play_file(a)
    wait(app, lambda: v.player.playing)
    assert v.player.log[:2] == [("open", "a.wav"), ("play", 0.0)]
    v.player.position = 2.5
    v.player.pause()
    v.view.set_position(2.5, False)
    v.play_file(a)                       # the same file again: goes on from where it was
    assert v.player.log[-1] == ("play", 2.5)
    v.view.zoom_at(v.view.width() / 2, 3)
    assert v.status_dict()["zoomed"] and v.status_dict()["scrollbar"]
    v.play_file(b)                       # another file: from its start, all of it shown, no scroll bar
    wait(app, lambda: v.player.playing and v.path == b)
    assert not v.status_dict()["zoomed"] and not v.status_dict()["scrollbar"]
    assert ("open", "b.wav") in v.player.log and v.player.log[-1] == ("play", 0.0)


def test_rename_convert_delete_and_undo_follow(app, tmp_path, fake_player):
    v = WaveformWindow()
    v.show()
    f = wav(tmp_path / "Old_Name.wav", 6)
    v.play_file(f)
    wait(app, lambda: v.player.playing and v.status_dict()["done"])
    v.view.zoom_at(v.view.width() / 2, 3)
    view = (round(v.view.start, 3), round(v.view.span, 3))
    v.player.position = 3.0
    new = f.rename(tmp_path / "New_Name.wav")
    v.path_changed(f, new)                       # renamed in the Saved window while playing
    wait(app, lambda: v.player.playing and v.path == new)
    d = v.status_dict()
    assert d["name"] == "New_Name.wav" and v.player.log[-1] == ("play", 3.0)
    assert (round(v.view.start, 3), round(v.view.span, 3)) == view
    flac = tmp_path / "New_Name.flac"
    import shutil
    shutil.copy(new, flac)                       # (a stand-in for the converted file)
    v.player.position = 4.0
    v.path_changed(new, flac)
    wait(app, lambda: v.path == flac and v.player.playing)
    assert v.player.log[-1] == ("play", 4.0)
    v.player.pause()
    v.view.set_position(4.0, False)
    flac.unlink()
    v.file_deleted(flac)                          # Saved > Delete
    d = v.status_dict()
    assert d["removed"] and d["message"] == "The file was moved or deleted." and not d["play_enabled"]
    assert not v.folder_button.isEnabled() and not v.other_button.isEnabled()
    shutil.copy(new, flac)
    v.file_restored(flac)                         # Saved > Undo
    wait(app, lambda: v.status_dict()["done"] and not v.status_dict()["removed"])
    d = v.status_dict()
    assert d["play_enabled"] and abs(d["position"] - 4.0) < 0.01 and v.folder_button.isEnabled()


def test_viewer_actions(app, tmp_path, fake_player):
    v = WaveformWindow()
    v.show()
    f = wav(tmp_path / "x.wav", 2)
    got = []
    v.open_folder_requested.connect(lambda p: got.append(("folder", p.name)))
    v.other_player_requested.connect(lambda p: got.append(("other", p.name)))
    v.new_recording_requested.connect(lambda: got.append(("new",)))
    v.play_file(f)
    wait(app, lambda: v.player.playing)
    v.folder_button.click()
    v.other_button.click()                        # our own playback pauses first
    assert not v.player.playing
    v.new_button.click()
    assert got == [("folder", "x.wav"), ("other", "x.wav"), ("new",)]
    v.set_recording(True)
    assert not v.new_button.isEnabled()
    v.set_recording(False)
    assert v.new_button.isEnabled()
    assert v.minimumWidth() >= 580
