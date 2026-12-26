"""Helpers for the waveform player tests: a WAV with short tone bursts at known times, a capture of the virtual
output with a sample-accurate clock, and a driver for ``python -m lyresbird.player``."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import numpy as np

from .helpers import SINK

ROOT = Path(__file__).resolve().parent.parent.parent
RATE = 48_000


def burst_wav(path: Path, seconds: float, bursts: list[float], freq: float = 1000.0, burst_len: float = 0.05,
              channels: int = 2) -> Path:
    n = int(seconds * RATE)
    x = np.zeros(n, np.float32)
    for b in bursts:
        i = int(b * RATE)
        m = int(burst_len * RATE)
        x[i:i + m] = 0.5 * np.sin(2 * np.pi * freq * np.arange(m) / RATE)
    pcm = (x * 32767).astype("<i2")
    if channels == 2:
        pcm = np.repeat(pcm, 2)
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return path


class Capture:
    """Records the virtual output's monitor (mono). time_of(i): monotonic time sample i was in the output."""

    def __init__(self, sink: str = SINK):
        self.p = subprocess.Popen(["pw-record", "--raw", "--format", "s16", "--rate", str(RATE), "--channels", "1",
                                   "--target", sink, "-P", "{ stream.capture.sink = true node.name = lyresbird-test-capture }",
                                   "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.chunks: list[bytes] = []
        self.total = 0
        self.offset = None   # min over chunks of (arrival − end sample / RATE): the least delayed clock
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        fd = self.p.stdout.fileno()
        while True:
            c = os.read(fd, 4096)
            if not c:
                break
            now = time.monotonic()
            self.chunks.append(c)
            self.total += len(c) // 2
            o = now - self.total / RATE
            self.offset = o if self.offset is None else min(self.offset, o)

    def stop(self) -> np.ndarray:
        self.p.terminate()
        self.p.wait(3)
        return np.frombuffer(b"".join(self.chunks)[: self.total * 2], "<i2").astype(np.float32) / 32768

    def onsets(self, x: np.ndarray, threshold: float = 0.1, gap: float = 0.2) -> list[float]:
        """Monotonic times at which bursts start."""
        idx = np.flatnonzero(np.abs(x) > threshold)
        out = []
        last = -10 ** 9
        for i in idx:
            if i - last > gap * RATE:
                out.append(self.offset + i / RATE)
            last = i
        return out


class Player:
    def __init__(self, env: dict | None = None):
        e = dict(os.environ if env is None else env)
        e["LYRESBIRD_PLAYBACK_TARGET"] = SINK
        self.p = subprocess.Popen([sys.executable, "-m", "lyresbird.player"], cwd=ROOT, env=e, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.events: list[tuple[float, dict]] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                self.events.append((time.monotonic(), json.loads(line)))
            except ValueError:
                pass

    def send(self, **j):
        self.p.stdin.write(json.dumps(j) + "\n")
        self.p.stdin.flush()

    def wait(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for t, e in list(self.events):
                if pred(e):
                    return t, e
            time.sleep(0.01)
        raise AssertionError(f"player event not seen; last: {self.events[-3:]}")

    def reported_at(self, when: float) -> float | None:
        """The position the player reported for monotonic time `when` (interpolated between state events)."""
        pts = [(t, e["pos"]) for t, e in self.events if e.get("event") == "state" and e.get("playing")]
        before = [p for p in pts if p[0] <= when]
        after = [p for p in pts if p[0] > when]
        if not before or not after:
            return None
        (t0, p0), (t1, p1) = before[-1], after[0]
        return p0 + (p1 - p0) * (when - t0) / max(t1 - t0, 1e-6)

    def close(self):
        if self.p.poll() is None:
            try:
                self.send(cmd="quit")
                self.p.stdin.close()
            except (BrokenPipeError, ValueError):
                pass
            try:
                self.p.wait(3)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


def _music_block(seconds: float, seed: int, rate: int = RATE) -> np.ndarray:
    """A few seconds of synthetic 'music' in one of five section styles (seed % 5): a soft low intro, a verse
    with a voice-like sound, a bright chorus with cymbals, a bass-only break that ends in silence, and a hi-hat
    and bell part. Stereo float32."""
    rng = np.random.default_rng(seed)
    style = seed % 5
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = np.zeros(n, np.float32)
    root = [55.0, 65.4, 49.0, 73.4][(seed // 5) % 4]

    def hits(every, length, make, offset=0.0):
        k = 0
        while (k * every + offset) < seconds:
            i = int((k * every + offset) * rate)
            m = min(n - i, int(length * rate))
            if m > 0:
                x[i:i + m] += make(np.arange(m) / rate).astype(np.float32)
            k += 1

    kick = lambda tt: 0.9 * np.exp(-tt * 9) * np.sin(2 * np.pi * (50 + 90 * np.exp(-tt * 30)) * tt)
    snare = lambda tt: 0.35 * np.exp(-tt * 22) * rng.standard_normal(len(tt))
    hat = lambda tt: 0.16 * np.exp(-tt * 60) * np.diff(rng.standard_normal(len(tt) + 1))
    cymbal = lambda tt: 0.22 * np.exp(-tt * 4) * np.diff(np.diff(rng.standard_normal(len(tt) + 2)))
    bell = lambda tt: 0.2 * np.exp(-tt * 6) * (np.sin(2 * np.pi * 4200 * tt) + 0.6 * np.sin(2 * np.pi * 6100 * tt))
    bass = 0.35 * np.sin(2 * np.pi * root * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 2 * t) ** 2)
    if style == 0:     # intro: soft low pad
        x += sum(0.16 * np.sin(2 * np.pi * root * 2 * r * t) for r in (1, 1.26, 1.5)) * np.minimum(t / 3, 1)
        x += 0.5 * bass
    elif style == 1:   # verse: kick, bass and a voice-like tone (harmonics shaped by formants)
        hits(0.5, 0.35, kick)
        x += bass
        f0 = 180 + 40 * np.floor(t * 1.5 % 3)
        voice = np.zeros(n)
        for h in range(1, 20):
            f = h * f0
            w = sum(np.exp(-((f - fm) / bw) ** 2) for fm, bw in ((700, 200), (1200, 250), (2600, 400)))
            voice += w * np.sin(2 * np.pi * np.cumsum(f) / rate)
        x += (0.12 * voice * (0.5 + 0.5 * np.sin(2 * np.pi * 0.7 * t) ** 2)).astype(np.float32)
    elif style == 2:   # chorus: everything, bright lead and cymbals
        hits(0.5, 0.35, kick)
        hits(1.0, 0.3, snare, 0.5)
        hits(0.25, 0.06, hat)
        hits(2.0, 1.5, cymbal)
        x += bass
        lead_f = root * 16 * (1 + 0.25 * (np.floor(t * 4) % 4))
        x += 0.16 * np.sin(2 * np.pi * np.cumsum(lead_f) / rate + 2 * np.sin(2 * np.pi * lead_f * 2 * t))
    elif style == 3:   # break: bass and kick only, then silence
        hits(1.0, 0.35, kick)
        x += 0.8 * bass
        x[int(n * 0.6):] = 0.0
    else:              # bright: hi-hats, shaker and bells over a quiet bass
        hits(0.125, 0.05, hat)
        hits(1.0, 0.8, bell, 0.25)
        x += 0.25 * bass
    x = np.tanh(x * 0.9).astype(np.float32) * 0.85
    return np.stack([x, np.roll(x, 40)], axis=1)


def music_wav(path: Path, seconds: float, block: float = 12.0, seed: int = 0, gain: float = 1.0) -> Path:
    """Writes `seconds` of synthetic music as 16-bit stereo 48 kHz WAV, block by block (constant memory).
    gain: 0.05 gives a quiet recording (about −26 dBFS peak), 2.5 a loud one that touches full scale."""
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        done, k = 0.0, 0
        while done < seconds - 1e-9:
            d = min(block, seconds - done)
            x = _music_block(d, seed + k) * gain
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
            done += d
            k += 1
    return path


# --- position from pitch: a chirp whose frequency says where in the file it is --------------------------------
CHIRP_F0, CHIRP_K = 300.0, 100.0   # Hz at 0 s, Hz per second


def chirp_wav(path: Path, seconds: float, amp: float = 0.4) -> Path:
    import wave
    t = np.arange(int(seconds * RATE)) / RATE
    x = amp * np.sin(2 * np.pi * (CHIRP_F0 * t + CHIRP_K * t * t / 2))
    pcm = np.repeat((x * 32767).astype("<i2"), 2)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return path


def chirp_positions(x: np.ndarray, hop: float = 0.01, win: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """(sample index of each window centre, file position heard there or NaN for silence)."""
    w = np.hanning(win)
    starts = np.arange(0, len(x) - win, int(hop * RATE))
    centres = starts + win // 2
    pos = np.full(len(starts), np.nan)
    pad = 32768
    freqs = np.fft.rfftfreq(pad, 1 / RATE)
    for k, s in enumerate(starts):
        seg = x[s:s + win]
        if np.sqrt(np.mean(seg ** 2)) < 0.05:
            continue
        spec = np.abs(np.fft.rfft(seg * w, pad))
        i = int(np.argmax(spec[1:-1])) + 1
        a, b, c = np.log(spec[i - 1:i + 2] + 1e-12)
        f = freqs[i] + (a - c) / (2 * (a - 2 * b + c)) * (freqs[1] - freqs[0])
        pos[k] = (f - CHIRP_F0) / CHIRP_K
    return centres, pos


def heard_start(times: np.ndarray, pos: np.ndarray, after: float, before: float, near: float,
                tolerance: float = 0.6) -> tuple[float, float] | None:
    """For a jump to about `near` made at `after`: (time the new audio was first heard, the file position it
    started from). The start position is the intercept of position − elapsed over the steady part."""
    sel = np.flatnonzero((times >= after) & (times < before) & ~np.isnan(pos) & (np.abs(pos - near) < tolerance))
    if len(sel) < 10:
        return None
    t_first = times[sel[0]]
    steady = sel[(times[sel] > t_first + 0.06) & (times[sel] < before - 0.03)]
    if len(steady) < 5:
        return None
    return float(t_first), float(np.median(pos[steady] - (times[steady] - t_first)))
