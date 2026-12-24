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
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
CHUNK = 1024 * 1024


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def ffprobe_duration(path: Path) -> float | None:
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        return float(json.loads(out.stdout)["format"]["duration"])
    except Exception:
        return None


def binary_split(path: Path, part_bytes: int, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    index = 1
    with path.open("rb") as src:
        while True:
            part_path = out_dir / f"{path.name}.part{index:03d}"
            written = 0
            with part_path.open("wb") as dst:
                while written < part_bytes:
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


def ffmpeg_segment_split(path: Path, part_bytes: int, out_dir: Path) -> list[Path] | None:
    """Playable segments via stream copy. None => caller should binary-split."""
    if not ffmpeg_available() or path.suffix.lower() not in VIDEO_EXTS:
        return None
    duration = ffprobe_duration(path)
    size = path.stat().st_size
    if not duration or duration <= 0 or size <= 0:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / f"{path.stem}.part%03d{path.suffix.lower()}"
    # Segments can only cut at keyframes, so a part may overshoot the cap;
    # retry with shorter segments before giving up to binary splitting.
    for factor in (0.92, 0.6, 0.4):
        segment_seconds = max(2.0, duration * (part_bytes / size) * factor)
        for old_part in out_dir.glob(f"{path.stem}.part*{path.suffix.lower()}"):
            old_part.unlink(missing_ok=True)
        try:
            result = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(path), "-c", "copy",
                 "-f", "segment", "-segment_time", f"{segment_seconds:.2f}",
                 "-reset_timestamps", "1", str(pattern)],
                capture_output=True, text=True, timeout=3600,
            )
        except Exception:
            return None
        if result.returncode != 0:
            return None
        parts = sorted(out_dir.glob(f"{path.stem}.part*{path.suffix.lower()}"))
        if len(parts) >= 2 and all(p.stat().st_size <= part_bytes for p in parts):
            return parts
    for old_part in out_dir.glob(f"{path.stem}.part*{path.suffix.lower()}"):
        old_part.unlink(missing_ok=True)
    return None


def split_file(path: Path, part_bytes: int, out_dir: Path) -> tuple[list[Path], bool]:
    """Return (parts, playable). playable=False means binary parts."""
    if path.stat().st_size <= part_bytes:
        return [path], True
    parts = ffmpeg_segment_split(path, part_bytes, out_dir)
    if parts:
        return parts, True
    return binary_split(path, part_bytes, out_dir), False
