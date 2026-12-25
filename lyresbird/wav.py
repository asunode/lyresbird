"""Streamed 16-bit PCM WAV files and their validation.

`StreamWav` writes a recording whose length is not known in advance: the header is updated at intervals, so even
if the process dies unexpectedly the file stays readable up to the last update. `TimelineWav` places audio on a
timeline (used by the following recorder).
"""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import os
from pathlib import Path
import struct
import sys

PCM = 1
EXTENSIBLE = 0xFFFE
PCM_SUBFORMAT = bytes.fromhex("0100000000001000800000aa00389b71")


class WavError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_rate: int
    bits_per_sample: int
    frames: int

    @property
    def duration_seconds(self) -> float:
        return self.frames / self.sample_rate


def _fmt_info(fmt: bytes, data_size: int) -> WavInfo:
    if len(fmt) < 16:
        raise WavError("INVALID_WAV", "fmt chunk is too short")
    tag, channels, rate, byte_rate, block_align, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == EXTENSIBLE and len(fmt) >= 40 and fmt[24:40] == PCM_SUBFORMAT:
        if struct.unpack_from("<H", fmt, 18)[0] != bits:
            raise WavError("UNSUPPORTED_WAV", "valid bits do not match the container")
    elif tag != PCM:
        raise WavError("UNSUPPORTED_WAV", f"only PCM is supported (format tag {tag:#06x})")
    if bits != 16:
        raise WavError("UNSUPPORTED_WAV", f"only 16-bit PCM is supported ({bits} bits)")
    if channels not in (1, 2):
        raise WavError("UNSUPPORTED_WAV", f"only mono or stereo is supported ({channels} channels)")
    if rate == 0 or block_align != channels * 2 or byte_rate != rate * block_align:
        raise WavError("INVALID_WAV", "inconsistent fmt fields (sample rate, block align or byte rate)")
    if not data_size or data_size % block_align:
        raise WavError("TRUNCATED_WAV", "audio data is empty or does not end on a frame boundary")
    return WavInfo(channels, rate, bits, data_size // block_align)


def pcm_layout(path: str | Path) -> tuple[WavInfo, int]:
    """Validates a WAV without loading its data; returns (info, data offset)."""
    path = Path(path)
    if not path.is_file():
        raise WavError("INVALID_SOURCE", f"not a regular file: {path}")
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise WavError("INVALID_WAV", "no RIFF/WAVE header")
        if struct.unpack_from("<I", head, 4)[0] != size - 8:
            raise WavError("TRUNCATED_WAV", "RIFF size does not match the file size (truncated or trailing data)")
        fmt = offset = data_size = None
        pos = 12
        while pos < size:
            if pos + 8 > size:
                raise WavError("TRUNCATED_WAV", "incomplete chunk header")
            f.seek(pos)
            cid, chunk = struct.unpack("<4sI", f.read(8))
            if pos + 8 + chunk > size:
                raise WavError("TRUNCATED_WAV", f"incomplete {cid!r} chunk: {size - pos - 8}/{chunk} bytes")
            if cid == b"fmt " and fmt is None:
                fmt = f.read(min(chunk, 1024))
            elif cid == b"data" and offset is None:
                offset, data_size = pos + 8, chunk
            pos += 8 + chunk + (chunk & 1)
    if fmt is None or offset is None:
        raise WavError("INVALID_WAV", "missing fmt or data chunk")
    return _fmt_info(fmt, data_size), offset


def inspect_wav(path: str | Path) -> WavInfo:
    return pcm_layout(path)[0]


def _header(channels: int, rate: int, data_size: int) -> bytes:
    block = channels * 2
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data_size, b"WAVE", b"fmt ", 16, PCM, channels,
                       rate, rate * block, block, 16, b"data", data_size)


class StreamWav:
    """Creates a new WAV file (never overwrites an existing one) and appends data to it."""

    def __init__(self, path: Path, rate: int, channels: int):
        self.path, self.rate, self.channels = path, rate, channels
        self.block = channels * 2
        self.data_size = 0
        self._f = open(path, "xb+")
        self._f.write(_header(channels, rate, 0))

    @property
    def frames(self) -> int:
        return self.data_size // self.block

    def write(self, data: bytes) -> None:
        self._f.write(data)
        self.data_size += len(data)

    def update_header(self) -> None:
        """Counts whole frames only; the rest of the file enters the header at the next update."""
        whole = self.data_size - self.data_size % self.block
        self._f.flush()
        pos = self._f.tell()
        self._f.seek(4)
        self._f.write(struct.pack("<I", 36 + whole))
        self._f.seek(40)
        self._f.write(struct.pack("<I", whole))
        self._f.seek(pos)
        self._f.flush()

    def close(self) -> WavInfo:
        rest = self.data_size % self.block
        if rest:  # partial frame: truncate the file to a frame boundary
            self._f.flush()
            self._f.truncate(44 + self.data_size - rest)
            self._f.seek(0, os.SEEK_END)
            self.data_size -= rest
        self.update_header()
        os.fsync(self._f.fileno())
        self._f.close()
        return inspect_wav(self.path)


class TimelineWav(StreamWav):
    """WAV (16 bit) written at positions on a timeline. Used by the following recorder.

    `mix(pos, data)`: writes `data` starting at frame `pos`. Beyond the end of the file the gap is filled with
    silence; inside the file the data is added to the existing samples (saturating). If the existing section is
    silent (the most common case: padding silence) it is overwritten instead of added.
    `pad(pos)`: extends the file with silence up to frame `pos`.
    Memory: the largest buffer is one call's data (padding is written in 1 s blocks).
    """

    BLOCK = 48000

    def _append(self, data: bytes) -> None:
        self._f.seek(44 + self.data_size)
        self._f.write(data)
        self.data_size += len(data)

    def pad(self, pos: int) -> None:
        missing = pos - self.frames
        while missing > 0:
            n = min(missing, self.BLOCK)
            self._append(bytes(n * self.block))
            missing -= n

    def mix(self, pos: int, data: bytes) -> None:
        if not data:
            return
        pos = max(0, pos)
        if pos >= self.frames:
            self.pad(pos)
            self._append(data)
            return
        overlap = min(len(data), (self.frames - pos) * self.block)
        self._f.seek(44 + pos * self.block)
        existing = self._f.read(overlap)
        if existing.count(0) == len(existing):
            new = data[:overlap]
        else:
            a, b = array("h", existing), array("h", data[:overlap])
            if sys.byteorder == "big":
                a.byteswap()
                b.byteswap()
            mixed = array("h", (max(-32768, min(32767, x + y)) for x, y in zip(a, b)))
            if sys.byteorder == "big":
                mixed.byteswap()
            new = mixed.tobytes()
        self._f.seek(44 + pos * self.block)
        self._f.write(new)
        if overlap < len(data):
            self._append(data[overlap:])
        else:
            self._f.seek(44 + self.data_size)

    def read_region(self, pos: int, frames: int) -> bytes:
        self._f.flush()
        self._f.seek(44 + pos * self.block)
        data = self._f.read(frames * self.block)
        self._f.seek(44 + self.data_size)
        return data
