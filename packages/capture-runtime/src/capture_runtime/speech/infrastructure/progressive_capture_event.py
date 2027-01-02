"""The events of a progressive capture, read from the speech worker's session frames.

The worker writes its frames without the published contract (see ``speech_session``), so
that a contract change does not change the worker. Here the runtime turns them into
contract types, which validate them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    OperationFailure,
    RawCaptureSegment,
)
from capture_runtime.problem_registry import registered_failure
from capture_runtime.speech.infrastructure.speech_worker_result import parse_speech_warnings


@dataclass(frozen=True, slots=True)
class ProgressiveCaptureEvent:
    event_type: CaptureEventType
    stage: str
    partial_revision: int | None = None
    covered_until_ms: int | None = None
    segments: tuple[RawCaptureSegment, ...] = ()
    error: OperationFailure | None = None
    extraction_engine: CaptureEngine | None = None
    # The capture's progress, which the runtime sets from covered time.
    progress: float | None = None
    # The recording's length, which the runtime sets from its container probe.
    duration_ms: int | None = None
    warnings: tuple[str, ...] = ()


def segment_event(payload: bytes) -> ProgressiveCaptureEvent:
    value = frame_object(payload)
    return ProgressiveCaptureEvent(
        CaptureEventType.SEGMENT,
        "extracting",
        partial_revision=int(value["partialRevision"]),
        covered_until_ms=int(value["coveredUntilMs"]),
        segments=tuple(RawCaptureSegment.model_validate(item) for item in value["segments"]),
        extraction_engine=_event_engine(value.get("extractionEngine")),
    )


def checkpoint_event(payload: bytes) -> ProgressiveCaptureEvent:
    value = frame_object(payload)
    return ProgressiveCaptureEvent(
        CaptureEventType.CHECKPOINT,
        "checkpoint",
        partial_revision=int(value["partialRevision"]),
        covered_until_ms=int(value["coveredUntilMs"]),
    )


def completion_event(payload: bytes) -> ProgressiveCaptureEvent:
    value = frame_object(payload)
    try:
        return ProgressiveCaptureEvent(
            CaptureEventType.COMPLETED,
            "completed",
            extraction_engine=_event_engine(value.get("extractionEngine")),
            warnings=parse_speech_warnings(value.get("warnings", []), maximum=1_000),
        )
    except ValueError as error:
        raise registered_failure(
            "Progressive worker returned an invalid completion event.",
            code="progressive_worker_event_invalid",
        ) from error


def failure_event(payload: bytes) -> ProgressiveCaptureEvent:
    value = frame_object(payload)
    return ProgressiveCaptureEvent(
        CaptureEventType.FAILED,
        str(value.get("stage") or "extraction"),
        error=OperationFailure.model_validate(value),
    )


def _event_engine(value: object) -> CaptureEngine | None:
    return None if value is None else CaptureEngine.model_validate(value)


def frame_object(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise registered_failure(
            "Progressive worker event was invalid.", code="extraction_failed"
        ) from error
    if not isinstance(value, dict):
        raise registered_failure(
            "Progressive worker event was not an object.", code="extraction_failed"
        )
    return value


__all__ = [
    "ProgressiveCaptureEvent",
    "checkpoint_event",
    "completion_event",
    "failure_event",
    "frame_object",
    "segment_event",
]
