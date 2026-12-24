import asyncio
import hashlib
import os

import pytest

from romigrab.queue_manager import DuplicateJob, Job, QueueManager
from romigrab.splitter import binary_split, split_file


def test_binary_split_reassembles_identical(tmp_path):
    data = os.urandom(2_500_000)
    source = tmp_path / "movie.bin"
    source.write_bytes(data)
    parts = binary_split(source, 1_000_000, tmp_path / "parts")
    assert len(parts) == 3
    assert all(p.stat().st_size <= 1_000_000 for p in parts)
    joined = b"".join(p.read_bytes() for p in parts)
    assert hashlib.sha256(joined).hexdigest() == hashlib.sha256(data).hexdigest()


def test_split_small_file_is_single(tmp_path):
    source = tmp_path / "small.mp4"
    source.write_bytes(b"x" * 1000)
    parts, playable = split_file(source, 1_000_000, tmp_path / "parts")
    assert parts == [source] and playable


@pytest.mark.asyncio
async def test_queue_dedupe_and_cancel():
    queue = QueueManager(max_concurrent=1)
    started = asyncio.Event()

    async def runner(job):
        job.status = "downloading"
        started.set()
        await asyncio.sleep(30)

    job = Job(user_id=1, url="https://youtu.be/x", platform="youtube", quality="best")
    await queue.submit(job, runner)
    await asyncio.wait_for(started.wait(), timeout=5)
    duplicate = Job(user_id=1, url="https://youtu.be/x", platform="youtube", quality="best")
    with pytest.raises(DuplicateJob):
        await queue.submit(duplicate, runner)
    assert queue.cancel(job.id) is True
    await asyncio.sleep(0.1)
    assert job.status == "cancelled"
    assert job.cancel_event.is_set()


@pytest.mark.asyncio
async def test_queue_concurrency_cap():
    queue = QueueManager(max_concurrent=2)
    running = 0
    peak = 0

    async def runner(job):
        nonlocal running, peak
        job.status = "downloading"
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.3)
        running -= 1
        job.status = "done"

    jobs = [Job(user_id=i, url=f"https://youtu.be/{i}", platform="youtube",
                quality="best") for i in range(5)]
    for job in jobs:
        await queue.submit(job, runner)
    await asyncio.gather(*(j.task for j in jobs))
    assert peak == 2
    assert all(j.status == "done" for j in jobs)


def test_ffmpeg_segment_split_playable(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    source = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc=duration=20:size=640x480:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=20",
         "-c:v", "libx264", "-b:v", "800k", "-g", "30", "-c:a", "aac", "-shortest",
         str(source)], check=True, timeout=120)
    size = source.stat().st_size
    assert size > 500_000
    parts, playable = split_file(source, size // 3, tmp_path / "parts")
    assert playable, "expected ffmpeg playable segments"
    assert len(parts) >= 2
    assert all(p.stat().st_size <= size // 3 for p in parts)
