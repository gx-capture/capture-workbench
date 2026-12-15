from __future__ import annotations

import pytest

from capture_runtime.speech.domain.transcript.models import SpeechWord
from capture_runtime.speech.domain.window.overlap import (
    LATER_COPY_MAX_EARLY_MS,
    LATER_COPY_MAX_LATE_MS,
    Sentence,
    join_overlap,
)

PHRASE = "甲乙丙丁戊己庚辛"


def _sentence(start_ms: int, text: str) -> Sentence:
    return tuple(
        SpeechWord(start_ms + index * 200, start_ms + (index + 1) * 200, character)
        for index, character in enumerate(text)
    )


def _joined(earlier_ms: int, later_ms: int, middle_ms: int) -> list[tuple[int, str]]:
    """The sentences left after joining an unfinished phrase with its copy and continuation."""
    kept, rest = join_overlap(
        [_sentence(earlier_ms, PHRASE)],
        [_sentence(later_ms, PHRASE + "壬。")],
        middle_ms=middle_ms,
        overlap_end_ms=120_000,
        later_end_ms=210_000,
    )
    return [(sentence[0].start_ms, "".join(w.text for w in sentence)) for sentence in kept + rest]


@pytest.mark.parametrize(
    ("shift_ms", "joins"),
    [(LATER_COPY_MAX_LATE_MS, True), (LATER_COPY_MAX_LATE_MS + 1, False)],
)
def test_a_later_copy_joins_up_to_one_chunk_cut_margin_later(shift_ms: int, joins: bool) -> None:
    # Both copies lie before the middle, so without a join the later window keeps nothing.
    sentences = _joined(100_000, 100_000 + shift_ms, middle_ms=115_000)
    assert sentences == [(100_000, PHRASE + "壬。" if joins else PHRASE)]


@pytest.mark.parametrize(
    ("shift_ms", "joins"),
    [(LATER_COPY_MAX_EARLY_MS, True), (LATER_COPY_MAX_EARLY_MS + 1, False)],
)
def test_a_later_copy_joins_up_to_the_longest_chunk_earlier(shift_ms: int, joins: bool) -> None:
    # Both copies lie after the middle, so without a join the earlier window keeps nothing and
    # the later copy stays at its own, earlier time.
    sentences = _joined(110_000, 110_000 - shift_ms, middle_ms=60_000)
    assert sentences == [(110_000 if joins else 110_000 - shift_ms, PHRASE + "壬。")]
