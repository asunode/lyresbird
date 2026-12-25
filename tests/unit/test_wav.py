import struct
import wave

import pytest

from lyresbird.wav import StreamWav, TimelineWav, WavError, inspect_wav, pcm_layout


def frames(n, value=0):
    return struct.pack("<hh", value, value) * n


def test_stream_wav_roundtrip(tmp_path):
    p = tmp_path / "a.wav"
    w = StreamWav(p, 48000, 2)
    w.write(frames(48000, 100))
    w.update_header()
    w.write(frames(24000, 100))
    info = w.close()
    assert info.frames == 72000 and inspect_wav(p).duration_seconds == pytest.approx(1.5)
    with wave.open(str(p)) as r:   # the standard library agrees
        assert r.getnframes() == 72000 and r.getframerate() == 48000 and r.getnchannels() == 2


def test_timeline_pad_and_mix(tmp_path):
    p = tmp_path / "t.wav"
    w = TimelineWav(p, 48000, 2)
    w.mix(10, frames(5, 1000))            # beyond the end: silence first, then the data
    assert w.frames == 15
    w.mix(12, frames(5, 30000))           # overlap is added (saturating), the rest is appended
    assert w.frames == 17
    region = w.read_region(10, 7)
    values = struct.unpack("<14h", region)
    assert values == (1000,) * 4 + (31000,) * 6 + (30000,) * 4
    w.pad(48000)
    assert w.frames == 48000
    w.close()
    info, offset = pcm_layout(p)
    assert info.frames == 48000 and offset == 44


def test_saturation(tmp_path):
    w = TimelineWav(tmp_path / "s.wav", 48000, 2)
    w.mix(0, frames(2, 30000))
    w.mix(0, frames(2, 30000))
    assert struct.unpack("<4h", w.read_region(0, 2)) == (32767,) * 4
    w.close()


@pytest.mark.parametrize("data", [b"", b"RIFF\0\0\0\0WAVE", b"not a wav file at all" * 10])
def test_invalid(tmp_path, data):
    p = tmp_path / "bad.wav"
    p.write_bytes(data)
    with pytest.raises(WavError):
        inspect_wav(p)
