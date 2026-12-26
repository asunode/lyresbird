"""Waveform analysis for the viewer: loudness and brightness per short block, computed piece by piece.

The file is never loaded whole. WAV (16-bit PCM) is read straight from disk; other formats (MP3, FLAC, other WAV
encodings) are decoded by the installed ffmpeg through a pipe, so a WAV still opens without ffmpeg.

Per block of BLOCK samples (10.7 ms at 48 kHz) three values are kept:
  peak  the largest absolute sample (uint16, 65535 = full scale); the line height
  rms   the root mean square (uint16); the brighter core of the line
  hue   the spectral centroid (power-weighted mean frequency) on a log scale from LOW_HZ to HIGH_HZ (uint8); the
        colour: low, dark sounds purple, then pink, red, orange, the brightest yellow

One hour is about 337 000 blocks, 1.7 MB. Results are cached in ``$XDG_CACHE_HOME/lyresbird/waveforms`` keyed by
the file's path, size and modification time; the cache is kept under CACHE_LIMIT bytes (oldest files go first).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading

import numpy as np

from .paths import waveform_cache_dir

BLOCK = 512                  # samples per block
FFT = 1024                   # spectrum window (this block and the previous one)
CHUNK_BLOCKS = 1024          # blocks analysed per piece (about 11 s at 48 kHz)
LOW_HZ, HIGH_HZ = 80.0, 10_000.0
FFMPEG_RATE = 48_000         # decoded formats are analysed at this rate
CACHE_LIMIT = 64 * 1024 * 1024
VERSION = 2                  # 2: the true sample peak is kept as well

# Colour stops (position 0..1 → RGB): purple, pink, red, orange, yellow.
STOPS = [(0.00, (124, 66, 255)), (0.27, (226, 70, 214)), (0.52, (255, 54, 84)), (0.76, (255, 138, 36)),
         (1.00, (255, 228, 64))]


class WaveformError(Exception):
    """code: missing / empty / unreadable / unsupported / no_ffmpeg / decode_failed / cancelled."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass
class SourceInfo:
    path: Path
    kind: str                 # "wav" (read directly) or "ffmpeg"
    format_name: str          # WAV / MP3 / FLAC / …
    rate: int                 # analysis sample rate
    channels: int             # channels of the decoded stream (WAV: the file's; ffmpeg: 1 or 2)
    frames: int | None        # exact (WAV) or estimated (ffmpeg) length in samples at `rate`
    data_offset: int = 0      # WAV: byte offset of the audio data
    file_channels: int = 0    # channels in the file (for the header line)
    file_rate: int = 0        # sample rate of the file

    @property
    def duration(self) -> float | None:
        return self.frames / self.rate if self.frames is not None else None


def palette(n: int = 256) -> np.ndarray:
    """n×3 uint8 lookup table for hue values 0..n-1."""
    x = np.linspace(0.0, 1.0, n)
    pos = [s[0] for s in STOPS]
    return np.stack([np.interp(x, pos, [s[1][i] for s in STOPS]) for i in range(3)], axis=1).round().astype(np.uint8)


def hue_of(frequency: float) -> float:
    """Colour position 0..1 of a frequency (the same mapping the analysis uses)."""
    return float(np.clip(np.log(max(frequency, 1e-9) / LOW_HZ) / np.log(HIGH_HZ / LOW_HZ), 0.0, 1.0))


# --- reading ---------------------------------------------------------------------------------------------
def _wav_layout(path: Path) -> tuple[int, int, int, int, int] | None:
    """Lenient RIFF/WAVE reader: (format tag, channels, rate, bits, data offset, frames) or None if not RIFF.
    A recording cut short (header not updated) still opens: the data length is clipped to the file size."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        fmt = None
        pos = 12
        while pos + 8 <= size:
            f.seek(pos)
            cid, n = struct.unpack("<4sI", f.read(8))
            if cid == b"fmt ":
                fmt = f.read(min(n, 40))
            elif cid == b"data":
                if fmt is None or len(fmt) < 16:
                    raise WaveformError("unreadable", "no fmt chunk before the audio data")
                tag, channels, rate, _br, align, bits = struct.unpack_from("<HHIIHH", fmt)
                if tag == 0xFFFE and len(fmt) >= 26:
                    tag = struct.unpack_from("<H", fmt, 24)[0]
                if not channels or not rate or not align:
                    raise WaveformError("unreadable", "inconsistent fmt chunk")
                available = min(n, size - pos - 8)
                return tag, channels, rate, bits, pos + 8, available // align
            pos += 8 + n + (n & 1)
        raise WaveformError("unreadable", "no audio data chunk")


def probe(path: str | Path) -> SourceInfo:
    path = Path(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        raise WaveformError("missing", str(path)) from None
    except OSError as e:
        raise WaveformError("unreadable", str(e)) from None
    if not path.is_file():
        raise WaveformError("unreadable", f"not a regular file: {path}")
    if st.st_size == 0:
        raise WaveformError("empty", str(path))
    fallback = None
    try:
        layout = _wav_layout(path)
    except WaveformError as e:
        layout, fallback = None, e
    except OSError as e:
        raise WaveformError("unreadable", str(e)) from None
    if layout is not None:
        tag, channels, rate, bits, offset, frames = layout
        if tag == 1 and bits == 16 and channels in (1, 2):
            if frames == 0:
                raise WaveformError("empty", str(path))
            return SourceInfo(path, "wav", "WAV", rate, channels, frames, offset, channels, rate)
        fallback = WaveformError("unsupported", f"WAV format tag {tag}, {bits}-bit, {channels} channels")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        if fallback is not None:
            raise fallback
        raise WaveformError("no_ffmpeg", path.suffix.lstrip(".").upper() or path.name)
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=sample_rate,channels:format=duration,format_name", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=10)
        j = json.loads(r.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise WaveformError("unreadable", str(e)) from None
    streams = j.get("streams") or []
    if r.returncode != 0 or not streams:
        raise WaveformError("unreadable", (r.stderr or "no audio stream").strip()[-300:])
    try:
        duration = float(j.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = None
    s = streams[0]
    name = path.suffix.lstrip(".").upper() or str(j.get("format", {}).get("format_name", "")).upper()
    frames = int(round(duration * FFMPEG_RATE)) if duration else None
    file_channels = int(s.get("channels") or 0)
    return SourceInfo(path, "ffmpeg", name, FFMPEG_RATE, 2 if file_channels >= 2 else 1, frames, 0, file_channels,
                      int(s.get("sample_rate") or 0))


def _mono(a: np.ndarray) -> tuple[np.ndarray, float]:
    """int16 frames (n × channels) → (float32 mono −1..1, the highest sample of any channel)."""
    if a.size == 0:
        return np.zeros(0, np.float32), 0.0
    top = max(int(a.max()), -int(a.min())) / 32768.0
    f = a.astype(np.float32)
    return (f.mean(axis=1) if a.shape[1] > 1 else f[:, 0]) * (1.0 / 32768.0), top


def read_chunks(info: SourceInfo, chunk_frames: int, stop: threading.Event | None = None):
    """Yields (float32 mono array −1..1 of at most chunk_frames samples, the highest absolute sample in the
    piece over all channels)."""
    if info.kind == "wav":
        frame_bytes = 2 * info.channels
        left = info.frames
        with open(info.path, "rb") as f:
            f.seek(info.data_offset)
            while left > 0:
                if stop is not None and stop.is_set():
                    raise WaveformError("cancelled")
                n = min(left, chunk_frames)
                data = f.read(n * frame_bytes)
                n = len(data) // frame_bytes
                if n == 0:
                    return   # the file got shorter while reading
                left -= n
                yield _mono(np.frombuffer(data, "<i2", n * info.channels).reshape(n, info.channels))
        return
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", str(info.path), "-map", "0:a:0",
           "-ac", str(info.channels), "-ar", str(FFMPEG_RATE), "-f", "s16le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err = bytearray()
    t = threading.Thread(target=lambda: err.extend(p.stderr.read()), daemon=True)
    t.start()
    got = 0
    try:
        frame_bytes = 2 * info.channels
        want = chunk_frames * frame_bytes
        while True:
            if stop is not None and stop.is_set():
                raise WaveformError("cancelled")
            data = p.stdout.read(want)
            if not data:
                break
            n = len(data) // frame_bytes
            got += n
            yield _mono(np.frombuffer(data, "<i2", n * info.channels).reshape(n, info.channels))
        code = p.wait()
        t.join(1)
        if code != 0 and got == 0:
            raise WaveformError("decode_failed", bytes(err).decode(errors="replace").strip()[-300:])
        if got == 0:
            raise WaveformError("empty", str(info.path))
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


# --- analysis --------------------------------------------------------------------------------------------
class BlockAnalyzer:
    """Turns a stream of mono samples into per-block (peak, rms, hue); keeps state between pieces."""

    def __init__(self, rate: int):
        self.rate = rate
        self.carry = np.zeros(BLOCK, np.float32)     # the previous block (first half of the spectrum window)
        self.rest = np.zeros(0, np.float32)          # samples that do not fill a block yet
        self.window = np.hanning(FFT).astype(np.float32)
        freqs = np.fft.rfftfreq(FFT, 1.0 / rate).astype(np.float32)
        self.freqs = np.where(freqs >= 20.0, freqs, 0.0).astype(np.float32)
        self.band = (freqs >= 20.0).astype(np.float32)
        self.scale = np.float32(1.0 / np.log(HIGH_HZ / LOW_HZ))

    def feed(self, x: np.ndarray, final: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        x = np.concatenate([self.rest, x]) if self.rest.size else x
        n = len(x) // BLOCK
        if final and len(x) % BLOCK:
            x = np.concatenate([x, np.zeros(BLOCK - len(x) % BLOCK, np.float32)])
            n += 1
        self.rest = x[n * BLOCK:].copy()
        if n == 0:
            e = np.zeros(0, np.uint16)
            return e, e, np.zeros(0, np.uint8)
        body = x[:n * BLOCK]
        blocks = body.reshape(n, BLOCK)
        peak = np.abs(blocks).max(axis=1)
        rms = np.sqrt(np.einsum("ij,ij->i", blocks, blocks) / BLOCK)
        buf = np.concatenate([self.carry, body])
        frames = np.lib.stride_tricks.sliding_window_view(buf, FFT)[::BLOCK][:n]
        spec = np.abs(np.fft.rfft(frames * self.window, axis=1)) ** 2
        power = spec @ self.band
        centroid = (spec @ self.freqs) / np.maximum(power, 1e-20)
        hue = np.clip(np.log(np.maximum(centroid, 1e-3) / LOW_HZ) * self.scale, 0.0, 1.0)
        self.carry = buf[-BLOCK:].copy()
        return (np.minimum(peak * 65535.0 + 0.5, 65535).astype(np.uint16),
                np.minimum(rms * 65535.0 + 0.5, 65535).astype(np.uint16),
                (hue * 255.0 + 0.5).astype(np.uint8))


def peak_dbfs(peak: float) -> float | None:
    """A sample peak (0..1) in dBFS, or None for digital silence."""
    return 20 * float(np.log10(peak)) if peak > 0 else None


def display_gain(top: float, fill: float = 0.85, floor_db: float = -30.0) -> float:
    """How much the drawing is enlarged so the highest peak `top` (0..1) fills `fill` of the height. A quiet but
    real recording fills the area like a loud one; below `floor_db` the gain stops growing, so a recording that is
    only faint noise stays small. Only the picture changes, never the sound."""
    return fill / max(top, 10 ** (floor_db / 20))


class Analysis:
    """Runs in a background thread; the UI reads `snapshot()` while it grows. Thread-safe."""

    def __init__(self, info: SourceInfo, use_cache: bool = True):
        self.info = info
        self.use_cache = use_cache
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        cap = (info.frames // BLOCK + 2) if info.frames else 4096
        self.peak = np.zeros(cap, np.uint16)
        self.rms = np.zeros(cap, np.uint16)
        self.hue = np.zeros(cap, np.uint8)
        self.blocks = 0                       # analysed so far
        self.total_blocks = cap - 1 if info.frames else None   # expected (exact once done)
        self.frames_read = 0
        self.true_peak = 0.0                  # highest absolute sample so far, any channel (0..1)
        self.top = 0                          # highest block peak so far (uint16 scale): the drawing is scaled to it
        self.done = False
        self.from_cache = False
        self.error: WaveformError | None = None
        self.thread: threading.Thread | None = None
        try:
            self.stat = os.stat(info.path)
        except OSError:
            self.stat = None

    @property
    def block_seconds(self) -> float:
        return BLOCK / self.info.rate

    @property
    def duration(self) -> float | None:
        if self.done and not self.error:
            return self.frames_read / self.info.rate
        return self.info.duration

    def progress(self) -> float:
        if self.done:
            return 1.0
        if not self.total_blocks:
            return 0.0
        return min(0.99, self.blocks / self.total_blocks)

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, daemon=True, name="waveform")
        self.thread.start()

    def cancel(self) -> None:
        self.stop_event.set()

    def snapshot(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
        with self.lock:
            return self.peak, self.rms, self.hue, self.blocks

    def _append(self, p: np.ndarray, r: np.ndarray, h: np.ndarray) -> None:
        n = len(p)
        with self.lock:
            need = self.blocks + n
            if need > len(self.peak):
                cap = max(need, len(self.peak) * 2)
                self.peak = np.concatenate([self.peak, np.zeros(cap - len(self.peak), np.uint16)])
                self.rms = np.concatenate([self.rms, np.zeros(cap - len(self.rms), np.uint16)])
                self.hue = np.concatenate([self.hue, np.zeros(cap - len(self.hue), np.uint8)])
            # write into the arrays (the UI only reads up to `blocks`, which grows after the write)
            self.peak[self.blocks:need] = p
            self.rms[self.blocks:need] = r
            self.hue[self.blocks:need] = h
            if n:
                self.top = max(self.top, int(p.max()))
            self.blocks = need

    def run(self) -> None:
        try:
            if self.use_cache and self._load_cache():
                return
            analyzer = BlockAnalyzer(self.info.rate)
            for x, top in read_chunks(self.info, CHUNK_BLOCKS * BLOCK, self.stop_event):
                self.frames_read += len(x)
                self.true_peak = max(self.true_peak, top)
                self._append(*analyzer.feed(x))
            if self.frames_read == 0:
                raise WaveformError("empty", str(self.info.path))
            self._append(*analyzer.feed(np.zeros(0, np.float32), final=True))
            with self.lock:
                self.total_blocks = self.blocks
            if self.use_cache:
                self._save_cache()
        except WaveformError as e:
            self.error = e
        except FileNotFoundError as e:
            self.error = WaveformError("missing", str(e))
        except (OSError, ValueError, MemoryError) as e:
            self.error = WaveformError("unreadable", f"{type(e).__name__}: {e}")
        finally:
            self.done = True

    # --- cache -------------------------------------------------------------------------------------------
    def _cache_file(self) -> Path:
        key = hashlib.sha1(str(Path(self.info.path).resolve()).encode()).hexdigest()
        return waveform_cache_dir() / f"{key}.npz"

    def _meta(self) -> dict:
        return {"version": VERSION, "block": BLOCK, "rate": self.info.rate, "path": str(Path(self.info.path).resolve()),
                "size": self.stat.st_size if self.stat else -1, "mtime_ns": self.stat.st_mtime_ns if self.stat else -1}

    def _load_cache(self) -> bool:
        f = self._cache_file()
        if self.stat is None or not f.is_file():
            return False
        try:
            with np.load(f, allow_pickle=False) as z:
                meta = json.loads(bytes(z["meta"]).decode())
                if meta != {**self._meta(), "frames": meta.get("frames"), "true_peak": meta.get("true_peak")}:
                    return False
                peak, rms, hue = z["peak"], z["rms"], z["hue"]
            if not (len(peak) == len(rms) == len(hue)) or peak.dtype != np.uint16 or hue.dtype != np.uint8:
                return False
        except (OSError, ValueError, KeyError, EOFError):
            return False
        with self.lock:
            self.peak, self.rms, self.hue = peak, rms, hue
            self.blocks = self.total_blocks = len(peak)
            self.frames_read = int(meta.get("frames") or len(peak) * BLOCK)
            self.true_peak = float(meta.get("true_peak") or 0.0)
            self.top = int(peak.max()) if len(peak) else 0
        self.from_cache = True
        try:
            os.utime(f)   # recently used: pruned last
        except OSError:
            pass
        return True

    def _save_cache(self) -> None:
        try:
            now = os.stat(self.info.path)
        except OSError:
            return
        if self.stat is None or (now.st_size, now.st_mtime_ns) != (self.stat.st_size, self.stat.st_mtime_ns):
            return   # the file changed while it was read: do not keep a stale result
        f = self._cache_file()
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            meta = json.dumps({**self._meta(), "frames": self.frames_read, "true_peak": self.true_peak}).encode()
            tmp = f.with_name(f".{f.stem}.{os.getpid()}.tmp.npz")
            n = self.blocks
            np.savez(tmp, meta=np.frombuffer(meta, np.uint8), peak=self.peak[:n], rms=self.rms[:n],
                     hue=self.hue[:n])
            os.replace(tmp, f)
            prune_cache()
        except OSError:
            pass


def prune_cache(limit: int = CACHE_LIMIT, folder: Path | None = None) -> int:
    """Deletes the least recently used cache files until the folder holds at most `limit` bytes. Returns the
    number of files deleted."""
    folder = folder or waveform_cache_dir()
    try:
        files = [(e.stat().st_mtime, e.stat().st_size, Path(e.path)) for e in os.scandir(folder)
                 if e.is_file() and e.name.endswith(".npz")]
    except OSError:
        return 0
    total = sum(s for _, s, _ in files)
    deleted = 0
    for _, size, p in sorted(files):
        if total <= limit:
            break
        try:
            p.unlink()
            total -= size
            deleted += 1
        except OSError:
            pass
    return deleted


# --- display ---------------------------------------------------------------------------------------------
def columns(peak: np.ndarray, rms: np.ndarray, hue: np.ndarray, ready: int, total: int, start: float,
            per_column: float, count: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Reduces blocks to `count` screen columns, the first starting at block `start`, each `per_column` blocks
    wide (may be below 1 when zoomed in). Returns (peak 0..1, rms 0..1, hue 0..1, valid) per column; columns
    past the analysed part (`ready`) or past the end (`total`) are not valid."""
    edges = start + np.arange(count + 1) * per_column
    lo = np.floor(edges[:-1]).astype(np.int64)
    hi = np.maximum(lo + 1, np.floor(edges[1:]).astype(np.int64))
    valid = (lo >= 0) & (lo < min(ready, total))
    out_p = np.zeros(count, np.float32)
    out_r = np.zeros(count, np.float32)
    out_h = np.zeros(count, np.float32)
    if not valid.any():
        return out_p, out_r, out_h, valid
    idx = np.flatnonzero(valid)
    a, b = lo[idx], np.minimum(hi[idx], ready)
    end = int(b[-1])
    p = peak[:end].astype(np.float32)
    r2 = rms[:end].astype(np.float32) ** 2
    h = hue[:end].astype(np.float32)
    mp = np.maximum.reduceat(p, a)
    sr = np.add.reduceat(r2, a)
    # colour: weighted by amplitude (by energy the bass would colour everything purple once zoomed out); +1 so
    # silent blocks still count a little
    wgt = rms[:end].astype(np.float32) + 1.0
    sh = np.add.reduceat(h * wgt, a)
    sw = np.add.reduceat(wgt, a)
    # reduceat sums a[i]..a[i+1]; the last one runs to `end`. Where columns overlap (zoomed in) a == next a, and
    # reduceat returns the single element, which is what we want.
    n = np.diff(np.append(a, end)).astype(np.float32)
    n = np.where(n > 0, n, 1.0)
    out_p[idx] = mp / 65535.0
    out_r[idx] = np.sqrt(sr / n) / 65535.0
    out_h[idx] = sh / sw / 255.0
    return out_p, out_r, out_h, valid
