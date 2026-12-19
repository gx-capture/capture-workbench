"""Application service for authenticated v2 streaming capture routes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Coroutine
from contextlib import suppress
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from capture_runtime.capture.application.use_cases import (
    AppendChunk,
    CancelCapture,
    CommitHostStructuring,
    FinalizeIngestion,
    OpenIngestion,
    PollCaptureEvents,
    StartCapture,
)
from capture_runtime.capture.domain.size_policy import SourceSizePolicy
from capture_runtime.capture.infrastructure.capture_extraction import (
    CaptureExtractionOutcome,
    CaptureExtractor,
    OcrExtractionFailure,
    OcrSourcePreflightError,
    PdfPageSelectionError,
    RecordingWorkerFailure,
)
from capture_runtime.capture.infrastructure.source_sniffing import (
    SNIFF_BYTES,
    UnsupportedMediaError,
)
from capture_runtime.capture.infrastructure.streaming import MAX_STREAM_CHUNK_BYTES
from capture_runtime.capture.infrastructure.streaming_repository import (
    StreamingPartialNotFoundError,
    StreamingRecordNotFoundError,
    StreamingRepository,
    StreamingTransitionError,
)
from capture_runtime.clock import Clock
from capture_runtime.constants import (
    DIARIZATION_REQUIREMENT_ID,
    SPEECH_RECOGNITION_REQUIREMENT_ID,
    TEXT_RECOGNITION_REQUIREMENT_ID,
)
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    CaptureDocument,
    CaptureEventType,
    CaptureOcrProjection,
    CaptureOperation,
    CaptureResult,
    CaptureSource,
    CaptureSourceKind,
    CaptureStatus,
    Ingestion,
    OcrProjectionStatus,
    OperationFailure,
    PartialCapture,
    RawCapture,
    RawCaptureSegment,
    StructuringMode,
)
from capture_runtime.contracts import StartCapture as StartCaptureRequest
from capture_runtime.diagnostic_log import (
    capture_elapsed_ms,
    record_cancelled_capture_wait_expired,
    record_worker_failure,
)
from capture_runtime.ocr.infrastructure.ocr_execution_proof import (
    OcrExecutionEvidenceSink,
    acceptance_ocr_execution_evidence_sink_from_environment,
)
from capture_runtime.ocr.infrastructure.ocr_projection import OcrPipeline
from capture_runtime.ocr.infrastructure.ocr_worker_result import OcrWorkerFailure
from capture_runtime.problem_registry import failure_retryable
from capture_runtime.processing_error import CaptureProcessingError
from capture_runtime.provisioning.infrastructure.engine_installation import (
    ExtractionRuntimeUnavailableError,
    RequirementResolutionTimeoutError,
    SpeechModelNotInstalledError,
)
from capture_runtime.speech.application.use_cases import SpeechCaptureOptions
from capture_runtime.speech.infrastructure.progressive_audio import (
    DEFAULT_CHECKPOINT_MS,
    ProgressiveAudioError,
    ProgressiveSessionEvent,
)
from capture_runtime.speech.infrastructure.progressive_capture import (
    ProgressiveCaptureProcessor,
    ProgressiveWorkerFailure,
)
from capture_runtime.speech.infrastructure.progressive_decoder import (
    ProgressiveDecoderError,
    progressive_decoder_ready,
)
from capture_runtime.structuring.infrastructure.ollama.lifecycle_impl import RuntimeUnavailableError
from capture_runtime.structuring.infrastructure.structuring import (
    StructuringValidationError,
    validate_structuring_candidate,
)
from capture_runtime.structuring.infrastructure.structuring_provider import (
    CaptureStructuringProvider,
)
from capture_runtime.worker_process import complete_worker_cleanup

_LOGGER = logging.getLogger(__name__)

MAX_EVENT_SEGMENTS = 1_000
CANCELLED_CAPTURE_WAIT_TIMEOUT_SECONDS = 15
# Advertised in the readiness capabilities: the event stream sends a heartbeat
# this often, and a client treats a capture without news for the stall timeout
# as stalled.
EVENT_HEARTBEAT_INTERVAL_MS = 5_000
EVENT_STALL_TIMEOUT_MS = 90_000
# A speech session's end is not the capture's: the capture publishes its next
# state (awaiting structuring, completed, failed or cancelled) once its status
# has moved. Forwarding the session's end let hosts read `completed` while the
# capture was still extracting.
_SESSION_END_EVENTS = frozenset(
    {CaptureEventType.COMPLETED, CaptureEventType.FAILED, CaptureEventType.CANCELLED}
)


_CAPTURE_CANCELLED = "The capture was cancelled."
_EXTRACTION_FAILED = "Capture extraction failed."
_RECORDING_WORKER_FAILED = {
    "speech_recognition_worker_failed": "The speech recognition worker failed.",
    "speech_recognition_memory_exhausted": "Speech recognition ran out of memory.",
    "speaker_identification_worker_failed": "The speaker identification worker failed.",
}


class StructuringProviderUnavailableError(RuntimeUnavailableError):
    """The runtime structuring provider cannot accept this capture."""

    def __init__(self) -> None:
        super().__init__("The structuring provider is unavailable.")


class StreamingCaptureService:
    def __init__(
        self,
        repository: StreamingRepository,
        *,
        clock: Clock,
        policy: SourceSizePolicy,
        processor: ProgressiveCaptureProcessor | None = None,
        extractor: CaptureExtractor | None = None,
        structurer: CaptureStructuringProvider | None = None,
        execution_evidence_sink: OcrExecutionEvidenceSink | None = None,
        max_chunk_bytes: int = MAX_STREAM_CHUNK_BYTES,
    ) -> None:
        self.repository = repository
        self._clock = clock
        self.max_chunk_bytes = max_chunk_bytes
        self.checkpoint_interval_ms = DEFAULT_CHECKPOINT_MS
        self.heartbeat_interval_ms = EVENT_HEARTBEAT_INTERVAL_MS
        self.stall_timeout_ms = EVENT_STALL_TIMEOUT_MS
        self._processor = processor
        self._extractor = extractor
        self._structurer = structurer
        self._execution_evidence_sink = (
            execution_evidence_sink
            if execution_evidence_sink is not None
            else acceptance_ocr_execution_evidence_sink_from_environment()
        )
        self._ocr_pipeline = OcrPipeline(runtime_version=RUNTIME_VERSION)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancellations: dict[str, asyncio.Event] = {}
        # Host OCR proofs are published at the awaiting_structuring checkpoint and are never
        # retained here while waiting for a host-owned commit.
        self._shutting_down = False
        # Cleared while an engine is uninstalled: a capture started meanwhile
        # waits here instead of reaching an engine whose files are going away.
        self._engines_available = asyncio.Event()
        self._engines_available.set()

        self.open_ingestion_use_case = OpenIngestion(repository, policy=policy)
        self.append_chunk_use_case = AppendChunk(repository, max_chunk_bytes=max_chunk_bytes)
        self.finalize_ingestion_use_case = FinalizeIngestion(repository, schedule=self._schedule)
        self.start_capture_use_case = StartCapture(repository, schedule=self._schedule)
        self.cancel_capture_use_case = CancelCapture(repository, request_cancel=self.request_cancel)
        self.events_use_case = PollCaptureEvents(repository)
        self.commit_host_result_use_case = CommitHostStructuring(
            repository,
            clock=clock,
            validate_document=_validate_runtime_document,
        )

    def supports_progressive_recording(self) -> bool:
        """Whether a finalized recording is transcribed in windows with partial results."""
        return progressive_decoder_ready()

    def _cancel_task(self, capture_id: str) -> None:
        """Cancel a normalized task at most once, including while it stops workers."""
        self._cancellations.setdefault(capture_id, asyncio.Event()).set()
        task = self._tasks.get(capture_id)
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def request_cancel(self, capture_id: str) -> None:
        normalized = self.repository.get_capture(capture_id).capture_id
        self._cancel_task(normalized)

    def get_ingestion(self, ingestion_id: str) -> Ingestion:
        return self.repository.get_ingestion(ingestion_id)

    async def delete_ingestion(self, ingestion_id: str) -> None:
        normalized = self.repository.get_ingestion(ingestion_id).ingestion_id
        tasks = []
        for capture_id, task in tuple(self._tasks.items()):
            operation = self.repository.get_capture(capture_id)
            if operation.ingestion_id != normalized:
                continue
            if operation.status not in {
                CaptureStatus.COMPLETED,
                CaptureStatus.FAILED,
                CaptureStatus.CANCELLED,
            }:
                # The repository maps a live, non-terminal capture to the
                # existing ingestion_delete_rejected problem without mutation.
                self.repository.delete_ingestion(normalized)
                return
            tasks.append(task)
        if tasks:
            await asyncio.wait(tasks)
        self.repository.delete_ingestion(normalized)

    def get_capture_by_client_request_id(self, client_request_id: str) -> CaptureOperation:
        return self.repository.get_capture_by_client_request_id(client_request_id)

    def get_capture(self, capture_id: str) -> CaptureOperation:
        return self.repository.get_capture(capture_id)

    def event_stream_should_close(self, capture_id: str) -> bool:
        operation = self.repository.get_capture(capture_id)
        if operation.status in {
            CaptureStatus.COMPLETED,
            CaptureStatus.FAILED,
            CaptureStatus.CANCELLED,
        }:
            return True
        return (
            operation.status is CaptureStatus.AWAITING_STRUCTURING
            and self.repository.capture_request(capture_id).structuring_mode is StructuringMode.HOST
        )

    def partial(self, capture_id: str) -> PartialCapture:
        return self.repository.read_partial(capture_id)

    def raw(self, capture_id: str) -> RawCapture:
        return self.repository.read_raw(capture_id)

    def ocr(self, capture_id: str) -> CaptureOcrProjection:
        # A recording has no OCR projection. One a 0.10.x runtime wrote for a
        # failed recording stays on disk and is not served.
        if self.repository.get_capture(capture_id).kind is CaptureSourceKind.RECORDING:
            raise StreamingPartialNotFoundError(capture_id)
        try:
            return self.repository.read_ocr_projection(capture_id)
        except StreamingPartialNotFoundError:
            operation = self.repository.get_capture(capture_id)
            if operation.status is not CaptureStatus.FAILED or operation.error is None:
                raise
            projection = self._ocr_pipeline.failed(
                capture_id=capture_id,
                source=operation.source,
                failure=operation.error,
                created_at=operation.updated_at,
            )
            self.repository.write_ocr_projection(capture_id, projection)
            return projection

    def terminal_result(self, capture_id: str) -> CaptureResult:
        operation = self.repository.get_capture(capture_id)
        if operation.status is not CaptureStatus.COMPLETED:
            raise StreamingPartialNotFoundError(capture_id)
        return CaptureResult(
            operation=operation,
            raw=self.repository.read_raw(capture_id),
            result=self.repository.read_result(capture_id),
        )

    async def structure(self, capture_id: str) -> CaptureDocument:
        operation = self.repository.get_capture(capture_id)
        if operation.status is CaptureStatus.COMPLETED:
            return self.repository.read_result(capture_id)
        request = self.repository.capture_request(capture_id)
        if request.structuring_mode is not StructuringMode.RUNTIME:
            raise StreamingTransitionError("host structuring requires a host-owned candidate")
        raw = self.repository.read_raw(capture_id)
        if self._structurer is None:
            raise StructuringProviderUnavailableError()
        self.repository.mark_structuring(capture_id)
        if capture_id in self._tasks:
            # The in-flight flow (`_process`) owns the state of the capture it
            # runs: it fails it, or leaves it for recovery at shutdown, itself.
            return await self._structure_marked(capture_id, raw, request.target_language)
        try:
            completed = await self._structure_marked(capture_id, raw, request.target_language)
            if self.repository.get_capture(capture_id).status is CaptureStatus.CANCELLED:
                raise StreamingTransitionError(_CAPTURE_CANCELLED)
            return completed
        except RuntimeUnavailableError as error:
            if self._stop_structuring(capture_id):
                raise StreamingTransitionError(_CAPTURE_CANCELLED) from error
            raise StructuringProviderUnavailableError() from error
        except StructuringValidationError as error:
            if self._stop_structuring(capture_id):
                raise StreamingTransitionError(_CAPTURE_CANCELLED) from error
            raise
        except ValidationError as error:
            if self._stop_structuring(capture_id):
                raise StreamingTransitionError(_CAPTURE_CANCELLED) from error
            raise StructuringValidationError(
                "structuring output does not satisfy CaptureDocument"
            ) from error
        except StreamingTransitionError:
            raise
        except asyncio.CancelledError as error:
            # A cancel request ends the capture. A request that is itself being
            # cancelled (the client went away, the runtime is stopping) only
            # gives the capture back, so it can be structured again.
            cancelled = self._stop_structuring(capture_id)
            task = asyncio.current_task()
            if cancelled and not (task is not None and task.cancelling()):
                raise StreamingTransitionError(_CAPTURE_CANCELLED) from error
            raise
        except Exception as error:
            if self._stop_structuring(capture_id):
                raise StreamingTransitionError(_CAPTURE_CANCELLED) from error
            raise

    async def _structure_marked(
        self, capture_id: str, raw: RawCapture, target_language: str | None
    ) -> CaptureDocument:
        structurer = self._structurer
        if structurer is None:
            raise StructuringProviderUnavailableError()
        candidate = await structurer.structure(
            raw,
            target_language=target_language,
            cancel_event=self._cancellations.setdefault(capture_id, asyncio.Event()),
        )
        document = _validate_runtime_document(candidate, raw)
        expected_engine = structurer.engine_identity
        if expected_engine is None or document.structuring_engine != expected_engine:
            raise StructuringValidationError(
                "structuring provider provenance is invalid", issues=[]
            )
        completed = CaptureDocument.model_validate(
            {
                **document.model_dump(mode="json", by_alias=True),
                "completedAt": self._clock.now().isoformat(),
            }
        )
        self.repository.write_result(capture_id, completed)
        self.repository.complete_capture(capture_id)
        return completed

    def _stop_structuring(self, capture_id: str) -> bool:
        """End a caller-driven attempt; return True when the capture was cancelled.

        The caller of the structure route can retry, so a failed attempt returns
        the capture to awaiting_structuring. The in-flight flow has nobody to
        retry and fails its capture itself; it does not come here. A cancel
        request is not turned back into awaiting_structuring.
        """

        cancellation = self._cancellations.get(capture_id)
        if cancellation is not None and cancellation.is_set():
            self._finish_cancelled_structuring(capture_id)
            return True
        self.repository.release_structuring(capture_id)
        return False

    def _finish_cancelled_structuring(self, capture_id: str) -> None:
        if self.repository.get_capture(capture_id).status is CaptureStatus.STRUCTURING:
            self.repository.cancel_capture(capture_id)

    def report_host_failure(
        self,
        capture_id: str,
        *,
        code: str,
        message: str,
        idempotency_key: str,
    ) -> CaptureOperation:
        operation = self.repository.get_capture(capture_id)
        request = self.repository.capture_request(capture_id)
        if (
            request.structuring_mode is not StructuringMode.HOST
            or operation.status is not CaptureStatus.AWAITING_STRUCTURING
        ):
            raise StreamingTransitionError("capture is not awaiting host structuring")
        return self.repository.fail_host_structure(
            capture_id,
            idempotency_key=idempotency_key,
            fingerprint=_failure_fingerprint(code, message),
            failure=OperationFailure(
                code=code,
                message=message,
                stage="structuring",
                retryable=False,
            ),
        )

    def fail_invalid_host_structure(
        self, capture_id: str, *, idempotency_key: str
    ) -> CaptureOperation:
        return self.report_host_failure(
            capture_id,
            code="structuring_invalid_output",
            message="Host structuring output failed strict schema or provenance validation.",
            idempotency_key=idempotency_key,
        )

    async def delete_capture_by_client_request_id(self, client_request_id: str) -> None:
        capture_id = self.get_capture_by_client_request_id(client_request_id).capture_id
        await self.delete_capture(capture_id)

    async def delete_capture(self, capture_id: str) -> None:
        normalized = self.repository.get_capture(capture_id).capture_id
        task = self._tasks.get(normalized)
        if task is not None:
            # Record the cancellation first: if this request is abandoned while it
            # waits, the capture is terminal and its source can be removed later,
            # instead of staying "extracting" with no task behind it.
            self.repository.cancel_capture(normalized)
            self._cancel_task(normalized)
            # wait() neither cancels the worker on request disconnect nor
            # propagates the worker task's own cancellation or exception.
            await asyncio.wait({task})
        self.repository.delete_capture(normalized)
        self._cancellations.pop(normalized, None)

    async def close(self) -> None:
        self._shutting_down = True
        tasks = tuple(self._tasks.values())
        for capture_id in tuple(self._tasks):
            self._cancel_task(capture_id)
        if tasks:
            await complete_worker_cleanup(asyncio.create_task(asyncio.wait(tasks)))
        self._cancellations.clear()
        await self._release_warm_speech_worker(shutdown=True)

    async def shutdown(self) -> None:
        await self.close()

    def has_active_capture(self) -> bool:
        return self.repository.has_active_capture()

    def hold_new_captures(self) -> bool:
        """Keep new captures from reaching an engine; False, holding nothing, while one runs."""

        if self.repository.has_active_capture():
            return False
        self._engines_available.clear()
        return True

    async def release_warm_workers(self) -> None:
        """Close the idle speech and OCR workers, which keep engine files open."""

        await self._release_warm_speech_worker()
        await self._release_warm_ocr_worker()

    def resume_captures(self) -> None:
        self._engines_available.set()

    @staticmethod
    async def _retire(retirement: Coroutine[Any, Any, None]) -> None:
        """Stay joined to a warm worker's retirement when the capture is cancelled.

        The worker has already left the warm cache; abandoning the wait would
        leave its process and GPU memory behind until shutdown.
        """
        await complete_worker_cleanup(asyncio.create_task(retirement))

    async def _release_warm_speech_worker(self, *, shutdown: bool = False) -> None:
        # A warm speech worker holds about 6 GB of GPU memory; buffered speech,
        # speaker and OCR extraction need it, and shutdown must not leave it.
        release = getattr(self._processor, "shutdown" if shutdown else "release_warm_worker", None)
        if release is not None:
            await release()

    async def _release_warm_ocr_worker(self) -> None:
        # A warm OCR worker holds its DirectML sessions in GPU memory, which
        # speech recognition needs.
        release = getattr(self._extractor, "release_warm_workers", None)
        if release is not None:
            await release()

    def _schedule(self, capture_id: str) -> None:
        capture_id = self.repository.get_capture(capture_id).capture_id
        if (
            (self._processor is None and self._extractor is None)
            or capture_id in self._tasks
            or self._shutting_down
        ):
            return
        cancellation = self._cancellations.setdefault(capture_id, asyncio.Event())
        self.repository.set_capture_running(capture_id, True)
        task = asyncio.create_task(
            self._process(capture_id, cancellation),
            name=f"progressive-capture-{capture_id}",
        )
        self._tasks[capture_id] = task

        def finished(_completed: asyncio.Task[None]) -> None:
            self.repository.set_capture_running(capture_id, False)
            self._tasks.pop(capture_id, None)
            self._cancellations.pop(capture_id, None)

        task.add_done_callback(finished)

    async def _wait_for_cancelled_captures(self, cancellation: asyncio.Event) -> None:
        if cancellation.is_set():
            return
        current_task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CANCELLED_CAPTURE_WAIT_TIMEOUT_SECONDS
        while cancelled_tasks := {
            task
            for capture_id, task in self._tasks.items()
            if task is not current_task
            if not task.done()
            if (requested := self._cancellations.get(capture_id)) is not None and requested.is_set()
        }:
            # Like delete, wait for the task to finish its worker cleanup
            # without propagating cancellation in either direction.
            _, pending = await asyncio.wait(cancelled_tasks, timeout=deadline - loop.time())
            if pending:
                record_cancelled_capture_wait_expired(
                    timeout_ms=int(CANCELLED_CAPTURE_WAIT_TIMEOUT_SECONDS * 1_000),
                    pending_count=len(pending),
                )
                return

    async def _process(self, capture_id: str, cancellation: asyncio.Event) -> None:
        raw_written = False
        try:
            await self._engines_available.wait()
            operation = self.repository.get_capture(capture_id)
            if operation.status is CaptureStatus.CANCELLED:
                return
            if operation.source is None:
                raise CaptureProcessingError.from_registry(
                    "finalized streaming source is unavailable", code="extraction_failed"
                )
            source_path = self.repository.source_path(operation.ingestion_id)
            processor = self._processor
            request = self.repository.capture_request(capture_id)
            _validate_recording_options(request, operation.kind)
            if operation.kind is CaptureSourceKind.RECORDING:
                await self._retire(self._release_warm_ocr_worker())
            if (
                request.identify_speakers
                or (request.require_speech_recognition_gpu and processor is None)
            ) and self._extractor is not None:
                # Speakers need the whole recording. The deterministic runtime
                # also handles GPU requests here because it has no session worker.
                extraction = await self._extract_finalized_source(
                    capture_id,
                    operation.source,
                    operation.kind,
                    source_path,
                    cancellation,
                )
            elif operation.kind is CaptureSourceKind.RECORDING and processor is not None:
                await self._wait_for_cancelled_captures(cancellation)
                if cancellation.is_set():
                    raise asyncio.CancelledError
                extraction = CaptureExtractionOutcome(
                    raw=await processor.process(
                        capture_id=capture_id,
                        source=operation.source,
                        source_path=source_path,
                        cancellation=cancellation,
                        sink=lambda events, session: self._persist_events(
                            capture_id, events, session
                        ),
                        **_speech_options(request),
                    )
                )
            elif operation.kind is not CaptureSourceKind.RECORDING and self._extractor is not None:
                extraction = await self._extract_finalized_source(
                    capture_id,
                    operation.source,
                    operation.kind,
                    source_path,
                    cancellation,
                )
            else:
                # No extractor for this kind is configured, so a retry fails too.
                raise CaptureProcessingError.from_registry(
                    "The selected capture kind is unavailable in this runtime.",
                    code="extraction_runtime_unavailable",
                )
            raw = extraction.raw
            self.repository.write_raw(capture_id, raw)
            if extraction.ocr_projection is not None:
                self.repository.write_ocr_projection(
                    capture_id,
                    extraction.ocr_projection.model_copy(update={"capture_id": capture_id}),
                )
            raw_written = True
            if cancellation.is_set():
                return
            await self._finish_extraction(operation, extraction, cancellation)
        except asyncio.CancelledError:
            if not cancellation.is_set() and not self._shutting_down:
                self._fail_as_registered(
                    capture_id,
                    "capture_interrupted",
                    "The capture was interrupted.",
                )
        except CaptureProcessingError as error:
            if isinstance(error, ProgressiveWorkerFailure) and not cancellation.is_set():
                self._record_progressive_worker_failure(operation, error)
            self._fail(
                capture_id,
                error.code,
                _safe_failure_message(error),
                stage=error.stage,
                retryable=error.retryable,
            )
        except OcrExtractionFailure as error:
            worker_error = _find_ocr_worker_failure(error)
            if worker_error is not None and not cancellation.is_set():
                self._record_ocr_worker_failure(operation, worker_error, error.failure.code)
            self._publish_ocr_failure_evidence(operation, error)
            self._fail(
                capture_id,
                error.failure.code,
                error.failure.message,
                stage=error.failure.stage or "extraction",
                retryable=error.failure.retryable,
                ocr_projection=error.projection,
            )
        except OcrSourcePreflightError:
            self._fail_as_registered(
                capture_id,
                "ocr_source_preflight_failed",
                "OCR source preflight failed.",
                stage="extraction",
            )
        except RecordingWorkerFailure as error:
            diagnostics = error.diagnostics
            if not cancellation.is_set():
                record_worker_failure(
                    requirement=(
                        DIARIZATION_REQUIREMENT_ID
                        if error.code == "speaker_identification_worker_failed"
                        else SPEECH_RECOGNITION_REQUIREMENT_ID
                    ),
                    code=error.code,
                    diagnostics=diagnostics,
                    cause=error.__cause__,
                    elapsed_ms=capture_elapsed_ms(operation.created_at, self._clock.now()),
                )
            self._fail_as_registered(
                capture_id,
                error.code,
                _RECORDING_WORKER_FAILED[error.code],
                stage="extraction",
            )
        except PdfPageSelectionError as error:
            # The source and the page limit decide this, so a retry fails the same way.
            self._fail_as_registered(
                capture_id,
                "invalid_pdf_page_selection",
                str(error)[:500] or "PDF page selection is invalid.",
                stage="extraction",
            )
        except StructuringValidationError:
            self._fail_as_registered(
                capture_id,
                "structuring_invalid_output" if raw_written else "extraction_failed",
                (
                    "Structuring output failed strict schema or provenance validation."
                    if raw_written
                    else _EXTRACTION_FAILED
                ),
                stage="structuring" if raw_written else "extraction",
            )
        except (RuntimeUnavailableError, ExtractionRuntimeUnavailableError) as error:
            self._fail(
                capture_id,
                "requirement_unavailable",
                _safe_failure_message(error),
                stage="structuring" if raw_written else "extraction",
                retryable=_requirement_unavailable_retryable(error),
            )
        except ProgressiveDecoderError as error:
            self._fail_as_registered(
                capture_id,
                "progressive_decode_failed",
                _safe_failure_message(error),
                stage="extraction",
            )
        except ValidationError:
            self._fail_as_registered(
                capture_id,
                "structuring_invalid_output" if raw_written else "extraction_output_invalid",
                (
                    "Structuring output failed strict schema or provenance validation."
                    if raw_written
                    else "Extraction output failed strict schema validation."
                ),
                stage="structuring" if raw_written else "extraction",
            )
        except ProgressiveAudioError as error:
            self._fail_as_registered(
                capture_id,
                "progressive_session_failed",
                _safe_failure_message(error),
                stage="extraction",
            )
        except StreamingTransitionError as error:
            self._fail_as_registered(
                capture_id,
                "structuring_failed" if raw_written else "extraction_failed",
                _safe_failure_message(error),
                stage="structuring" if raw_written else "extraction",
            )
        except Exception as error:
            if isinstance(error, OcrWorkerFailure) and not cancellation.is_set():
                self._record_ocr_worker_failure(operation, error, "extraction_failed")
            _LOGGER.warning(
                "Capture %s failed: class=%s",
                "structuring" if raw_written else "extraction",
                type(error).__name__,
            )
            self._fail_as_registered(
                capture_id,
                "structuring_failed" if raw_written else "extraction_failed",
                "Capture structuring failed." if raw_written else _EXTRACTION_FAILED,
                stage="structuring" if raw_written else "extraction",
            )

    async def _extract_finalized_source(
        self,
        capture_id: str,
        source: CaptureSource,
        declared_kind: CaptureSourceKind,
        source_path: Path,
        cancellation: asyncio.Event,
    ) -> CaptureExtractionOutcome:
        extractor = self._extractor
        if extractor is None:
            raise CaptureProcessingError.from_registry(
                "The capture extractor is unavailable.",
                code="extraction_runtime_unavailable",
            )
        if cancellation.is_set():
            raise asyncio.CancelledError
        await self._retire(self._release_warm_speech_worker())
        try:
            content: bytes | Path
            if declared_kind is CaptureSourceKind.RECORDING:
                content = source_path
                with source_path.open("rb") as recording:
                    prefix = recording.read(SNIFF_BYTES)
            else:
                content = await asyncio.to_thread(source_path.read_bytes)
                prefix = content[:SNIFF_BYTES]
            sniffed = extractor.sniff(prefix)
        except UnsupportedMediaError as error:
            raise CaptureProcessingError.from_registry(
                "Uploaded source content is not a supported capture kind.",
                code="unsupported_media_type",
            ) from error
        except OSError as error:
            raise CaptureProcessingError.from_registry(
                "Ingested source content could not be opened.",
                code="ingestion_source_unavailable",
            ) from error
        if sniffed.kind is not declared_kind:
            raise CaptureProcessingError.from_registry(
                "Uploaded source content does not match its declared capture kind.",
                code="source_kind_mismatch",
            )
        request = self.repository.capture_request(capture_id)
        if request.pdf_page_numbers is not None and declared_kind is not CaptureSourceKind.PDF:
            raise CaptureProcessingError.from_registry(
                "PDF page selection is only valid for PDF sources.",
                code="invalid_pdf_page_selection",
            )

        def report_progress(
            done: int, total: int, stage: str, pages: tuple[int, int] | None = None
        ) -> None:
            if cancellation.is_set() or self._shutting_down:
                return
            operation = self.repository.get_capture(capture_id)
            if operation.status is not CaptureStatus.EXTRACTING:
                return
            # Reserve the existing final 10% for structuring. A page checkpoint
            # says nothing about the validity of the eventual terminal envelope.
            progress = 0.9 * done / total
            moved = progress > (operation.progress or 0)
            pages_moved = pages is not None and pages != (
                operation.pages_done,
                operation.pages_total,
            )
            if not moved and not pages_moved:
                return
            try:
                self.repository.append_event(
                    capture_id,
                    event_type=CaptureEventType.CHECKPOINT,
                    stage=stage,
                    progress=progress if moved else None,
                    pages=pages,
                )
            except OSError:
                # Page progress is an observability signal. A failed checkpoint
                # write skips this update; the next page or terminal event
                # still records state, and OCR itself must not fail with it.
                return

        def report_ocr_progress(completed_pages: int, total_pages: int) -> None:
            report_progress(
                completed_pages,
                total_pages,
                "extracting",
                (completed_pages, total_pages),
            )

        await self._wait_for_cancelled_captures(cancellation)
        if cancellation.is_set():
            raise asyncio.CancelledError
        if declared_kind is CaptureSourceKind.RECORDING:
            extraction = await extractor.extract(
                content,
                source,
                cancellation,
                identify_speakers=request.identify_speakers,
                staged_progress=lambda stage, permille: report_progress(permille, 1000, stage),
                **_speech_options(request),
            )
        elif request.pdf_page_numbers is None:
            extraction = await extractor.extract(
                content,
                source,
                cancellation,
                ocr_progress=report_ocr_progress,
            )
        else:
            extraction = await extractor.extract(
                content,
                source,
                cancellation,
                pdf_page_numbers=tuple(request.pdf_page_numbers),
                ocr_progress=report_ocr_progress,
            )
        raw = extraction.raw
        partial = PartialCapture(
            capture_id=capture_id,
            source=raw.source,
            revision=1,
            # A document has no media time. A recording extracted in one pass
            # covers its measured length, when a worker measured it.
            covered_until_ms=(
                extraction.duration_ms if declared_kind is CaptureSourceKind.RECORDING else None
            ),
            segments=raw.segments,
            source_text=raw.source_text,
            extraction_engine=raw.extraction_engine,
            updated_at=raw.created_at,
        )
        self.repository.write_partial(partial)
        pages_total = self._processed_page_count(capture_id, declared_kind, extraction)
        # Every processed page is done now; say so unless the last page
        # checkpoint already did.
        current = self.repository.get_capture(capture_id)
        final_pages = None if pages_total is None else (pages_total, pages_total)
        if final_pages == (current.pages_done, current.pages_total):
            final_pages = None
        self._publish_extracted_segments(capture_id, partial.revision, raw.segments, final_pages)
        return extraction

    def _publish_extracted_segments(
        self,
        capture_id: str,
        partial_revision: int,
        segments: list[RawCaptureSegment],
        final_pages: tuple[int, int] | None,
    ) -> None:
        """Send the extracted segments, and with the first event the final page count.

        One event holds at most 1,000 segments; a long transcript split by
        speaker has more. A document without text has no segment event, so a
        checkpoint carries its page count.
        """
        if not segments:
            if final_pages is not None:
                self.repository.append_event(
                    capture_id,
                    event_type=CaptureEventType.CHECKPOINT,
                    stage="extracting",
                    pages=final_pages,
                )
            return
        for start in range(0, len(segments), MAX_EVENT_SEGMENTS):
            self.repository.append_event(
                capture_id,
                event_type=CaptureEventType.SEGMENT,
                stage="extracting",
                partial_revision=partial_revision,
                segments=segments[start : start + MAX_EVENT_SEGMENTS],
                pages=final_pages if start == 0 else None,
            )

    async def _finish_extraction(
        self,
        operation: CaptureOperation,
        extraction: CaptureExtractionOutcome,
        cancellation: asyncio.Event,
    ) -> None:
        capture_id = operation.capture_id
        raw = extraction.raw
        if not raw.segments:
            self._complete_empty_capture(capture_id, raw)
            self._publish_execution_proof(capture_id, operation.kind.value, extraction)
            return
        request = self.repository.capture_request(capture_id)
        if request.structuring_mode is StructuringMode.RUNTIME:
            self.repository.mark_awaiting_structuring(capture_id)
            await self.structure(capture_id)
            self._publish_execution_proof(capture_id, operation.kind.value, extraction)
        else:
            self.repository.mark_awaiting_structuring(capture_id)
            if cancellation.is_set():
                return
            if (
                extraction.ocr_projection is not None
                and extraction.ocr_projection.status is OcrProjectionStatus.COMPLETED
            ):
                self._publish_execution_proof(capture_id, operation.kind.value, extraction)

    def _complete_empty_capture(self, capture_id: str, raw: RawCapture) -> None:
        document = CaptureDocument(
            source=raw.source,
            raw_segments=[],
            blocks=[],
            source_text="",
            target_text="",
            extraction_engine=raw.extraction_engine,
            diarization_engine=raw.diarization_engine,
            speakers=raw.speakers,
            suggested_requirement_ids=raw.suggested_requirement_ids,
            structuring_engine=None,
            warnings=raw.warnings,
            created_at=raw.created_at,
            completed_at=self._clock.now(),
        )
        self.repository.write_result(capture_id, document)
        self.repository.complete_capture(capture_id)

    def _processed_page_count(
        self,
        capture_id: str,
        kind: CaptureSourceKind,
        extraction: CaptureExtractionOutcome,
    ) -> int | None:
        """How many pages a finished document extraction processed, when known.

        The OCR projection holds one page per processed page; an extractor
        without one still reports its page selection, and an image is one page.
        """
        if kind is CaptureSourceKind.RECORDING:
            return None
        if extraction.ocr_projection is not None and extraction.ocr_projection.processed_page_count:
            return extraction.ocr_projection.processed_page_count
        scope = extraction.raw.ocr_page_scope
        if scope is not None:
            return len(scope.requested_page_numbers)
        if kind is CaptureSourceKind.IMAGE:
            return 1
        return self.repository.get_capture(capture_id).pages_total

    def _publish_execution_proof(
        self,
        capture_id: str,
        source_role: str,
        extraction: CaptureExtractionOutcome,
    ) -> None:
        proof = extraction._execution_proof
        if proof is None:
            return
        self._execution_evidence_sink.record(capture_id, source_role, proof)

    def _record_progressive_worker_failure(
        self, operation: CaptureOperation, error: ProgressiveWorkerFailure
    ) -> None:
        diagnostics = error.diagnostics
        record_worker_failure(
            requirement=SPEECH_RECOGNITION_REQUIREMENT_ID,
            code=error.code,
            diagnostics=diagnostics,
            cause=error.__cause__,
            elapsed_ms=capture_elapsed_ms(operation.created_at, self._clock.now()),
        )

    def _record_ocr_worker_failure(
        self, operation: CaptureOperation, error: OcrWorkerFailure, code: str
    ) -> None:
        diagnostics = error._diagnostics
        record_worker_failure(
            requirement=TEXT_RECOGNITION_REQUIREMENT_ID,
            code=code,
            diagnostics=diagnostics,
            cause=error.__cause__,
            elapsed_ms=capture_elapsed_ms(operation.created_at, self._clock.now()),
        )

    def _publish_ocr_failure_evidence(
        self,
        operation: CaptureOperation,
        error: OcrExtractionFailure,
    ) -> None:
        """Best-effort private evidence; never changes the public failure path."""

        source = operation.source
        diagnostics_error = _find_ocr_worker_failure(error)
        if source is None or diagnostics_error is None:
            return
        diagnostics = getattr(diagnostics_error, "_diagnostics", None)
        record_failure = getattr(self._execution_evidence_sink, "record_failure", None)
        if diagnostics is None or not callable(record_failure):
            return
        try:
            record_failure(
                source_sha256=source.sha256,
                source_role=operation.kind.value,
                diagnostics=diagnostics,
                worker_sha256=getattr(diagnostics_error, "_worker_sha256", None),
                provenance=diagnostics_error.provenance,
            )
        except Exception:
            # The artifact sink is an acceptance-only diagnostic adapter.  A
            # failed diagnostic write must not replace or expose the OCR error.
            return

    async def _persist_events(
        self,
        capture_id: str,
        events: tuple[ProgressiveSessionEvent, ...],
        partial: PartialCapture | None,
    ) -> None:
        if partial is not None:
            self.repository.write_partial(partial)
        for event in events:
            if event.event_type in _SESSION_END_EVENTS:
                continue
            self.repository.append_event(
                capture_id,
                event_type=event.event_type,
                stage=event.stage,
                partial_revision=event.partial_revision,
                covered_until_ms=event.covered_until_ms,
                segments=list(event.segments),
                error=event.error,
                progress=event.progress,
                duration_ms=event.duration_ms,
            )

    def _fail_as_registered(
        self, capture_id: str, code: str, message: str, *, stage: str = "extraction"
    ) -> None:
        """Fail the capture; whether trying again can succeed is its code's registered value."""

        self._fail(capture_id, code, message, stage=stage, retryable=failure_retryable(code))

    def _fail(
        self,
        capture_id: str,
        code: str,
        message: str,
        *,
        stage: str,
        retryable: bool,
        ocr_projection: CaptureOcrProjection | None = None,
    ) -> None:
        with suppress(StreamingRecordNotFoundError):
            failure = OperationFailure(
                code=code,
                message=message,
                stage=stage,
                retryable=retryable,
            )
            operation = self.repository.get_capture(capture_id)
            if operation.kind is not CaptureSourceKind.RECORDING:
                self._keep_failed_ocr_projection(capture_id, operation, failure, ocr_projection)
            self.repository.fail_capture(capture_id, failure)

    def _keep_failed_ocr_projection(
        self,
        capture_id: str,
        operation: CaptureOperation,
        failure: OperationFailure,
        ocr_projection: CaptureOcrProjection | None,
    ) -> None:
        """A failed document keeps a readable OCR projection; a recording has none."""
        try:
            self.repository.read_ocr_projection(capture_id)
        except StreamingPartialNotFoundError:
            projection = ocr_projection
            if projection is None:
                projection = self._ocr_pipeline.failed(
                    capture_id=capture_id,
                    source=operation.source,
                    failure=failure,
                    created_at=operation.updated_at,
                )
            else:
                projection = projection.model_copy(update={"capture_id": capture_id})
            self.repository.write_ocr_projection(capture_id, projection)


def _validate_recording_options(request: StartCaptureRequest, kind: CaptureSourceKind) -> None:
    recording = kind is CaptureSourceKind.RECORDING
    if request.require_speech_recognition_gpu and not recording:
        raise CaptureProcessingError.from_registry(
            "GPU speech recognition can only be required for recordings.",
            code="invalid_speech_recognition_gpu_requirement",
        )
    if request.expected_terms is not None and (
        not recording or request.spoken_language not in (None, "zh")
    ):
        raise CaptureProcessingError.from_registry(
            "Expected terms are only valid for Chinese recordings.",
            code="invalid_expected_terms",
        )
    if request.identify_speakers and not recording:
        raise CaptureProcessingError.from_registry(
            "Speaker identification is only valid for recordings.",
            code="invalid_speaker_identification",
        )
    if request.spoken_language is not None and not recording:
        raise CaptureProcessingError.from_registry(
            "A spoken language is only valid for recordings.",
            code="invalid_spoken_language",
        )


def _speech_options(request: StartCaptureRequest) -> SpeechCaptureOptions:
    options: SpeechCaptureOptions = {}
    if request.require_speech_recognition_gpu:
        options["require_speech_recognition_gpu"] = True
    if request.spoken_language is not None:
        options["spoken_language"] = request.spoken_language
    if request.expected_terms is not None:
        options["expected_terms"] = request.expected_terms
    return options


def _find_ocr_worker_failure(error: BaseException) -> OcrWorkerFailure | None:
    current: BaseException | None = error
    visited: set[int] = set()
    for _ in range(8):
        if current is None or id(current) in visited:
            return None
        visited.add(id(current))
        if isinstance(current, OcrWorkerFailure):
            return current
        current = current.__cause__ or current.__context__
    return None


def _requirement_unavailable_retryable(error: BaseException) -> bool:
    """Only an engine check that timed out can pass the next time.

    An engine or speech model that is not installed and ready needs an
    installation, and an unavailable structuring provider has causes of both
    kinds, so neither is retryable (see `requirement_unavailable` in the
    failure code registry).
    """

    return isinstance(error, RequirementResolutionTimeoutError)


def _safe_failure_message(error: BaseException) -> str:
    if isinstance(error, RuntimeUnavailableError):
        return "Structuring failed at a bounded runtime boundary."
    if isinstance(error, CaptureProcessingError):
        return str(error)[:500] or _EXTRACTION_FAILED
    # Fixed runtime sentences that name only a requirement id.
    if isinstance(error, (SpeechModelNotInstalledError, RequirementResolutionTimeoutError)):
        return str(error)[:500]
    return "Capture extraction failed at a bounded runtime boundary."


def _failure_fingerprint(code: str, message: str) -> str:
    canonical = json.dumps(
        {"code": code, "message": message},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


__all__ = [
    "StreamingCaptureService",
    "StreamingTransitionError",
    "StructuringProviderUnavailableError",
]


def _validate_runtime_document(candidate: object, raw: RawCapture) -> CaptureDocument:
    try:
        return CaptureDocument.model_validate(validate_structuring_candidate(candidate, raw))
    except ValidationError as error:
        raise StructuringValidationError(
            "structuring output does not satisfy CaptureDocument",
            issues=[
                {
                    "location": [str(part) for part in issue["loc"]],
                    "message": issue["msg"],
                    "type": issue["type"],
                }
                for issue in error.errors()
            ],
        ) from error
