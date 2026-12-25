"""Converts a recording to WAV / MP3 / FLAC (with the installed ffmpeg), verifies it and puts it in place.

  python -m lyresbird.convert --source S.wav --target S.mp3 --format mp3 [--source-action trash|delete|keep]
                              [--old O.mp3] [--events]

Safety rules:
- The new file is first written as a **temporary** file: a nameless file in the recordings folder (Linux
  O_TMPFILE). It has no name and is not visible in the folder; if the process or ffmpeg dies the kernel deletes it,
  so no partial file is left behind. If the file system does not support O_TMPFILE a hidden temporary name is used
  (`.<name>.<format>.part-<pid>`); it is deleted on errors and signals, and a file left by a dead process is cleaned
  up by the next conversion.
- Verification: the new file is decoded from start to end (readability) and its sample count is compared with the
  source (length). For a lossless target (FLAC, WAV) the sha256 of the decoded samples must be identical to the
  source's.
- Once verified, the file is linked to its name without overwriting any existing file (`link`; if the name is
  taken, `_2`, `_3` …).
- Only then is the source disposed of: `delete` (only lossless and identical), `trash` (move to Trash), `keep`.
  If verification fails the source stays in place.
- `--events`: JSON lines on stdout ({"progress": 0..1}, {"stage": "..."}, finally {"ok": ...} or {"error": code,
  "message": ..., "detail": ...}); if stdin closes (the UI died) the work is abandoned before the file is linked and
  the source is left untouched.
"""
from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from .i18n import tr

FORMATS = ("wav", "mp3", "flac")
LOSSLESS = ("wav", "flac")
MP3_BITRATE = "192k"
# for MP3 the decoded length may differ this much from the source (encoder delay is corrected by the LAME header)
MP3_LENGTH_TOLERANCE = 0.1
CODEC = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", MP3_BITRATE, "-f", "mp3"],
    "flac": ["-c:a", "flac", "-compression_level", "5", "-f", "flac"],
    "wav": ["-c:a", "pcm_s16le", "-f", "wav"],
}
TRASH_ROOT = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "Trash"


class ConversionError(RuntimeError):
    """`code` is the i18n key suffix (convert.<code>); str() is the translated message."""

    def __init__(self, code: str, detail: str = "", **values):
        super().__init__(tr(f"convert.{code}", **values))
        self.code = code
        self.detail = detail


class Cancelled(Exception):
    pass


def _child_setup() -> None:
    """The child (ffmpeg) gets SIGKILL when its parent dies, and runs at low priority."""
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    except OSError:
        pass
    try:
        os.nice(10)
    except OSError:
        pass


def probe(path: str) -> dict:
    """ffprobe: codec, sample rate, channel count and container duration of the first audio stream."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=codec_name,sample_rate,channels,sample_fmt:format=duration,format_name",
                        "-of", "json", path], capture_output=True, text=True, timeout=30,
                       pass_fds=_fds(path))
    if r.returncode != 0:
        raise ConversionError("unreadable", r.stderr.strip()[-300:])
    j = json.loads(r.stdout or "{}")
    stream = (j.get("streams") or [{}])[0]
    if not stream:
        raise ConversionError("no_audio")
    return {"codec": stream.get("codec_name"), "rate": int(stream.get("sample_rate") or 0),
            "channels": int(stream.get("channels") or 0), "sample_fmt": stream.get("sample_fmt"),
            "duration": float((j.get("format") or {}).get("duration") or 0),
            "container": (j.get("format") or {}).get("format_name")}


def _fds(path: str) -> tuple:
    if path.startswith("/proc/self/fd/"):
        return (int(path.rsplit("/", 1)[1]),)
    return ()


def pcm_digest(path: str, rate: int, channels: int, cancel: threading.Event | None = None) -> tuple[int, str]:
    """Decodes the file to s16le PCM from start to end: (frame count, sha256). Decoding error → ConversionError.
    Constant memory: the output is read in 1 MB chunks."""
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-i", path,
                          "-map", "0:a:0", "-ar", str(rate), "-ac", str(channels), "-f", "s16le", "-c:a", "pcm_s16le",
                          "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=_fds(path),
                         preexec_fn=_child_setup)
    h = hashlib.sha256()
    n = 0
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            chunk = p.stdout.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            n += len(chunk)
        err = p.stderr.read().decode(errors="replace").strip()
        code = p.wait()
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    if code != 0 or err:
        raise ConversionError("decode_failed", f"ffmpeg exit {code}: {err[-300:]}")
    return n // (2 * channels), h.hexdigest()


def in_trash(path: Path) -> bool:
    try:
        return path.resolve().parent == (TRASH_ROOT / "files").resolve()
    except OSError:
        return False


def delete_permanently(path: Path) -> None:
    """Deletes the file; if it is in the Trash, its .trashinfo entry too."""
    os.unlink(path)
    if in_trash(path):
        try:
            (TRASH_ROOT / "info" / (path.name + ".trashinfo")).unlink()
        except OSError:
            pass


def move_to_trash(path: Path) -> Path:
    from .names import move_to_trash as _t   # QFile.moveToTrash (QtCore; no QApplication needed)
    return _t(path)


def _clean_stale_parts(folder: Path) -> list[str]:
    """Fallback path: deletes `.*.part-<pid>` files left by a dead process."""
    removed = []
    for f in folder.glob(".*.part-*"):
        try:
            pid = int(f.name.rsplit("-", 1)[1])
        except ValueError:
            continue
        try:
            os.kill(pid, 0)
            continue          # the process is alive: its own work
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        try:
            f.unlink()
            removed.append(f.name)
        except OSError:
            pass
    return removed


class TempFile:
    """A temporary file in the recordings folder: nameless (O_TMPFILE) if possible, otherwise a hidden name."""

    def __init__(self, folder: Path, hint: str):
        self.folder = folder
        self.name: Path | None = None
        try:
            self.fd = os.open(folder, os.O_TMPFILE | os.O_RDWR, 0o666)
            self.method = "O_TMPFILE"
        except OSError as e:
            if e.errno not in (errno.EOPNOTSUPP, errno.EISDIR, errno.EINVAL, errno.ENOENT):
                raise
            _clean_stale_parts(folder)
            self.name = folder / f".{hint}.part-{os.getpid()}"
            self.fd = os.open(self.name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o666)
            self.method = "hidden_name"

    @property
    def path(self) -> str:
        """The path ffmpeg / ffprobe open (the fd is passed to the child)."""
        return f"/proc/self/fd/{self.fd}" if self.name is None else str(self.name)

    def link(self, target: Path) -> Path:
        """Links without overwriting an existing file; if the name is taken tries _2, _3 …"""
        os.fsync(self.fd)
        candidate, n = target, 2
        while True:
            try:
                if self.name is None:
                    os.link(f"/proc/self/fd/{self.fd}", candidate, follow_symlinks=True)
                else:
                    os.link(self.name, candidate)
                break
            except FileExistsError:
                candidate, n = target.with_name(f"{target.stem}_{n}{target.suffix}"), n + 1
                if n > 999:
                    raise
        if self.name is not None:
            os.unlink(self.name)
            self.name = None
        try:
            dfd = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(dfd)
            os.close(dfd)
        except OSError:
            pass
        return candidate

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass
        if self.name is not None:
            try:
                os.unlink(self.name)
            except OSError:
                pass
            self.name = None


def convert(source: Path, target: Path, fmt: str, source_action: str = "keep", old: Path | None = None,
            report=lambda j: None, cancel: threading.Event | None = None) -> dict:
    """See the module description. Returns a result dict on success; raises on error/cancel (source untouched)."""
    cancel = cancel or threading.Event()
    if fmt not in FORMATS:
        raise ConversionError("unknown_format", format=fmt)
    if source_action == "delete" and fmt not in LOSSLESS:
        raise ConversionError("lossy_delete")
    t0 = time.monotonic()
    s = probe(str(source))
    if not s["rate"] or not s["channels"]:
        raise ConversionError("source_format")
    duration = s["duration"] or 0.0
    temp = TempFile(target.parent, f"{target.stem}.{fmt}")
    ffmpeg = None
    try:
        report({"stage": "converting", "temp": temp.method})
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(source), "-map", "0:a:0",
               "-map_metadata", "-1", *CODEC[fmt], "-progress", "pipe:1", "-nostats", temp.path]
        ffmpeg = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  pass_fds=(temp.fd,), preexec_fn=_child_setup)
        err_lines: list[str] = []
        threading.Thread(target=lambda: err_lines.extend(ffmpeg.stderr), daemon=True).start()
        last = 0.0
        for line in ffmpeg.stdout:
            if cancel.is_set():
                raise Cancelled()
            if line.startswith("out_time_us=") and duration > 0:
                try:
                    ratio = min(1.0, int(line.split("=", 1)[1]) / 1e6 / duration)
                except ValueError:
                    continue
                if ratio - last >= 0.01:
                    last = ratio
                    report({"progress": round(ratio * 0.8, 3)})   # 80 % conversion, 20 % verification
        code = ffmpeg.wait()
        if cancel.is_set():
            raise Cancelled()
        if code != 0:
            why = f"ffmpeg killed by signal {-code}" if code < 0 else f"ffmpeg exit {code}"
            raise ConversionError("failed", f"{why}: {''.join(err_lines)[-300:]}")
        t_encode = time.monotonic() - t0

        # verification
        report({"stage": "verifying", "progress": 0.8})
        n = probe(temp.path)
        if n["codec"] != {"mp3": "mp3", "flac": "flac", "wav": "pcm_s16le"}[fmt]:
            raise ConversionError("wrong_codec", str(n))
        if n["rate"] != s["rate"] or n["channels"] != s["channels"]:
            raise ConversionError("rate_mismatch", f"{s} → {n}")
        s_frames, s_digest = pcm_digest(str(source), s["rate"], s["channels"], cancel)
        report({"progress": 0.9})
        n_frames, n_digest = pcm_digest(temp.path, s["rate"], s["channels"], cancel)
        s_sec, n_sec = s_frames / s["rate"], n_frames / s["rate"]
        if fmt in LOSSLESS:
            if n_frames != s_frames or n_digest != s_digest:
                raise ConversionError("samples_mismatch",
                                      f"frames {s_frames} → {n_frames}; digest {s_digest[:12]} → {n_digest[:12]}")
        elif abs(n_sec - s_sec) > MP3_LENGTH_TOLERANCE or (n["duration"] and
                                                             abs(n["duration"] - s_sec) > MP3_LENGTH_TOLERANCE):
            raise ConversionError("length_mismatch",
                                  f"original {s_sec:.3f} s, new {n_sec:.3f} s (container {n['duration']:.3f} s)")
        if cancel.is_set():
            raise Cancelled()

        # put in place (without overwriting), only then dispose of the source
        new = temp.link(target)
        source_state = "kept"
        if source_action == "delete":
            delete_permanently(source)
            source_state = "deleted"
        elif source_action == "trash":
            if in_trash(source):
                source_state = f"trash:{source}"
            else:
                source_state = f"trash:{move_to_trash(source)}"
        old_state = None
        if old is not None and old.exists() and old != new:
            old_state = f"trash:{move_to_trash(old)}"
        return {"ok": True, "path": str(new), "format": fmt, "size": new.stat().st_size,
                "source": source_state, "old": old_state, "seconds": round(n_sec, 3), "source_seconds": round(s_sec, 3),
                "container_seconds": round(n["duration"], 3), "identical": n_digest == s_digest, "temp": temp.method,
                "encode_seconds": round(t_encode, 2), "total_seconds": round(time.monotonic() - t0, 2)}
    finally:
        if ffmpeg is not None and ffmpeg.poll() is None:
            ffmpeg.kill()
            ffmpeg.wait()
        temp.close()


def main() -> int:
    ap = argparse.ArgumentParser(prog="lyresbird.convert", description="Converts a recording to WAV/MP3/FLAC.")
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--target", type=Path, required=True, help="wanted path (if taken, _2, _3 … is added)")
    ap.add_argument("--format", choices=FORMATS, required=True)
    ap.add_argument("--source-action", choices=("trash", "delete", "keep"), default="keep")
    ap.add_argument("--old", type=Path, help="older file to move to Trash on success (e.g. the previous MP3)")
    ap.add_argument("--events", action="store_true", help="JSON lines; cancel when stdin closes")
    a = ap.parse_args()
    lock = threading.Lock()

    def say(j: dict) -> None:
        with lock:
            try:
                print(json.dumps(j, ensure_ascii=False), flush=True)
            except (BrokenPipeError, ValueError):
                pass

    cancel = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, lambda *_: cancel.set())
    if a.events:
        def watch():
            for line in sys.stdin:
                if line.strip() == "cancel":
                    break
            cancel.set()   # stdin closed (the UI died) or cancel was requested
        threading.Thread(target=watch, daemon=True).start()
    try:
        result = convert(a.source, a.target, a.format, a.source_action, a.old, say if a.events else (lambda j: None),
                         cancel)
    except Cancelled:
        say({"error": "cancelled", "message": tr("convert.cancelled"), "cancelled": True})
        return 3
    except ConversionError as e:
        say({"error": e.code, "message": str(e), "detail": e.detail})
        return 1
    except Exception as e:   # unexpected: the source is still untouched
        say({"error": "unexpected", "message": tr("convert.unexpected"), "detail": f"{type(e).__name__}: {e}"})
        return 2
    say(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
