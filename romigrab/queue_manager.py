"""Download queue: global concurrency cap, large-file serialization,
per-user active limit, duplicate detection, real cancellation."""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

LARGE_FILE_BYTES = 200 * 1024 * 1024  # above this, jobs run one at a time


@dataclass
class Job:
    user_id: int
    url: str
    platform: str
    quality: str
    title: str = ""
    estimated_bytes: int | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    status: str = "queued"  # queued|downloading|uploading|done|failed|cancelled
    percent: float = 0.0
    upload_percent: float = 0.0
    created_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task | None = None

    @property
    def dedupe_key(self) -> tuple[int, str, str]:
        return (self.user_id, self.url, self.quality)

    @property
    def is_large(self) -> bool:
        return bool(self.estimated_bytes and self.estimated_bytes > LARGE_FILE_BYTES)


class DuplicateJob(Exception):
    pass


class QueueManager:
    def __init__(self, max_concurrent: int = 2, per_user_active: int = 1):
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._large_lock = asyncio.Lock()
        self.per_user_active = per_user_active
        self.jobs: dict[str, Job] = {}

    def active_jobs(self) -> list[Job]:
        return [j for j in self.jobs.values()
                if j.status in ("queued", "downloading", "uploading")]

    def user_active_count(self, user_id: int) -> int:
        return sum(1 for j in self.active_jobs() if j.user_id == user_id)

    def queue_position(self, job: Job) -> int:
        queued = [j for j in self.active_jobs() if j.status == "queued"]
        queued.sort(key=lambda j: j.created_at)
        return queued.index(job) + 1 if job in queued else 0

    async def submit(self, job: Job,
                     runner: Callable[[Job], Awaitable[None]]) -> Job:
        for existing in self.active_jobs():
            if existing.dedupe_key == job.dedupe_key:
                raise DuplicateJob("این دانلود همین الان در حال انجامه 🦊")
        if self.user_active_count(job.user_id) >= self.per_user_active + 2:
            raise DuplicateJob("صف تو پره! بذار قبلی‌ها تموم بشن بعد لینک جدید بده 🦊")
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job, runner))
        return job

    async def _run(self, job: Job, runner: Callable[[Job], Awaitable[None]]) -> None:
        try:
            async with self._semaphore:
                if job.cancel_event.is_set():
                    job.status = "cancelled"
                    return
                if job.is_large:
                    async with self._large_lock:
                        await runner(job)
                else:
                    await runner(job)
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.cancel_event.set()
        finally:
            # Keep finished jobs briefly for status/retry lookups, then prune.
            asyncio.get_running_loop().call_later(600, self.jobs.pop, job.id, None)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ("queued", "downloading", "uploading"):
            return False
        job.cancel_event.set()
        if job.task and not job.task.done():
            job.task.cancel()
        job.status = "cancelled"
        return True
