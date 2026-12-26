"""Measures a recording with CONSTANT memory: tone levels, levels over time, silent parts.

The file is read in 1 s blocks; no array grows with the file length (the largest array is one block:
48000 × 2 samples). All results are collected in one pass. Needs numpy (dev dependency).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from lyresbird.wav import pcm_layout

SILENCE_DBFS = -70.0
SILENCE_MIN_SECONDS = 0.2
SLICE_SECONDS = 0.01            # silence resolution
MAX_SILENT_PARTS = 200
MAX_WINDOWS = 2000              # the timeline keeps at most this many windows


def _db(x: float) -> float:
    return float(20 * np.log10(max(x, 1e-10)))


def measure(path: Path, freqs=(440.0, 1000.0), window_seconds: float = 0.5,
            ranges: dict[str, tuple[float, float]] | None = None) -> dict:
    """One-pass measurement.

    Returns: seconds, tone levels (whole file and the requested [start, end) ranges, dBFS), a window timeline
    (rms + tones), silent parts, peak. Tone level: single-frequency DFT amplitude, a full-scale sine = 0 dBFS.
    Phase continuity between blocks is kept by the global sample index, so the result equals one DFT over the file.
    """
    info, offset = pcm_layout(path)
    rate, ch = info.sample_rate, info.channels
    ranges = dict(ranges or {})
    ranges["all"] = (0.0, float("inf"))
    sums = {(a, f): 0j for a in ranges for f in freqs}
    counts = {a: 0 for a in ranges}
    window = int(rate * window_seconds)
    slice_ = int(rate * SLICE_SECONDS)
    block = rate - rate % window if window <= rate else window   # aligned to window and slice boundaries
    timeline, silent, peak = [], [], 0.0
    silent_start = None
    threshold = 10 ** (SILENCE_DBFS / 20)
    with open(path, "rb") as f:
        f.seek(offset)
        n0 = 0
        while n0 < info.frames:
            k = min(block, info.frames - n0)
            x = np.frombuffer(f.read(k * ch * 2), dtype="<i2").reshape(-1, ch).astype(np.float32) / 32768
            m = x.mean(axis=1)
            n = np.arange(n0, n0 + k)
            t = n / rate
            for a, (start, end) in ranges.items():
                sel = (t >= start) & (t < end)
                if not sel.any():
                    continue
                counts[a] += int(sel.sum())
                for fr in freqs:
                    sums[(a, fr)] += complex(np.dot(m[sel], np.exp(-2j * np.pi * fr * n[sel] / rate)))
            peak = max(peak, float(np.abs(x).max()))
            for i in range(0, k - window + 1, window):
                if len(timeline) >= MAX_WINDOWS:
                    break
                p = m[i:i + window]
                ni = n[i:i + window]
                timeline.append({"t": round((n0 + i) / rate, 2),
                                 "rms_dbfs": round(_db(float(np.sqrt((x[i:i + window] ** 2).mean()))), 1),
                                 **{f"{fr:g}": round(_db(abs(np.dot(p, np.exp(-2j * np.pi * fr * ni / rate)))
                                                         * 2 / len(p)), 1) for fr in freqs}})
            for j in range(0, k - slice_ + 1, slice_):
                quiet = float(np.abs(x[j:j + slice_]).max()) < threshold
                b = (n0 + j) // slice_
                if quiet and silent_start is None:
                    silent_start = b
                elif not quiet and silent_start is not None:
                    if (b - silent_start) * SLICE_SECONDS >= SILENCE_MIN_SECONDS and len(silent) < MAX_SILENT_PARTS:
                        silent.append((round(silent_start * SLICE_SECONDS, 2),
                                       round((b - silent_start) * SLICE_SECONDS, 2)))
                    silent_start = None
            n0 += k
    if silent_start is not None:
        b = info.frames // slice_
        if (b - silent_start) * SLICE_SECONDS >= SILENCE_MIN_SECONDS and len(silent) < MAX_SILENT_PARTS:
            silent.append((round(silent_start * SLICE_SECONDS, 2), round((b - silent_start) * SLICE_SECONDS, 2)))
    levels = {a: {f"{fr:g}Hz_dbfs": (round(_db(abs(sums[(a, fr)]) * 2 / counts[a]), 1) if counts[a] else None)
                  for fr in freqs} for a in ranges}
    return {"seconds": round(info.frames / rate, 3), "frames": info.frames, "rate": rate, "channels": ch,
            "peak_dbfs": round(_db(peak), 1), "levels": levels, "timeline": timeline, "silent_parts": silent}


def amplitudes(path: Path, freq: float, start: float, end: float, window_seconds: float = 0.01) -> np.ndarray:
    """Single-frequency amplitudes of 10 ms windows in [start, end) (linear, full scale = 1). Windows outside the
    file are 0. The array is bounded by the range length (callers ask for short ranges)."""
    info, offset = pcm_layout(path)
    rate, ch = info.sample_rate, info.channels
    p = int(rate * window_seconds)
    count = max(0, int((end - start) / window_seconds))
    result = np.zeros(count, dtype=np.float32)
    with open(path, "rb") as f:
        for i in range(count):
            n0 = int(round((start + i * window_seconds) * rate))
            if n0 < 0 or n0 + p > info.frames:
                continue
            f.seek(offset + n0 * ch * 2)
            x = np.frombuffer(f.read(p * ch * 2), dtype="<i2").reshape(-1, ch).astype(np.float32).mean(axis=1) / 32768
            n = np.arange(n0, n0 + p)
            result[i] = abs(np.dot(x, np.exp(-2j * np.pi * freq * n / rate))) * 2 / p
    return result


def tone_db(path, freq: float, start: float, end: float, peak: bool = False) -> float:
    """Median (peak=True: maximum) of the 10 ms window amplitudes, dBFS. Not affected by phase jumps."""
    g = amplitudes(Path(path), freq, start, end)
    if not len(g):
        return -200.0
    v = float(g.max() if peak else np.median(g))
    return float(round(20 * np.log10(v), 1)) if v > 1e-10 else -200.0


def absent_db(path, freq: float, window_seconds: float = 0.25) -> float:
    """The loudest a tone is anywhere in the file: maximum over Hann windows (half overlapping), dBFS.

    For a tone that must be absent while another tone is present. A single rectangular DFT over the whole file
    sees the present tone's leakage and the clicks where it starts and stops: a file with no trace of the absent
    tone measured −79 … −91 dBFS (660 Hz present, 990 Hz absent, 6 s). Here such a file stays near −60 dBFS,
    while 10 ms of the absent tone at −10 dBFS shows about −32 dBFS and the whole file at −50 dBFS about −49."""
    info, offset = pcm_layout(Path(path))
    rate, ch = info.sample_rate, info.channels
    L = int(rate * window_seconds)
    hann = np.hanning(L)
    basis = np.exp(-2j * np.pi * freq * np.arange(L) / rate) * hann
    scale = hann.sum() / 2
    best = 0.0
    with open(path, "rb") as f:
        for n0 in range(0, info.frames - L + 1, L // 2):
            f.seek(offset + n0 * ch * 2)
            x = np.frombuffer(f.read(L * ch * 2), dtype="<i2").reshape(-1, ch).astype(np.float64).mean(axis=1) / 32768
            best = max(best, abs(np.dot(x, basis)) / scale)
    return float(round(20 * np.log10(best), 1)) if best > 1e-10 else -200.0


PRESENT = 10 ** (-30 / 20)


def missing_time(followed: dict, reference: dict, freq: float, a_abs: float, b_abs: float) -> dict:
    """In [a_abs, b_abs] (monotonic): time where the reference has the tone and the followed recording does not.
    The two recordings are aligned by their t0_monotonic."""
    gr = amplitudes(Path(reference["path"]), freq, a_abs - reference["t0_monotonic"], b_abs - reference["t0_monotonic"])
    gf = amplitudes(Path(followed["path"]), freq, a_abs - followed["t0_monotonic"], b_abs - followed["t0_monotonic"])
    n = min(len(gr), len(gf))
    present = gr[:n] >= PRESENT
    missing = present & (gf[:n] < PRESENT)
    return {"missing_seconds": round(float(missing.sum()) * 0.01, 2),
            "reference_tone_seconds": round(float(present.sum()) * 0.01, 2)}
