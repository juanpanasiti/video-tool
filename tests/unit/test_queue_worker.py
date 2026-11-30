"""Unit tests for presentation/web/queue_worker.py::QueueWorker."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from pytest_mock import MockerFixture

from application.ports import (
    IAudioExtractor,
    IClipper,
    IConcatenator,
    INotifier,
    IPreferencesStore,
    IThumbnailer,
    IVideoMetadata,
    IVideoRepository,
)
from domain.models import AppConfig, ClipInterval, ClipJob, ClipResult, JobStatus, VideoFile
from presentation.web.queue_worker import QueueWorker, estimate_eta_seconds, format_eta
from presentation.web.state import AppState


def _make_state(mocker: MockerFixture, tmp_path: Path) -> AppState:
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    return AppState(
        config=AppConfig(source=source, target=target),
        repository=mocker.Mock(spec=IVideoRepository),
        clipper=mocker.Mock(spec=IClipper),
        audio_extractor=mocker.Mock(spec=IAudioExtractor),
        preferences_store=mocker.Mock(spec=IPreferencesStore),
        notifier=mocker.Mock(spec=INotifier),
        thumbnailer=mocker.Mock(spec=IThumbnailer),
        video_metadata=mocker.Mock(spec=IVideoMetadata),
        concatenator=mocker.Mock(spec=IConcatenator),
    )


def _make_video(path: Path) -> VideoFile:
    return VideoFile(name=path.stem, extension=path.suffix, path=path)


async def _run_until(worker: QueueWorker, predicate, timeout: float = 2.0) -> None:
    """Drive the worker's queue until *predicate* is true or *timeout* elapses."""
    task = asyncio.create_task(worker.run_forever())
    try:
        async with asyncio.timeout(timeout):
            while not predicate():
                await asyncio.sleep(0.005)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_processes_single_job_to_done(mocker: MockerFixture, tmp_path: Path) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    process_uc = mocker.Mock()
    process_uc.execute.return_value = ClipResult(
        title="clip", output_path=tmp_path / "out.mp4", success=True
    )
    worker = QueueWorker(state, process_uc)
    worker.notify()

    await _run_until(worker, lambda: job.status in (JobStatus.DONE, JobStatus.ERROR))

    assert job.status == JobStatus.DONE
    assert job.progress == 1.0
    process_uc.execute.assert_called_once()


async def test_failed_result_marks_job_error(mocker: MockerFixture, tmp_path: Path) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    process_uc = mocker.Mock()
    process_uc.execute.return_value = ClipResult(
        title="clip", output_path=tmp_path / "out.mp4", success=False, error="boom"
    )
    worker = QueueWorker(state, process_uc)
    worker.notify()

    await _run_until(worker, lambda: job.status in (JobStatus.DONE, JobStatus.ERROR))

    assert job.status == JobStatus.ERROR


async def test_processes_jobs_in_fifo_order(mocker: MockerFixture, tmp_path: Path) -> None:
    state = _make_state(mocker, tmp_path)
    state.preferences.max_concurrent_jobs = 1
    video = _make_video(tmp_path / "a.mp4")
    job1 = state.enqueue(video, ClipInterval(title="clip1"))
    job2 = state.enqueue(video, ClipInterval(title="clip2"))

    processed_order: list[str] = []

    def fake_execute(job: ClipJob, target: Path, on_progress=None, cancel_event=None) -> ClipResult:
        processed_order.append(job.id)
        return ClipResult(title=job.interval.title, output_path=target / "out.mp4", success=True)

    process_uc = mocker.Mock()
    process_uc.execute.side_effect = fake_execute
    worker = QueueWorker(state, process_uc)
    worker.notify()

    await _run_until(worker, lambda: job2.status in (JobStatus.DONE, JobStatus.ERROR))

    assert processed_order == [job1.id, job2.id]


async def test_status_changed_callback_fires_on_start_and_finish(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    process_uc = mocker.Mock()
    process_uc.execute.return_value = ClipResult(
        title="clip", output_path=tmp_path / "out.mp4", success=True
    )
    worker = QueueWorker(state, process_uc)
    statuses_seen: list[JobStatus] = []
    worker.on_status_changed(lambda j: statuses_seen.append(j.status))
    worker.notify()

    await _run_until(worker, lambda: job.status in (JobStatus.DONE, JobStatus.ERROR))

    assert JobStatus.PROCESSING in statuses_seen
    assert statuses_seen[-1] == JobStatus.DONE


async def test_paused_worker_does_not_pick_up_pending_jobs(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    state.enqueue(video, ClipInterval(title="clip"))

    process_uc = mocker.Mock()
    worker = QueueWorker(state, process_uc)
    worker.pause()
    worker.notify()

    task = asyncio.create_task(worker.run_forever())
    try:
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    process_uc.execute.assert_not_called()


async def test_resume_lets_paused_worker_process_pending_job(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    process_uc = mocker.Mock()
    process_uc.execute.return_value = ClipResult(
        title="clip", output_path=tmp_path / "out.mp4", success=True
    )
    worker = QueueWorker(state, process_uc)
    worker.pause()

    task = asyncio.create_task(worker.run_forever())
    try:
        await asyncio.sleep(0.05)
        assert job.status == JobStatus.PENDING

        worker.resume()
        async with asyncio.timeout(2.0):
            while job.status not in (JobStatus.DONE, JobStatus.ERROR):
                await asyncio.sleep(0)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert job.status == JobStatus.DONE


async def test_cancel_job_aborts_processing_job_and_marks_cancelled(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    import threading

    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    started = threading.Event()

    def slow_execute(job: ClipJob, target: Path, on_progress=None, cancel_event=None) -> ClipResult:
        started.set()
        assert cancel_event is not None
        cancel_event.wait(timeout=2.0)
        return ClipResult(
            title=job.interval.title,
            output_path=target / "out.mp4",
            success=False,
            cancelled=True,
            error="Cancelled by user.",
        )

    process_uc = mocker.Mock()
    process_uc.execute.side_effect = slow_execute
    worker = QueueWorker(state, process_uc)
    worker.notify()

    task = asyncio.create_task(worker.run_forever())
    try:
        async with asyncio.timeout(2.0):
            while not started.is_set():
                await asyncio.sleep(0.01)
            assert worker.cancel_job(job.id) is True
            while job.status != JobStatus.CANCELLED:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert job.status == JobStatus.CANCELLED
    assert not worker.cancel_job(job.id)


async def test_cancel_job_removes_pending_job(mocker: MockerFixture, tmp_path: Path) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))
    worker = QueueWorker(state, mocker.Mock())

    assert worker.cancel_job(job.id) is True
    assert state.jobs == []


def test_estimate_eta_seconds_handles_boundaries_and_valid_progress() -> None:
    assert estimate_eta_seconds(0.0, 5.0) is None
    assert estimate_eta_seconds(0.005, 5.0) is None
    assert estimate_eta_seconds(0.5, 0.5) is None
    assert estimate_eta_seconds(1.0, 10.0) is None

    eta = estimate_eta_seconds(0.25, 10.0)
    assert eta is not None
    assert abs(eta - 30.0) < 1e-6


def test_format_eta_formats_minutes_and_hours() -> None:
    assert format_eta(None) == ""
    assert format_eta(65.2) == "~01:05 restante"
    assert format_eta(3665.0) == "~1:01:05 restante"


def test_update_progress_populates_job_eta_when_elapsed(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))
    worker = QueueWorker(state, mocker.Mock())
    worker._started_at[job.id] = 100.0
    mocker.patch("presentation.web.queue_worker.time.monotonic", return_value=110.0)

    worker._update_progress(job, 25.0, 100.0)

    assert job.progress == 0.25
    assert job.eta_seconds is not None
    assert abs(job.eta_seconds - 30.0) < 1e-6


async def test_processes_up_to_max_concurrent_jobs_in_parallel(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    import threading

    state = _make_state(mocker, tmp_path)
    state.preferences.max_concurrent_jobs = 2
    v1 = _make_video(tmp_path / "a.mp4")
    v2 = _make_video(tmp_path / "b.mp4")
    v3 = _make_video(tmp_path / "c.mp4")
    j1 = state.enqueue(v1, ClipInterval(title="c1"))
    j2 = state.enqueue(v2, ClipInterval(title="c2"))
    j3 = state.enqueue(v3, ClipInterval(title="c3"))

    lock = threading.Lock()
    active = 0
    peak_active = 0
    both_running = threading.Event()

    def parallel_execute(job: ClipJob, target: Path, on_progress=None, cancel_event=None) -> ClipResult:
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
            if active == 2:
                both_running.set()
        if job.id in (j1.id, j2.id):
            both_running.wait(timeout=2.0)
        with lock:
            active -= 1
        return ClipResult(title=job.interval.title, output_path=target / f"{job.id}.mp4", success=True)

    process_uc = mocker.Mock()
    process_uc.execute.side_effect = parallel_execute
    worker = QueueWorker(state, process_uc)
    worker.notify()

    await _run_until(
        worker,
        lambda: all(j.status == JobStatus.DONE for j in (j1, j2, j3)),
    )

    assert peak_active == 2


async def test_parallel_worker_serializes_same_output_path_collision(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    import threading

    state = _make_state(mocker, tmp_path)
    state.preferences.max_concurrent_jobs = 2
    video = _make_video(tmp_path / "a.mp4")
    j1 = state.enqueue(video, ClipInterval(start="0", end="1"))
    j2 = state.enqueue(video, ClipInterval(start="2", end="3"))

    lock = threading.Lock()
    active = 0
    peak_active = 0

    def execute_fn(job: ClipJob, target: Path, on_progress=None, cancel_event=None) -> ClipResult:
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
        threading.Event().wait(0.05)
        with lock:
            active -= 1
        return ClipResult(title=job.interval.title, output_path=target / "a.mp4", success=True)

    process_uc = mocker.Mock()
    process_uc.execute.side_effect = execute_fn
    worker = QueueWorker(state, process_uc)
    worker.notify()

    await _run_until(worker, lambda: j1.status == JobStatus.DONE and j2.status == JobStatus.DONE)

    assert peak_active == 1


async def test_active_count_and_on_progress_callback_and_unknown_cancel(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    state = _make_state(mocker, tmp_path)
    video = _make_video(tmp_path / "a.mp4")
    job = state.enqueue(video, ClipInterval(title="clip"))

    seen_progress: list[float] = []

    def execute_with_progress(
        job: ClipJob, target: Path, on_progress=None, cancel_event=None
    ) -> ClipResult:
        assert worker.active_count == 1
        assert on_progress is not None
        on_progress(50.0, 100.0)
        return ClipResult(title=job.interval.title, output_path=target / "a.mp4", success=True)

    process_uc = mocker.Mock()
    process_uc.execute.side_effect = execute_with_progress
    worker = QueueWorker(state, process_uc)
    worker.on_progress(lambda j: seen_progress.append(j.progress))
    assert worker.cancel_job("does-not-exist") is False
    worker.notify()

    await _run_until(worker, lambda: job.status == JobStatus.DONE)

    assert worker.active_count == 0
    assert seen_progress == [0.5]

