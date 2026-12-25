from lyresbird.ui import shortcut as ks


def test_parse_list():
    assert ks.parse_list("@as []") == []
    assert ks.parse_list("['<Super>r', '<Alt>F4']") == ["<Super>r", "<Alt>F4"]
    assert ks.parse_list("'<Super><Shift>r'") == ["<Super><Shift>r"]
    assert ks.parse_list("garbage") == []


def test_normalize():
    assert ks.normalize("<Shift><Super>R") == ks.normalize("<Super><Shift>r")
    assert ks.normalize("<Primary>q") == ks.normalize("<Control>q") == ks.normalize("<Ctrl>Q")
    assert ks.normalize("<Super>r") != ks.normalize("<Super><Shift>r")
    assert ks.normalize("") is None


def test_own_path_and_command():
    assert ks.PATH.endswith("/custom-keybindings/lyresbird/") and ks.NAME == "Lyresbird"
    assert ks.command().endswith("--shortcut")
    assert ks.DEFAULT_KEY not in ks.ALTERNATIVES
