"""Cancelling the task of a run reaches its worker: cancel, then end of input, then the Job."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from capture_runtime import worker_process
from capture_runtime.capture.infrastructure.capture_extraction import (
    StandaloneRuntimeCaptureExtractor,
)
from capture_runtime.capture.infrastructure.capture_worker_client import WorkerClient
from capture_runtime.worker_client import InstalledEngine
from capture_runtime.worker_contracts import MAX_WORKER_INPUT_BYTES, WorkerRequest, WorkerResponse
from capture_runtime.worker_process import (
    WORKER_TERMINATE_GRACE_SECONDS,
    WorkerCancelledError,
)
from tests.support.worker_process import WorkerProcess, pid_is_live

FIXTURES = Path(__file__).parents[1] / "fixtures"
CANCELLABLE_WORKER = FIXTURES / "cancellable_worker.py"
ONE_RUN_WORKER = FIXTURES / "cancellable_one_run_worker.py"
INPUT_RECORDING_WORKER = FIXTURES / "input_recording_worker.py"
DEAF_WORKER = FIXTURES / "deaf_worker.py"
# The grace period is longer, so a run that ends sooner ended by itself.
WITHIN_GRACE_SECONDS = 1.5
assert WORKER_TERMINATE_GRACE_SECONDS > WITHIN_GRACE_SECONDS

# How a run reaches its worker: kept for the next run, or a process of its own.
ROUTES = ["warm", "one-run"]


def _recorded(record: Path) -> list[dict[str, Any]]:
    """What every worker recorded so far, worker by worker.

    Each writes a file of its own: two processes that append to one file lose lines on
    Windows. A line without its end is still being written.
    """

    texts = [path.read_text("utf-8") for path in sorted(record.parent.glob(f"{record.name}.*"))]
    return [
        json.loads(line) for text in texts for line in text[: text.rfind("\n") + 1].splitlines()
    ]


def _events(record: Path) -> list[str]:
    return [line["event"] for line in _recorded(record)]


async def _until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not ready():
            await asyncio.sleep(0.01)


async def _cancelled(
    task: asyncio.Task[Any], *, expected: type[BaseException] = asyncio.CancelledError
) -> float:
    """Join a cancelled task; the seconds it took."""

    started = time.monotonic()
    done, _pending = await asyncio.wait({task}, timeout=20)
    assert done, "the cancellation did not end"
    with pytest.raises(expected):
        task.result()
    return time.monotonic() - started


def _assert_nothing_is_left(owner: WorkerProcess, record: Path) -> None:
    assert owner.active_process_count == 0
    assert owner.open_job_count == 0
    assert owner.warm_worker_count == 0
    assert all(process.returncode is not None for process in owner.spawned)
    # The recorded process is the worker itself, not a launcher it runs under.
    assert not any(pid_is_live(line["pid"]) for line in _recorded(record))


class _Run:
    """One run of a fixture worker through one route, and what the worker recorded."""

    def __init__(
        self,
        tmp_path: Path,
        route: str,
        executable: Path = CANCELLABLE_WORKER,
        *,
        operation: str = "run",
        on_progress: Callable[[dict[str, object]], None] | None = None,
        **options: object,
    ) -> None:
        self.owner = WorkerProcess()
        self.record = tmp_path / "worker-record.jsonl"
        self.progress: list[dict[str, object]] = []
        self.cancel_event = asyncio.Event()
        self.first_progress = asyncio.Event()
        self._route = route
        self._executable = executable
        self._operation = operation
        self._on_progress = on_progress
        self._options = {"record": str(self.record), **options}
        self.task: asyncio.Task[WorkerResponse] = asyncio.create_task(self.send())

    async def send(self) -> WorkerResponse:
        request: Callable[..., Awaitable[WorkerResponse]] = self.owner.request
        if self._route == "warm":
            request = self.owner.request_warm
        return await request(
            self._executable,
            self._operation,
            {"options": self._options},
            cancel_event=self.cancel_event,
            progress_handler=self._progressed,
            timeout_seconds=30,
            **({"idle_seconds": 30} if self._route == "warm" else {}),
        )

    def _progressed(self, payload: dict[str, object]) -> None:
        self.progress.append(payload)
        self.first_progress.set()
        if self._on_progress is not None:
            self._on_progress(payload)

    async def started(self) -> None:
        await asyncio.wait_for(self.first_progress.wait(), timeout=10)

    def events(self) -> list[str]:
        return _events(self.record)

    def assert_nothing_is_left(self) -> None:
        _assert_nothing_is_left(self.owner, self.record)


@pytest.mark.parametrize("route", ROUTES)
def test_a_cancelled_run_ends_by_itself_and_cleans_up(tmp_path: Path, route: str) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="pages")
        await work.started()
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() == ["preparing", "started", "cleaned-up"]
        assert [process.returncode for process in work.owner.spawned] == [0]
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_the_worker_reads_the_cancel_before_the_end_of_its_input(
    tmp_path: Path, route: str
) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, INPUT_RECORDING_WORKER)
        await work.started()
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() == ["run", "cancel", "end-of-input"]
        request, cancel, _end = _recorded(work.record)
        assert cancel["message"]["payload"] == {"requestId": request["message"]["requestId"]}
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_worker_that_ignores_the_cancel_is_killed_after_the_grace_period(
    tmp_path: Path, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_process, "WORKER_TERMINATE_GRACE_SECONDS", 0.6)

    async def run() -> None:
        work = _Run(tmp_path, route, mode="ignore-cancel")
        await work.started()
        work.task.cancel()
        assert 0.5 < await _cancelled(work.task) < 3
        assert work.events() == ["preparing", "started"]
        work.assert_nothing_is_left()

    asyncio.run(run())


def _filler_for_the_largest_request(record: Path) -> str:
    payload = {"options": {"record": str(record), "filler": ""}}
    empty = WorkerRequest("0" * 32, "run", payload).to_dict()
    frame = json.dumps(empty, ensure_ascii=False, separators=(",", ":")) + "\n"
    return "x" * (MAX_WORKER_INPUT_BYTES - len(frame.encode("utf-8")))


@pytest.mark.parametrize("stop", ["task", "event"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_worker_that_does_not_read_does_not_hold_the_cancellation(
    tmp_path: Path, route: str, stop: str
) -> None:
    async def run() -> None:
        # Nothing more fits beside the largest request before the worker reads.
        filler = _filler_for_the_largest_request(tmp_path / "worker-record.jsonl")
        work = _Run(tmp_path, route, DEAF_WORKER, filler=filler)
        await _until(lambda: work.owner.active_process_count == 1)
        await asyncio.sleep(0.3)
        assert not work.task.done()
        if stop == "task":
            work.task.cancel()
        else:
            work.cancel_event.set()
        assert await _cancelled(work.task) < WORKER_TERMINATE_GRACE_SECONDS + 2
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("method", ["write", "close"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_worker_whose_input_fails_is_still_stopped(
    tmp_path: Path, route: str, method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_process, "WORKER_TERMINATE_GRACE_SECONDS", 0.6)

    def fail(*_args: object) -> None:
        raise RuntimeError("fixture input failure")

    async def run() -> None:
        work = _Run(tmp_path, route, mode="ignore-cancel")
        await work.started()
        (process,) = work.owner.spawned
        with monkeypatch.context() as input_failure:
            input_failure.setattr(process.stdin, method, fail)
            work.task.cancel()
            # The cancellation stays one; it does not become the input's error.
            assert await _cancelled(work.task) < 3
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_dead_worker_does_not_hold_the_cancellation(tmp_path: Path, route: str) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="ignore-cancel")
        await work.started()
        for pid in {line["pid"] for line in _recorded(work.record)}:
            os.kill(pid, signal.SIGTERM)
        # Cancelled before the runtime can notice the exit: its input is still open.
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_second_cancellation_stays_joined_to_the_workers_end(
    tmp_path: Path, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_process, "WORKER_TERMINATE_GRACE_SECONDS", 2.0)

    async def run() -> None:
        work = _Run(tmp_path, route, mode="ignore-cancel")
        await work.started()
        work.task.cancel()
        await asyncio.sleep(0.2)
        work.task.cancel()
        await asyncio.sleep(0.2)
        assert not work.task.done()
        await _cancelled(work.task)
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_second_cancellation_does_not_cut_the_workers_cleanup_short(
    tmp_path: Path, route: str
) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="pages")
        await work.started()
        work.task.cancel()
        # The first one arrives; the second one comes before the worker can have ended.
        await asyncio.sleep(0)
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() == ["preparing", "started", "cleaned-up"]
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_nothing_is_reported_after_a_cancellation_between_two_pages(
    tmp_path: Path, route: str
) -> None:
    async def run() -> None:
        def cancel_at_the_third_page(_payload: dict[str, object]) -> None:
            if len(work.progress) == 3:
                work.task.cancel()

        work = _Run(tmp_path, route, mode="pages", on_progress=cancel_at_the_third_page)
        await work.started()
        await _cancelled(work.task)
        assert [payload["page"] for payload in work.progress] == [1, 2, 3]
        # It stopped at the page in progress; it was not killed there.
        assert work.events() == ["preparing", "started", "cleaned-up"]
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_cancellation_while_the_worker_prepares_starts_no_run(tmp_path: Path, route: str) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="pages", prepareSeconds=0.5)
        await _until(lambda: work.events() == ["preparing"])
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() == ["preparing"]
        assert [process.returncode for process in work.owner.spawned] == [0]
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_cancellation_before_the_worker_has_read_its_request_starts_no_run(
    tmp_path: Path, route: str
) -> None:
    async def run() -> None:
        # Preparing takes a while, so a slow machine still cancels before the run starts.
        work = _Run(tmp_path, route, mode="pages", prepareSeconds=0.5)
        await _until(lambda: len(work.owner.spawned) == 1)
        work.task.cancel()
        # The worker still starts its interpreter, then reads the request and the cancel;
        # it may have begun to prepare when it reads the second one.
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() in ([], ["preparing"])
        assert [process.returncode for process in work.owner.spawned] == [0]
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_one_run_server_reads_a_cancel_that_arrives_with_its_request(tmp_path: Path) -> None:
    async def run() -> None:
        work = _Run(tmp_path, "one-run", ONE_RUN_WORKER, mode="pages")
        await _until(lambda: len(work.owner.spawned) == 1)
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        # It only listens once it has prepared, so the run begins and stops at once.
        assert work.events() == ["preparing", "started", "cleaned-up"]
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_cancellation_while_the_worker_is_created_leaves_no_process(
    tmp_path: Path, route: str
) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="pages")
        await asyncio.sleep(0)
        # The process is being created; the request has not been written.
        assert work.owner.spawned == []
        work.task.cancel()
        await _cancelled(work.task)
        await asyncio.sleep(0.5)
        assert work.events() == []
        work.assert_nothing_is_left()

    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_a_cancel_event_ends_the_run_like_a_cancelled_task(tmp_path: Path, route: str) -> None:
    async def run() -> None:
        work = _Run(tmp_path, route, mode="pages")
        await work.started()
        work.cancel_event.set()
        took = await _cancelled(work.task, expected=WorkerCancelledError)
        assert took < WITHIN_GRACE_SECONDS
        assert work.events() == ["preparing", "started", "cleaned-up"]
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_cancelled_preflight_is_killed_at_once(tmp_path: Path) -> None:
    # There is no run that a cancel could reach, so waiting for one would only delay.
    async def run() -> None:
        work = _Run(tmp_path, "one-run", operation="preflight", mode="ignore-cancel")
        await _until(lambda: work.events() == ["started"])
        work.task.cancel()
        assert await _cancelled(work.task) < WITHIN_GRACE_SECONDS
        assert work.events() == ["started"]
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_an_idle_worker_only_sees_the_end_of_its_input(tmp_path: Path) -> None:
    async def run() -> None:
        work = _Run(tmp_path, "warm", INPUT_RECORDING_WORKER, reply=True)
        await asyncio.wait_for(work.task, timeout=10)
        await work.owner.release_warm()
        assert work.events() == ["run", "end-of-input"]
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_cancelled_release_stays_joined_to_the_idle_workers_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_process, "WORKER_TERMINATE_GRACE_SECONDS", 0.6)

    async def run() -> None:
        work = _Run(tmp_path, "warm", INPUT_RECORDING_WORKER, reply=True, ignoreEnd=True)
        await asyncio.wait_for(work.task, timeout=10)
        release = asyncio.create_task(work.owner.release_warm())
        await _until(lambda: "end-of-input" in work.events())
        release.cancel()
        await _cancelled(release)
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_cancellation_while_another_warm_worker_retires_leaves_none_unowned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker_process, "WORKER_TERMINATE_GRACE_SECONDS", 0.6)

    async def run() -> None:
        work = _Run(tmp_path, "warm", INPUT_RECORDING_WORKER, reply=True, ignoreEnd=True)
        # Two runs at once: the second one to finish takes the first one's place.
        second = asyncio.create_task(work.send())
        await _until(lambda: "end-of-input" in work.events())
        last = second if work.task.done() else work.task
        last.cancel()
        await _cancelled(last)
        assert work.owner.warm_worker_count == 1
        assert work.owner.active_process_count == 1
        await work.owner.release_warm()
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_cancel_for_a_finished_run_does_not_stop_the_next_one(tmp_path: Path) -> None:
    async def run() -> None:
        work = _Run(tmp_path, "warm", mode="answer")
        first = await asyncio.wait_for(work.task, timeout=10)
        assert first.result is not None
        stale = WorkerRequest("stale", "cancel", {"requestId": first.result["requestId"]})
        (process,) = work.owner.spawned
        assert process.stdin is not None
        process.stdin.write(json.dumps(stale.to_dict()).encode() + b"\n")
        second = await asyncio.wait_for(work.send(), timeout=10)
        assert second.result is not None
        assert second.result["pid"] == first.result["pid"]
        await work.owner.release_warm()
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_cancel_for_another_run_does_not_stop_the_run_in_progress(tmp_path: Path) -> None:
    async def run() -> None:
        work = _Run(tmp_path, "warm", mode="pages")
        await work.started()
        other = WorkerRequest("stale", "cancel", {"requestId": "another-run"})
        (process,) = work.owner.spawned
        assert process.stdin is not None
        process.stdin.write(json.dumps(other.to_dict()).encode() + b"\n")
        # Longer than the worker takes to read its input.
        await asyncio.sleep(0.3)
        pages = len(work.progress)
        await _until(lambda: len(work.progress) > pages)
        work.task.cancel()
        await _cancelled(work.task)
        work.assert_nothing_is_left()

    asyncio.run(run())


def test_a_malformed_message_to_an_idle_worker_ends_it(tmp_path: Path) -> None:
    async def run() -> None:
        work = _Run(tmp_path, "warm", mode="answer")
        await asyncio.wait_for(work.task, timeout=10)
        (process,) = work.owner.spawned
        assert process.stdin is not None
        process.stdin.write(b"not a message\n")
        assert await asyncio.wait_for(process.wait(), timeout=10) == 0
        await work.owner.release_warm()
        work.assert_nothing_is_left()

    asyncio.run(run())


async def _delete_after_start(
    capture: asyncio.Task[Any], cancellation: asyncio.Event, owner: WorkerProcess, record: Path
) -> None:
    """Cancel as the capture service does, the event first, then the task."""

    await _until(lambda: "started" in _events(record))
    cancellation.set()
    capture.cancel()
    assert await _cancelled(capture) < WITHIN_GRACE_SECONDS
    assert _events(record) == ["preparing", "started", "cleaned-up"]
    _assert_nothing_is_left(owner, record)


@pytest.mark.parametrize(
    ("call", "requirement_id"),
    [("run", "speech-recognition"), ("diarize", "speaker-diarization")],
)
def test_a_deleted_recording_capture_reaches_its_one_run_worker(
    tmp_path: Path, call: str, requirement_id: str
) -> None:
    source = tmp_path / "source.wav"
    source.write_bytes(b"fixture")
    record = tmp_path / "worker-record.jsonl"
    owner = WorkerProcess()
    engine = InstalledEngine(requirement_id, "fixture", ONE_RUN_WORKER, tmp_path)

    async def run() -> None:
        cancellation = asyncio.Event()
        worker_run = asyncio.create_task(
            getattr(WorkerClient(owner), call)(
                engine,
                source_path=source,
                media_type="audio/wav",
                options={"record": str(record), "mode": "quiet-pages"},
                cancel_event=cancellation,
            )
        )
        # The extractor joins every buffered recording worker this way.
        capture = asyncio.create_task(
            StandaloneRuntimeCaptureExtractor._await_worker(worker_run, cancellation)
        )
        await _delete_after_start(capture, cancellation, owner, record)

    asyncio.run(run())


@pytest.mark.parametrize(
    "page_side", [pytest.param(640, id="warm"), pytest.param(4096, id="one-run")]
)
def test_a_deleted_ocr_capture_reaches_its_worker(tmp_path: Path, page_side: int) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"fixture")
    record = tmp_path / "worker-record.jsonl"
    owner = WorkerProcess()
    engine = InstalledEngine("text-recognition", "fixture", CANCELLABLE_WORKER, tmp_path)
    raster = {"width": page_side, "height": page_side, "scale": 1, "coordinateSystem": "pixel"}

    async def run() -> None:
        cancellation = asyncio.Event()
        capture = asyncio.create_task(
            WorkerClient(owner, ocr_idle_seconds=30).run_ocr(
                engine,
                source_path=source,
                media_type="application/pdf",
                options={
                    "record": str(record),
                    "mode": "quiet-pages",
                    "pageManifest": [{"page": 1, "raster": raster}],
                },
                cancel_event=cancellation,
            )
        )
        await _delete_after_start(capture, cancellation, owner, record)

    asyncio.run(run())
