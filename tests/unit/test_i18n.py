from pathlib import Path
import re
import string

from lyresbird import i18n

PACKAGE = Path(i18n.__file__).resolve().parent
ALLOWED = set("…—·“”●→× ")   # typographic characters used in English UI text


def fields(text):
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


def test_every_string_formats():
    for key, text in i18n.EN.items():
        i18n.tr(key, **{f: "x" for f in fields(text)})


def test_catalogs_have_the_same_keys_and_fields():
    for code, catalog in i18n.CATALOGS.items():
        for key, text in catalog.items():
            assert key in i18n.EN, f"{code}: unknown key {key}"
            assert fields(text) == fields(i18n.EN[key]), f"{code}: {key} placeholders differ"


def test_english_text_is_plain():
    for key, text in i18n.EN.items():
        odd = {c for c in text if ord(c) > 127 and c not in ALLOWED}
        assert not odd, f"{key}: {odd}"


def test_language_fallback(monkeypatch):
    monkeypatch.setenv("LYRESBIRD_LANG", "")
    monkeypatch.setenv("LANG", "tr_TR.UTF-8")
    assert i18n._language() == "en"


def test_ui_code_has_no_literal_user_text():
    """User-visible text goes through tr(): no setText("...")/QLabel("...") with a literal in the UI modules."""
    pattern = re.compile(r'(setText|setToolTip|QLabel|QAction|button)\(\s*f?"[A-Za-z][^"]*"')
    for f in (PACKAGE / "ui").glob("*.py"):
        if f.name in ("tray_helper.py", "shortcut.py"):
            continue
        hits = [m.group(0) for m in pattern.finditer(f.read_text(encoding="utf-8"))]
        assert not hits, f"{f.name}: {hits}"
