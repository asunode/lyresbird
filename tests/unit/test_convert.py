import shutil
import subprocess

import pytest

from lyresbird import convert

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                                reason="ffmpeg is not installed")


@pytest.fixture()
def wav(tmp_path):
    p = tmp_path / "Tone_2026-12-25_18-00.wav"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=500:d=3:r=48000",
                    "-af", "volume=0.3", "-ac", "2", "-c:a", "pcm_s16le", str(p)], check=True, timeout=60)
    return p


def test_flac_is_identical_and_source_deleted(wav):
    _, before = convert.pcm_digest(str(wav), 48000, 2)
    r = convert.convert(wav, wav.with_suffix(".flac"), "flac", "delete")
    assert r["ok"] and r["identical"] and r["source"] == "deleted" and not wav.exists()
    assert convert.pcm_digest(r["path"], 48000, 2)[1] == before
    assert convert.probe(r["path"])["codec"] == "flac"


def test_mp3_keeps_the_source(wav):
    size = wav.stat().st_size
    r = convert.convert(wav, wav.with_suffix(".mp3"), "mp3", "keep")
    assert r["ok"] and r["source"] == "kept" and wav.stat().st_size == size
    assert abs(r["seconds"] - 3.0) < 0.06 and convert.probe(r["path"])["codec"] == "mp3"


def test_never_overwrites(wav):
    target = wav.with_suffix(".flac")
    target.write_bytes(b"existing")
    r = convert.convert(wav, target, "flac", "keep")
    assert target.read_bytes() == b"existing" and r["path"] != str(target) and wav.exists()


@pytest.mark.parametrize("fmt,action,code", [("ogg", "keep", "unknown_format"), ("mp3", "delete", "lossy_delete")])
def test_refuses(wav, fmt, action, code):
    with pytest.raises(convert.ConversionError) as e:
        convert.convert(wav, wav.with_suffix("." + fmt), fmt, action)
    assert e.value.code == code and wav.exists()


def test_no_leftovers_after_failure(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFF" + b"\0" * 100)
    with pytest.raises(convert.ConversionError):
        convert.convert(bad, bad.with_suffix(".flac"), "flac", "delete")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bad.wav"]
