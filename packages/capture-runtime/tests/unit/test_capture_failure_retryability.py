"""Every capture failure states whether trying it again can succeed (#525).

`retryable` is true only when the same capture, with the same input and
environment, may succeed when tried again. The failure code registry holds the
value of each code; the tests drive the failure paths that produce a code
where the suite can, and otherwise check the registry and the helper the
call site uses.
"""

from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from capture_runtime._pdf_source import PdfPageSelectionError
from capture_runtime.capture.application.streaming_capture_service import StreamingCaptureService
from capture_runtime.capture.domain.size_policy import DOCUMENT_MAX_UPLOAD_BYTES, SourceSizePolicy
from capture_runtime.capture.infrastructure.capture_extraction import (
    OcrSourcePreflightError,
    RecordingWorkerFailure,
)
from capture_runtime.capture.infrastructure.streaming_repository import (
    StreamingRepository,
    StreamingTransitionError,
)
from capture_runtime.contracts import (
    OperationFailure,
    StartCapture,
    StructuringMode,
)
from capture_runtime.ocr.infrastructure import ocr_projection
from capture_runtime.ocr.infrastructure.ocr_projection import (
    OcrEngineFailure,
    OcrEngineRequest,
    OcrEngineRun,
    OcrPageManifest,
    OcrPipeline,
    OcrTerminalOutcome,
)
from capture_runtime.problem_registry import (
    DEFAULT_FAILURE_CODE_REGISTRY,
    ProblemRegistryError,
    failure_retryable,
)
from capture_runtime.processing_error import CaptureProcessingError
from capture_runtime.provisioning.infrastructure.engine_installation import (
    ExtractionRuntimeUnavailableError,
    RequirementResolutionTimeoutError,
    SpeechModelNotInstalledError,
)
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
    ProgressiveAudioError,
    ProgressiveSessionEvent,
)
from capture_runtime.speech.infrastructure.progressive_capture import _reported_retryable
from capture_runtime.speech.infrastructure.progressive_decoder import ProgressiveDecoderError
from capture_runtime.speech.infrastructure.speech_session import (
    MAX_SESSION_FRAME_PAYLOAD,
    SessionFrame,
    SessionFrameDecoder,
    SessionFrameType,
    SpeechSessionProtocol,
    SpeechSessionProtocolError,
    encode_audio_input,
    encode_control,
    encode_credit,
)
from capture_runtime.structuring.infrastructure.ollama.lifecycle_impl import RuntimeUnavailableError
from capture_runtime.structuring.infrastructure.structuring import StructuringValidationError
from capture_runtime.worker_process import WorkerFailureDiagnostics
from tests.integration.test_speech_session import FakeBackend, _start
from tests.integration.test_streaming_progressive import (
    FakeProgressiveProcessor,
    FixedClock,
    _open,
)
from tests.unit.test_ocr_projection import _streaming_request
from tests.unit.test_recording_worker_failures import _persisted_failure
from tests.unit.test_speaker_extraction import AUDIO

# The decision for every registered failure code. None: each failure states it
# where it fails (installation jobs, and a capture code whose causes differ).
EXPECTED_RETRYABLE: dict[str, bool | None] = {
    # Capture: input and request
    "ingestion_source_unavailable": False,
    "unsupported_media_type": False,
    "source_kind_mismatch": False,
    "invalid_pdf_page_selection": False,
    "invalid_speaker_identification": False,
    "invalid_spoken_language": False,
    # Capture: extraction
    "capture_interrupted": True,
    "extraction_failed": False,
    "extraction_output_invalid": False,
    "extraction_no_text": False,
    "extraction_runtime_unavailable": False,
    "requirement_unavailable": None,
    "speech_recognition_worker_failed": False,
    "speaker_identification_worker_failed": False,
    "worker_failed": False,
    "ocr_source_preflight_failed": False,
    "ocr_no_text": False,
    "ocr_page_failed": False,
    "ocr_worker_failed": False,
    "ocr_worker_protocol": False,
    "ocr_worker_timeout": True,
    "ocr_runtime_unavailable": False,
    # Capture: progressive transcription
    "progressive_decode_failed": False,
    "progressive_decoder_init_failed": False,
    "progressive_engine_resolution_failed": False,
    "progressive_event_persist_failed": False,
    "progressive_partial_invalid": False,
    "progressive_session_failed": False,
    "progressive_stall": True,
    "progressive_worker_event_invalid": False,
    "progressive_worker_exit": False,
    "progressive_worker_finish_failed": False,
    "progressive_worker_frame_read_failed": False,
    "progressive_worker_input_failed": False,
    "progressive_worker_start_failed": False,
    "session_backpressure": True,
    "session_cancelled": True,
    "session_closed": False,
    "session_conflict": False,
    "session_credit_invalid": False,
    "session_credit_required": False,
    "session_failed": True,
    "session_frame_invalid": False,
    "session_frame_too_large": False,
    "session_input_invalid": False,
    "session_json_invalid": False,
    "session_not_started": False,
    "session_start_invalid": False,
    # Capture: structuring by the runtime
    "structuring_failed": False,
    "structuring_invalid_output": False,
    # Installation and structuring model installation
    "installation_cancelled": None,
    "runtime_restarted": None,
    "manual_action_required": None,
    "installation_failed": None,
    "installation_timeout": None,
    "installation_io_failed": None,
    "installation_unexpected": None,
    "direct_model_retries_exhausted": None,
    "direct_model_checksum": None,
    "worker_archive_integrity": None,
    "engine_probe_failed": None,
}
FIXED = sorted(code for code, value in EXPECTED_RETRYABLE.items() if value is not None)


def test_every_failure_code_has_a_retryability_decision() -> None:
    # A new code fails here until it is decided in the registry and listed above.
    registered = {
        code: definition.retryable
        for code, definition in DEFAULT_FAILURE_CODE_REGISTRY.definitions.items()
    }
    assert registered == EXPECTED_RETRYABLE


@pytest.mark.parametrize("code", FIXED)
def test_a_code_with_one_decision_reports_it(code: str) -> None:
    assert failure_retryable(code) is EXPECTED_RETRYABLE[code]
    failure = CaptureProcessingError.from_registry("A synthetic failure.", code=code)
    assert (failure.code, failure.retryable) == (code, EXPECTED_RETRYABLE[code])


@pytest.mark.parametrize(
    "code", ["requirement_unavailable", "installation_failed", "not_a_registered_code"]
)
def test_a_code_decided_per_failure_has_no_registry_value(code: str) -> None:
    with pytest.raises(ProblemRegistryError):
        failure_retryable(code)


def test_the_retryability_is_not_in_the_wire_entry() -> None:
    for entry in DEFAULT_FAILURE_CODE_REGISTRY.as_dicts():
        assert set(entry) == {"code", "message"}


def _validation_error() -> ValidationError:
    try:
        OperationFailure.model_validate({})
    except ValidationError as error:
        return error
    raise AssertionError("an empty failure must not validate")


def _recording_worker_failure(code: str) -> RecordingWorkerFailure:
    diagnostics = WorkerFailureDiagnostics(stage_sequence=(), failure_class="worker")
    return RecordingWorkerFailure(code, diagnostics)  # type: ignore[arg-type]


# What a recording capture's extraction raises, and the failure the host reads.
EXTRACTION_FAILURES: list[tuple[str, Any, str, bool]] = [
    ("interrupted", asyncio.CancelledError(), "capture_interrupted", True),
    ("preflight", OcrSourcePreflightError(), "ocr_source_preflight_failed", False),
    (
        "speech worker",
        _recording_worker_failure("speech_recognition_worker_failed"),
        "speech_recognition_worker_failed",
        False,
    ),
    (
        "speaker worker",
        _recording_worker_failure("speaker_identification_worker_failed"),
        "speaker_identification_worker_failed",
        False,
    ),
    ("page selection", PdfPageSelectionError("page 9"), "invalid_pdf_page_selection", False),
    ("invalid extraction", StructuringValidationError("bad"), "extraction_failed", False),
    ("model not installed", SpeechModelNotInstalledError("x"), "requirement_unavailable", False),
    ("not installed", ExtractionRuntimeUnavailableError("x"), "requirement_unavailable", False),
    (
        "engine check timeout",
        RequirementResolutionTimeoutError("speech-recognition"),
        "requirement_unavailable",
        True,
    ),
    ("runtime unavailable", RuntimeUnavailableError("x"), "requirement_unavailable", False),
    ("decode", ProgressiveDecoderError("x"), "progressive_decode_failed", False),
    ("output invalid", _validation_error(), "extraction_output_invalid", False),
    ("session", ProgressiveAudioError("x"), "progressive_session_failed", False),
    ("transition", StreamingTransitionError("x"), "extraction_failed", False),
    ("unexpected", RuntimeError("x"), "extraction_failed", False),
    (
        "processing",
        CaptureProcessingError.from_registry("stalled", code="progressive_stall"),
        "progressive_stall",
        True,
    ),
]


@pytest.mark.parametrize(
    ("raised", "code", "retryable"),
    [case[1:] for case in EXTRACTION_FAILURES],
    ids=[case[0] for case in EXTRACTION_FAILURES],
)
def test_an_extraction_failure_reports_its_decision(
    tmp_path: Path, raised: BaseException, code: str, retryable: bool
) -> None:
    failure = _persisted_failure(tmp_path, raised)
    assert (failure.code, failure.retryable) == (code, retryable)
    if EXPECTED_RETRYABLE[code] is not None:
        assert failure.retryable is EXPECTED_RETRYABLE[code]


class _RaisingStructurer:
    engine_identity = None

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def structure(self, raw: Any, *, target_language: Any, cancel_event: Any) -> Any:
        raise self._error


STRUCTURING_FAILURES: list[tuple[str, BaseException, str, bool]] = [
    ("invalid output", StructuringValidationError("bad"), "structuring_invalid_output", False),
    ("invalid model", _validation_error(), "structuring_invalid_output", False),
    ("provider unavailable", RuntimeUnavailableError("x"), "requirement_unavailable", False),
    ("transition", StreamingTransitionError("x"), "structuring_failed", False),
    ("unexpected", RuntimeError("x"), "structuring_failed", False),
]


@pytest.mark.parametrize(
    ("raised", "code", "retryable"),
    [case[1:] for case in STRUCTURING_FAILURES],
    ids=[case[0] for case in STRUCTURING_FAILURES],
)
def test_a_runtime_structuring_failure_reports_its_decision(
    tmp_path: Path, raised: BaseException, code: str, retryable: bool
) -> None:
    async def scenario() -> OperationFailure:
        clock = FixedClock()
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository, source=AUDIO)
        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=policy,
            processor=FakeProgressiveProcessor(clock),  # type: ignore[arg-type]
            structurer=_RaisingStructurer(raised),  # type: ignore[arg-type]
        )
        operation = service.start_capture_use_case.execute(
            StartCapture(
                client_request_id="structuring-failure",
                ingestion_id=ingestion_id,
                structuring_mode=StructuringMode.RUNTIME,
            )
        )
        await asyncio.gather(service._tasks[operation.capture_id], return_exceptions=True)
        failed = service.get_capture(operation.capture_id)
        await service.shutdown()
        assert failed.error is not None
        return failed.error

    failure = asyncio.run(scenario())
    assert (failure.code, failure.stage, failure.retryable) == (code, "structuring", retryable)


@pytest.mark.parametrize("kind", ["timeout", "protocol", "worker", "unavailable"])
def test_an_ocr_worker_failure_reports_its_decision(kind: str) -> None:
    manifest = (OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),)

    class FailingEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            raise OcrEngineFailure(kind=kind)  # type: ignore[arg-type]

    outcome = OcrPipeline().extract(
        _streaming_request(manifest, [], lambda: False), FailingEngine()
    )
    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.retryable is EXPECTED_RETRYABLE[outcome.failure.code]
    assert outcome.projection.failure == outcome.failure


@pytest.mark.parametrize(
    ("code", "message"),
    [("ocr_no_text", "OCR produced no text."), ("ocr_page_failed", "OCR page processing failed.")],
)
def test_an_ocr_page_failure_takes_its_registered_value(code: str, message: str) -> None:
    failure = ocr_projection._registered_failure(code, message)
    assert (failure.code, failure.retryable) == (code, EXPECTED_RETRYABLE[code])


def _error_frame(frames: list[bytes]) -> tuple[str, bool]:
    assert len(frames) == 1
    frame = frames[0]
    assert frame[0] == ord(SessionFrameType.ERROR.value)
    payload = json.loads(frame[5:].decode("utf-8"))
    return payload["code"], payload["retryable"]


def _frame(frame_type: SessionFrameType, payload: bytes) -> SessionFrame:
    return SessionFrame(frame_type, payload)


def _started(backend: FakeBackend | None = None) -> SpeechSessionProtocol:
    protocol = SpeechSessionProtocol(backend or FakeBackend())
    assert protocol.handle(next(iter(SessionFrameDecoder().feed(_start())))) == []
    return protocol


def _decoded(wire: bytes) -> SessionFrame:
    return next(iter(SessionFrameDecoder().feed(wire)))


class _FailingBackend(FakeBackend):
    def input(self, window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
        raise RuntimeError("synthetic worker failure")


def _session_failure(code: str) -> list[bytes]:
    if code == "session_cancelled":
        return _started().handle(_decoded(encode_control(SessionFrameType.CANCEL)))
    if code == "session_closed":
        protocol = _started()
        protocol.handle(_decoded(encode_control(SessionFrameType.CANCEL)))
        return protocol.handle(_decoded(_start("session-2")))
    if code == "session_not_started":
        return SpeechSessionProtocol(FakeBackend()).handle(_decoded(encode_credit(1)))
    if code == "session_conflict":
        return _started().handle(_decoded(_start("session-2")))
    if code == "session_start_invalid":
        return SpeechSessionProtocol(FakeBackend()).handle(_decoded(_start(version="2")))
    if code == "session_json_invalid":
        return SpeechSessionProtocol(FakeBackend()).handle(
            _frame(SessionFrameType.START, b"not json")
        )
    if code == "session_credit_invalid":
        return _started().handle(_frame(SessionFrameType.CREDIT, struct.pack(">I", 0)))
    if code == "session_credit_required":
        return _started().handle(_decoded(encode_audio_input(DecodedAudioWindow(0, 1, b"x"))))
    if code == "session_input_invalid":
        protocol = _started()
        protocol.handle(_decoded(encode_credit(1)))
        return protocol.handle(_frame(SessionFrameType.INPUT, b"\x00" * 16))
    if code == "session_frame_invalid":
        return _started().handle(_frame(SessionFrameType.HEARTBEAT, b"{}"))
    if code == "session_failed":
        protocol = _started(_FailingBackend())
        protocol.handle(_decoded(encode_credit(1)))
        return protocol.handle(_decoded(encode_audio_input(DecodedAudioWindow(0, 1, b"x"))))
    raise AssertionError(code)


SESSION_PROTOCOL_CODES = [
    "session_cancelled",
    "session_closed",
    "session_not_started",
    "session_conflict",
    "session_start_invalid",
    "session_json_invalid",
    "session_credit_invalid",
    "session_credit_required",
    "session_input_invalid",
    "session_frame_invalid",
    "session_failed",
]


@pytest.mark.parametrize("code", SESSION_PROTOCOL_CODES)
def test_the_session_worker_reports_the_registered_value(code: str) -> None:
    assert _error_frame(_session_failure(code)) == (code, EXPECTED_RETRYABLE[code])


def test_the_session_frame_decoder_reports_the_registered_value() -> None:
    with pytest.raises(SpeechSessionProtocolError) as too_large:
        SessionFrameDecoder().feed(struct.pack(">BI", ord("I"), MAX_SESSION_FRAME_PAYLOAD + 1))
    with pytest.raises(SpeechSessionProtocolError) as full:
        SessionFrameDecoder(max_buffer_bytes=5).feed(b"\x00" * 6)
    for caught in (too_large.value, full.value):
        assert caught.retryable is EXPECTED_RETRYABLE[caught.code]
    assert (too_large.value.code, full.value.code) == (
        "session_frame_too_large",
        "session_backpressure",
    )


@pytest.mark.parametrize("worker_value", [True, False])
def test_the_runtime_reports_the_registered_value_of_a_worker_failure(worker_value: bool) -> None:
    # An installed worker built before a decision still states its own value.
    for code in ("session_credit_required", "session_failed", "extraction_no_text"):
        failure = OperationFailure(
            code=code, message="m", stage="extraction", retryable=worker_value
        )
        assert _reported_retryable(failure) is EXPECTED_RETRYABLE[code]
    unregistered = OperationFailure(
        code="unregistered_code", message="m", stage="extraction", retryable=worker_value
    )
    assert _reported_retryable(unregistered) is worker_value
