"""Waveform analysis without sound hardware: tone colours, heights, silence, files, errors and the cache."""
from pathlib import Path
import os
import shutil
import subprocess
import time
import wave

import numpy as np
import pytest

from lyresbird import waveform as wf

RATE = 48_000


def tone(freq: float, seconds: float = 1.0, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def analyse(x: np.ndarray):
    a = wf.BlockAnalyzer(RATE)
    p, r, h = a.feed(x, final=True)
    inner = slice(4, len(p) - 4)   # leave out the edges (the spectrum window overlaps the start)
    return p[inner] / 65535, r[inner] / 65535, h[inner] / 255


def write_wav(path: Path, x: np.ndarray, channels: int = 2, rate: int = RATE) -> Path:
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    if channels == 2:
        pcm = np.repeat(pcm, 2)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache" / "lyresbird" / "waveforms"


def run(path, use_cache=True) -> wf.Analysis:
    a = wf.Analysis(wf.probe(path), use_cache=use_cache)
    a.run()
    return a


# --- colour, height, silence -----------------------------------------------------------------------------------
def test_known_tones_go_purple_middle_yellow():
    hues = {f: float(np.median(analyse(tone(f))[2])) for f in (100, 1000, 8000)}
    assert hues[100] < 0.12 < 0.4 < hues[1000] < 0.65 < 0.88 < hues[8000]
    lut = wf.palette(256)
    low, mid, high = (lut[int(hues[f] * 255)] for f in (100, 1000, 8000))
    assert low[2] > low[1] and low[2] > 200        # purple: much blue, little green
    assert mid[0] > 230 and mid[1] < 120           # the middle of the scale: red
    assert high[0] > 230 and high[1] > 180 and high[2] < 120   # yellow
    for f in (100, 1000, 8000):
        assert abs(hues[f] - wf.hue_of(f)) < 0.03


@pytest.mark.parametrize("amp", [1.0, 0.5, 0.25, 0.1])
def test_height_follows_amplitude(amp):
    peak, rms, _ = analyse(tone(1000, amp=amp))
    assert abs(np.median(peak) - amp) < 0.01 * amp + 1e-3
    assert abs(np.median(rms) - amp / np.sqrt(2)) < 0.01 * amp + 1e-3


def test_silence_is_flat():
    x = np.concatenate([tone(440), np.zeros(RATE, np.float32), tone(440)])
    peak, _, _ = analyse(x)
    blocks = len(peak) + 8
    quiet = peak[blocks // 3 + 2: 2 * blocks // 3 - 6]
    assert quiet.max() == 0
    assert (peak[: blocks // 3 - 8] > 0.4).all()


def test_columns_reduce_and_zoom():
    x = np.concatenate([tone(100, 2), np.zeros(RATE * 2, np.float32), tone(8000, 2, 0.25)])
    a = wf.BlockAnalyzer(RATE)
    p, r, h = a.feed(x, final=True)
    n = len(p)
    cp, cr, ch, valid = wf.columns(p, r, h, n, n, 0, n / 60, 60)
    assert valid.all()
    assert cp[:18].min() > 0.45 and cp[22:38].max() == 0 and 0.2 < cp[45:].min() < 0.27
    assert ch[:18].max() < 0.15 and ch[45:].min() > 0.85
    # zoomed in (half a block per column) and past the end / not analysed yet
    cp2, _, _, valid2 = wf.columns(p, r, h, n // 2, n, 10, 0.5, 40)
    assert valid2.all() and (cp2 > 0.45).all()
    _, _, _, valid3 = wf.columns(p, r, h, n // 2, n, n // 2 - 10, 1, 40)
    assert valid3[:10].all() and not valid3[10:].any()


# --- files -----------------------------------------------------------------------------------------------------
def test_wav_analysis_duration_and_cache(tmp_path, cache):
    f = write_wav(tmp_path / "a.wav", np.concatenate([tone(1000, 3), np.zeros(RATE, np.float32)]))
    a = run(f)
    assert a.error is None and not a.from_cache
    assert abs(a.duration - 4.0) < 1e-6 and a.blocks == a.total_blocks == -(-4 * RATE // wf.BLOCK)
    assert len(list(cache.glob("*.npz"))) == 1
    b = run(f)
    assert b.from_cache and b.blocks == a.blocks and abs(b.duration - 4.0) < 1e-6
    assert (b.peak[: b.blocks] == a.peak[: a.blocks]).all() and (b.hue[: b.blocks] == a.hue[: a.blocks]).all()
    # the file changes: the cache is not used
    time.sleep(0.01)
    write_wav(f, tone(100, 2))
    c = run(f)
    assert not c.from_cache and abs(c.duration - 2.0) < 1e-6


def test_cache_has_an_upper_limit(tmp_path, cache):
    cache.mkdir(parents=True)
    for i in range(10):
        p = cache / f"{i:02d}.npz"
        p.write_bytes(b"x" * 1000)
        os.utime(p, (1000 + i, 1000 + i))
    assert wf.prune_cache(limit=4500, folder=cache) == 6
    assert sorted(p.name for p in cache.iterdir()) == ["06.npz", "07.npz", "08.npz", "09.npz"]


def test_wav_is_read_piece_by_piece(tmp_path, monkeypatch):
    f = write_wav(tmp_path / "b.wav", tone(500, 30))
    sizes = []
    real = wf.read_chunks

    def spy(info, chunk, stop=None):
        for x, top in real(info, chunk, stop):
            sizes.append(len(x))
            yield x, top
    monkeypatch.setattr(wf, "read_chunks", spy)
    a = wf.Analysis(wf.probe(f), use_cache=False)
    a.run()
    assert a.error is None and len(sizes) >= 2 and max(sizes) == wf.CHUNK_BLOCKS * wf.BLOCK


def test_very_short_file(tmp_path, cache):
    f = write_wav(tmp_path / "short.wav", tone(1000, 0.004))   # 192 samples, less than one block
    a = run(f)
    assert a.error is None and a.blocks == 1 and abs(a.duration - 0.004) < 1e-6


def test_header_only_wav_is_empty(tmp_path):
    f = write_wav(tmp_path / "empty.wav", np.zeros(0, np.float32))
    with pytest.raises(wf.WaveformError) as e:
        wf.probe(f)
    assert e.value.code == "empty"


def test_zero_byte_and_missing_files(tmp_path):
    (tmp_path / "zero.mp3").write_bytes(b"")
    with pytest.raises(wf.WaveformError) as e:
        wf.probe(tmp_path / "zero.mp3")
    assert e.value.code == "empty"
    with pytest.raises(wf.WaveformError) as e:
        wf.probe(tmp_path / "nothing.wav")
    assert e.value.code == "missing"


def test_damaged_file(tmp_path):
    f = tmp_path / "broken.wav"
    f.write_bytes(os.urandom(5000))
    with pytest.raises(wf.WaveformError) as e:
        wf.probe(f)
    assert e.value.code in ("unreadable", "decode_failed")


def test_cut_short_wav_still_opens(tmp_path, cache):
    f = write_wav(tmp_path / "cut.wav", tone(1000, 2))
    data = f.read_bytes()
    f.write_bytes(data[: len(data) - RATE * 2])   # a crash before the header was updated: half a second missing
    a = run(f)
    assert a.error is None and abs(a.duration - 1.5) < 1e-3


def test_wav_without_ffmpeg_and_mp3_message(tmp_path, monkeypatch, cache):
    f = write_wav(tmp_path / "c.wav", tone(1000, 1))
    m = tmp_path / "c.mp3"
    m.write_bytes(b"ID3" + bytes(100))
    monkeypatch.setattr(wf.shutil, "which", lambda name: None)
    assert run(f).error is None
    with pytest.raises(wf.WaveformError) as e:
        wf.probe(m)
    assert e.value.code == "no_ffmpeg" and e.value.detail == "MP3"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
@pytest.mark.parametrize("fmt", ["mp3", "flac"])
def test_mp3_and_flac_through_ffmpeg(tmp_path, cache, fmt):
    x = np.concatenate([tone(100, 2), np.zeros(RATE, np.float32), tone(8000, 2)])
    w = write_wav(tmp_path / "s.wav", x)
    f = tmp_path / f"s.{fmt}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(w), str(f)], check=True)
    info = wf.probe(f)
    assert info.kind == "ffmpeg" and info.format_name == fmt.upper() and abs(info.duration - 5.0) < 0.1
    a = run(f)
    assert a.error is None and abs(a.duration - 5.0) < 0.06
    p, h = a.peak[: a.blocks] / 65535, a.hue[: a.blocks] / 255
    sec = int(RATE / wf.BLOCK)
    assert np.median(h[sec // 2: sec]) < 0.15 and np.median(h[int(3.5 * sec): int(4.5 * sec)]) > 0.85
    assert p[int(2.3 * sec): int(2.7 * sec)].max() < 0.003   # below −50 dBFS: drawn flat


def test_true_peak_and_display_gain(tmp_path, cache):
    # left channel louder than right: the mono mix would hide the true peak
    t = np.arange(RATE) / RATE
    left, right = 0.5 * np.sin(2 * np.pi * 440 * t), 0.05 * np.sin(2 * np.pi * 440 * t)
    f = tmp_path / "lr.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.stack([left, right], axis=1) * 32767).astype("<i2").tobytes())
    a = run(f)
    assert abs(a.true_peak - 0.5) < 0.002 and abs(wf.peak_dbfs(a.true_peak) - (-6.02)) < 0.05
    a2 = run(f)                                    # from the cache: the same peak
    assert a2.from_cache and abs(a2.true_peak - a.true_peak) < 1e-6
    assert wf.peak_dbfs(0.0) is None
    # display: a loud and a quiet recording both fill 85 %; faint noise stays small
    assert abs(wf.display_gain(1.0) - 0.85) < 1e-9
    assert abs(wf.display_gain(10 ** (-26 / 20)) * 10 ** (-26 / 20) - 0.85) < 1e-9
    noise = 10 ** (-48 / 20)
    assert wf.display_gain(noise) * noise < 0.15


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_true_peak_of_mp3(tmp_path, cache):
    src = write_wav(tmp_path / "s.wav", tone(1000, 1, 0.25))
    mp3 = tmp_path / "s.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-b:a", "192k", str(mp3)], check=True)
    a = run(mp3)
    assert a.error is None and a.info.channels == 2 and abs(wf.peak_dbfs(a.true_peak) - (-12.04)) < 0.5
