from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from capture_runtime.capture.application.streaming_capture_service import StreamingCaptureService
from capture_runtime.capture.domain.size_policy import (
    DOCUMENT_MAX_UPLOAD_BYTES,
    SourceSizePolicy,
)
from capture_runtime.capture.infrastructure.streaming_repository import StreamingRepository
from capture_runtime.clock import Clock
from capture_runtime.config import ExtractionRuntimeConfig
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    CaptureSource,
    CaptureSourceKind,
    OpenIngestion,
    PartialCapture,
    RawCapture,
    RawCaptureSegment,
    StartCapture,
    StructuringMode,
    TimeLocator,
)
from capture_runtime.diagnostic_log import configure_diagnostic_log
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
)
from capture_runtime.speech.infrastructure.progressive_capture import (
    ProgressiveCaptureProcessor,
    _ProgressiveState,
    _session_worker_launch,
    _SessionWorker,
    _with_progress,
    _worker_key,
)
from capture_runtime.speech.infrastructure.progressive_capture_event import ProgressiveCaptureEvent
from capture_runtime.speech.infrastructure.progressive_decoder import ProgressiveDecoderError
from capture_runtime.speech.infrastructure.speech_session import (
    SessionFrameDecoder,
    SessionFrameType,
    encode_error,
)
from capture_runtime.structuring.infrastructure.contracts import StructuringValidationError
from capture_runtime.structuring.infrastructure.structuring_provider import (
    FakeCaptureStructuringProvider,
)
from capture_runtime.testing.deterministic_extractor import DeterministicCaptureExtractor
from capture_runtime.worker_client import InstalledEngine


def test_progressive_worker_launch_strips_windows_extended_path_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("capture_runtime.worker_process.os.name", "nt")
    command, cwd = _session_worker_launch(Path(r"\\?\C:\capture-workbench\runtime\worker.exe"))

    assert command == [r"C:\capture-workbench\runtime\worker.exe", "session"]
    assert cwd == r"C:\capture-workbench\runtime"


def test_streaming_progress_follows_the_covered_time() -> None:
    # 0.7.1 left a streaming capture's progress unchanged until it ended.
    checkpoint = ProgressiveCaptureEvent(
        CaptureEventType.CHECKPOINT, "checkpoint", covered_until_ms=60_000
    )

    assert _with_progress(checkpoint, 120_000).progress == 0.475
    assert _with_progress(checkpoint, 30_000).progress == 0.9
    assert _with_progress(checkpoint, None).progress is None
    heartbeat = ProgressiveCaptureEvent(CaptureEventType.HEARTBEAT, "transcribing")
    assert _with_progress(heartbeat, 120_000).progress is None


def test_runtime_heartbeats_repeat_the_workers_last_stage() -> None:
    async def scenario() -> None:
        process_stdout = asyncio.StreamReader()

        def heartbeat(stage: bytes) -> bytes:
            return struct.pack(">BI", ord(SessionFrameType.HEARTBEAT.value), len(stage)) + stage

        process_stdout.feed_data(
            heartbeat(json.dumps({"stage": "loading-model"}).encode())
            + heartbeat(json.dumps({"stage": "input_ack"}).encode())
        )
        process_stdout.feed_eof()

        class Stdin:
            def write(self, _value: bytes) -> None:
                return None

            async def drain(self) -> None:
                return None

        class Process:
            stdin = Stdin()
            stdout = process_stdout
            returncode = 0

            async def wait(self) -> int:
                return 0

        worker = _SessionWorker(Process(), asyncio.create_task(asyncio.sleep(0)))
        seen: list[ProgressiveCaptureEvent] = []

        async def on_event(event: ProgressiveCaptureEvent) -> None:
            seen.append(event)

        await worker.input(DecodedAudioWindow(0, 1_000, b"pcm"), asyncio.Event(), on_event)
        assert [event.stage for event in seen] == ["loading-model"]
        assert worker._stage == "loading-model"
        await worker.close()

    asyncio.run(scenario())


class _FakeSessionWorker:
    def __init__(self) -> None:
        self.alive = True
        self.closed = False

    async def close(self) -> None:
        self.alive = False
        self.closed = True


def _warm_processor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, idle: float
) -> tuple[ProgressiveCaptureProcessor, list[_FakeSessionWorker]]:
    spawned: list[_FakeSessionWorker] = []

    async def start(*, engine, config, high_accuracy_models=None):
        spawned.append(_FakeSessionWorker())
        return spawned[-1]

    monkeypatch.setattr(_SessionWorker, "start", start)
    config = ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
        speech_worker_idle_seconds=idle,
    )
    processor = ProgressiveCaptureProcessor(
        clock=FixedClock(),
        config=config,
        engine_manager=None,  # type: ignore[arg-type]
    )
    return processor, spawned


def _engine(tmp_path: Path, name: str = "speech", content_id: str | None = None) -> InstalledEngine:
    return InstalledEngine(
        requirement_id="speech-recognition",
        artifact_version="0.7.2",
        executable=tmp_path / name / "capture-engine-speech-recognition.exe",
        model_dir=tmp_path / name / "model",
        worker_sha256="b" * 64,
        content_id=content_id,
    )


def test_a_completed_capture_leaves_its_worker_warm_for_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=60)
        engine = _engine(tmp_path)
        first = await processor._acquire(engine)
        await processor._park(_worker_key(engine, processor.config), first)  # type: ignore[arg-type]

        assert await processor._acquire(engine) is first
        assert len(spawned) == 1 and not first.closed  # type: ignore[union-attr]

        await processor._park(_worker_key(engine, processor.config), first)  # type: ignore[arg-type]
        other = await processor._acquire(_engine(tmp_path, "upgraded"))
        assert first.closed  # type: ignore[union-attr]
        assert other is spawned[1]
        await processor.shutdown()

    asyncio.run(scenario())


def test_a_warm_worker_is_not_reused_for_another_speech_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=60)
        engine = _engine(tmp_path)
        first = await processor._acquire(engine)
        await processor._park(_worker_key(engine, processor.config), first)  # type: ignore[arg-type]

        processor.config = replace(processor.config, speech_recognition_model="tea-asr-1.1-mini")
        assert await processor._acquire(engine) is spawned[1]
        assert first.closed  # type: ignore[union-attr]
        await processor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("model", "sent"), [("auto", None), ("tea-asr-1.1-mini", "tea-asr-1.1-mini")]
)
def test_a_session_worker_is_told_the_chosen_speech_model(
    tmp_path: Path, model: str, sent: str | None
) -> None:
    script = tmp_path / "session_worker.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdout.write(json.dumps(os.environ.get('CAPTURE_SESSION_SPEECH_MODEL')))\n",
        encoding="utf-8",
    )
    engine = replace(_engine(tmp_path), executable=script, model_dir=tmp_path)
    config = ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
        speech_recognition_model=model,
    )

    async def scenario() -> object:
        worker = await _SessionWorker.start(engine=engine, config=config)
        try:
            output = await worker.stdout.read()
        finally:
            await worker.close()
        return json.loads(output)

    assert asyncio.run(scenario()) == sent


def _session_worker_writing_audio(
    tmp_path: Path,
) -> tuple[InstalledEngine, ExtractionRuntimeConfig]:
    script = tmp_path / "session_worker.py"
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "directory = Path(os.environ['CAPTURE_SESSION_TEMP_DIR'])\n"
        "(directory / 'window.wav').write_bytes(b'audio')\n"
        "sys.stdout.buffer.write((str(directory) + '\\n').encode('utf-8'))\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stdin.buffer.read()\n",
        encoding="utf-8",
    )
    engine = replace(_engine(tmp_path), executable=script, model_dir=tmp_path)
    config = ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
    )
    return engine, config


def test_session_worker_close_removes_only_its_audio_directory(tmp_path: Path) -> None:
    engine, config = _session_worker_writing_audio(tmp_path)
    config.temp_dir.mkdir()
    other_audio = config.temp_dir / "other.wav"
    other_audio.write_bytes(b"other")

    async def scenario() -> None:
        worker = await _SessionWorker.start(engine=engine, config=config)
        try:
            directory = Path((await asyncio.wait_for(worker.stdout.readline(), 5)).decode().strip())
            assert directory.parent == config.temp_dir
            assert directory.name.startswith("capture-speech-session-")
            assert (directory / "window.wav").read_bytes() == b"audio"
        finally:
            await worker.close()
        assert not directory.exists()
        assert config.temp_dir.is_dir()
        assert other_audio.read_bytes() == b"other"
        await worker.close()

    asyncio.run(scenario())


def test_successive_session_workers_use_different_directories(tmp_path: Path) -> None:
    engine, config = _session_worker_writing_audio(tmp_path)
    config.temp_dir.mkdir()

    async def run_worker() -> Path:
        worker = await _SessionWorker.start(engine=engine, config=config)
        try:
            line = await asyncio.wait_for(worker.stdout.readline(), 5)
            assert line
            return Path(line.decode().strip())
        finally:
            await worker.close()

    async def scenario() -> None:
        assert await run_worker() != await run_worker()

    asyncio.run(scenario())


def test_session_worker_close_preserves_audio_if_process_does_not_exit(tmp_path: Path) -> None:
    class Process:
        stdin = stdout = object()
        returncode = None

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

        async def wait(self) -> int:
            raise TimeoutError

    directory = tmp_path / "session"
    directory.mkdir()
    audio = directory / "window.wav"
    audio.write_bytes(b"audio")

    async def scenario() -> None:
        process = Process()
        worker = _SessionWorker(
            process, asyncio.create_task(asyncio.sleep(0, result=())), temp_dir=directory
        )
        await worker.close()
        assert process.terminated and process.killed
        assert audio.read_bytes() == b"audio"

    asyncio.run(scenario())


def test_session_worker_start_failure_removes_its_directory(tmp_path: Path, monkeypatch) -> None:
    engine, config = _session_worker_writing_audio(tmp_path)

    async def fail(*args, env, **kwargs):
        directory = Path(env["CAPTURE_SESSION_TEMP_DIR"])
        assert directory.is_dir()
        raise OSError("process creation failed")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail)
    with pytest.raises(OSError, match="process creation failed"):
        asyncio.run(_SessionWorker.start(engine=engine, config=config))
    assert list(config.temp_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("required", "sent"),
    [(False, ("0", "0", "1")), (True, ("1", "1", "0"))],
)
def test_a_session_worker_is_told_the_effective_gpu_settings(
    tmp_path: Path, monkeypatch, required: bool, sent: tuple[str, str, str]
) -> None:
    # The runtime prefers the CPU and allows fallback; a capture that requires the GPU
    # overrides both for its own session worker only.
    engine, config = _session_worker_writing_audio(tmp_path)
    config = replace(config, speech_prefer_gpu=False, speech_recognition_allow_cpu_fallback=True)
    seen: list[tuple[str, str, str]] = []

    async def capture_environment(*args, env, **kwargs):
        seen.append(
            (
                env["CAPTURE_SESSION_REQUIRE_SPEECH_RECOGNITION_GPU"],
                env["CAPTURE_SESSION_PREFER_GPU"],
                env["CAPTURE_SESSION_ALLOW_CPU_FALLBACK"],
            )
        )
        raise OSError("process creation stopped by the test")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture_environment)
    with pytest.raises(OSError, match="stopped by the test"):
        asyncio.run(_SessionWorker.start(engine=engine, config=config.for_speech(required)))
    assert seen == [sent]
    assert list(config.temp_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("content_id", "variant", "sent"),
    [("cpu", "cuda", "cpu"), ("cuda", "cpu", "cuda"), (None, "cpu", None)],
)
def test_a_session_worker_is_told_the_installed_content_and_not_the_variant(
    tmp_path: Path, content_id: str | None, variant: str, sent: str | None
) -> None:
    script = tmp_path / "session_worker.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdout.write(json.dumps({\n"
        "  'model': os.environ.get('CAPTURE_SESSION_SPEECH_MODEL'),\n"
        "  'content': os.environ.get('CAPTURE_SESSION_SPEECH_CONTENT'),\n"
        "}))\n",
        encoding="utf-8",
    )
    engine = replace(
        _engine(tmp_path, content_id=content_id), executable=script, model_dir=tmp_path
    )
    config = ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
        speech_recognition_model="auto",
        speech_recognition_variant=variant,
    )

    async def scenario() -> object:
        worker = await _SessionWorker.start(engine=engine, config=config)
        try:
            output = await worker.stdout.read()
        finally:
            await worker.close()
        return json.loads(output)

    assert asyncio.run(scenario()) == {"model": None, "content": sent}


def test_a_warm_worker_is_not_reused_for_another_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=60)
        engine = _engine(tmp_path, content_id="cuda")
        first = await processor._acquire(engine)
        await processor._park(_worker_key(engine, processor.config), first)  # type: ignore[arg-type]

        other = replace(engine, content_id="cpu")
        assert await processor._acquire(other) is spawned[1]
        assert first.closed  # type: ignore[union-attr]
        await processor.shutdown()

    asyncio.run(scenario())


def test_a_warm_worker_is_not_reused_once_the_high_accuracy_unit_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Installing or removing the unit changes which model auto loads (#274).
    async def scenario() -> None:
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=60)
        engine = _engine(tmp_path, content_id="cuda")
        unit = tmp_path / "high-accuracy"
        first = await processor._acquire(engine)
        await processor._park(_worker_key(engine, processor.config), first)  # type: ignore[arg-type]

        installed = await processor._acquire(engine, processor.config, unit)
        assert installed is spawned[1] and first.closed  # type: ignore[union-attr]
        await processor._park(_worker_key(engine, processor.config, unit), installed)  # type: ignore[arg-type]
        assert await processor._acquire(engine, processor.config, unit) is installed

        await processor._park(_worker_key(engine, processor.config, unit), installed)  # type: ignore[arg-type]
        assert await processor._acquire(engine) is spawned[2]
        assert installed.closed  # type: ignore[union-attr]
        await processor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("installed", [False, True])
def test_a_session_worker_is_given_the_high_accuracy_unit_when_it_is_installed(
    tmp_path: Path, installed: bool
) -> None:
    script = tmp_path / "session_worker.py"
    script.write_text(
        "import json, os, sys\n"
        "sys.stdout.write(json.dumps(os.environ.get('CAPTURE_SESSION_HIGH_ACCURACY_MODEL_PATH')))\n",
        encoding="utf-8",
    )
    engine = replace(_engine(tmp_path, content_id="cuda"), executable=script, model_dir=tmp_path)
    unit = tmp_path / "high-accuracy"
    unit.mkdir()
    config = ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
    )

    async def scenario() -> object:
        worker = await _SessionWorker.start(
            engine=engine, config=config, high_accuracy_models=unit if installed else None
        )
        try:
            output = await worker.stdout.read()
        finally:
            await worker.close()
        return json.loads(output)

    sent = asyncio.run(scenario())
    assert (sent is not None) == installed
    if installed:
        assert Path(str(sent)).resolve() == unit.resolve()


def test_a_warm_worker_closes_when_idle_released_or_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=0.01)
        engine = _engine(tmp_path)
        key = _worker_key(engine, processor.config)
        await processor._park(key, await processor._acquire(engine))  # type: ignore[arg-type]
        await asyncio.sleep(0.1)
        assert spawned[0].closed and processor._warm is None

        processor.config = replace(processor.config, speech_worker_idle_seconds=60)
        await processor._park(key, await processor._acquire(engine))  # type: ignore[arg-type]
        await processor.release_warm_worker()
        assert spawned[1].closed and processor._warm is None

        processor.config = replace(processor.config, speech_worker_idle_seconds=0)
        await processor._park(key, await processor._acquire(engine))  # type: ignore[arg-type]
        assert spawned[2].closed and processor._warm is None

    asyncio.run(scenario())


def test_progressive_state_reorders_segments_from_overlapping_worker_events() -> None:
    source = CaptureSource(
        sha256="a" * 64,
        file_name="sample.wav",
        media_type="audio/wav",
        bytes=10,
    )
    state = _ProgressiveState(
        source=source,
        capture_id="capture-state-order",
        clock=FixedClock(),
    )
    engine = CaptureEngine(
        engine="speech-recognition",
        model="tea-asr-1.1-mini",
        digest=f"sha256:{'b' * 64}",
        device="cpu",
    )
    state.apply(
        ProgressiveCaptureEvent(
            CaptureEventType.SEGMENT,
            "extracting",
            partial_revision=1,
            covered_until_ms=120_000,
            segments=(
                RawCaptureSegment(
                    segment_id="segment-later",
                    order=0,
                    locator=TimeLocator(start_ms=110_000, end_ms=120_000),
                    text="later",
                ),
            ),
            extraction_engine=engine,
        )
    )
    state.apply(
        ProgressiveCaptureEvent(
            CaptureEventType.SEGMENT,
            "extracting",
            partial_revision=2,
            covered_until_ms=210_000,
            segments=(
                RawCaptureSegment(
                    segment_id="segment-earlier",
                    order=0,
                    locator=TimeLocator(start_ms=90_000, end_ms=100_000),
                    text="earlier",
                ),
            ),
            extraction_engine=engine,
        )
    )

    assert [segment.order for segment in state.segments] == [0, 1]
    assert [segment.text for segment in state.segments] == ["earlier", "later"]


class FixedClock(Clock):
    def __init__(self) -> None:
        self.current = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current


class FakeProgressiveProcessor:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.engine = CaptureEngine(
            engine="speech-recognition",
            model="tea-asr-1.1-mini",
            digest=f"sha256:{'a' * 64}",
            device="cpu",
        )

    async def process(self, *, capture_id, source, source_path, cancellation, sink):
        assert source_path.is_file()
        assert not cancellation.is_set()
        segment = RawCaptureSegment(
            segment_id="segment-1",
            order=0,
            locator=TimeLocator(start_ms=0, end_ms=1_000),
            text="hello streaming",
        )
        partial = PartialCapture(
            capture_id=capture_id,
            source=source,
            revision=1,
            covered_until_ms=1_000,
            segments=[segment],
            source_text=segment.text,
            extraction_engine=self.engine,
            updated_at=self.clock.now(),
        )
        await sink(
            (
                ProgressiveCaptureEvent(
                    CaptureEventType.SEGMENT,
                    "extracting",
                    partial_revision=1,
                    covered_until_ms=1_000,
                    segments=(segment,),
                    extraction_engine=self.engine,
                ),
            ),
            partial,
        )
        return RawCapture(
            source=source,
            segments=[segment],
            source_text=segment.text,
            extraction_engine=self.engine,
            created_at=self.clock.now(),
        )


class SessionEndingProcessor(FakeProgressiveProcessor):
    """Ends its session with `completed`, as the speech recognition worker does."""

    async def process(self, *, capture_id, source, source_path, cancellation, sink):
        raw = await super().process(
            capture_id=capture_id,
            source=source,
            source_path=source_path,
            cancellation=cancellation,
            sink=sink,
        )
        await sink((ProgressiveCaptureEvent(CaptureEventType.COMPLETED, "completed"),), None)
        return raw


class FailingStructurer:
    engine_identity = None

    async def structure(self, raw, *, target_language, cancel_event):
        raise StructuringValidationError("invalid generated structure", issues=[])


class FailingDecoderProcessor:
    async def process(self, *, capture_id, source, source_path, cancellation, sink):
        raise ProgressiveDecoderError("decoder failed")


def _open(
    repository: StreamingRepository,
    kind: CaptureSourceKind = CaptureSourceKind.RECORDING,
    *,
    source: bytes = b"audio-fixture",
) -> tuple[str, str]:
    digest = hashlib.sha256(source).hexdigest()
    ingestion = repository.create_ingestion(
        OpenIngestion(
            client_request_id="progressive-ingestion",
            kind=kind,
            file_name="sample.mp3" if kind is CaptureSourceKind.RECORDING else "sample.png",
            media_type="audio/mpeg" if kind is CaptureSourceKind.RECORDING else "image/png",
            total_bytes=len(source),
            source_sha256=digest,
        )
    )
    repository.append_chunk(
        ingestion.ingestion_id,
        chunk_index=0,
        byte_offset=0,
        data=source,
        sha256=digest,
        max_chunk_bytes=4 * 1024 * 1024,
        declared_total_bytes=len(source),
    )
    repository.finalize_ingestion(ingestion.ingestion_id, total_bytes=len(source), sha256=digest)
    return ingestion.ingestion_id, digest


def test_progressive_runtime_materializes_partial_raw_result_and_terminal_events(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=FakeProgressiveProcessor(clock),  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-capture",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "completed":
                break
            await asyncio.sleep(0.01)
        completed = service.get_capture(operation.capture_id)
        assert completed.status.value == "completed"
        terminal = service.terminal_result(operation.capture_id)
        assert terminal.raw.source_text == "hello streaming"
        assert terminal.result.target_text == "hello streaming"
        event_types = [
            event.event_type
            for event in repository.read_events(operation.capture_id, after_sequence=-1)
        ]
        assert CaptureEventType.SEGMENT in event_types
        assert CaptureEventType.COMPLETED in event_types
        await service.shutdown()

    handler = configure_diagnostic_log(tmp_path)
    assert handler is not None
    try:
        asyncio.run(scenario())
    finally:
        handler.close()
    log = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert log.count(" capture-ended ") == 1
    assert "capture-ended kind=recording outcome=completed code=none stage=none elapsedMs=0" in log


@pytest.mark.parametrize("exit_code", [7, 0xC0000005])
def test_progressive_worker_exit_records_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exit_code: int,
) -> None:
    expected_term = "霧禾環"

    class Decoder:
        def __init__(self, *_args, **_kwargs):
            pass

        def windows(self):
            yield from ()

    class EngineManager:
        async def resolve_active_engine(self, _requirement_id):
            return _engine(tmp_path)

    class Process:
        def __init__(self):
            self.stdin = self
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = None

        def write(self, frame: bytes) -> None:
            if frame[:1] == SessionFrameType.START.value.encode():
                assert json.loads(frame[5:])["expectedTerms"] == [expected_term]
            elif frame[:1] == SessionFrameType.FINISH.value.encode():
                self.stderr.feed_data(
                    b"capture-worker-stage:speech-model-load-cpu-failed-unknown\n"
                    b"capture-worker-stage:speech-output-empty\n"
                    b"Bearer fixture-secret-token\n" + expected_term.encode("utf-8")
                )
                self.stderr.feed_eof()
                self.stdout.feed_eof()

        async def drain(self) -> None:
            pass

        async def wait(self) -> int:
            self.returncode = exit_code
            return exit_code

    async def spawn(*_args, **_kwargs):
        return Process()

    monkeypatch.setattr(
        "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder", Decoder
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def scenario() -> None:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        processor = ProgressiveCaptureProcessor(
            clock=clock,
            config=ExtractionRuntimeConfig(
                temp_dir=tmp_path / "temp",
                max_pdf_pages=10,
                max_image_pixels=100_000,
                ocr_render_scale=2,
                max_audio_duration_ms=60_000,
                speech_prefer_gpu=True,
            ),
            engine_manager=EngineManager(),
        )
        service = StreamingCaptureService(
            repository, clock=clock, policy=policy, processor=processor
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-worker-exit",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.HOST,
                expected_terms=[expected_term],
            )
        )
        try:
            await service._tasks[operation.capture_id]
            failed = service.get_capture(operation.capture_id)
            assert failed.error is not None
            assert failed.error.code == "progressive_worker_finish_failed"
            assert failed.error.message == (
                "Progressive speech recognition worker failed while finishing the session."
            )
            # The worker's failure does not say whether its cause is transient.
            assert failed.error.retryable is False
            assert expected_term not in failed.model_dump_json(by_alias=True)
            assert all(
                expected_term not in event.model_dump_json(by_alias=True)
                for event in repository.read_events(operation.capture_id, after_sequence=0)
            )
            metadata = tmp_path / "streaming" / "captures" / operation.capture_id / "metadata.json"
            assert expected_term in metadata.read_text(encoding="utf-8")
            await service.delete_capture(operation.capture_id)
            assert not metadata.exists()
        finally:
            await service.shutdown()

    handler = configure_diagnostic_log(tmp_path)
    assert handler is not None
    try:
        asyncio.run(scenario())
    finally:
        handler.close()
    log = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert log.count(" worker-failure ") == 1
    assert (
        "worker-failure requirement=speech-recognition code=progressive_worker_finish_failed "
        f"class=exit-before-response exit={exit_code} cause=IncompleteReadError "
        "stages=speech-model-load-cpu-failed-unknown>speech-output-empty elapsedMs=0"
    ) in log
    assert "fixture-secret-token" not in log
    assert expected_term not in log
    assert expected_term not in caplog.text


@pytest.mark.parametrize(
    ("marker", "logged"),
    [
        (
            b"capture-worker-error:OSError:1455\r\n",
            "workerErrorType=OSError osErrorNumber=1455",
        ),
        # A worker built before the marker existed.
        (b"", "workerErrorType=none osErrorNumber=none"),
    ],
)
@pytest.mark.parametrize("memory_exhausted", [False, True])
def test_a_failed_session_logs_the_workers_os_error_without_changing_the_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    marker: bytes,
    logged: str,
    memory_exhausted: bool,
) -> None:
    # A session worker that ran out of memory reports its own code (#515); its log line
    # carries the same marker.
    worker_error = (
        {
            "code": "speech_recognition_memory_exhausted",
            "message": "Speech recognition ran out of memory.",
            "retryable": True,
        }
        if memory_exhausted
        else {
            "code": "session_failed",
            "message": "Speech recognition session failed at OSError after "
            "stage speech-transcription-call-complete.",
            "retryable": True,
        }
    )
    host_error = {
        **worker_error,
        "stage": "extraction",
        "message": worker_error["message"]
        if memory_exhausted
        else "Speech recognition session failed at stages "
        "speech-transcription-call-start>speech-transcription-call-complete.",
    }
    private_path = r"C:\Users\secret-user\models\aligner\model.safetensors"

    class Decoder:
        duration_ms = 1_000

        def __init__(self, *_args, **_kwargs):
            pass

        def windows(self):
            yield from ()

    class EngineManager:
        async def resolve_active_engine(self, _requirement_id):
            return _engine(tmp_path)

    class Process:
        def __init__(self):
            self.stdin = self
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode = None

        def write(self, frame: bytes) -> None:
            if frame[:1] != SessionFrameType.FINISH.value.encode():
                return
            self.stderr.feed_data(
                b"capture-worker-stage:speech-transcription-call-start\n"
                b"capture-worker-stage:speech-transcription-call-complete\n"
                + f"[WinError 1455] The paging file is too small: '{private_path}'\n".encode()
                + marker
            )
            self.stderr.feed_eof()
            self.stdout.feed_data(
                _session_frame(
                    SessionFrameType.ERROR,
                    json.dumps(worker_error).encode(),
                )
            )

        async def drain(self) -> None:
            pass

        async def wait(self) -> int:
            self.returncode = 1
            return 1

        def terminate(self) -> None:
            self.returncode = 1

    async def spawn(*_args, **_kwargs):
        return Process()

    monkeypatch.setattr(
        "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder", Decoder
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def scenario() -> None:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        processor = ProgressiveCaptureProcessor(
            clock=clock,
            config=ExtractionRuntimeConfig(
                temp_dir=tmp_path / "temp",
                max_pdf_pages=10,
                max_image_pixels=100_000,
                ocr_render_scale=2,
                max_audio_duration_ms=60_000,
                speech_prefer_gpu=True,
            ),
            engine_manager=EngineManager(),
        )
        service = StreamingCaptureService(
            repository, clock=clock, policy=policy, processor=processor
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-session-os-error",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.HOST,
            )
        )
        try:
            await service._tasks[operation.capture_id]
            failed = service.get_capture(operation.capture_id)
            assert failed.error is not None
            # What the host receives does not depend on the marker.
            assert failed.error.model_dump() == host_error
        finally:
            await service.shutdown()

    handler = configure_diagnostic_log(tmp_path)
    assert handler is not None
    try:
        asyncio.run(scenario())
    finally:
        handler.close()
    log = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert log.count(" worker-failure ") == 1
    assert (
        f"worker-failure requirement=speech-recognition code={worker_error['code']} class=worker "
        "exit=none cause=none "
        "stages=speech-transcription-call-start>speech-transcription-call-complete "
        f"elapsedMs=0 {logged}\n"
    ) in log
    assert "secret-user" not in log
    assert "paging file" not in log


def _session_frame(frame_type: SessionFrameType, payload: bytes = b"") -> bytes:
    return struct.pack(">BI", ord(frame_type.value), len(payload)) + payload


def _sealed_segment_frame() -> bytes:
    segment = RawCaptureSegment(
        segment_id="segment-1",
        order=0,
        locator=TimeLocator(start_ms=0, end_ms=1_000),
        text="hello",
    )
    engine = CaptureEngine(
        engine="speech-recognition",
        model="tea-asr-1.1-mini",
        digest=f"sha256:{'b' * 64}",
        device="cpu",
    )
    payload = json.dumps(
        {
            "partialRevision": 1,
            "coveredUntilMs": 1_000,
            "segments": [segment.model_dump(mode="json", by_alias=True)],
            "extractionEngine": engine.model_dump(mode="json", by_alias=True),
        }
    ).encode()
    return _session_frame(SessionFrameType.SEALED_SEGMENT, payload)


def test_cancelling_during_failure_diagnostics_propagates_and_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cancelling the capture while diagnostics waits on stderr must propagate.
    # That bounded wait used to swallow it and record a worker failure.
    class Decoder:
        duration_ms = 1_000

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def windows(self):
            yield from ()

    class EngineManager:
        async def resolve_active_engine(self, _requirement_id: str):
            return _engine(tmp_path)

    class Process:
        def __init__(self) -> None:
            self.stdin = self
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode: int | None = None

        def write(self, frame: bytes) -> None:
            if frame[:1] == SessionFrameType.FINISH.value.encode():
                self.stdout.feed_eof()

        async def drain(self) -> None:
            return None

        def terminate(self) -> None:
            self.returncode = 1

        def kill(self) -> None:
            self.returncode = 1

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = 1
            return self.returncode

    async def spawn(*_args: object, **_kwargs: object) -> Process:
        return Process()

    real_wait_for = asyncio.wait_for
    armed = True

    async def wait_for(fut: object, timeout: float | None = None) -> object:
        nonlocal armed
        if armed and timeout == 0.2:
            # The stderr drain is the first bounded wait on this path.
            armed = False
            running = asyncio.current_task()
            assert running is not None
            running.cancel()
        return await real_wait_for(fut, timeout)

    monkeypatch.setattr(
        "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder", Decoder
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(asyncio, "wait_for", wait_for)

    async def scenario() -> None:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        processor = ProgressiveCaptureProcessor(
            clock=clock,
            config=ExtractionRuntimeConfig(
                temp_dir=tmp_path / "temp",
                max_pdf_pages=10,
                max_image_pixels=100_000,
                ocr_render_scale=2,
                max_audio_duration_ms=60_000,
                speech_prefer_gpu=True,
            ),
            engine_manager=EngineManager(),
        )
        service = StreamingCaptureService(
            repository, clock=clock, policy=policy, processor=processor
        )
        try:
            operation = service.start_capture_use_case.execute(
                StartCapture(
                    client_request_id="cancel-during-diagnostics",
                    ingestion_id=ingestion_id,
                    structuring_mode=StructuringMode.HOST,
                )
            )
            await service._tasks[operation.capture_id]
            failed = service.get_capture(operation.capture_id)
            assert failed.error is not None
            assert failed.error.code == "capture_interrupted"
            assert armed is False
        finally:
            await service.shutdown()

    handler = configure_diagnostic_log(tmp_path)
    assert handler is not None
    try:
        asyncio.run(scenario())
    finally:
        handler.close()
    log = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert " worker-failure " not in log


def test_a_warm_workers_second_failure_reports_only_its_own_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Decoder:
        duration_ms = 1_000

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def windows(self):
            yield from ()

    class EngineManager:
        async def resolve_active_engine(self, _requirement_id: str):
            return _engine(tmp_path)

    class Process:
        def __init__(self) -> None:
            self.stdin = self
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode: int | None = None
            self.finishes = 0

        def write(self, frame: bytes) -> None:
            if frame[:1] != SessionFrameType.FINISH.value.encode():
                return
            self.finishes += 1
            if self.finishes == 1:
                self.stderr.feed_data(b"capture-worker-stage:speech-model-load-cpu-start\n")
                self.stdout.feed_data(_sealed_segment_frame())
                # The worker's completion payload, as speech_session._event_frame writes it.
                self.stdout.feed_data(
                    _session_frame(SessionFrameType.COMPLETED, b'{"stage":"completed"}')
                )
                return
            self.stderr.feed_data(b"capture-worker-stage:speech-output-empty\n")
            self.stderr.feed_eof()
            self.stdout.feed_eof()

        async def drain(self) -> None:
            return None

        def terminate(self) -> None:
            self.returncode = 1

        def kill(self) -> None:
            self.returncode = 1

        async def wait(self) -> int:
            if self.returncode is None:
                self.returncode = 1
            return self.returncode

    spawned: list[Process] = []

    async def spawn(*_args: object, **_kwargs: object) -> Process:
        spawned.append(Process())
        return spawned[-1]

    monkeypatch.setattr(
        "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder", Decoder
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def scenario() -> None:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        processor = ProgressiveCaptureProcessor(
            clock=clock,
            config=ExtractionRuntimeConfig(
                temp_dir=tmp_path / "temp",
                max_pdf_pages=10,
                max_image_pixels=100_000,
                ocr_render_scale=2,
                max_audio_duration_ms=60_000,
                speech_prefer_gpu=True,
            ),
            engine_manager=EngineManager(),
        )
        service = StreamingCaptureService(
            repository, clock=clock, policy=policy, processor=processor
        )
        try:
            first = service.start_capture_use_case.execute(
                StartCapture(
                    client_request_id="warm-worker-first",
                    ingestion_id=ingestion_id,
                    structuring_mode=StructuringMode.HOST,
                )
            )
            await service._tasks[first.capture_id]
            assert processor._warm is not None
            tail = processor._warm.worker._stderr_tail
            assert tail is not None
            for _ in range(50):
                if b"speech-model-load-cpu-start" in tail:
                    break
                await asyncio.sleep(0)
            assert b"speech-model-load-cpu-start" in tail

            second = service.start_capture_use_case.execute(
                StartCapture(
                    client_request_id="warm-worker-second",
                    ingestion_id=ingestion_id,
                    structuring_mode=StructuringMode.HOST,
                )
            )
            await service._tasks[second.capture_id]
            failed = service.get_capture(second.capture_id)
            assert failed.error is not None
            assert failed.status.value == "failed"
            assert len(spawned) == 1
        finally:
            await service.shutdown()

    handler = configure_diagnostic_log(tmp_path)
    assert handler is not None
    try:
        asyncio.run(scenario())
    finally:
        handler.close()
    log = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert log.count(" worker-failure ") == 1
    assert "stages=speech-output-empty " in log
    assert "speech-model-load-cpu-start" not in log


def test_an_audio_capture_first_releases_a_warm_ocr_worker(tmp_path: Path) -> None:
    # A warm OCR worker holds DirectML sessions in GPU memory that speech needs.
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        released: list[bool] = []

        class Extractor:
            async def release_warm_workers(self) -> None:
                released.append(True)

        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=FakeProgressiveProcessor(clock),  # type: ignore[arg-type]
            extractor=Extractor(),  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="audio-after-ocr",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "completed":
                break
            await asyncio.sleep(0.01)
        assert service.get_capture(operation.capture_id).status.value == "completed"
        assert released == [True]
        await service.shutdown()

    asyncio.run(scenario())


def test_progressive_runtime_does_not_publish_the_session_end_as_the_capture_end(
    tmp_path: Path,
) -> None:
    # 0.7.1 streamed the session's `completed` while the capture was still
    # extracting, so hosts that stop at `completed` read a stale snapshot.
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=SessionEndingProcessor(clock),  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-host-capture",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.HOST,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "awaiting_structuring":
                break
            await asyncio.sleep(0.01)
        assert service.get_capture(operation.capture_id).status.value == "awaiting_structuring"
        events = repository.read_events(operation.capture_id, after_sequence=-1)
        assert CaptureEventType.COMPLETED not in [event.event_type for event in events]
        assert (events[-1].event_type, events[-1].stage) == (
            CaptureEventType.CHECKPOINT,
            "awaiting_structuring",
        )
        await service.shutdown()

    asyncio.run(scenario())


def test_progressive_runtime_preserves_structuring_phase_failure_after_raw_materialization(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=FakeProgressiveProcessor(clock),  # type: ignore[arg-type]
            structurer=FailingStructurer(),  # type: ignore[arg-type]
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-structuring-failure",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "failed":
                break
            await asyncio.sleep(0.01)
        failed = service.get_capture(operation.capture_id)
        assert failed.status.value == "failed"
        assert failed.error is not None
        assert failed.error.code == "structuring_invalid_output"
        assert failed.error.stage == "structuring"
        assert repository.read_raw(operation.capture_id).source_text == "hello streaming"
        await service.shutdown()

    asyncio.run(scenario())


def test_progressive_runtime_exposes_bounded_decoder_failure(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=FailingDecoderProcessor(),  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="progressive-decoder-failure",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "failed":
                break
            await asyncio.sleep(0.01)
        failed = service.get_capture(operation.capture_id)
        assert failed.status.value == "failed"
        assert failed.error is not None
        assert failed.error.code == "progressive_decode_failed"
        assert failed.error.stage == "extraction"
        await service.shutdown()

    asyncio.run(scenario())


def test_streaming_runtime_fails_when_audio_processor_is_unavailable(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=None,
            extractor=DeterministicCaptureExtractor(clock),
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="missing-audio-processor",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "failed":
                break
            await asyncio.sleep(0.01)
        failed = service.get_capture(operation.capture_id)
        assert failed.status.value == "failed"
        assert failed.error is not None
        assert failed.error.code == "extraction_runtime_unavailable"
        assert failed.error.retryable is False
        assert failed.error.stage == "extraction"
        await service.shutdown()

    asyncio.run(scenario())


class LanguageRecordingProcessor(FakeProgressiveProcessor):
    def __init__(self, clock: Clock) -> None:
        super().__init__(clock)
        self.languages: list[str | None] = []

    async def process(self, *, spoken_language=None, **kwargs):
        self.languages.append(spoken_language)
        return await super().process(**kwargs)


async def _finish(service: StreamingCaptureService, capture_id: str) -> str:
    for _ in range(100):
        status = service.get_capture(capture_id).status.value
        if status in {"completed", "failed"}:
            return status
        await asyncio.sleep(0.01)
    return service.get_capture(capture_id).status.value


@pytest.mark.parametrize("language", [None, "ja"])
def test_an_audio_capture_hands_its_spoken_language_to_recognition(
    tmp_path: Path, language: str | None
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        processor = LanguageRecordingProcessor(clock)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=processor,  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="spoken-language",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
                spoken_language=language,
            )
        )
        assert await _finish(service, operation.capture_id) == "completed"
        assert processor.languages == [language]
        await service.shutdown()

    asyncio.run(scenario())


def test_a_spoken_language_on_a_non_audio_capture_fails_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository, CaptureSourceKind.IMAGE)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=LanguageRecordingProcessor(clock),  # type: ignore[arg-type]
            extractor=DeterministicCaptureExtractor(clock),
            structurer=FakeCaptureStructuringProvider(clock),
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="spoken-language-image",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
                spoken_language="ja",
            )
        )
        assert await _finish(service, operation.capture_id) == "failed"
        failed = service.get_capture(operation.capture_id)
        assert failed.error is not None
        assert failed.error.code == "invalid_spoken_language"
        await service.shutdown()

    asyncio.run(scenario())


def test_start_capture_accepts_only_listed_spoken_languages() -> None:
    for language in ("jp", "JA", "japanese", ""):
        with pytest.raises(ValueError):
            StartCapture(
                client_request_id="spoken-language-invalid",
                ingestion_id="ingestion",
                structuring_mode=StructuringMode.RUNTIME,
                spoken_language=language,
            )


def test_deterministic_audio_extractor_does_not_leak_pdf_page_scope() -> None:
    async def scenario() -> None:
        clock = FixedClock()
        content = b"ID3CAPTURE_TEXT:deterministic audio"
        source = CaptureSource(
            sha256=hashlib.sha256(content).hexdigest(),
            file_name="sample.mp3",
            media_type="audio/mpeg",
            bytes=len(content),
        )
        extraction = await DeterministicCaptureExtractor(clock).extract(
            content,
            source,
            asyncio.Event(),
        )
        assert extraction.raw.ocr_page_scope is None

    asyncio.run(scenario())


def test_session_worker_sinks_worker_heartbeat_before_input_ack() -> None:
    async def scenario() -> None:
        process_stdout = asyncio.StreamReader()

        def heartbeat(stage: bytes) -> bytes:
            return struct.pack(">BI", ord(SessionFrameType.HEARTBEAT.value), len(stage)) + stage

        process_stdout.feed_data(
            heartbeat(json.dumps({"stage": "transcribing"}).encode())
            + heartbeat(json.dumps({"stage": "input_ack"}).encode())
        )
        process_stdout.feed_eof()

        class Stdin:
            def write(self, _value: bytes) -> None:
                return None

            async def drain(self) -> None:
                return None

        class Process:
            stdin = Stdin()
            stdout = process_stdout
            returncode = 0

            async def wait(self) -> int:
                return 0

        worker = _SessionWorker(Process(), asyncio.create_task(asyncio.sleep(0)))
        seen: list[ProgressiveCaptureEvent] = []

        async def on_event(event: ProgressiveCaptureEvent) -> None:
            seen.append(event)

        events = await worker.input(
            DecodedAudioWindow(0, 1_000, b"pcm"),
            asyncio.Event(),
            on_event,
        )
        assert [event.stage for event in seen] == ["transcribing"]
        assert events == [seen[0]]
        await worker.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("language", [None, "ja"])
def test_session_start_names_the_spoken_language_only_when_given(language: str | None) -> None:
    async def scenario() -> list[bytes]:
        written: list[bytes] = []

        class Stdin:
            def write(self, value: bytes) -> None:
                written.append(value)

            async def drain(self) -> None:
                return None

        class Process:
            stdin = Stdin()
            stdout = asyncio.StreamReader()
            returncode = 0

            async def wait(self) -> int:
                return 0

        worker = _SessionWorker(Process(), asyncio.create_task(asyncio.sleep(0)))
        source = CaptureSource(
            sha256="a" * 64, file_name="sample.mp3", media_type="audio/mpeg", bytes=10
        )
        await worker.begin(capture_id="capture-1", source=source, spoken_language=language)
        await worker.close()
        return written

    written = asyncio.run(scenario())
    frame = next(iter(SessionFrameDecoder().feed(b"".join(written))))
    assert frame.frame_type is SessionFrameType.START
    start = json.loads(frame.payload)
    assert start.get("spokenLanguage") == language
    assert ("spokenLanguage" in start) is (language is not None)


def test_a_capture_started_while_an_engine_is_uninstalled_waits_for_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=FakeProgressiveProcessor(clock),  # type: ignore[arg-type]
            structurer=FakeCaptureStructuringProvider(clock),
        )
        assert service.hold_new_captures()
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="capture-during-uninstall",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        await asyncio.sleep(0.05)
        assert service.get_capture(operation.capture_id).status.value == "extracting"
        # An active capture keeps the next uninstall from holding captures.
        assert service.hold_new_captures() is False

        service.resume_captures()
        for _ in range(100):
            if service.get_capture(operation.capture_id).status.value == "completed":
                break
            await asyncio.sleep(0.01)
        assert service.get_capture(operation.capture_id).status.value == "completed"
        await service.shutdown()

    asyncio.run(scenario())


class _ScriptedSessionWorker:
    """A session worker that covers one second of the recording per window."""

    alive = True

    def __init__(self, engine: CaptureEngine) -> None:
        self.engine = engine
        self.covered = 0

    async def begin(self, *, capture_id, source, **speech_options) -> None:
        return None

    async def input(self, window, cancellation, on_event):
        self.covered = window.end_ms
        segment = RawCaptureSegment(
            segment_id=f"segment-{window.end_ms}",
            order=0,
            locator=TimeLocator(start_ms=window.start_ms, end_ms=window.end_ms),
            text=f"words until {window.end_ms}",
        )
        event = ProgressiveCaptureEvent(
            CaptureEventType.SEGMENT,
            "extracting",
            partial_revision=window.end_ms // 1_000,
            covered_until_ms=window.end_ms,
            segments=(segment,),
            extraction_engine=self.engine,
        )
        await on_event(event)
        return [event]

    async def finish(self, cancellation, on_event):
        events = [ProgressiveCaptureEvent(CaptureEventType.COMPLETED, "completed")]
        await on_event(events[0])
        return events

    async def close(self) -> None:
        self.alive = False


class _ThreeWindowDecoder:
    def __init__(self, *_args, **_kwargs) -> None:
        self.windows_list = [
            DecodedAudioWindow(start, start + 1_000, b"pcm") for start in (0, 1_000, 2_000)
        ]

    duration_ms = 4_000

    def windows(self):
        yield from self.windows_list


def test_an_audio_capture_reports_its_duration_and_covered_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosts show 12:04 / 41:30: covered time grows against the probed length."""

    async def scenario() -> None:
        clock = FixedClock()
        processor, _spawned = _warm_processor(tmp_path, monkeypatch, idle=0)
        engine_identity = FakeProgressiveProcessor(clock).engine

        async def start(*, engine, config, high_accuracy_models=None):
            return _ScriptedSessionWorker(engine_identity)

        async def resolve(_requirement_id):
            return _engine(tmp_path)

        monkeypatch.setattr(_SessionWorker, "start", start)
        monkeypatch.setattr(processor, "_resolve_engine", lambda: resolve("speech-recognition"))
        monkeypatch.setattr(
            "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder",
            _ThreeWindowDecoder,
        )
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=processor,
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="duration-capture",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.HOST,
            )
        )
        for _ in range(200):
            if service.get_capture(operation.capture_id).status.value == "awaiting_structuring":
                break
            await asyncio.sleep(0.01)
        current = service.get_capture(operation.capture_id)
        assert current.status.value == "awaiting_structuring"
        assert (current.duration_ms, current.covered_until_ms) == (4_000, 3_000)
        assert (current.pages_done, current.pages_total) == (None, None)
        timed = [
            (event.covered_until_ms, event.duration_ms)
            for event in repository.read_events(operation.capture_id, after_sequence=-1)
            if event.covered_until_ms is not None
        ]
        assert timed == [(1_000, 4_000), (2_000, 4_000), (3_000, 4_000)]
        await service.shutdown()

        reloaded = StreamingRepository(
            tmp_path / "streaming",
            clock=clock,
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        reloaded.initialize()
        again = reloaded.get_capture(operation.capture_id)
        assert (again.duration_ms, again.covered_until_ms) == (4_000, 3_000)

    asyncio.run(scenario())


@pytest.mark.parametrize("limit_ms", [60_000, 1_500])
def test_finalized_ingestion_decodes_without_spool_and_maps_duration_overflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit_ms: int,
) -> None:
    import io
    import wave
    from contextlib import closing

    import capture_runtime.speech.infrastructure.progressive_capture as capture_module

    async def scenario() -> None:
        processor, _ = _warm_processor(tmp_path, monkeypatch, idle=0)
        processor.config = replace(processor.config, max_audio_duration_ms=limit_ms)
        identity = FakeProgressiveProcessor(FixedClock()).engine
        pulls = 0
        original_windows = capture_module.PyAVFileDecoder.windows

        def observed_windows(decoder):
            nonlocal pulls
            with closing(original_windows(decoder)) as windows:
                for window in windows:
                    pulls += 1
                    yield window

        monkeypatch.setattr(capture_module.PyAVFileDecoder, "windows", observed_windows)

        class Worker(_ScriptedSessionWorker):
            async def input(self, window, cancellation, on_event):
                # The decoder must wait while the consumer owns this window.
                pending_before = pulls
                await asyncio.sleep(0.01)
                assert pulls == pending_before
                assert not list(tmp_path.rglob("*.spool"))
                return await super().input(window, cancellation, on_event)

        async def start(*, engine, config, high_accuracy_models=None):
            return Worker(identity)

        async def resolve():
            return _engine(tmp_path)

        monkeypatch.setattr(_SessionWorker, "start", start)
        monkeypatch.setattr(processor, "_resolve_engine", resolve)
        monkeypatch.setattr(capture_module, "DEFAULT_WINDOW_MS", 1_000)
        monkeypatch.setattr(capture_module, "DEFAULT_OVERLAP_MS", 200)
        content = io.BytesIO()
        with wave.open(content, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16_000)
            audio.writeframes(bytes(16_000 * 2 * 3))
        repository = StreamingRepository(
            tmp_path / "streaming",
            clock=FixedClock(),
            retention_hours=4,
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
        )
        repository.initialize()
        ingestion_id, _ = _open(repository, source=content.getvalue())
        service = StreamingCaptureService(
            repository,
            clock=FixedClock(),
            policy=SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES),
            processor=processor,
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="finalized-recording",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.HOST,
            )
        )
        try:
            for _ in range(200):
                current = service.get_capture(operation.capture_id)
                if current.status.value in {"awaiting_structuring", "failed"}:
                    break
                await asyncio.sleep(0.01)
            if limit_ms == 60_000:
                assert current.status.value == "awaiting_structuring"
                assert current.covered_until_ms == 3_000
                assert current.duration_ms == 3_000
            else:
                assert current.status.value == "failed"
                assert current.error is not None
                assert (current.error.code, current.error.stage, current.error.retryable) == (
                    "worker_failed",
                    "extraction",
                    False,
                )
                assert current.covered_until_ms >= 1_000
            assert not list(tmp_path.rglob("*.spool"))
        finally:
            await service.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel_count", [1, 2, 3])
def test_cancelling_during_decode_joins_the_decoder_and_releases_source(
    tmp_path, monkeypatch, cancel_count
):
    import threading
    import wave
    from contextlib import suppress

    import av

    async def scenario():
        path = tmp_path / "recording.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16_000)
            audio.writeframes(bytes(16_000 * 2 * 3))
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=0)

        async def begin(self, **_kwargs):
            return None

        monkeypatch.setattr(_FakeSessionWorker, "begin", begin, raising=False)

        async def resolve():
            return _engine(tmp_path)

        monkeypatch.setattr(processor, "_resolve_engine", resolve)
        original_open = av.open
        entered = threading.Event()
        released = threading.Event()
        closed = threading.Event()
        close_count = 0
        worker_close_count = 0
        generators = []
        from capture_runtime.speech.infrastructure.progressive_decoder import PyAVFileDecoder

        original_windows = PyAVFileDecoder.windows
        original_close = _FakeSessionWorker.close

        def windows(decoder):
            generator = original_windows(decoder)
            generators.append(generator)
            return generator

        async def close_worker(worker):
            nonlocal worker_close_count
            worker_close_count += 1
            assert closed.is_set()
            await original_close(worker)

        monkeypatch.setattr(PyAVFileDecoder, "windows", windows)
        monkeypatch.setattr(_FakeSessionWorker, "close", close_worker)

        class Container:
            def __init__(self):
                self.container = original_open(str(path))
                self.streams = self.container.streams
                self.duration = self.container.duration

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                nonlocal close_count
                close_count += 1
                self.container.close()
                closed.set()

            def decode(self, stream):
                for frame in self.container.decode(stream):
                    entered.set()
                    assert released.wait(5)
                    yield frame

        monkeypatch.setattr(av, "open", lambda *_args: Container())

        async def sink(_events, _partial):
            return None

        task = asyncio.create_task(
            processor.process(
                capture_id="cancel-decode",
                source=CaptureSource(
                    sha256="a" * 64,
                    file_name="recording.wav",
                    media_type="audio/wav",
                    bytes=path.stat().st_size,
                ),
                source_path=path,
                cancellation=asyncio.Event(),
                sink=sink,
            )
        )
        try:
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            for _ in range(cancel_count):
                task.cancel()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            assert not task.done()
            released.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert closed.is_set() and close_count == 1
            assert not generators[0].gi_running
            assert generators[0].gi_frame is None
            assert spawned[0].closed and worker_close_count == 1
            path.unlink()
        finally:
            released.set()
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await processor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("strict_first", [True, False])
@pytest.mark.parametrize("same_settings", [True, False])
def test_progressive_gpu_policy_is_local_and_controls_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict_first: bool, same_settings: bool
) -> None:
    async def scenario() -> None:
        processor, _ = _warm_processor(tmp_path, monkeypatch, idle=60)
        original = replace(
            processor.config,
            speech_prefer_gpu=same_settings,
            speech_recognition_allow_cpu_fallback=not same_settings,
        )
        processor.config = original
        starts: list[ExtractionRuntimeConfig] = []

        async def start(*, engine, config, high_accuracy_models=None):
            starts.append(config)
            identity = FakeProgressiveProcessor(FixedClock()).engine
            return _ScriptedSessionWorker(identity.model_copy(update={"device": "cuda"}))

        async def resolve():
            return _engine(tmp_path, content_id="cuda")

        async def sink(*args):
            pass

        monkeypatch.setattr(processor, "_resolve_engine", resolve)
        monkeypatch.setattr(_SessionWorker, "start", start)
        monkeypatch.setattr(
            "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder",
            _ThreeWindowDecoder,
        )
        source = CaptureSource(
            sha256="a" * 64, file_name="sample.mp3", media_type="audio/mpeg", bytes=10
        )
        try:
            sequence = [True, True, None, False] if strict_first else [None, False, True, True]
            for index, required in enumerate(sequence):
                await processor.process(
                    capture_id=f"capture-{index}",
                    source=source,
                    source_path=tmp_path / "sample.mp3",
                    cancellation=asyncio.Event(),
                    sink=sink,
                    **({} if required is None else {"require_speech_recognition_gpu": required}),
                )
                assert processor.config is original
            assert len(starts) == 2
            strict, normal = starts if strict_first else starts[::-1]
            assert strict.require_speech_recognition_gpu
            assert strict.speech_prefer_gpu and not strict.speech_recognition_allow_cpu_fallback
            assert normal == original and not normal.require_speech_recognition_gpu
        finally:
            await processor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("case", "speakers"),
    [
        ("cpu", False),
        ("session", False),
        ("image", False),
        ("available", False),
        ("available", True),
        ("hidden", False),
        ("hidden", True),
    ],
)
def test_required_speech_gpu_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, speakers: bool
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        kind = CaptureSourceKind.IMAGE if case == "image" else CaptureSourceKind.RECORDING
        ingestion_id, _ = _open(repository, kind, source=b"ID3CAPTURE_TEXT:fixture")
        processor, spawned = _warm_processor(tmp_path, monkeypatch, idle=60)

        async def resolve():
            return _engine(tmp_path, content_id="cpu" if case == "cpu" else "cuda")

        if case == "session":
            monkeypatch.setattr(
                "capture_runtime.speech.infrastructure.progressive_capture.PyAVFileDecoder",
                _ThreeWindowDecoder,
            )
            monkeypatch.setattr(_SessionWorker, "start", _unavailable_session)

        monkeypatch.setattr(processor, "_resolve_engine", resolve)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=policy,
            processor=processor if case in {"cpu", "session"} else None,
            extractor=DeterministicCaptureExtractor(
                clock, speech_gpu_available=case == "available"
            ),
        )
        try:
            operation = service.start_capture_use_case.execute(
                StartCapture(
                    client_request_id="required-speech-gpu",
                    ingestion_id=ingestion_id,
                    structuring_mode=StructuringMode.HOST,
                    identify_speakers=speakers,
                    require_speech_recognition_gpu=True,
                )
            )
            await service._tasks[operation.capture_id]
            current = service.get_capture(operation.capture_id)
            assert not spawned
            if case == "available":
                assert current.status.value == "awaiting_structuring"
                assert service.raw(operation.capture_id).extraction_engine.device == "cuda"
                return
            assert current.error is not None
            assert current.error.code == (
                "invalid_speech_recognition_gpu_requirement"
                if case == "image"
                else "speech_recognition_gpu_unavailable"
            )
            assert current.error.stage == "extraction" and not current.error.retryable
        finally:
            await service.shutdown()

    asyncio.run(scenario())


async def _unavailable_session(
    *,
    engine: InstalledEngine,
    config: ExtractionRuntimeConfig,
    high_accuracy_models: Path | None = None,
):
    assert config.require_speech_recognition_gpu and engine.content_id == "cuda"

    class Process:
        returncode = 0

        def __init__(self):
            self.stdin = self
            self.stdout = asyncio.StreamReader()

        def write(self, frame: bytes) -> None:
            if frame[:1] == SessionFrameType.INPUT.value.encode():
                self.stdout.feed_data(
                    encode_error("speech_recognition_gpu_unavailable", "No GPU.", retryable=False)
                )

        async def drain(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    return _SessionWorker(Process(), asyncio.create_task(asyncio.sleep(0)))
