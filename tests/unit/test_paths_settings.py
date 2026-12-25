from pathlib import Path

from lyresbird import paths
from lyresbird.ui import settings


def test_music_dir_from_user_dirs(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_MUSIC_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    (tmp_path / "cfg").mkdir()
    assert paths.music_dir() == tmp_path / "Music"
    (tmp_path / "cfg" / "user-dirs.dirs").write_text('XDG_MUSIC_DIR="$HOME/Muzik"\n')
    assert paths.music_dir() == tmp_path / "Muzik"
    assert paths.recordings_dir() == tmp_path / "Muzik" / "Lyresbird"
    (tmp_path / "cfg" / "user-dirs.dirs").write_text('XDG_MUSIC_DIR="$HOME/"\n')   # disabled: not the home itself
    assert paths.music_dir() == tmp_path / "Music"


def test_names_differ_from_other_apps(monkeypatch, tmp_path):
    monkeypatch.delenv("LYRESBIRD_SOCKET", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert paths.socket_path() == str(tmp_path / "lyresbird.sock")
    assert paths.settings_file() == tmp_path / "cfg" / "lyresbird" / "settings.json"


def test_settings_roundtrip(tmp_path, monkeypatch):
    p = tmp_path / "s" / "settings.json"
    monkeypatch.setenv("LYRESBIRD_SETTINGS", str(p))
    assert settings.load() == {"format": "wav"}
    settings.save({"format": "flac"})
    assert settings.load()["format"] == "flac"
    p.write_text("{broken")
    assert settings.load() == {"format": "wav"}
    p.write_text('{"format": "ogg"}')
    assert settings.load()["format"] == "wav"
    assert not [f for f in p.parent.iterdir() if f.name.startswith(".")]
