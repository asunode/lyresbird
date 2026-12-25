import subprocess
import sys

from lyresbird import __version__
from lyresbird.__main__ import parse_answer


def test_parse_answer():
    one = [{"no": 3}]
    assert parse_answer("yes 2", []) == (2, True)
    assert parse_answer("n 4", []) == (4, False)
    assert parse_answer("y", one) == (3, True)
    assert parse_answer("y", []) is None
    assert parse_answer("maybe", one) is None


def test_help_and_version():
    for module in ("lyresbird", "lyresbird.convert", "lyresbird.ui"):
        r = subprocess.run([sys.executable, "-m", module, "--help"], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and "usage" in r.stdout.lower()
    r = subprocess.run([sys.executable, "-m", "lyresbird.ui", "--version"], capture_output=True, text=True,
                       timeout=30)
    assert r.stdout.strip() == f"Lyresbird {__version__}"
