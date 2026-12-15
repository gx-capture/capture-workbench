"""Bounded progressive audio extraction and checkpoint orchestration."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    OperationFailure,
    RawCaptureSegment,
    TimeLocator,
)
from capture_runtime.speech.application.use_cases import TranscribeAudioWindow
from capture_runtime.speech.domain import (
    DEFAULT_OVERLAP_MS,
    DEFAULT_WINDOW_MS,
    MAX_PROGRESSIVE_WINDOW_BYTES,
    AudioWindow,
)
from capture_runtime.speech.domain.transcript.models import (
    MAX_UNFINISHED_CHUNKS,
    SpeechWord,
    UnfinishedChunk,
    unfinished_chunk_warning,
)
from capture_runtime.speech.domain.window.models import WindowTranscript, WindowTranscriptSegment
from capture_runtime.speech.domain.window.overlap import Sentence, join_overlap

DEFAULT_CHECKPOINT_MS = 300_000
DEFAULT_HEARTBEAT_MS = 5_000
DEFAULT_STALL_TIMEOUT_MS = 90_000


class ProgressiveAudioError(RuntimeError):
    """Base class for safe progressive-session failures."""


class ProgressiveSessionClosedError(ProgressiveAudioError):
    pass


# Backwards compatibility alias for domain AudioWindow
DecodedAudioWindow = AudioWindow


class WindowTranscriber(Protocol):
    def transcribe(self, window: DecodedAudioWindow) -> WindowTranscript: ...


@dataclass(frozen=True, slots=True)
class ProgressiveSessionEvent:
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


class ProgressiveAudioSession:
    """Merge decoded window transcripts and emit checkpoints."""

    def __init__(
        self,
        *,
        transcriber: WindowTranscriber,
        window_ms: int = DEFAULT_WINDOW_MS,
        overlap_ms: int = DEFAULT_OVERLAP_MS,
        checkpoint_ms: int = DEFAULT_CHECKPOINT_MS,
    ) -> None:
        if not 0 < overlap_ms < window_ms:
            raise ValueError("overlap must be positive and smaller than the window")
        if min(window_ms, checkpoint_ms) <= 0:
            raise ValueError("progressive timing limits must be positive")
        self._transcribe_window = TranscribeAudioWindow(transcriber)
        self.overlap_ms = overlap_ms
        self.checkpoint_ms = checkpoint_ms
        self._covered_until_ms = 0
        self._last_window_text_end_ms = 0
        self._next_checkpoint_ms = checkpoint_ms
        self._partial_revision = 0
        self._segments: list[RawCaptureSegment] = []
        # Sentences that reach into the last half overlap of the latest window, until the
        # next window arrives (see _release_held_tail).
        self._held_tail: list[Sentence] = []
        self._engine: CaptureEngine | None = None
        self._warnings: dict[str, None] = {}
        self._unfinished_chunks: set[UnfinishedChunk] = set()
        self._pending_events: list[ProgressiveSessionEvent] = []
        self._terminal = False
        self._finished = False

    @property
    def extraction_engine(self) -> CaptureEngine | None:
        return self._engine

    def consume_window(self, window: DecodedAudioWindow) -> list[ProgressiveSessionEvent]:
        """Consume an already decoded bounded window from the worker seam."""

        self._ensure_open()
        result = self._transcribe_window.execute(window)
        self._consume_result(window, result)
        return self.drain_events()

    def finish(self) -> list[ProgressiveSessionEvent]:
        self._ensure_open()
        self._finished = True
        self._seal_held_tail()
        if self._covered_until_ms > 0 and self._covered_until_ms < self._next_checkpoint_ms:
            self._emit_checkpoint(self._covered_until_ms)
        self._terminal = True
        warnings = tuple(self._warnings)
        if self._unfinished_chunks:
            warnings += (unfinished_chunk_warning(len(self._unfinished_chunks)),)
        self._pending_events.append(
            ProgressiveSessionEvent(
                CaptureEventType.COMPLETED,
                "completed",
                warnings=warnings,
            )
        )
        return self.drain_events()

    def cancel(self) -> list[ProgressiveSessionEvent]:
        if not self._terminal:
            self._terminal = True
            self._pending_events.append(
                ProgressiveSessionEvent(CaptureEventType.CANCELLED, "cancelled")
            )
        return self.drain_events()

    def drain_events(self) -> list[ProgressiveSessionEvent]:
        events = self._pending_events
        self._pending_events = []
        return events

    def _consume_result(self, window: DecodedAudioWindow, result: WindowTranscript) -> None:
        self._engine = result.extraction_engine
        self._warnings.update(dict.fromkeys(result.warnings))
        self._collect_unfinished_chunks(window, result.unfinished_chunks)
        heard = _sentences(window, result.segments)
        self._merge_sentences(window, self._release_held_tail(window, heard))
        self._last_window_text_end_ms = max(
            (max(word.end_ms, word.start_ms + 1) for sentence in heard for word in sentence),
            default=0,
        )
        self._covered_until_ms = max(self._covered_until_ms, window.end_ms)
        self._emit_due_checkpoints()

    def _collect_unfinished_chunks(
        self, window: DecodedAudioWindow, chunks: tuple[UnfinishedChunk, ...]
    ) -> None:
        for chunk in chunks:
            if len(self._unfinished_chunks) == MAX_UNFINISHED_CHUNKS:
                break
            self._unfinished_chunks.add(
                UnfinishedChunk(
                    chunk.loop_detected,
                    min(window.start_ms + chunk.start_ms, window.end_ms),
                    min(window.start_ms + chunk.end_ms, window.end_ms),
                )
            )

    def _release_held_tail(
        self, window: DecodedAudioWindow, heard: list[Sentence]
    ) -> list[Sentence]:
        """Seal what the previous window keeps of the overlap; return what is left of this one.

        Consecutive windows both hear the overlap, and speech recognition writes it
        differently in each: other words, Simplified or Traditional script, and above all
        other sentences. A window that starts inside a turn often has no punctuation for its
        first 30 seconds, so whole sentences must not decide which window keeps the text.
        """
        overlap_ms = max(0, self._covered_until_ms - window.start_ms)
        held, rest = self._held_tail, heard
        # Include words already sealed before the midpoint when checking for silence.
        if self._last_window_text_end_ms > window.start_ms:
            held, rest = join_overlap(
                held,
                rest,
                middle_ms=window.start_ms + overlap_ms // 2,
                overlap_end_ms=self._covered_until_ms,
                later_end_ms=window.end_ms,
            )
        self._held_tail = []
        self._seal(held)
        return rest

    def _seal_held_tail(self) -> None:
        held, self._held_tail = self._held_tail, []
        self._seal(held)

    def _merge_sentences(self, window: DecodedAudioWindow, heard: list[Sentence]) -> None:
        # Sentences in the last half overlap are held until the next window shows how much of
        # them this one keeps.
        tail_from_ms = window.end_ms - self.overlap_ms // 2
        sealed: list[Sentence] = []
        for sentence in heard:
            reaches_tail = any(word.end_ms > tail_from_ms for word in sentence)
            (self._held_tail if reaches_tail else sealed).append(sentence)
        self._seal(sealed)

    def _seal(self, heard: list[Sentence]) -> None:
        newly_sealed: list[RawCaptureSegment] = []
        for sentence in heard:
            text = "".join(word.text for word in sentence)
            if not text.strip():
                continue
            start_ms = sentence[0].start_ms
            end_ms = max(start_ms + 1, *(word.end_ms for word in sentence))
            normalized = _normalize_text(text)
            duplicate = next(
                (
                    current
                    for current in reversed(self._segments)
                    if _normalize_text(current.text) == normalized
                    and _segment_overlaps(current, start_ms, end_ms)
                ),
                None,
            )
            if duplicate is not None:
                locator = duplicate.locator
                assert isinstance(locator, TimeLocator)
                duplicate.locator = TimeLocator(
                    start_ms=min(locator.start_ms, start_ms),
                    end_ms=max(locator.end_ms, end_ms),
                )
                continue
            sealed = RawCaptureSegment(
                segment_id=f"segment-{len(self._segments) + 1}",
                order=len(self._segments),
                locator=TimeLocator(start_ms=start_ms, end_ms=end_ms),
                text=text.strip(),
            )
            self._segments.append(sealed)
            newly_sealed.append(sealed)
        self._canonicalize_segments()
        if newly_sealed:
            self._partial_revision += 1
            self._pending_events.append(
                ProgressiveSessionEvent(
                    CaptureEventType.SEGMENT,
                    "extracting",
                    partial_revision=self._partial_revision,
                    covered_until_ms=self._covered_until_ms,
                    segments=tuple(sorted(newly_sealed, key=lambda segment: segment.order)),
                )
            )

    def _canonicalize_segments(self) -> None:
        """Keep durable raw segments ordered when overlap windows arrive out of order."""

        self._segments.sort(
            key=lambda segment: (
                _segment_start(segment),
                _segment_end(segment),
                segment.segment_id,
            )
        )
        for order, segment in enumerate(self._segments):
            segment.order = order

    def _emit_due_checkpoints(self) -> None:
        # A checkpoint reports progress even before any text: recordings often
        # open with minutes of waiting, and the speech after must still be heard.
        while self._covered_until_ms >= self._next_checkpoint_ms:
            self._emit_checkpoint(self._next_checkpoint_ms)
            self._next_checkpoint_ms += self.checkpoint_ms

    def _emit_checkpoint(self, covered_until_ms: int) -> None:
        self._pending_events.append(
            ProgressiveSessionEvent(
                CaptureEventType.CHECKPOINT,
                "checkpoint",
                partial_revision=self._partial_revision,
                covered_until_ms=covered_until_ms,
            )
        )

    def _ensure_open(self) -> None:
        if self._terminal or self._finished:
            raise ProgressiveSessionClosedError("progressive audio session is closed")


def _sentences(
    window: DecodedAudioWindow, segments: Iterable[WindowTranscriptSegment]
) -> list[Sentence]:
    """The sentences of a window, in the time of the recording."""

    def in_recording(word: SpeechWord) -> SpeechWord:
        start_ms = min(window.start_ms + max(0, word.start_ms), window.end_ms - 1)
        end_ms = min(window.start_ms + word.end_ms, window.end_ms)
        return SpeechWord(start_ms, max(start_ms, end_ms), word.text)

    return [
        tuple(
            in_recording(word)
            for word in segment.words
            or (SpeechWord(segment.start_ms, segment.end_ms, segment.text),)
        )
        for segment in segments
        if segment.text.strip()
    ]


def _normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def _overlaps(first_start: int, first_end: int, second_start: int, second_end: int) -> bool:
    return max(first_start, second_start) < min(first_end, second_end)


def _segment_overlaps(segment: RawCaptureSegment, start_ms: int, end_ms: int) -> bool:
    locator = segment.locator
    return isinstance(locator, TimeLocator) and _overlaps(
        locator.start_ms, locator.end_ms, start_ms, end_ms
    )


def _segment_start(segment: RawCaptureSegment) -> int:
    locator = segment.locator
    if not isinstance(locator, TimeLocator):
        raise ProgressiveAudioError("progressive audio segment locator is not time-based")
    return locator.start_ms


def _segment_end(segment: RawCaptureSegment) -> int:
    locator = segment.locator
    if not isinstance(locator, TimeLocator):
        raise ProgressiveAudioError("progressive audio segment locator is not time-based")
    return locator.end_ms


__all__ = [
    "DEFAULT_CHECKPOINT_MS",
    "DEFAULT_HEARTBEAT_MS",
    "DEFAULT_OVERLAP_MS",
    "DEFAULT_STALL_TIMEOUT_MS",
    "DEFAULT_WINDOW_MS",
    "DecodedAudioWindow",
    "MAX_PROGRESSIVE_WINDOW_BYTES",
    "ProgressiveAudioError",
    "ProgressiveAudioSession",
    "ProgressiveSessionClosedError",
    "ProgressiveSessionEvent",
    "WindowTranscriber",
]
