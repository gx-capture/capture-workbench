from __future__ import annotations

import pytest

from capture_runtime.diarization.infrastructure.speaker_alignment import (
    SpeakerSample,
    SpeakerSegment,
    TimedWord,
    assign_speakers,
    speaker_samples,
    speaker_segments,
)
from capture_runtime.diarization.infrastructure.speaker_turns import SpeakerTurn


def test_span_takes_the_speaker_who_talks_longest_in_it() -> None:
    turns = [SpeakerTurn(0, 1_000, "SPEAKER_00"), SpeakerTurn(1_000, 4_000, "SPEAKER_01")]

    assigned = assign_speakers([(0, 900), (800, 2_000), (5_000, 6_000)], turns, turns)

    assert [item.speaker for item in assigned] == ["SPEAKER_00", "SPEAKER_01", None]
    assert assigned[1].candidates == ("SPEAKER_00", "SPEAKER_01")
    assert [item.overlap for item in assigned] == [False, False, False]


def test_equal_shares_leave_the_speaker_undecided() -> None:
    turns = [SpeakerTurn(0, 500, "SPEAKER_00"), SpeakerTurn(500, 1_000, "SPEAKER_01")]

    (assigned,) = assign_speakers([(0, 1_000)], turns, turns)

    assert assigned.speaker is None
    assert assigned.candidates == ("SPEAKER_00", "SPEAKER_01")


def test_simultaneous_speech_is_flagged_from_the_overlapping_timeline() -> None:
    exclusive = [SpeakerTurn(0, 2_000, "SPEAKER_00")]
    overlapping = [SpeakerTurn(0, 2_000, "SPEAKER_00"), SpeakerTurn(1_000, 1_500, "SPEAKER_01")]

    assigned = assign_speakers([(0, 900), (1_100, 1_400)], exclusive, overlapping)

    assert [item.speaker for item in assigned] == ["SPEAKER_00", "SPEAKER_00"]
    assert [item.overlap for item in assigned] == [False, True]


def test_zero_length_span_takes_the_speaker_of_the_containing_turn() -> None:
    turns = [SpeakerTurn(0, 2_000, "SPEAKER_00")]

    (assigned,) = assign_speakers([(1_000, 1_000)], turns, turns)

    assert assigned.speaker == "SPEAKER_00"
    assert assigned.candidates == ("SPEAKER_00",)
    assert assigned.overlap is False


@pytest.mark.parametrize(
    ("spans", "expected"),
    [
        pytest.param([(200, 300), (400, 400)], ["SPEAKER_01", "SPEAKER_01"], id="preceding"),
        pytest.param([(400, 400)], ["SPEAKER_02"], id="latest-start"),
        pytest.param([(50, 150), (400, 400)], ["SPEAKER_03", "SPEAKER_02"], id="unrelated"),
    ],
)
def test_zero_length_span_at_a_turn_boundary(
    spans: list[tuple[int, int]], expected: list[str]
) -> None:
    turns = [
        SpeakerTurn(0, 200, "SPEAKER_03"),
        SpeakerTurn(200, 400, "SPEAKER_01"),
        SpeakerTurn(400, 800, "SPEAKER_02"),
    ]

    assigned = assign_speakers(spans, turns, turns)

    assert [item.speaker for item in assigned] == expected
    assert assigned[-1].candidates == ("SPEAKER_01", "SPEAKER_02")
    assert assigned[-1].overlap is False


def test_zero_length_span_can_take_a_speaker_from_overlapping_turns() -> None:
    exclusive = [SpeakerTurn(0, 2_000, "SPEAKER_00")]
    overlapping = [SpeakerTurn(1_000, 1_500, "SPEAKER_01"), *exclusive]

    point, word = assign_speakers([(1_200, 1_200), (1_200, 1_400)], exclusive, overlapping)

    assert (point.speaker, point.candidates, point.overlap) == (
        "SPEAKER_01",
        ("SPEAKER_00", "SPEAKER_01"),
        True,
    )
    assert (word.speaker, word.candidates, word.overlap) == (
        "SPEAKER_00",
        ("SPEAKER_00", "SPEAKER_01"),
        True,
    )


def test_zero_length_span_outside_turns_prefers_the_preceding_speaker() -> None:
    turns = [SpeakerTurn(0, 500, "SPEAKER_00"), SpeakerTurn(2_000, 2_500, "SPEAKER_01")]
    spans = [(0, 400), (600, 700), (1_900, 1_900), (2_000, 2_400)]

    assigned = assign_speakers(spans, turns, turns)

    assert [item.speaker for item in assigned] == ["SPEAKER_00", None, "SPEAKER_00", "SPEAKER_01"]
    assert assigned[2].candidates == ()
    assert assigned[2].overlap is False


def test_zero_length_spans_outside_turns_take_the_following_speaker_when_needed() -> None:
    turns = [SpeakerTurn(1_000, 2_000, "SPEAKER_00"), SpeakerTurn(2_000, 2_500, "SPEAKER_01")]
    spans = [(100, 100), (200, 300), (400, 400), (1_000, 1_000), (2_000, 2_400)]

    assigned = assign_speakers(spans, turns, turns)

    assert [item.speaker for item in assigned] == [
        "SPEAKER_00",
        None,
        "SPEAKER_00",
        "SPEAKER_00",
        "SPEAKER_01",
    ]
    assert assigned[0].candidates == ()
    assert assigned[0].overlap is False


def test_zero_length_spans_outside_turns_without_an_assigned_neighbor_stay_unassigned() -> None:
    turns = [SpeakerTurn(1_000, 2_000, "SPEAKER_00")]

    assigned = assign_speakers([(100, 100), (200, 400), (500, 500)], turns, turns)

    assert [item.speaker for item in assigned] == [None, None, None]


@pytest.mark.parametrize("spans", [[(2_000, 3_000), (0, 1_000)], [(500, 100)], [(-1, 100)]])
def test_unordered_or_invalid_spans_are_rejected(spans: list[tuple[int, int]]) -> None:
    with pytest.raises(ValueError, match="Transcript spans"):
        assign_speakers(spans, [], [])


def test_words_join_into_segments_that_break_on_speaker_segment_and_pause() -> None:
    turns = [SpeakerTurn(0, 2_000, "SPEAKER_00"), SpeakerTurn(2_000, 9_000, "SPEAKER_01")]
    words = [
        TimedWord(0, 500, " Good", 0),
        TimedWord(500, 1_000, " morning", 0),
        TimedWord(2_100, 2_600, " Hello", 0),
        TimedWord(2_600, 3_000, " there", 1),
        TimedWord(5_000, 5_400, " again", 1),
    ]

    segments = speaker_segments(words, turns, turns)

    assert [(item.start_ms, item.end_ms, item.text, item.speaker) for item in segments] == [
        (0, 1_000, "Good morning", "SPEAKER_00"),
        (2_100, 2_600, "Hello", "SPEAKER_01"),
        (2_600, 3_000, "there", "SPEAKER_01"),
        (5_000, 5_400, "again", "SPEAKER_01"),
    ]


def test_zero_length_word_keeps_the_sentence_in_one_speaker_row() -> None:
    turns = [SpeakerTurn(0, 2_000, "SPEAKER_00")]
    words = [
        TimedWord(100, 300, "對，", 0),
        TimedWord(300, 300, "對", 0),
        TimedWord(300, 800, "方是紙鶴。", 0),
    ]

    assert speaker_segments(words, turns, turns) == [
        SpeakerSegment(100, 800, "對，對方是紙鶴。", "SPEAKER_00", False)
    ]


def test_zero_length_word_keeps_simultaneous_speech_in_one_row() -> None:
    exclusive = [SpeakerTurn(0, 2_000, "SPEAKER_00")]
    overlapping = [*exclusive, SpeakerTurn(1_000, 1_500, "SPEAKER_01")]
    words = [
        TimedWord(1_050, 1_150, "對，", 0),
        TimedWord(1_150, 1_150, "對", 0),
        TimedWord(1_150, 1_300, "方是紙鶴。", 0),
    ]

    assert speaker_segments(words, exclusive, overlapping) == [
        SpeakerSegment(1_050, 1_300, "對，對方是紙鶴。", "SPEAKER_00", True)
    ]


def test_zero_length_words_in_simultaneous_speech_do_not_make_a_solo_sample() -> None:
    exclusive = [SpeakerTurn(0, 2_000, "SPEAKER_00")]
    overlapping = [*exclusive, SpeakerTurn(1_000, 1_500, "SPEAKER_01")]
    words = [TimedWord(1_100, 1_100, "紙", 0), TimedWord(1_300, 1_300, "鶴", 0)]

    segments = speaker_segments(words, exclusive, overlapping)

    assert segments == [SpeakerSegment(1_100, 1_300, "紙鶴", "SPEAKER_01", True)]
    assert speaker_samples(segments) == []


def test_sample_is_each_speakers_longest_short_segment_spoken_alone() -> None:
    segments = [
        SpeakerSegment(0, 3_000, "short", "SPEAKER_00", False),
        SpeakerSegment(3_000, 9_000, "longer", "SPEAKER_00", False),
        SpeakerSegment(9_000, 30_000, "too long", "SPEAKER_00", False),
        SpeakerSegment(30_000, 38_000, "talked over", "SPEAKER_01", True),
        SpeakerSegment(38_000, 40_000, "alone", "SPEAKER_01", False),
        SpeakerSegment(40_000, 45_000, "only overlapping", "SPEAKER_02", True),
        SpeakerSegment(45_000, 47_000, "nobody", None, False),
    ]

    assert speaker_samples(segments) == [
        SpeakerSample("SPEAKER_00", 3_000, 9_000, "longer"),
        SpeakerSample("SPEAKER_01", 38_000, 40_000, "alone"),
    ]
