"""Background worker that drains AppState's clip job queue (with configurable concurrency).

Runs as an asyncio task on the NiceGUI event loop so the UI stays responsive
while clips for different videos are queued and processed in parallel.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable

from nicegui import run

from application.use_cases.process_clip_job import ProcessClipJob
from domain.models import ClipJob, JobStatus
from presentation.web.state import AppState

logger = logging.getLogger("video_tool.queue_worker")


def estimate_eta_seconds(progress: float, elapsed_seconds: float) -> float | None:
    """Return estimated remaining seconds, or None if progress/elapsed are too small."""
    if progress < 0.01 or progress >= 1.0 or elapsed_seconds < 1.0:
        return None
    return max(0.0, elapsed_seconds * (1.0 - progress) / progress)


def format_eta(seconds: float | None) -> str:
    """Format an ETA in seconds as ``~MM:SS restante`` or ``~H:MM:SS restante``."""
    if seconds is None:
        return ""
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"~{hrs}:{mins:02d}:{secs:02d} restante"
    return f"~{mins:02d}:{secs:02d} restante"


class QueueWorker:
    """Consumes PENDING ClipJobs from AppState.jobs in FIFO order, up to max_concurrent_jobs."""

    def __init__(self, state: AppState, process_uc: ProcessClipJob) -> None:
        self._state = state
        self._process_uc = process_uc
        self._wakeup = asyncio.Event()
        self._on_status_changed: Callable[[ClipJob], None] | None = None
        self._on_progress: Callable[[ClipJob], None] | None = None
        self._cancel_events: dict[str, threading.Event] = {}
        self._started_at: dict[str, float] = {}
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self.paused = False

    @property
    def active_count(self) -> int:
        """Number of jobs currently being processed concurrently."""
        return len(self._active_tasks)

    @property
    def _max_concurrency(self) -> int:
        return max(1, self._state.preferences.max_concurrent_jobs)

    def cancel_job(self, job_id: str) -> bool:
        """Cancel a PENDING job (removing it) or signal a PROCESSING job to abort."""
        if self._state.cancel(job_id):
            return True
        event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()
            return True
        return False

    def pause(self) -> None:
        """Stop picking up new PENDING jobs. Does not interrupt an in-flight job."""
        self.paused = True

    def resume(self) -> None:
        """Resume picking up PENDING jobs and wake the worker immediately."""
        self.paused = False
        self.notify()

    def on_status_changed(self, callback: Callable[[ClipJob], None]) -> None:
        """Register a UI callback invoked when a job is added, starts, or finishes.

        Fires rarely (once per job transition) so the callback may safely
        rebuild whole UI panels.
        """
        self._on_status_changed = callback

    def on_progress(self, callback: Callable[[ClipJob], None]) -> None:
        """Register a UI callback invoked on every frame-level progress tick.

        Fires many times per second while a clip is encoding — the callback
        MUST be cheap (e.g. update a single progress bar's value) and must
        NOT rebuild UI panels or hit the file system.
        """
        self._on_progress = callback

    def notify(self) -> None:
        """Wake the worker up after a new job was enqueued."""
        self._wakeup.set()

    async def run_forever(self) -> None:
        """Drain the queue forever, launching up to ``max_concurrent_jobs`` tasks."""
        while True:
            launched = False
            while len(self._active_tasks) < self._max_concurrency:
                job = self._next_pending()
                if job is None:
                    break
                job.status = JobStatus.PROCESSING
                task = asyncio.create_task(self._run_and_cleanup(job))
                self._active_tasks[job.id] = task
                launched = True

            if not launched:
                self._wakeup.clear()
                if (
                    not self.paused
                    and len(self._active_tasks) < self._max_concurrency
                    and self._next_pending() is not None
                ):
                    continue
                await self._wakeup.wait()

    async def _run_and_cleanup(self, job: ClipJob) -> None:
        try:
            await self._process(job)
        finally:
            self._active_tasks.pop(job.id, None)
            self.notify()

    @staticmethod
    def _output_key(job: ClipJob) -> tuple[str, str, str, bool, bool, str]:
        """Collision key representing the target output file for *job*."""
        return (
            job.interval.subfolder or "",
            job.video.name,
            job.interval.title or "",
            job.interval.audio_only,
            job.interval.as_gif,
            job.video.extension,
        )

    def _next_pending(self) -> ClipJob | None:
        if self.paused:
            return None
        active_keys = {
            self._output_key(j) for j in self._state.jobs if j.status == JobStatus.PROCESSING
        }
        for job in self._state.jobs:
            if job.status == JobStatus.PENDING and self._output_key(job) not in active_keys:
                return job
        return None

    async def _process(self, job: ClipJob) -> None:
        job.status = JobStatus.PROCESSING
        logger.info("Job %s started: %s", job.id, job.display_title)
        self._emit_status(job)

        loop = asyncio.get_running_loop()
        cancel_event = threading.Event()
        self._cancel_events[job.id] = cancel_event
        self._started_at[job.id] = time.monotonic()

        def on_progress(current: float, total: float) -> None:
            loop.call_soon_threadsafe(self._update_progress, job, current, total)

        try:
            result = await run.io_bound(
                self._process_uc.execute,
                job=job,
                target=self._state.config.target,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        finally:
            self._cancel_events.pop(job.id, None)
            self._started_at.pop(job.id, None)
            job.eta_seconds = None
        assert result is not None  # io_bound only returns None if the callback itself does
        job.result = result
        job.progress = 1.0 if result.success else job.progress
        if result.cancelled:
            job.status = JobStatus.CANCELLED
            logger.info("Job %s cancelled: %s", job.id, job.display_title)
        elif result.success:
            job.status = JobStatus.DONE
            logger.info("Job %s finished: %s", job.id, result.output_path)
        else:
            job.status = JobStatus.ERROR
            logger.error("Job %s failed: %s", job.id, result.error)
        self._emit_status(job)

    def _update_progress(self, job: ClipJob, current: float, total: float) -> None:
        job.progress = current / total if total else 0.0
        started_at = self._started_at.get(job.id)
        if started_at is not None:
            job.eta_seconds = estimate_eta_seconds(job.progress, time.monotonic() - started_at)
        if self._on_progress is not None:
            self._on_progress(job)

    def _emit_status(self, job: ClipJob) -> None:
        if self._on_status_changed is not None:
            self._on_status_changed(job)
