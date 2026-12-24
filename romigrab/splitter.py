"""File splitting for >MAX_PART_MB uploads.

Videos are split with ffmpeg stream-copy segments (playable parts) when that
produces parts within the size cap; everything else falls back to binary
parts that reassemble byte-identically (cat / copy /b instructions are sent
to the user by the handler).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
CHUNK = 1024 * 1024


class SplitCancelled(Exception):
    pass


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def ffprobe_duration(path: Path) -> float | None:
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "json", str(path)],
            check=False, capture_output=True, text=True, timeout=30,
        )
        return float(json.loads(out.stdout)["format"]["duration"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def binary_split(path: Path, part_bytes: int, out_dir: Path,
                 cancel_event: threading.Event | None = None) -> list[Path]:
    if part_bytes <= 0:
        raise ValueError("part_bytes must be positive")
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    index = 1
    with path.open("rb") as src:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SplitCancelled
            part_path = out_dir / f"{path.name}.part{index:03d}"
            written = 0
            with part_path.open("wb") as dst:
                while written < part_bytes:
                    if cancel_event is not None and cancel_event.is_set():
                        raise SplitCancelled
                    chunk = src.read(min(CHUNK, part_bytes - written))
                    if not chunk:
                        break
                    dst.write(chunk)
                    written += len(chunk)
            if written == 0:
                part_path.unlink(missing_ok=True)
                break
            parts.append(part_path)
            index += 1
    return parts


def _segment_parts(out_dir: Path, stem: str, suffix: str) -> list[Path]:
    """List segment outputs without glob (stems may contain glob chars)."""
    prefix = f"{stem}.part"
    return sorted(
        p for p in out_dir.iterdir()
        if p.is_file() and p.name.startswith(prefix)
        and p.name.endswith(suffix)
        and p.name[len(prefix):-len(suffix)].isdigit())


def _run_ffmpeg(args: list[str], cancel_event: threading.Event | None,
                timeout: float = 3600) -> int:
    """Run ffmpeg, killing it promptly when cancelled. Returns exit code."""
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    try:
        while True:
            code = proc.poll()
            if code is not None:
                return code
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                proc.wait()
                raise SplitCancelled
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                return -1
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def ffmpeg_segment_split(path: Path, part_bytes: int, out_dir: Path,
                         cancel_event: threading.Event | None = None
                         ) -> list[Path] | None:
    """Playable segments via stream copy. None => caller should binary-split."""
    if part_bytes <= 0:
        raise ValueError("part_bytes must be positive")
    if not ffmpeg_available() or path.suffix.lower() not in VIDEO_EXTS:
        return None
    duration = ffprobe_duration(path)
    size = path.stat().st_size
    if not duration or duration <= 0 or size <= 0:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    pattern = out_dir / f"{path.stem}.part%03d{suffix}"
    # Segments can only cut at keyframes, so a part may overshoot the cap;
    # retry with shorter segments before giving up to binary splitting.
    for factor in (0.92, 0.6, 0.4):
        segment_seconds = max(2.0, duration * (part_bytes / size) * factor)
        for old_part in _segment_parts(out_dir, path.stem, suffix):
            old_part.unlink(missing_ok=True)
        try:
            code = _run_ffmpeg(
                ["ffmpeg", "-y", "-v", "error", "-i", str(path), "-c", "copy",
                 "-f", "segment", "-segment_time", f"{segment_seconds:.2f}",
                 "-reset_timestamps", "1", str(pattern)],
                cancel_event)
        except SplitCancelled:
            raise
        except OSError:
            return None
        if code != 0:
            return None
        parts = _segment_parts(out_dir, path.stem, suffix)
        if len(parts) >= 2 and all(p.stat().st_size <= part_bytes for p in parts):
            return parts
    for old_part in _segment_parts(out_dir, path.stem, suffix):
        old_part.unlink(missing_ok=True)
    return None


def split_file(path: Path, part_bytes: int, out_dir: Path,
               cancel_event: threading.Event | None = None
               ) -> tuple[list[Path], bool]:
    """Return (parts, playable). playable=False means binary parts."""
    if part_bytes <= 0:
        raise ValueError("part_bytes must be positive")
    if path.stat().st_size <= part_bytes:
        return [path], True
    parts = ffmpeg_segment_split(path, part_bytes, out_dir, cancel_event)
    if parts:
        return parts, True
    return binary_split(path, part_bytes, out_dir, cancel_event), False
