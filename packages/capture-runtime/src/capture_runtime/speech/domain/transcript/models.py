"""Transcript aggregate and repetition loop stopping policy."""

from __future__ import annotations

import re
from dataclasses import dataclass

# The length at which recognition cuts a recording into chunks.
ASR_CHUNK_SECONDS = 30
# A chunk is cut at the quietest point within this distance of its full length.
CHUNK_CUT_MARGIN_SECONDS = 5
LOOP_REPEATS = 32
LOOP_MAX_PERIOD = 16
MAX_UNFINISHED_CHUNKS = 1_000
MODEL_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SENTENCE_ENDINGS = ("。", "！", "？", "!", "?", "；", ";", "…", ".")


@dataclass(frozen=True, slots=True)
class UnfinishedChunk:
    """A chunk that still reached the generation limit or looped after it was halved.

    It is only counted. The cause and the range in the recording tell the windows of one
    recording whether two of them met the same chunk.
    """

    loop_detected: bool
    start_ms: int
    end_ms: int


def unfinished_chunk_warning(count: int) -> str:
    return f"Speech recognition generation limit reached in {count} chunk(s)."


@dataclass(frozen=True, slots=True)
class SpeechWord:
    """A single word or subword token with timestamps."""

    start_ms: int
    end_ms: int
    text: str

    def __post_init__(self) -> None:
        if self.start_ms < 0 or self.end_ms < self.start_ms:
            raise ValueError("word time interval is invalid")
        if not self.text:
            raise ValueError("word text must not be empty")

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True, slots=True)
class SpeechTranscriptSegment:
    """A segment of transcribed text with optional word alignments."""

    start_ms: int
    end_ms: int
    text: str
    words: tuple[SpeechWord, ...] = ()

    def __post_init__(self) -> None:
        if self.start_ms < 0 or self.end_ms < self.start_ms:
            raise ValueError("segment time interval is invalid")

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True, slots=True)
class SpeechTranscript:
    """Aggregate root representing a complete transcribed speech result."""

    segments: tuple[SpeechTranscriptSegment, ...]
    duration_ms: int
    model: str
    device: str
    digest: str
    warning: str | None = None
    elapsed_ms: int | None = None
    stage_ms: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.duration_ms < 0:
            raise ValueError("transcript duration must be non-negative")
        prev_start = -1
        for segment in self.segments:
            if segment.start_ms < prev_start:
                raise ValueError("segments must be ordered by start_ms")
            prev_start = segment.start_ms
            if segment.end_ms > self.duration_ms:
                raise ValueError("segment end_ms exceeds transcript duration")

    @property
    def text(self) -> str:
        return "".join(segment.text for segment in self.segments)


@dataclass(frozen=True, slots=True)
class SpeechProvenance:
    """What recognized a recording: the model and its digest, the device, and the time it took."""

    model: str
    digest: str
    device: str
    elapsed_ms: int | None = None
    stage_ms: dict[str, int] | None = None
    # None when the recognizer was given no expected terms.
    expected_term_count: int | None = None

    def __post_init__(self) -> None:
        if not self.model or not self.device:
            raise ValueError("speech provenance must name a model and a device")
        if MODEL_DIGEST.fullmatch(self.digest) is None:
            raise ValueError("speech provenance digest is invalid")
        if min((self.elapsed_ms or 0, *(self.stage_ms or {}).values())) < 0:
            raise ValueError("speech provenance times must not be negative")


@dataclass(frozen=True, slots=True)
class RepetitionLoopPolicy:
    """Detection and collapsing policy for greedy decoding repetition loops."""

    repeats: int = LOOP_REPEATS
    max_period: int = LOOP_MAX_PERIOD

    def __post_init__(self) -> None:
        if self.repeats < 2:
            raise ValueError("repeats must be at least 2")
        if self.max_period < 1:
            raise ValueError("max_period must be at least 1")

    def is_repeating_sequence(self, tokens: list[int]) -> bool:
        for period in range(1, self.max_period + 1):
            span = period * self.repeats
            if len(tokens) < span:
                break
            if (
                tokens[-1] == tokens[-1 - period]
                and tokens[-span:] == tokens[-period:] * self.repeats
            ):
                return True
        return False


@dataclass(frozen=True, slots=True)
class SpeechRecognitionResult:
    segments: tuple[SpeechTranscriptSegment, ...]
    duration_ms: int
    device: str
    model: str
    digest: str
    device_warning: str | None = None
    elapsed_ms: int | None = None
    stage_ms: dict[str, int] | None = None
    unfinished_chunks: tuple[UnfinishedChunk, ...] = ()
    silent: bool = False

    @property
    def warning(self) -> str | None:
        if not self.unfinished_chunks:
            return self.device_warning
        detail = unfinished_chunk_warning(len(self.unfinished_chunks))
        return f"{self.device_warning}; {detail}" if self.device_warning else detail
