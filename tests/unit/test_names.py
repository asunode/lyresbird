import datetime as dt
from pathlib import Path

import pytest

from lyresbird import names

WHEN = dt.datetime(2026, 12, 25, 16, 22)


@pytest.mark.parametrize("app,title,expected", [
    ("Firefox", "Video title", "Video-title_2026-12-25_16-22.wav"),
    ("Google Chrome", "Playback", "Google-Chrome_2026-12-25_16-22.wav"),
    ("Firefox", "A very long video title: Slow-motion sunset over the harbour, episode 12",
     "A-very-long-video-title-Slow-motion_2026-12-25_16-22.wav"),
    ("mpv", 'Song / Famous — Ø:Å*?"<>|', "Song-Famous-O-A_2026-12-25_16-22.wav"),
    ("Firefox", "Firefox", "Firefox_2026-12-25_16-22.wav"),
    ("VLC media player", "", "VLC-media-player_2026-12-25_16-22.wav"),
    ("System-audio", "", "System-audio_2026-12-25_16-22.wav"),
    ("", "", "Recording_2026-12-25_16-22.wav"),
    ("Café", "Straße ıı", "Strasse-ii_2026-12-25_16-22.wav"),
])
def test_recording_name(tmp_path, app, title, expected):
    assert names.recording_name(tmp_path, app, title, WHEN).name == expected


def test_recording_name_avoids_other_formats(tmp_path):
    (tmp_path / "Video_2026-12-25_16-22.mp3").write_bytes(b"x")
    assert names.recording_name(tmp_path, "App", "Video", WHEN).name == "Video_2026-12-25_16-22_2.wav"


@pytest.mark.parametrize("typed,code", [("   ", "name.empty"), ("a/b", "name.slash"), (".hidden", "name.dot"),
                                        ("x" * 300, "name.too_long")])
def test_check_name_rejects(typed, code):
    with pytest.raises(names.NameError_) as e:
        names.check_name(Path("/x/old.wav"), typed)
    assert e.value.code == code and str(e.value)


def test_check_name_keeps_extension():
    assert names.check_name(Path("/x/old.flac"), "New name.flac").name == "New name.flac"
    assert names.check_name(Path("/x/old.wav"), "  Ærø café ").name == "Ærø café.wav"


def test_rename_never_overwrites(tmp_path):
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    a.write_bytes(b"A")
    b.write_bytes(b"B")
    with pytest.raises(names.NameError_) as e:
        names.rename(a, "b")
    assert e.value.code == "name.exists" and a.read_bytes() == b"A" and b.read_bytes() == b"B"
    c = names.rename(a, "c")
    assert c.name == "c.wav" and c.read_bytes() == b"A" and not a.exists()
    assert names.rename(c, "c") == c


def test_restore_from_trash(tmp_path):
    trash = tmp_path / "Trash" / "files"
    info = tmp_path / "Trash" / "info"
    trash.mkdir(parents=True)
    info.mkdir()
    (trash / "r.wav").write_bytes(b"R")
    (info / "r.wav.trashinfo").write_text("[Trash Info]\n")
    original = tmp_path / "r.wav"
    names.restore_from_trash(trash / "r.wav", original)
    assert original.read_bytes() == b"R" and not (trash / "r.wav").exists() and not (info / "r.wav.trashinfo").exists()
    (trash / "r.wav").write_bytes(b"S")
    with pytest.raises(names.NameError_):
        names.restore_from_trash(trash / "r.wav", original)
    assert original.read_bytes() == b"R"


@pytest.mark.parametrize("n,text", [(999, "999 bytes"), (1000, "1.0 kB"), (288044, "288.0 kB"),
                                    (11590776, "11.6 MB"), (51159072, "51.2 MB"), (1234567890, "1.2 GB")])
def test_size_text(n, text):
    assert names.size_text(n) == text
