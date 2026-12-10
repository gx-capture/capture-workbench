"""Domain models and algorithms for speaker turns, alignment, and samples."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Final

SPEAKER_LABEL: Final = re.compile(r"[A-Za-z0-9_]{1,32}")
MAX_PAUSE_MS: Final = 1_000
MAX_SAMPLE_MS: Final = 10_000


@dataclass(frozen=True, slots=True)
class SpeakerTurn:
    start_ms: int
    end_ms: int
    speaker: str

    def __post_init__(self) -> None:
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError(
                "SpeakerTurn times must be non-negative and ordered, got "
                f"({self.start_ms}, {self.end_ms})"
            )
        if not SPEAKER_LABEL.fullmatch(self.speaker):
            raise ValueError(f"Invalid speaker label: {self.speaker!r}")


@dataclass(frozen=True, slots=True)
class SpeakerAssignment:
    speaker: str | None
    candidates: tuple[str, ...]
    overlap: bool


@dataclass(frozen=True, slots=True)
class TimedWord:
    start_ms: int
    end_ms: int
    text: str
    segment: int


@dataclass(frozen=True, slots=True)
class SpeakerSegment:
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None
    overlap: bool


@dataclass(frozen=True, slots=True)
class SpeakerSample:
    speaker: str
    start_ms: int
    end_ms: int
    text: str


def _covering(
    spans: Sequence[tuple[int, int]], turns: Sequence[SpeakerTurn]
) -> Iterator[list[SpeakerTurn]]:
    """Yield overlapping turns or turns containing a point, in start-time order."""
    ordered = sorted(turns, key=lambda turn: (turn.start_ms, turn.end_ms, turn.speaker))
    cursor = 0
    active: list[SpeakerTurn] = []
    for start_ms, end_ms in spans:
        while cursor < len(ordered) and ordered[cursor].start_ms <= end_ms:
            active.append(ordered[cursor])
            cursor += 1
        active = [turn for turn in active if turn.end_ms >= start_ms]
        if start_ms == end_ms:
            yield [turn for turn in active if turn.start_ms <= start_ms]
        else:
            yield [turn for turn in active if turn.start_ms < end_ms and turn.end_ms > start_ms]


def _speaker_by_overlap(start_ms: int, end_ms: int, primary: Sequence[SpeakerTurn]) -> str | None:
    scores: dict[str, int] = {}
    for turn in primary:
        shared = min(end_ms, turn.end_ms) - max(start_ms, turn.start_ms)
        scores[turn.speaker] = scores.get(turn.speaker, 0) + shared
    best = max(scores.values(), default=0)
    winners = [name for name, score in scores.items() if score == best]
    return winners[0] if len(winners) == 1 else None


def _speaker_assignment(
    speaker: str | None, start_ms: int, end_ms: int, audible: Sequence[SpeakerTurn]
) -> SpeakerAssignment:
    overlap = any(
        left.speaker != right.speaker
        and (
            max(left.start_ms, right.start_ms) < min(left.end_ms, right.end_ms)
            if start_ms == end_ms
            else max(start_ms, left.start_ms, right.start_ms)
            < min(end_ms, left.end_ms, right.end_ms)
        )
        for index, left in enumerate(audible)
        for right in audible[index + 1 :]
    )
    return SpeakerAssignment(
        speaker=speaker,
        candidates=tuple(sorted({turn.speaker for turn in audible})),
        overlap=overlap,
    )


def assign_speakers(
    spans: Sequence[tuple[int, int]],
    exclusive_turns: Sequence[SpeakerTurn],
    turns: Sequence[SpeakerTurn],
) -> list[SpeakerAssignment]:
    """Assign speakers by duration overlap or by containment for zero-length spans."""
    if any(start_ms < 0 or end_ms < start_ms for start_ms, end_ms in spans):
        raise ValueError("Transcript spans must have non-negative, ordered times")
    if any(right[0] < left[0] for left, right in zip(spans, spans[1:], strict=False)):
        raise ValueError("Transcript spans must be ordered by start time")
    result: list[SpeakerAssignment] = []
    preceding_speaker: str | None = None
    leading_points: list[int] = []
    for (start_ms, end_ms), primary, audible in zip(
        spans, _covering(spans, exclusive_turns), _covering(spans, turns), strict=True
    ):
        if start_ms == end_ms:
            speaker = preceding_speaker
            if audible and all(turn.speaker != preceding_speaker for turn in audible):
                speaker = audible[-1].speaker
            if speaker is None:
                leading_points.append(len(result))
        else:
            speaker = _speaker_by_overlap(start_ms, end_ms, primary)
        if speaker is not None:
            preceding_speaker = speaker
            # Leading points outside all turns take the first following assignment.
            for index in leading_points:
                result[index] = replace(result[index], speaker=speaker)
            leading_points.clear()
        result.append(_speaker_assignment(speaker, start_ms, end_ms, audible))
    return result


def speaker_segments(
    words: Sequence[TimedWord],
    exclusive_turns: Sequence[SpeakerTurn],
    turns: Sequence[SpeakerTurn],
) -> list[SpeakerSegment]:
    """Join words into segments that each have one speaker and one overlap state."""
    assigned = assign_speakers(
        [(word.start_ms, word.end_ms) for word in words], exclusive_turns, turns
    )
    groups: list[list[tuple[TimedWord, SpeakerAssignment]]] = []
    for word, assignment in zip(words, assigned, strict=True):
        previous = groups[-1][-1] if groups else None
        if (
            previous is None
            or assignment.speaker != previous[1].speaker
            or assignment.overlap != previous[1].overlap
            or word.segment != previous[0].segment
            or word.start_ms - previous[0].end_ms > MAX_PAUSE_MS
        ):
            groups.append([])
        groups[-1].append((word, assignment))
    return [
        SpeakerSegment(
            start_ms=group[0][0].start_ms,
            end_ms=max(word.end_ms for word, _ in group),
            text="".join(word.text for word, _ in group).strip(),
            speaker=group[0][1].speaker,
            overlap=group[0][1].overlap,
        )
        for group in groups
    ]


def speaker_samples(segments: Sequence[SpeakerSegment]) -> list[SpeakerSample]:
    """Pick, per speaker, the longest segment of at most ten seconds spoken alone."""
    best: dict[str, SpeakerSegment] = {}
    for segment in segments:
        duration = segment.end_ms - segment.start_ms
        if segment.speaker is None or segment.overlap or not 0 < duration <= MAX_SAMPLE_MS:
            continue
        current = best.get(segment.speaker)
        if current is None or duration > current.end_ms - current.start_ms:
            best[segment.speaker] = segment
    return [
        SpeakerSample(speaker, segment.start_ms, segment.end_ms, segment.text)
        for speaker, segment in sorted(best.items())
    ]


@dataclass(frozen=True, slots=True)
class TurnTimeline:
    """Aggregate root managing speaker turns and speech alignment invariants."""

    turns: tuple[SpeakerTurn, ...]
    exclusive_turns: tuple[SpeakerTurn, ...]
    duration_ms: int

    def __post_init__(self) -> None:
        if self.duration_ms < 0:
            raise ValueError(f"duration_ms must be non-negative, got {self.duration_ms}")
        if any(
            right.start_ms < left.end_ms
            for left, right in zip(self.exclusive_turns, self.exclusive_turns[1:], strict=False)
        ):
            raise ValueError("exclusive_turns must not overlap")

    def assign_speakers(self, spans: Sequence[tuple[int, int]]) -> list[SpeakerAssignment]:
        return assign_speakers(spans, self.exclusive_turns, self.turns)

    def align_words(self, words: Sequence[TimedWord]) -> list[SpeakerSegment]:
        return speaker_segments(words, self.exclusive_turns, self.turns)


__all__ = [
    "MAX_PAUSE_MS",
    "MAX_SAMPLE_MS",
    "SPEAKER_LABEL",
    "SpeakerAssignment",
    "SpeakerSample",
    "SpeakerSegment",
    "SpeakerTurn",
    "TimedWord",
    "TurnTimeline",
    "assign_speakers",
    "speaker_samples",
    "speaker_segments",
]


@dataclass(frozen=True, slots=True)
class DiarizationResult:
    turns: tuple[SpeakerTurn, ...]
    exclusive_turns: tuple[SpeakerTurn, ...]
    duration_ms: int
    engine: str
    model: str
    digest: str
    device: str
    warnings: tuple[str, ...]
    elapsed_ms: int | None = None
    stage_ms: dict[str, int] | None = None
