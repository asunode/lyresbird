"""Fixtures for the PipeWire tests (they need a running PipeWire session; nothing is played on the speakers).

Every test here is marked `pipewire` and is skipped by a plain `pytest` run; run them with `pytest -m pipewire`.
Results are also written as JSON to tests/results/ (git-ignored), which is useful for reports.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess

import pytest

from . import helpers as h

RESULTS = h.ROOT / "tests" / "results"


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/pipewire" in str(item.fspath).replace(os.sep, "/"):
            item.add_marker(pytest.mark.pipewire)


@pytest.fixture(scope="session")
def guard():
    if not h.GUARD.is_alive():
        h.GUARD.start()
    yield h.GUARD
    h.kill_children()


@pytest.fixture(scope="session")
def sink(guard):
    if not shutil.which("pw-cli") or subprocess.run(["pw-dump"], capture_output=True, timeout=10).returncode:
        pytest.skip("PipeWire is not available")
    with h.VirtualSink() as s:
        yield s
    assert s.removed, "the virtual output was not removed"
    assert s.default_after == s.default_before, "the default output changed"


@pytest.fixture()
def browser(sink):
    b = h.FakeBrowser(max_seconds=1800)
    yield b
    b.close()


@pytest.fixture(scope="session")
def workroot():
    # On the same file system as the home folder, so Qt uses the private XDG_DATA_HOME/Trash of each app run
    # (on another file system, for example a tmpfs /tmp, it would use that mount's own .Trash-UID folder).
    root = Path(os.environ.get("LYRESBIRD_TEST_WORKDIR") or RESULTS / "work")
    root.mkdir(parents=True, exist_ok=True)
    yield root
    if not os.environ.get("LYRESBIRD_TEST_KEEP"):
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def workdir(workroot, request):
    d = workroot / request.node.name.replace("[", "_").replace("]", "")
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    yield d
    for pid in h.app_processes():   # no leftover app for the next test
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


@pytest.fixture()
def report(request):
    """Collects a test's measurements and writes them to tests/results/<test>.json."""
    data: dict = {}
    yield data
    RESULTS.mkdir(parents=True, exist_ok=True)
    data["peak_rss_mb"] = dict(h.GUARD.peak)
    (RESULTS / f"{request.node.name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str),
                                                       encoding="utf-8")
