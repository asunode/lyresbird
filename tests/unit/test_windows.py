"""The windows offscreen: they build, show English text from the catalog and behave without the controller."""
from pathlib import Path
import struct
import wave

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from lyresbird.ui import theme, windows as w  # noqa: E402
from lyresbird.ui.watcher import Row  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a, False)
    yield a


@pytest.fixture(autouse=True)
def no_windows_left():
    """Each test starts and ends without top-level windows, so one test's windows can't affect the next."""
    yield
    a = QApplication.instance()
    if a is None:
        return
    for top in a.topLevelWidgets():
        top.close()
        top.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    a.processEvents()


@pytest.mark.parametrize("s,text", [(4, "4 s"), (59.6, "1 min"), (60, "1 min"), (61, "1 min 1 s"), (600, "10 min"),
                                    (3600, "1 h"), (3605, "1 h 5 s"), (3660, "1 h 1 min"), (7322, "2 h 2 min 2 s"),
                                    (0, "0 s")])
def test_duration_text(s, text):
    assert w.duration_text(s) == text


def test_clock_text():
    assert w.clock_text(65) == "01:05" and w.clock_text(3725) == "1:02:05"


def test_panel(app, tmp_path):
    p = w.SourcePanel(tmp_path)
    p.show()
    system = Row("system", "sink", True, "All system audio", "Speakers")
    rows = [Row("41", "41", False, "Firefox", "Song title"), Row("42", "42", False, "mpv", "")]
    p.update_rows(system, rows, audible={"42"})
    assert p.order == ["42", "41"] and not p.empty.isVisible()
    assert p.rows["42"].title.full_text() == "(unknown title)"
    p.update_rows(system, [], audible=set())
    assert p.empty.isVisible() and not p.rows
    assert p.title_bar.title.text() == "What do you want to record?"
    p.close()


def test_elided_label(app):
    lbl = w.ElidedLabel("A very long title " * 20)
    lbl.resize(120, 20)
    lbl.show()
    app.processEvents()
    assert lbl.is_elided() and lbl.toolTip() == lbl.full_text()
    lbl.close()


def test_finish_window(app, tmp_path):
    path = tmp_path / "Song_2026-12-25_18-00.wav"
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes(struct.pack("<hh", 0, 0) * 48000)
    fw = w.FinishWindow({"path": str(path), "seconds": 61, "kept_candidates": [{"file": "/x/b.wav", "title": "B"}]},
                        "192.0 kB")
    fw.show()
    assert fw.info.text() == "Length 1 min 1 s  ·  192.0 kB"
    assert [b.text() for b in (fw.delete_button, fw.folder_button, fw.play_button)] == ["Delete", "Open folder", "Play"]
    assert "was saved to a separate file: b.wav" in fw.notes[0].text()
    renamed = []
    fw.rename_requested.connect(renamed.append)
    fw.name_edit.setText("New name")
    fw.name_edit.returnPressed.emit()
    assert renamed == ["New name"]
    fw.conversion_started("mp3")
    assert fw.converting and not fw.title_bar.close_button.isEnabled()
    fw.close()
    assert fw.isVisible()            # does not close during a conversion
    fw.conversion_done(None, None, "Conversion failed.", error=True)
    assert not fw.converting and fw.message.text() == "Conversion failed."
    fw.show_deleted()
    assert fw.deleted and fw.strip.isVisible() and fw.strip_text.text() == "Moved to Trash."
    fw.show_restored()
    assert not fw.deleted
    fw.close()


def test_other_windows(app):
    q = w.QuestionWindow({"no": 2, "serial": 55, "app": "Firefox", "title": "Clip", "trusted": True,
                          "reason": "several candidates"})
    assert q.title_bar.title.text() == "New audio started" and q.yes_button.text() == "Add to recording"
    got = []
    q.answered.connect(lambda no, yes: got.append((no, yes)))
    q.no_button.click()
    assert got == [(2, False)]
    r = w.RecordingWindow(has_tray=True)
    r.set_state(65, "Firefox — Clip", "Waiting for the source; still recording", warning=True)
    assert r.time_label.text() == "01:05" and r.state_label.property("tone") == "warning"
    e = w.ErrorWindow("No audio output was found.", "detail")
    assert e.title_bar.title.text() == "Couldn't record"
    for x in (q, r, e):
        x.close()


def test_themes(app):
    for dark in (False, True):
        c = theme.colors(dark)
        assert set(c) >= {"window", "text", "accent", "error", "warning"}
        theme.apply(app, dark)
        assert bool(app.property("lyresbird_dark")) == dark
    assert not theme.app_icon().isNull()


def test_app_icon_uses_pipewire_icon_key(tmp_path):
    from lyresbird.ui import app_icons
    finder = app_icons.IconFinder()
    found = []
    finder._icon = lambda name: found.append(name) or (object() if name == "audio-x-generic" else None)
    finder._index = {}
    icon, _ = finder.find({"application.icon-name": "audio-x-generic", "application.name": "Tunebox"})
    assert icon is not None and found[0] == "audio-x-generic"
