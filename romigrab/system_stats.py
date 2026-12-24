"""Process-scoped system stats (never whole-host numbers as user allowance)."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path


def process_rss_bytes() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return 0


def _cpu_times() -> float:
    try:
        # comm (field 2) may contain spaces/parens; fields after the last
        # ")" start at field 3, so utime/stime are offsets 11/12 there.
        rest = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
        ticks = int(rest[11]) + int(rest[12])  # utime + stime
        return ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return 0.0


def process_cpu_percent(sample_seconds: float = 0.25) -> float:
    start_cpu, start_wall = _cpu_times(), time.time()
    time.sleep(sample_seconds)
    elapsed = time.time() - start_wall
    if elapsed <= 0:
        return 0.0
    return max(0.0, (_cpu_times() - start_cpu) / elapsed * 100)


def disk_info(path: Path) -> tuple[int, int, int]:
    path.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(path)
    return usage.total, usage.used, usage.free
