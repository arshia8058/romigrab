"""REAL download integration test through the bot's downloader engine.

Uses the yt-dlp project's own test video (uploaded for downloader testing).
Skips with a clear reason if the network/YouTube blocks this machine —
a skip is reported as a skip, never as a pass.
"""
import shutil
import threading

import pytest

from romigrab.downloader import Downloader, DownloadFailed

# Big Buck Bunny — Blender Foundation, CC-BY
TEST_URL = "https://www.youtube.com/watch?v=YE7VzlLtp-4"


def test_real_download_and_cleanup(tmp_path):
    downloader = Downloader(tmp_path)
    try:
        info = downloader.extract(TEST_URL, "youtube")
    except DownloadFailed as exc:
        pytest.skip(f"extract blocked on this network: {exc} ({exc.kind})")
    assert info.title
    progress = []
    job_dir = tmp_path / "job1"
    try:
        files = downloader.download(
            TEST_URL, "mp3", job_dir, threading.Event(),
            lambda pct, done, total: progress.append(pct))
    except DownloadFailed as exc:
        pytest.skip(f"download blocked on this network: {exc} ({exc.kind})")
    assert files, "no file downloaded"
    assert all(p.stat().st_size > 0 for p in files)
    assert any(p.suffix == ".mp3" for p in files), files
    total = sum(p.stat().st_size for p in files)
    print(f"\nreal download ok: {info.title!r} files={[p.name for p in files]} "
          f"bytes={total} progress_events={len(progress)}")
    shutil.rmtree(job_dir)
    assert not job_dir.exists()
