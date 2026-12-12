"""File-backed storage for the v2 streaming ingestion and event seams."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

from capture_runtime.capture.domain.ingestion.models import IngestionChunk, IngestionTransitionError
from capture_runtime.capture.domain.operation.models import CaptureTransitionError
from capture_runtime.capture.domain.size_policy import SourceSizePolicy
from capture_runtime.capture.infrastructure._streaming_persistence import (
    _atomic_json,
    _file_sha256,
    _StreamingRepositoryPersistence,
    datetime_from_text,
)
from capture_runtime.capture.infrastructure._streaming_records import (
    _CaptureRecord,
    _IngestionRecord,
)
from capture_runtime.capture.infrastructure._streaming_transitions import (
    _TERMINAL_CAPTURE_STATUSES,
    _cancel_capture,
    _complete_capture,
    _create_capture_operation,
    _fail_capture,
    _mark_awaiting_structuring,
    _mark_ingestion_ready,
    _mark_structuring,
    _release_structuring,
    operation_domain,
)
from capture_runtime.capture.infrastructure.source_sniffing import (
    SNIFF_BYTES,
    recording_prefix_verdict,
)
from capture_runtime.clock import Clock
from capture_runtime.contract_set import canonical_json_bytes
from capture_runtime.contracts import (
    CaptureDocument,
    CaptureEvent,
    CaptureEventType,
    CaptureOcrProjection,
    CaptureOperation,
    CaptureSource,
    CaptureSourceKind,
    CaptureStatus,
    Ingestion,
    IngestionStatus,
    OpenIngestion,
    OperationFailure,
    PartialCapture,
    RawCapture,
    StartCapture,
)
from capture_runtime.diagnostic_log import capture_elapsed_ms, record_capture_ended
from capture_runtime.problem_registry import failure_retryable
from capture_runtime.storage.common import (
    project_stored_capture,
    project_stored_capture_kind,
    project_stored_failure_field,
)


class StreamingRecordNotFoundError(KeyError):
    pass


class StreamingIdempotencyConflictError(ValueError):
    pass


class CaptureIngestionMismatchError(StreamingIdempotencyConflictError):
    """The same capture used a different ingestion of the same source."""


StreamingTransitionError = CaptureTransitionError


class StreamingPartialNotFoundError(StreamingRecordNotFoundError):
    pass


_SAFE_ID = re.compile(r"^[0-9a-f-]{36}$")
_MAX_EVENT_REPLAY = 1_024
_LOGGER = logging.getLogger(__name__)


def _historical_result(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None
    if isinstance(payload, dict) and "suggestedUnits" in payload:
        return payload
    return None


def _matches_historical_commit(
    path: Path, candidate: CaptureDocument, fingerprint: str | None
) -> bool:
    """Verify a retry against the original spelling covered by its fingerprint."""
    if fingerprint is None:
        return False
    try:
        historical = _historical_result(path)
    except OSError:
        return False
    if historical is None:
        return False
    projected = project_stored_capture(historical)
    payload = candidate.model_dump(mode="json", by_alias=True)
    for key in ("extractionEngine", "suggestedRequirementIds"):
        if payload[key] != projected.get(key):
            return False
    payload["extractionEngine"] = historical["extractionEngine"]
    del payload["suggestedRequirementIds"]
    payload["suggestedUnits"] = historical["suggestedUnits"]
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest() == fingerprint


def _read_stored_capture[ModelT: BaseModel](model: type[ModelT], path: Path) -> ModelT:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return model.model_validate(project_stored_capture(payload))


def _identifier(value: str) -> str:
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise StreamingRecordNotFoundError(value) from error
    normalized = str(parsed)
    if normalized != value.lower() or _SAFE_ID.fullmatch(normalized) is None:
        raise StreamingRecordNotFoundError(value)
    return normalized


def _progress_update(operation: CaptureOperation, event: CaptureEvent) -> dict[str, int]:
    """The page and media progress an event moves the operation to.

    Counts only move forward, so a late or repeated checkpoint never shows a
    host fewer pages or less covered time than it already saw.
    """
    update: dict[str, int] = {}
    if event.pages_total is not None and event.pages_done is not None:
        done = event.pages_done
        if operation.pages_total == event.pages_total and operation.pages_done is not None:
            done = max(done, operation.pages_done)
        update["pages_total"] = event.pages_total
        update["pages_done"] = done
    if event.duration_ms is not None:
        update["duration_ms"] = event.duration_ms
    if event.covered_until_ms is not None and operation.kind is CaptureSourceKind.RECORDING:
        update["covered_until_ms"] = max(operation.covered_until_ms or 0, event.covered_until_ms)
    return update


def partial_wire_payload(partial: PartialCapture) -> dict[str, object]:
    """The partial's JSON body, without `coveredUntilMs` when coverage is unknown.

    A document has no media time and a recording may not know its coverage yet;
    the key is then left out rather than sent or stored as null.
    """
    payload: dict[str, object] = partial.model_dump(mode="json", by_alias=True)
    if payload["coveredUntilMs"] is None:
        del payload["coveredUntilMs"]
    return payload


class StreamingRepository:
    """A bounded, recoverable repository behind the streaming service seam."""

    def __init__(
        self,
        root: Path,
        *,
        clock: Clock,
        retention_hours: int,
        policy: SourceSizePolicy,
    ) -> None:
        self.root = root
        self._clock = clock
        self._retention = timedelta(hours=retention_hours)
        self._policy = policy
        self._ingestions: dict[str, _IngestionRecord] = {}
        self._ingestion_idempotency: dict[str, str] = {}
        self._captures: dict[str, _CaptureRecord] = {}
        self._running_captures: set[str] = set()
        self._terminal_event_pending: set[str] = set()
        # Ingestions whose startup recovery hit an I/O failure. They stay protected
        # from pruning for the life of this process; the next start retries them.
        self._recovery_deferred: set[str] = set()
        self._capture_idempotency: dict[str, str] = {}
        self._persistence = _StreamingRepositoryPersistence(root)
        self._lock = threading.RLock()

    def initialize(self) -> None:
        with self._lock:
            self._persistence.initialize()
            self._ingestions.clear()
            self._ingestion_idempotency.clear()
            self._captures.clear()
            self._running_captures.clear()
            self._terminal_event_pending.clear()
            self._capture_idempotency.clear()
            self._recovery_deferred.clear()
            invalid_directories = self._load_ingestions()
            all_captures_loaded = self._load_captures()
            # A crash in create_ingestion leaves a directory without metadata;
            # nothing can reach it, so it only holds disk space. When a capture
            # could not be loaded, its reference is unknown: keep them all.
            referenced = {record.operation.ingestion_id for record in self._captures.values()}
            for directory in invalid_directories if all_captures_loaded else []:
                try:
                    directory_id = _identifier(directory.name)
                except StreamingRecordNotFoundError:
                    directory_id = directory.name
                if directory_id not in referenced:
                    self._persistence.delete_ingestion_directory(directory)
            protected: set[str] = set(self._recovery_deferred)
            for record in self._ingestions.values():
                try:
                    if record.status is IngestionStatus.OPEN:
                        self._reconcile_open_source(record)
                    if record.status is IngestionStatus.FAILED:
                        for capture in self._captures.values():
                            if (
                                capture.operation.ingestion_id == record.ingestion_id
                                and capture.operation.status is CaptureStatus.WAITING_INPUT
                            ):
                                self._fail_capture_locked(
                                    capture,
                                    OperationFailure(
                                        code="ingestion_source_unavailable",
                                        message=(
                                            "Streaming source content is unavailable after restart."
                                        ),
                                        stage="input",
                                        retryable=failure_retryable("ingestion_source_unavailable"),
                                    ),
                                )
                except OSError:
                    # Do not include exception text: it may contain a user path.
                    _LOGGER.warning("Startup ingestion recovery deferred after an I/O failure")
                    protected.add(record.ingestion_id)
            self._recovery_deferred = protected
            self.prune_expired()

    def _reconcile_open_source(self, record: _IngestionRecord) -> None:
        """Reconcile accepted bytes; defer inaccessible files until another start."""
        # Resolution is inside the caller's OSError boundary too.
        source_path = self._ingestion_directory(record.ingestion_id) / "source.bin"
        try:
            size = source_path.stat().st_size
        except FileNotFoundError:
            size = -1
        if size >= record.next_offset:
            # Even an exact-length source must be readable for finalization and
            # extraction. A locked/unreadable source is left untouched rather
            # than expiring potentially valid bytes on a temporary I/O failure.
            with source_path.open("r+b" if size > record.next_offset else "rb") as source:
                source.read(1)
                if size > record.next_offset:
                    source.truncate(record.next_offset)
                    source.flush()
                    os.fsync(source.fileno())
            return
        previous_status, previous_expiry = record.status, record.expires_at
        record.status = IngestionStatus.FAILED
        record.expires_at = self._clock.now()
        try:
            self._persist_ingestion(record)
        except OSError:
            record.status, record.expires_at = previous_status, previous_expiry
            raise

    def create_ingestion(self, request: OpenIngestion) -> Ingestion:
        with self._lock:
            existing_id = self._ingestion_idempotency.get(request.client_request_id)
            if existing_id is not None:
                existing = self._ingestions[existing_id]
                if existing.request != request:
                    raise StreamingIdempotencyConflictError(request.client_request_id)
                return self._ingestion_snapshot(existing)
            ingestion_id = str(uuid4())
            record = _IngestionRecord(
                request=request,
                ingestion_id=ingestion_id,
                status=IngestionStatus.OPEN,
                expires_at=self._clock.now() + timedelta(hours=2),
            )
            self._persistence.create_ingestion_directory(ingestion_id)
            self._ingestions[ingestion_id] = record
            self._ingestion_idempotency[request.client_request_id] = ingestion_id
            self._persist_ingestion(record)
            return self._ingestion_snapshot(record)

    def get_ingestion(self, ingestion_id: str) -> Ingestion:
        with self._lock:
            return self._ingestion_snapshot(self._get_ingestion(ingestion_id))

    def append_chunk(
        self,
        ingestion_id: str,
        *,
        chunk_index: int,
        byte_offset: int,
        data: bytes,
        sha256: str,
        max_chunk_bytes: int,
        declared_total_bytes: int,
    ) -> Ingestion:
        with self._lock:
            record = self._get_ingestion(ingestion_id)
            try:
                chunk = IngestionChunk(chunk_index, byte_offset, len(data), sha256)
                current = record.domain()
                accepted = record.accepted_chunks.get(chunk_index)
                updated = current.append(
                    chunk,
                    actual_sha256=hashlib.sha256(data).hexdigest(),
                    declared_total_bytes=declared_total_bytes,
                    max_chunk_bytes=max_chunk_bytes,
                    accepted_chunk=IngestionChunk(chunk_index, *accepted) if accepted else None,
                )
            except ValueError as error:
                raise StreamingTransitionError(str(error)) from error
            if updated is current:
                return self._ingestion_snapshot(record)
            self._require_recording_signature(record, ingestion_id, byte_offset, data)
            self._persistence.write_source(
                self._ingestion_directory(ingestion_id) / "source.bin", record.next_offset, data
            )
            record.accepted_chunks[chunk_index] = (byte_offset, len(data), sha256)
            record.next_chunk_index = updated.next_chunk_index
            record.next_offset = updated.received_bytes
            self._persist_ingestion(record)
            return self._ingestion_snapshot(record)

    def _require_recording_signature(
        self, record: _IngestionRecord, ingestion_id: str, byte_offset: int, data: bytes
    ) -> None:
        """A source over the document limit must start like a recording.

        Checked on each new chunk that still lies inside the signature window,
        before it is stored: bytes already accepted are never changed.
        """
        if byte_offset >= SNIFF_BYTES or not self._policy.needs_recording_signature(
            record.request.kind, record.request.total_bytes
        ):
            return
        stored = b""
        if byte_offset:
            source_path = self._ingestion_directory(ingestion_id) / "source.bin"
            with source_path.open("rb") as source:
                stored = source.read(byte_offset)
        if recording_prefix_verdict((stored + data)[:SNIFF_BYTES]) is False:
            raise StreamingTransitionError("source content is not a recording")

    def finalize_ingestion(
        self,
        ingestion_id: str,
        *,
        total_bytes: int,
        sha256: str,
    ) -> Ingestion:
        with self._lock:
            record = self._get_ingestion(ingestion_id)
            current = record.domain()
            # Replay is a metadata decision; do not reread a previously finalized source.
            actual_sha256 = (
                record.finalized_sha256
                if record.status is IngestionStatus.READY
                else _file_sha256(self._ingestion_directory(ingestion_id) / "source.bin")
            )
            try:
                updated = current.finalize(
                    total_bytes=total_bytes, sha256=sha256, actual_sha256=actual_sha256 or ""
                )
            except IngestionTransitionError as error:
                raise StreamingTransitionError(str(error)) from error
            if updated is current:
                return self._ingestion_snapshot(record)
            record.status = updated.status
            record.finalized_sha256 = updated.finalized_sha256
            self._persist_ingestion(record)
            return self._ingestion_snapshot(record)

    def create_capture(self, request: StartCapture) -> CaptureOperation:
        with self._lock:
            existing_id = self._capture_idempotency.get(request.client_request_id)
            if existing_id is not None:
                existing = self._captures[existing_id]
                if existing.request == request:
                    return existing.operation
                if self._matches_replacement_ingestion(existing, request):
                    raise CaptureIngestionMismatchError(request.client_request_id)
                raise StreamingIdempotencyConflictError(request.client_request_id)
            ingestion = self._get_ingestion(request.ingestion_id)
            now = self._clock.now()
            capture_id = str(uuid4())
            source = (
                self._source_for(ingestion) if ingestion.status is IngestionStatus.READY else None
            )
            operation = _create_capture_operation(
                capture_id,
                request,
                ingestion,
                source=source,
                now=now,
            )
            record = _CaptureRecord(operation=operation, request=request)
            self._persistence.create_capture_directory(capture_id)
            self._captures[capture_id] = record
            self._capture_idempotency[request.client_request_id] = capture_id
            self._persist_capture(record)
            self.append_event(capture_id, event_type=CaptureEventType.ACCEPTED, stage="queued")
            return self._captures[capture_id].operation

    def _matches_replacement_ingestion(
        self, existing: _CaptureRecord, request: StartCapture
    ) -> bool:
        original = existing.request
        if request.model_copy(update={"ingestion_id": original.ingestion_id}) != original:
            return False
        # A legacy projection can infer a kind without a recorded kind or ingestion.
        original_id = original.ingestion_id.lower()
        if existing.stored_kind is None:
            ingestion = self._ingestions.get(original_id)
            if ingestion is None or ingestion.request.kind != existing.operation.kind:
                return False
        source = existing.operation.source
        replacement = self._ingestions.get(request.ingestion_id.lower())
        return (
            source is not None
            and replacement is not None
            and replacement.ingestion_id.lower() != original_id
            and replacement.status is IngestionStatus.READY
            and replacement.request.kind == existing.operation.kind
            and replacement.finalized_sha256 == source.sha256
            and self._source_for(replacement) == source
        )

    def get_capture_by_client_request_id(self, client_request_id: str) -> CaptureOperation:
        with self._lock:
            capture_id = self._capture_idempotency.get(client_request_id)
            if capture_id is None:
                raise StreamingRecordNotFoundError(client_request_id)
            return self.get_capture(capture_id)

    def get_capture(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            self._repair_pending_terminal_event_locked(record)
            return record.operation

    def capture_request(self, capture_id: str) -> StartCapture:
        with self._lock:
            return self._get_capture(capture_id).request

    def has_active_capture(self) -> bool:
        """Whether any capture has not reached a terminal status."""

        with self._lock:
            return any(
                record.operation.status not in _TERMINAL_CAPTURE_STATUSES
                for record in self._captures.values()
            )

    def capture_ids_for_ingestion(self, ingestion_id: str) -> list[str]:
        with self._lock:
            self._get_ingestion(ingestion_id)
            return [
                record.operation.capture_id
                for record in self._captures.values()
                if record.operation.ingestion_id == ingestion_id
            ]

    def mark_ingestion_ready(self, ingestion_id: str) -> list[CaptureOperation]:
        with self._lock:
            changed: list[CaptureOperation] = []
            ingestion = self._get_ingestion(ingestion_id)
            for record in self._captures.values():
                if record.operation.ingestion_id != ingestion_id:
                    continue
                if record.operation.status is not CaptureStatus.WAITING_INPUT:
                    continue
                now = self._clock.now()
                record.operation = _mark_ingestion_ready(
                    record.operation,
                    ingestion,
                    source=self._source_for(ingestion),
                    now=now,
                )
                self._persist_capture(record)
                self.append_event(
                    record.operation.capture_id,
                    event_type=CaptureEventType.INPUT_CHECKPOINT,
                    stage="extracting",
                )
                changed.append(record.operation)
            return changed

    def append_event(
        self,
        capture_id: str,
        *,
        event_type: CaptureEventType,
        stage: str,
        partial_revision: int | None = None,
        covered_until_ms: int | None = None,
        segments: list[Any] | None = None,
        error: OperationFailure | None = None,
        progress: float | None = None,
        pages: tuple[int, int] | None = None,
        duration_ms: int | None = None,
        _terminal_transition: bool = False,
        _created_at: datetime | None = None,
    ) -> CaptureEvent:
        """Append an event and fold its progress into the operation.

        `pages` is (pagesDone, pagesTotal) for a document; `duration_ms` and
        `covered_until_ms` describe a recording. The event validates them
        against the capture kind before anything is written.
        """
        with self._lock:
            record = self._get_capture(capture_id)
            domain = operation_domain(record.operation).record_event(
                event_type,
                progress=progress,
                partial_revision=partial_revision,
                terminal_transition=_terminal_transition,
            )
            sequence = domain.last_event_sequence
            event = CaptureEvent(
                event_id=f"{capture_id}/{sequence}",
                sequence=sequence,
                capture_id=capture_id,
                kind=record.operation.kind,
                event_type=event_type,
                stage=stage,
                progress=(record.operation.progress if progress is None else progress),
                partial_revision=partial_revision,
                covered_until_ms=covered_until_ms,
                segments=segments or [],
                error=error,
                created_at=_created_at or self._clock.now(),
                pages_done=None if pages is None else pages[0],
                pages_total=None if pages is None else pages[1],
                duration_ms=duration_ms,
            )
            operation = record.operation
            # Validate before the event is written, so the persisted operation
            # never holds a combination a reload would reject.
            updated = CaptureOperation.model_validate(
                {
                    **operation.model_dump(),
                    "last_event_sequence": sequence,
                    "partial_revision": domain.partial_revision,
                    "progress": domain.progress,
                    **_progress_update(operation, event),
                    "updated_at": self._clock.now(),
                }
            )
            self._persistence.append_event(
                self._capture_directory(capture_id) / "events.jsonl", event
            )
            record.operation = updated
            try:
                self._persist_capture(record)
            except OSError:
                if operation.status in _TERMINAL_CAPTURE_STATUSES:
                    # A later read reconciles the durable event with saved metadata.
                    record.operation = operation
                raise
            return event

    def read_events(self, capture_id: str, *, after_sequence: int) -> list[CaptureEvent]:
        with self._lock:
            record = self._get_capture(capture_id)
            self._repair_pending_terminal_event_locked(record)
            if after_sequence < -1:
                raise ValueError("event cursor must not be less than -1")
            path = self._capture_directory(capture_id) / "events.jsonl"
            events: list[CaptureEvent] = []
            for line in self._persistence.read_event_lines(path):
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                    if isinstance(payload, dict) and "kind" not in payload:
                        payload["kind"] = record.operation.kind.value
                    projected = project_stored_capture_kind(payload)
                    # A host-reported failure keeps the code the host chose,
                    # even one that is also a retired runtime code.
                    if not record.host_reported_failure:
                        projected = project_stored_failure_field(projected, "error")
                    event = CaptureEvent.model_validate(projected)
                except ValidationError as error:
                    raise RuntimeError("streaming event log is corrupted") from error
                if event.sequence > after_sequence:
                    events.append(event)
            if len(events) <= _MAX_EVENT_REPLAY:
                return events
            latest_sequence = record.operation.last_event_sequence
            return [
                CaptureEvent(
                    event_id=f"{capture_id}/resync/{latest_sequence}",
                    sequence=latest_sequence,
                    capture_id=capture_id,
                    event_type=CaptureEventType.RESYNC_REQUIRED,
                    stage="resync",
                    kind=record.operation.kind,
                    progress=record.operation.progress,
                    partial_revision=record.operation.partial_revision,
                    covered_until_ms=record.operation.covered_until_ms,
                    pages_done=record.operation.pages_done,
                    pages_total=record.operation.pages_total,
                    duration_ms=record.operation.duration_ms,
                    created_at=self._clock.now(),
                )
            ]

    def write_partial(self, partial: PartialCapture) -> None:
        with self._lock:
            record = self._get_capture(partial.capture_id)
            if partial.revision < record.operation.partial_revision:
                raise StreamingTransitionError("partial revision regressed")
            _atomic_json(
                self._capture_directory(partial.capture_id) / "partial.json",
                partial_wire_payload(partial),
            )
            record.operation = record.operation.model_copy(
                update={
                    "partial_revision": partial.revision,
                    "updated_at": partial.updated_at,
                }
            )
            self._persist_capture(record)

    def write_raw(self, capture_id: str, raw: RawCapture) -> None:
        with self._lock:
            self._get_capture(capture_id)
            _atomic_json(
                self._capture_directory(capture_id) / "raw.json",
                raw.model_dump(mode="json", by_alias=True),
            )

    def read_raw(self, capture_id: str) -> RawCapture:
        with self._lock:
            self._get_capture(capture_id)
            try:
                return _read_stored_capture(
                    RawCapture, self._capture_directory(capture_id) / "raw.json"
                )
            except (OSError, ValueError) as error:
                raise StreamingPartialNotFoundError(capture_id) from error

    def write_ocr_projection(self, capture_id: str, projection: CaptureOcrProjection) -> None:
        with self._lock:
            self._get_capture(capture_id)
            _atomic_json(
                self._capture_directory(capture_id) / "ocr.json",
                projection.model_dump(mode="json", by_alias=True),
            )

    def read_ocr_projection(self, capture_id: str) -> CaptureOcrProjection:
        with self._lock:
            self._get_capture(capture_id)
            try:
                return _read_stored_capture(
                    CaptureOcrProjection, self._capture_directory(capture_id) / "ocr.json"
                )
            except (OSError, ValueError) as error:
                raise StreamingPartialNotFoundError(capture_id) from error

    def write_result(self, capture_id: str, result: CaptureDocument) -> None:
        with self._lock:
            self._get_capture(capture_id)
            _atomic_json(
                self._capture_directory(capture_id) / "result.json",
                result.model_dump(mode="json", by_alias=True),
            )

    def commit_host_result(
        self,
        capture_id: str,
        *,
        idempotency_key: str,
        fingerprint: str,
        result: CaptureDocument,
    ) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            result_path = self._capture_directory(capture_id) / "result.json"
            if record.operation.status is CaptureStatus.COMPLETED:
                if record.commit_idempotency_key == idempotency_key and (
                    record.commit_fingerprint == fingerprint
                    or _matches_historical_commit(
                        result_path,
                        result,
                        record.commit_fingerprint,
                    )
                ):
                    return record.operation
                raise StreamingIdempotencyConflictError(idempotency_key)
            operation_domain(record.operation).require_host_structuring(
                record.request.structuring_mode
            )
            historical = _historical_result(result_path)
            if historical is None:
                _atomic_json(result_path, result.model_dump(mode="json", by_alias=True))
            else:
                # The previous runtime can stop between writing the document and saving
                # terminal metadata. Finish that transition using the original document.
                stored = CaptureDocument.model_validate(project_stored_capture(historical))
                if stored.model_copy(update={"completed_at": result.completed_at}) != result:
                    raise StreamingIdempotencyConflictError(idempotency_key)
                result = stored
            record.commit_idempotency_key = idempotency_key
            record.commit_fingerprint = fingerprint
            return self._complete_capture_locked(record, now=result.completed_at)

    def read_result(self, capture_id: str) -> CaptureDocument:
        with self._lock:
            self._get_capture(capture_id)
            try:
                return _read_stored_capture(
                    CaptureDocument, self._capture_directory(capture_id) / "result.json"
                )
            except (OSError, ValueError) as error:
                raise StreamingPartialNotFoundError(capture_id) from error

    def mark_awaiting_structuring(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            if record.operation.status in _TERMINAL_CAPTURE_STATUSES:
                return record.operation
            now = self._clock.now()
            record.operation = _mark_awaiting_structuring(record.operation, now=now)
            self._persist_capture(record)
            self.append_event(
                capture_id,
                event_type=CaptureEventType.CHECKPOINT,
                stage="awaiting_structuring",
                partial_revision=record.operation.partial_revision,
            )
            return record.operation

    def mark_structuring(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            domain = operation_domain(record.operation).begin_structuring()
            if domain.status is record.operation.status:
                return record.operation
            now = self._clock.now()
            record.operation = _mark_structuring(record.operation, now=now)
            self._persist_capture(record)
            return record.operation

    def release_structuring(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            domain = operation_domain(record.operation).release_structuring()
            if domain.status is record.operation.status:
                return record.operation
            now = self._clock.now()
            record.operation = _release_structuring(record.operation, now=now)
            self._persist_capture(record)
            return record.operation

    def fail_host_structure(
        self,
        capture_id: str,
        *,
        idempotency_key: str,
        fingerprint: str,
        failure: OperationFailure,
    ) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            if record.operation.status is CaptureStatus.FAILED:
                if (
                    record.failure_idempotency_key == idempotency_key
                    and record.failure_fingerprint == fingerprint
                ):
                    return record.operation
                raise StreamingIdempotencyConflictError(idempotency_key)
            operation_domain(record.operation).require_host_structuring(
                record.request.structuring_mode
            )
            record.failure_idempotency_key = idempotency_key
            record.failure_fingerprint = fingerprint
            return self._fail_capture_locked(record, failure)

    def complete_capture(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            if record.operation.status in _TERMINAL_CAPTURE_STATUSES:
                return record.operation
            return self._complete_capture_locked(record, now=self._clock.now())

    def _complete_capture_locked(
        self, record: _CaptureRecord, *, now: datetime
    ) -> CaptureOperation:
        self._persist_terminal_capture(record, _complete_capture(record.operation, now=now))
        event = operation_domain(record.operation).completed_event(now)
        try:
            self.append_event(
                event.capture_id,
                event_type=CaptureEventType.COMPLETED,
                _terminal_transition=True,
                _created_at=event.completed_at,
                stage="completed",
            )
        except OSError:
            self._terminal_event_pending.add(record.operation.capture_id)
            raise
        return record.operation

    def fail_capture(self, capture_id: str, failure: OperationFailure) -> CaptureOperation:
        with self._lock:
            return self._fail_capture_locked(self._get_capture(capture_id), failure)

    def _fail_capture_locked(
        self, record: _CaptureRecord, failure: OperationFailure
    ) -> CaptureOperation:
        if record.operation.status in _TERMINAL_CAPTURE_STATUSES:
            return record.operation
        now = self._clock.now()
        self._persist_terminal_capture(record, _fail_capture(record.operation, failure, now=now))
        try:
            self.append_event(
                record.operation.capture_id,
                event_type=CaptureEventType.FAILED,
                _terminal_transition=True,
                stage=failure.stage or "failed",
                error=failure,
            )
        except OSError:
            self._terminal_event_pending.add(record.operation.capture_id)
            raise
        return record.operation

    def _repair_pending_terminal_event_locked(self, record: _CaptureRecord) -> None:
        """Best effort: a repair that fails stays pending and never blocks a read.

        Deletion reads the capture first; a full disk must not keep the user from
        deleting the capture that would free the space.
        """
        capture_id = record.operation.capture_id
        if capture_id not in self._terminal_event_pending:
            return
        try:
            self._repair_terminal_event_locked(record)
        except OSError:
            _LOGGER.warning("Terminal event repair deferred after an I/O failure")
            return
        self._terminal_event_pending.discard(capture_id)

    def _repair_terminal_event_locked(self, record: _CaptureRecord) -> None:
        """Reconcile a persisted terminal operation with its durable event log."""
        operation = record.operation
        if operation.status not in _TERMINAL_CAPTURE_STATUSES:
            return
        path = self._capture_directory(operation.capture_id) / "events.jsonl"
        last = self._persistence.recover_last_event(path)
        sequence = 0 if last is None else last[0]
        event_type = {
            CaptureStatus.COMPLETED: CaptureEventType.COMPLETED,
            CaptureStatus.FAILED: CaptureEventType.FAILED,
            CaptureStatus.CANCELLED: CaptureEventType.CANCELLED,
        }[operation.status]
        if last is None or last[1] != event_type.value:
            failure = operation.error if operation.status is CaptureStatus.FAILED else None
            event = CaptureEvent(
                event_id=f"{operation.capture_id}/{sequence + 1}",
                sequence=sequence + 1,
                capture_id=operation.capture_id,
                kind=operation.kind,
                event_type=event_type,
                stage=(failure.stage or "failed") if failure else operation.status.value,
                error=failure,
                progress=operation.progress,
                created_at=operation.updated_at,
            )
            self._persistence.append_event(path, event)
            sequence += 1
        if operation.last_event_sequence != sequence:
            record.operation = operation.model_copy(update={"last_event_sequence": sequence})
            try:
                self._persist_capture(record)
            except OSError:
                # The event is durable, but keep metadata in memory equal to disk.
                record.operation = operation
                raise

    def read_partial(self, capture_id: str) -> PartialCapture:
        with self._lock:
            record = self._get_capture(capture_id)
            try:
                payload = json.loads(
                    (self._capture_directory(capture_id) / "partial.json").read_text(
                        encoding="utf-8"
                    )
                )
                if (
                    record.operation.kind is not CaptureSourceKind.RECORDING
                    and isinstance(payload, dict)
                    and payload.get("coveredUntilMs") == 0
                ):
                    # A 0.10.x document partial said 0; a document has no media time.
                    payload = {
                        key: value for key, value in payload.items() if key != "coveredUntilMs"
                    }
                return PartialCapture.model_validate(project_stored_capture(payload))
            except (OSError, ValueError) as error:
                raise StreamingPartialNotFoundError(capture_id) from error

    def cancel_capture(self, capture_id: str) -> CaptureOperation:
        with self._lock:
            record = self._get_capture(capture_id)
            if record.operation.status in _TERMINAL_CAPTURE_STATUSES:
                return record.operation
            now = self._clock.now()
            self._persist_terminal_capture(record, _cancel_capture(record.operation, now=now))
            try:
                self.append_event(
                    capture_id,
                    event_type=CaptureEventType.CANCELLED,
                    _terminal_transition=True,
                    stage="cancelled",
                )
            except OSError:
                self._terminal_event_pending.add(record.operation.capture_id)
                raise
            return record.operation

    def set_capture_running(self, capture_id: str, running: bool) -> None:
        """Protect source ownership until the worker task has fully stopped."""
        with self._lock:
            if running:
                self._get_capture(capture_id)
                self._running_captures.add(capture_id)
            else:
                self._running_captures.discard(capture_id)

    def delete_capture(self, capture_id: str) -> None:
        """Delete a capture, and its uploaded source once no capture uses it.

        Sources are confidential host documents: the runtime keeps one only
        while a capture still refers to it.
        """
        with self._lock:
            record = self._get_capture(capture_id)
            normalized = record.operation.capture_id
            if normalized in self._running_captures:
                raise StreamingTransitionError("capture workers are still running")
            self._captures.pop(normalized, None)
            self._terminal_event_pending.discard(normalized)
            key = record.request.client_request_id
            if self._capture_idempotency.get(key) == normalized:
                del self._capture_idempotency[key]
            directory = self._capture_directory(normalized)
            self._persistence.delete_capture_directory(directory)
            ingestion_id = record.operation.ingestion_id
            if ingestion_id in self._ingestions and not any(
                other.operation.ingestion_id == ingestion_id for other in self._captures.values()
            ):
                self.delete_ingestion(ingestion_id)

    def prune_expired(self) -> None:
        with self._lock:
            now = self._clock.now()
            protected_ingestions = self._recovery_deferred
            cutoff = now - self._retention
            # A terminal capture expires one retention period after it ended. An
            # unfinished one with no activity for that long is abandoned (a host
            # that never structured it, or work a runtime stop interrupted);
            # running work records events, which keeps it fresh.
            expired_captures = [
                capture_id
                for capture_id, record in self._captures.items()
                if record.operation.updated_at < cutoff
                and capture_id not in self._running_captures
                and record.operation.ingestion_id not in protected_ingestions
            ]
            for capture_id in expired_captures:
                self.delete_capture(capture_id)

            active_ingestions = protected_ingestions | {
                record.operation.ingestion_id
                for record in self._captures.values()
                if record.operation.status not in _TERMINAL_CAPTURE_STATUSES
                or record.operation.capture_id in self._running_captures
            }
            expired_ingestions = [
                ingestion_id
                for ingestion_id, record in self._ingestions.items()
                if (
                    record.expires_at <= now
                    or not self._policy.is_allowed(record.request.kind, record.request.total_bytes)
                )
                and ingestion_id not in active_ingestions
            ]
            for ingestion_id in expired_ingestions:
                record = self._ingestions.get(ingestion_id)
                if record is not None:
                    self._delete_ingestion_record(record, ingestion_id)

    def _delete_ingestion_record(self, record: _IngestionRecord, normalized: str) -> None:
        self._ingestions.pop(normalized, None)
        self._ingestion_idempotency.pop(record.request.client_request_id, None)
        directory = self._ingestion_directory(normalized)
        self._persistence.delete_ingestion_directory(directory)

    def delete_ingestion(self, ingestion_id: str) -> None:
        with self._lock:
            normalized = _identifier(ingestion_id)
            record = self._get_ingestion(normalized)
            if any(
                operation.ingestion_id == normalized
                and (
                    operation.status not in _TERMINAL_CAPTURE_STATUSES
                    or operation.capture_id in self._running_captures
                )
                for operation in (capture.operation for capture in self._captures.values())
            ):
                raise StreamingTransitionError("ingestion has an active capture")
            self._delete_ingestion_record(record, normalized)

    def source_path(self, ingestion_id: str) -> Path:
        with self._lock:
            self._get_ingestion(ingestion_id)
            return self._ingestion_directory(ingestion_id) / "source.bin"

    def _get_ingestion(self, ingestion_id: str) -> _IngestionRecord:
        normalized = _identifier(ingestion_id)
        try:
            return self._ingestions[normalized]
        except KeyError as error:
            raise StreamingRecordNotFoundError(ingestion_id) from error

    def _get_capture(self, capture_id: str) -> _CaptureRecord:
        normalized = _identifier(capture_id)
        try:
            return self._captures[normalized]
        except KeyError as error:
            raise StreamingRecordNotFoundError(capture_id) from error

    def _source_for(self, record: _IngestionRecord) -> CaptureSource:
        if record.status is not IngestionStatus.READY or record.finalized_sha256 is None:
            raise StreamingTransitionError("source is not finalized")
        return CaptureSource(
            sha256=record.finalized_sha256,
            file_name=record.request.file_name,
            media_type=record.request.media_type,
            bytes=record.request.total_bytes,
        )

    def _ingestion_directory(self, ingestion_id: str) -> Path:
        return self._persistence.ingestion_directory(_identifier(ingestion_id))

    def _capture_directory(self, capture_id: str) -> Path:
        return self._persistence.capture_directory(_identifier(capture_id))

    @staticmethod
    def _ingestion_snapshot(record: _IngestionRecord) -> Ingestion:
        return record.snapshot()

    def _persist_ingestion(self, record: _IngestionRecord) -> None:
        self._persistence.persist_ingestion(record)

    def _persist_capture(self, record: _CaptureRecord) -> None:
        self._persistence.persist_capture(record)

    def _persist_terminal_capture(
        self, record: _CaptureRecord, operation: CaptureOperation
    ) -> None:
        previous = record.operation
        record.operation = operation
        try:
            self._persist_capture(record)
        except OSError:
            record.operation = previous
            raise
        failure = operation.error if operation.status is CaptureStatus.FAILED else None
        record_capture_ended(
            kind=operation.kind,
            outcome=operation.status,
            code=failure.code if failure else None,
            stage=failure.stage if failure else None,
            elapsed_ms=capture_elapsed_ms(operation.created_at, operation.updated_at),
        )

    def _load_ingestions(self) -> list[Path]:
        records, invalid_directories = self._persistence.load_ingestions(
            _identifier,
            datetime_parser=datetime_from_text,
        )
        for record in records:
            self._ingestions[record.ingestion_id] = record
            self._ingestion_idempotency[record.request.client_request_id] = record.ingestion_id

        return invalid_directories

    def _load_captures(self) -> bool:
        """Load captures; returns whether every capture directory could be loaded."""
        records, complete = self._persistence.load_captures(self._ingestions)
        ambiguous: set[str] = set()
        for record in records:
            try:
                ingestion_id = _identifier(record.operation.ingestion_id)
            except StreamingRecordNotFoundError:
                ingestion_id = record.operation.ingestion_id
            update: dict[str, object] = {"ingestion_id": ingestion_id}
            # An event written just before its metadata save failed is on disk: the
            # next event continues after it instead of reusing its sequence.
            try:
                logged = (
                    self._persistence.recover_last_event_sequence(
                        self._capture_directory(record.operation.capture_id) / "events.jsonl"
                    )
                    if record.operation.status not in _TERMINAL_CAPTURE_STATUSES
                    else None
                )
            except OSError:
                logged = None
            if (
                record.operation.status not in _TERMINAL_CAPTURE_STATUSES
                and logged is not None
                and logged > record.operation.last_event_sequence
            ):
                update["last_event_sequence"] = logged
            record.operation = record.operation.model_copy(update=update)
            self._captures[record.operation.capture_id] = record
            try:
                self._repair_terminal_event_locked(record)
            except OSError:
                self._terminal_event_pending.add(record.operation.capture_id)
                _LOGGER.warning("Startup terminal event recovery deferred after an I/O failure")
                self._recovery_deferred.add(ingestion_id)
            key = record.request.client_request_id
            if key in ambiguous:
                continue
            if key in self._capture_idempotency:
                del self._capture_idempotency[key]
                ambiguous.add(key)
                _LOGGER.warning("Ambiguous client request ID omitted from capture index")
            else:
                self._capture_idempotency[key] = record.operation.capture_id
        return complete


__all__ = [
    "CaptureIngestionMismatchError",
    "StreamingIdempotencyConflictError",
    "StreamingPartialNotFoundError",
    "StreamingRecordNotFoundError",
    "StreamingRepository",
    "StreamingTransitionError",
]
