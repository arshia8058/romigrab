"""Download queue: global concurrency cap, large-file serialization,
per-user job cap, duplicate detection, real cancellation."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

log = logging.getLogger("romigrab.queue")

LARGE_FILE_BYTES = 200 * 1024 * 1024  # above this, jobs run one at a time
ACTIVE_STATUSES = ("queued", "downloading", "uploading")


@dataclass
class Job:
    user_id: int
    url: str
    platform: str
    quality: str
    title: str = ""
    estimated_bytes: int | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "queued"  # queued|downloading|uploading|done|failed|cancelled
    percent: float = 0.0
    upload_percent: float = 0.0
    created_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task | None = None
    # Called when the job is cancelled before its runner ever started
    # (still waiting for a slot), so the user still gets a status update.
    on_cancelled: Callable[[Job], Awaitable[None]] | None = None
    _runner_started: bool = field(default=False, repr=False)

    @property
    def dedupe_key(self) -> tuple[int, str, str]:
        return (self.user_id, self.url, self.quality)

    @property
    def is_large(self) -> bool:
        return bool(self.estimated_bytes and self.estimated_bytes > LARGE_FILE_BYTES)


class DuplicateJob(Exception):
    pass


class QueueManager:
    def __init__(self, max_concurrent: int = 2, max_user_jobs: int = 3):
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent))
        self._large_lock = asyncio.Lock()
        self.max_user_jobs = max(1, max_user_jobs)
        self.jobs: dict[str, Job] = {}

    def active_jobs(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.status in ACTIVE_STATUSES]

    def user_active_count(self, user_id: int) -> int:
        return sum(1 for j in self.active_jobs() if j.user_id == user_id)

    def queue_position(self, job: Job) -> int:
        queued = sorted(
            (j for j in self.active_jobs() if j.status == "queued"),
            key=lambda j: j.created_at)
        for index, queued_job in enumerate(queued, start=1):
            if queued_job.id == job.id:
                return index
        return 0

    async def submit(self, job: Job,
                     runner: Callable[[Job], Awaitable[None]]) -> Job:
        # No awaits between the checks and registration, so concurrent
        # submitters on the event loop cannot race past the dedupe check.
        for existing in self.active_jobs():
            if existing.dedupe_key == job.dedupe_key:
                raise DuplicateJob("این دانلود همین الان در حال انجامه 🦊")
        if self.user_active_count(job.user_id) >= self.max_user_jobs:
            raise DuplicateJob("صف تو پره! بذار قبلی‌ها تموم بشن بعد لینک جدید بده 🦊")
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job, runner))
        # Let _run reach its first await: cancelling a task that has not
        # started yet would close the coroutine without running cleanup.
        await asyncio.sleep(0)
        return job

    async def _run(self, job: Job, runner: Callable[[Job], Awaitable[None]]) -> None:
        try:
            # Large jobs take the large lock BEFORE a concurrency slot, so a
            # waiting large job does not block a slot small jobs could use.
            if job.is_large:
                async with self._large_lock, self._semaphore:
                    await self._execute(job, runner)
            else:
                async with self._semaphore:
                    await self._execute(job, runner)
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.cancel_event.set()
            if not job._runner_started and job.on_cancelled is not None:
                try:
                    await job.on_cancelled(job)
                except Exception:  # status update must not mask cancellation
                    log.debug("on_cancelled callback failed", exc_info=True)
        except Exception:  # runner bugs must not vanish as unretrieved tasks
            job.status = "failed"
            log.exception("job %s runner crashed", job.id)
        finally:
            try:
                asyncio.get_running_loop().call_later(
                    600, self.jobs.pop, job.id, None)
            except RuntimeError:
                self.jobs.pop(job.id, None)

    async def _execute(self, job: Job,
                       runner: Callable[[Job], Awaitable[None]]) -> None:
        if job.cancel_event.is_set():
            raise asyncio.CancelledError
        job._runner_started = True
        await runner(job)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.status not in ACTIVE_STATUSES:
            return False
        job.cancel_event.set()
        if job.task and not job.task.done():
            job.task.cancel()
        job.status = "cancelled"
        return True

    async def shutdown(self) -> None:
        """Cancel every active job and wait for runners to unwind."""
        tasks = []
        for job in self.active_jobs():
            job.cancel_event.set()
            if job.task and not job.task.done():
                job.task.cancel()
                tasks.append(job.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
