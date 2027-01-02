"""Bounded binary session protocol for progressive speech recognition windows.

The frames between the runtime and the speech worker of one release. The worker checks
only the shape of what it receives: the runtime has checked a capture's options against
its contract before it starts the worker, and reads the worker's frames into contract types.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Protocol

from capture_runtime.processing_error import SpeechGpuUnavailable, SpeechRecognitionMemoryExhausted
from capture_runtime.speech.application.use_cases import (
    looks_like_expected_terms,
    looks_like_language_code,
)
from capture_runtime.speech.domain.transcript.models import SpeechProvenance
from capture_runtime.speech.domain.window.models import SealedSegment
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
    ProgressiveSessionEvent,
    SessionEventKind,
)

SESSION_PROTOCOL_VERSION = "3"
MAX_SESSION_FRAME_PAYLOAD = 4 * 1024 * 1024
MAX_SESSION_BUFFER_BYTES = MAX_SESSION_FRAME_PAYLOAD + 5
MAX_SESSION_CREDITS = 32
# The codes this protocol reports, with whether trying again can succeed. The values are those
# of the failure code registry, which the worker does not contain.
SESSION_FAILURE_RETRYABLE: Final = {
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
}
_HEADER = struct.Struct(">BI")
_AUDIO_HEADER = struct.Struct(">QQ")


class SessionFrameType(StrEnum):
    START = "S"
    INPUT = "I"
    CREDIT = "C"
    CANCEL = "X"
    FINISH = "F"
    HEARTBEAT = "h"
    SEALED_SEGMENT = "s"
    CHECKPOINT = "k"
    COMPLETED = "d"
    ERROR = "e"


class SpeechSessionProtocolError(ValueError):
    """A failure of the session protocol, with one of the codes it reports."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = SESSION_FAILURE_RETRYABLE[code]


@dataclass(frozen=True, slots=True)
class SessionFrame:
    frame_type: SessionFrameType
    payload: bytes


class SessionFrameDecoder:
    """Incremental decoder that rejects oversized declarations before buffering."""

    def __init__(self, *, max_buffer_bytes: int = MAX_SESSION_BUFFER_BYTES) -> None:
        if max_buffer_bytes < 5 or max_buffer_bytes > MAX_SESSION_BUFFER_BYTES:
            raise ValueError("session frame buffer limit is invalid")
        self.max_buffer_bytes = max_buffer_bytes
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[SessionFrame]:
        if len(self._buffer) + len(data) > self.max_buffer_bytes:
            raise SpeechSessionProtocolError(
                "session_backpressure",
                "Speech recognition session frame buffer is full.",
            )
        self._buffer.extend(data)
        frames: list[SessionFrame] = []
        while len(self._buffer) >= _HEADER.size:
            raw_type, payload_size = _HEADER.unpack(self._buffer[: _HEADER.size])
            if payload_size > MAX_SESSION_FRAME_PAYLOAD:
                raise SpeechSessionProtocolError(
                    "session_frame_too_large",
                    "Speech recognition session frame exceeds the bounded payload limit.",
                )
            frame_size = _HEADER.size + payload_size
            if len(self._buffer) < frame_size:
                break
            try:
                frame_type = SessionFrameType(chr(raw_type))
            except ValueError as error:
                raise SpeechSessionProtocolError(
                    "session_frame_invalid", "Speech recognition session frame type is invalid."
                ) from error
            payload = bytes(self._buffer[_HEADER.size : frame_size])
            del self._buffer[:frame_size]
            frames.append(SessionFrame(frame_type, payload))
        return frames


class SpeechSessionBackend(Protocol):
    def start(self, metadata: dict[str, Any]) -> None: ...

    def input(self, window: DecodedAudioWindow) -> Iterable[ProgressiveSessionEvent]: ...

    def finish(self) -> Iterable[ProgressiveSessionEvent]: ...

    def cancel(self) -> None: ...


class SpeechSessionProtocol:
    """State machine for start/input/credit/cancel/finish worker messages."""

    def __init__(
        self,
        backend: SpeechSessionBackend,
        *,
        max_credits: int = MAX_SESSION_CREDITS,
        failure_context: Callable[[], str] | None = None,
        failure_reporter: Callable[[BaseException], None] | None = None,
    ) -> None:
        self.backend = backend
        self.max_credits = max_credits
        self.failure_context = failure_context
        # Reports the error that failed the session to the runtime's diagnostic
        # log, outside the error frame, whose message hosts receive.
        self.failure_reporter = failure_reporter
        self._started = False
        self._terminal = False
        self._credits = 0

    def handle(self, frame: SessionFrame) -> list[bytes]:
        if self._terminal:
            return [self._error("session_closed", "Speech recognition session is already closed.")]
        try:
            if frame.frame_type is SessionFrameType.START:
                self._start(frame.payload)
                return []
            if not self._started:
                raise SpeechSessionProtocolError(
                    "session_not_started", "Speech recognition session must start before input."
                )
            if frame.frame_type is SessionFrameType.CREDIT:
                self._credit(frame.payload)
                return []
            if frame.frame_type is SessionFrameType.INPUT:
                return self._input(frame.payload)
            if frame.frame_type is SessionFrameType.CANCEL:
                self.backend.cancel()
                self._terminal = True
                return [
                    self._error(
                        "session_cancelled",
                        "Speech recognition session was cancelled.",
                    )
                ]
            if frame.frame_type is SessionFrameType.FINISH:
                return self._finish()
            raise SpeechSessionProtocolError(
                "session_frame_invalid", "Frame type is not valid for a client session."
            )
        except SpeechGpuUnavailable as error:
            self._terminal = True
            return [encode_error(error.code, str(error), retryable=error.retryable)]
        except SpeechRecognitionMemoryExhausted as error:
            self._terminal = True
            # The error that ran out of memory names its number in the diagnostic log.
            if self.failure_reporter is not None and error.__cause__ is not None:
                self.failure_reporter(error.__cause__)
            return [encode_error(error.code, str(error), retryable=error.retryable)]
        except SpeechSessionProtocolError as error:
            self._terminal = error.code in {"session_cancelled", "session_failed"}
            return [self._error(error.code, str(error))]
        except Exception as error:
            self._terminal = True
            if self.failure_reporter is not None:
                self.failure_reporter(error)
            context = self.failure_context() if self.failure_context is not None else ""
            detail = f" after stage {context}" if _safe_stage(context) else ""
            return [
                self._error(
                    "session_failed",
                    f"Speech recognition session failed at {type(error).__name__}{detail}.",
                )
            ]

    def _start(self, payload: bytes) -> None:
        if self._started:
            raise SpeechSessionProtocolError(
                "session_conflict", "Speech recognition session already started."
            )
        metadata = _json_object(payload)
        expected = {
            "protocolVersion",
            "sessionId",
            "sampleRate",
            "channels",
            "windowMs",
            "overlapMs",
            "source",
        }
        # With no spokenLanguage the speech model's default applies.
        if (
            not expected <= set(metadata) <= expected | {"spokenLanguage", "expectedTerms"}
            or metadata["protocolVersion"] != SESSION_PROTOCOL_VERSION
        ):
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session start is invalid."
            )
        if not isinstance(metadata["sessionId"], str) or not metadata["sessionId"]:
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session id is invalid."
            )
        for field in ("sampleRate", "channels", "windowMs", "overlapMs"):
            value = metadata[field]
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise SpeechSessionProtocolError(
                    "session_start_invalid", "Speech recognition session timing is invalid."
                )
        if metadata["overlapMs"] >= metadata["windowMs"]:
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session overlap is invalid."
            )
        source = metadata["source"]
        if (
            not isinstance(source, dict)
            or set(source) != {"sha256", "fileName", "mediaType", "bytes"}
            or not all(
                isinstance(source[field], str) and source[field]
                for field in ("sha256", "fileName", "mediaType")
            )
            or not isinstance(source["bytes"], int)
            or isinstance(source["bytes"], bool)
            or source["bytes"] <= 0
        ):
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session source is invalid."
            )
        language = metadata.get("spokenLanguage")
        if "spokenLanguage" in metadata and not looks_like_language_code(language):
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session language is invalid."
            )
        terms = metadata.get("expectedTerms")
        if not looks_like_expected_terms(terms):
            raise SpeechSessionProtocolError(
                "session_start_invalid", "Speech recognition session expected terms are invalid."
            )
        if terms is not None and language not in (None, "zh"):
            raise SpeechSessionProtocolError(
                "session_start_invalid",
                "Speech recognition session expected terms require Chinese.",
            )
        self.backend.start(metadata)
        self._started = True

    def _credit(self, payload: bytes) -> None:
        if len(payload) != 4:
            raise SpeechSessionProtocolError("session_credit_invalid", "Session credit is invalid.")
        amount = struct.unpack(">I", payload)[0]
        if amount <= 0 or amount > self.max_credits or self._credits + amount > self.max_credits:
            raise SpeechSessionProtocolError(
                "session_credit_invalid",
                "Session credit exceeds the bounded window limit.",
            )
        self._credits += amount

    def _input(self, payload: bytes) -> list[bytes]:
        if self._credits <= 0:
            raise SpeechSessionProtocolError(
                "session_credit_required",
                "Session input requires available credit.",
            )
        if len(payload) <= _AUDIO_HEADER.size:
            raise SpeechSessionProtocolError(
                "session_input_invalid", "Session audio input is empty."
            )
        start_ms, end_ms = _AUDIO_HEADER.unpack(payload[: _AUDIO_HEADER.size])
        window = DecodedAudioWindow(start_ms, end_ms, payload[_AUDIO_HEADER.size :])
        self._credits -= 1
        output = self._event_frames(self.backend.input(window))
        output.append(_frame(SessionFrameType.HEARTBEAT, _json_bytes({"stage": "input_ack"})))
        return output

    def _finish(self) -> list[bytes]:
        output = self._event_frames(self.backend.finish())
        terminal_frames = {
            ord(SessionFrameType.COMPLETED.value),
            ord(SessionFrameType.ERROR.value),
        }
        if not output or not any(frame[0] in terminal_frames for frame in output):
            output.append(_frame(SessionFrameType.COMPLETED, b"{}"))
        if any(frame[0] == ord(SessionFrameType.ERROR.value) for frame in output):
            self._terminal = True
        else:
            # A completed session leaves the worker ready for the next START, so
            # a warm worker keeps its loaded models for the next capture.
            self._started = False
            self._credits = 0
        return output

    @staticmethod
    def _event_frames(events: Iterable[ProgressiveSessionEvent]) -> list[bytes]:
        return [_event_frame(event) for event in events]

    @staticmethod
    def _error(code: str, message: str) -> bytes:
        return encode_error(code, message, retryable=SESSION_FAILURE_RETRYABLE[code])


def encode_audio_input(window: DecodedAudioWindow) -> bytes:
    return _frame(
        SessionFrameType.INPUT,
        _AUDIO_HEADER.pack(window.start_ms, window.end_ms) + window.payload,
    )


def encode_credit(amount: int) -> bytes:
    return _frame(SessionFrameType.CREDIT, struct.pack(">I", amount))


def encode_control(frame_type: SessionFrameType, payload: dict[str, Any] | None = None) -> bytes:
    if frame_type not in {
        SessionFrameType.START,
        SessionFrameType.CANCEL,
        SessionFrameType.FINISH,
    }:
        raise ValueError("frame type is not a control message")
    return _frame(frame_type, _json_bytes(payload or {}))


def encode_error(code: str, message: str, *, retryable: bool) -> bytes:
    return _frame(
        SessionFrameType.ERROR,
        _json_bytes({"code": code, "message": message[:500], "retryable": retryable}),
    )


def encode_heartbeat(stage: str = "processing") -> bytes:
    return _frame(SessionFrameType.HEARTBEAT, _json_bytes({"stage": stage}))


def _frame(frame_type: SessionFrameType, payload: bytes) -> bytes:
    if len(payload) > MAX_SESSION_FRAME_PAYLOAD:
        raise ValueError("session frame payload exceeds the bounded limit")
    return _HEADER.pack(ord(frame_type.value), len(payload)) + payload


def _json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _json_object(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SpeechSessionProtocolError(
            "session_json_invalid", "Session control payload is invalid."
        ) from error
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise SpeechSessionProtocolError(
            "session_json_invalid", "Session control payload must be an object."
        )
    return value


def _safe_stage(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value))


def _event_frame(event: ProgressiveSessionEvent) -> bytes:
    if event.kind is SessionEventKind.SEGMENT:
        payload: dict[str, Any] = {
            "partialRevision": event.partial_revision,
            "coveredUntilMs": event.covered_until_ms,
            "segments": [_segment_payload(segment) for segment in event.segments],
        }
        if event.provenance is not None:
            payload["extractionEngine"] = _provenance_payload(event.provenance)
        return _frame(SessionFrameType.SEALED_SEGMENT, _json_bytes(payload))
    if event.kind is SessionEventKind.CHECKPOINT:
        return _frame(
            SessionFrameType.CHECKPOINT,
            _json_bytes(
                {
                    "partialRevision": event.partial_revision,
                    "coveredUntilMs": event.covered_until_ms,
                }
            ),
        )
    return _frame(
        SessionFrameType.COMPLETED,
        _json_bytes(
            {
                "stage": "completed",
                "warnings": list(event.warnings),
                "extractionEngine": (
                    None if event.provenance is None else _provenance_payload(event.provenance)
                ),
            }
        ),
    )


def _segment_payload(segment: SealedSegment) -> dict[str, Any]:
    """A segment as the runtime reads it. The worker does not know who speaks."""

    return {
        "segmentId": segment.segment_id,
        "order": segment.order,
        "locator": {"kind": "time", "startMs": segment.start_ms, "endMs": segment.end_ms},
        "text": segment.text,
        "speaker": None,
        "speakerOverlap": False,
    }


def _provenance_payload(provenance: SpeechProvenance) -> dict[str, Any]:
    """The provenance as the runtime reads it. The worker does not report the device's name."""

    payload: dict[str, Any] = {
        "engine": "speech-recognition",
        "model": provenance.model,
        "digest": provenance.digest,
        "device": provenance.device,
        "deviceName": None,
        "elapsedMs": provenance.elapsed_ms,
        "stageMs": provenance.stage_ms,
    }
    if provenance.expected_term_count is not None:
        payload["expectedTermCount"] = provenance.expected_term_count
    return payload


__all__ = [
    "MAX_SESSION_BUFFER_BYTES",
    "MAX_SESSION_CREDITS",
    "MAX_SESSION_FRAME_PAYLOAD",
    "SESSION_FAILURE_RETRYABLE",
    "SESSION_PROTOCOL_VERSION",
    "SessionFrame",
    "SessionFrameDecoder",
    "SessionFrameType",
    "SpeechSessionBackend",
    "SpeechSessionProtocol",
    "SpeechSessionProtocolError",
    "encode_audio_input",
    "encode_control",
    "encode_credit",
    "encode_error",
    "encode_heartbeat",
]
