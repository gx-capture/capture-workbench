from __future__ import annotations

import importlib.util
import json
import sys
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
MANIFEST_PATH = SCRIPTS / "speech_dialogue_manifest.json"


def _load(module_name: str):
    path = SCRIPTS / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(SCRIPTS))
try:
    score = _load("speech_dialogue_score")
    mix = _load("speech_dialogue_mix")
    benchmark = _load("speech_dialogue_benchmark")
    level = _load("speech_level_benchmark")
finally:
    sys.path.remove(str(SCRIPTS))


def _dialogue(scored: dict) -> dict:
    return {**scored, "wordSpeakerCorrect": None, "wordSpeakerTotal": None}


def test_character_alignment_preserves_matches_with_linear_memory() -> None:
    reference = "a" * 255 + "x" + "b" * 255 + "y"
    hypothesis = "a" * 255 + "q" + "b" * 255 + "z"

    tracemalloc.start()
    try:
        kept = score.matched_positions(reference, hypothesis)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert kept == ([True] * 255 + [False]) * 2
    assert peak < 512 * 1024
    assert score.matched_positions("aab", "ac") == [False, True, False]


def test_trim_silence_drops_quiet_edges() -> None:
    audio = np.array([0, 10, 400, 10, 900, 0, 0], dtype=np.int16)
    trimmed, leading, trailing = mix.trim_silence(audio, threshold=200)
    assert trimmed.tolist() == [400, 10, 900]
    assert (leading, trailing) == (2, 2)


def test_trim_silence_of_all_quiet_is_empty() -> None:
    trimmed, leading, trailing = mix.trim_silence(np.zeros(4, dtype=np.int16))
    assert trimmed.tolist() == []
    assert (leading, trailing) == (4, 0)


def test_place_utterances_honors_gaps_and_sample_rounding() -> None:
    placed = mix.place_utterances([1000, 500], [0, 250], sample_rate=1000)
    assert placed[1]["startSample"] == 1250
    bumped = mix.place_utterances([1], [0], sample_rate=16000)
    assert (bumped[0]["startMs"], bumped[0]["endMs"]) == (0, 1)
    with pytest.raises(ValueError, match="zero"):
        mix.place_utterances([10], [5])
    with pytest.raises(ValueError, match="before the start"):
        mix.place_utterances([100, 100, 50], [0, -40, -1000], sample_rate=1000)


def test_render_trims_silence_then_overlaps_at_the_planned_gap() -> None:
    mixed, described, trimmed = mix.render_dialogue(
        [
            {
                "speaker": "A",
                "text": "甲",
                "gapBeforeMs": 0,
                "designLength": "long",
                "samples": np.array([0, 0, 1000, 1000, 1000, 1000, 0, 0], dtype=np.int16),
            },
            {
                "speaker": "B",
                "text": "乙",
                "gapBeforeMs": -2,
                "designLength": "short",
                "samples": np.array([2000, 2000, 2000, 2000, 2000], dtype=np.int16),
            },
        ],
        sample_rate=1000,
    )
    assert trimmed[0].tolist() == [1000, 1000, 1000, 1000]
    assert described[0]["trimmedLeadingSamples"] == 2
    assert described[0]["trimmedTrailingSamples"] == 2
    assert (described[1]["startSample"], described[1]["endSample"]) == (2, 7)
    assert mixed.tolist() == [1000, 1000, 3000, 3000, 2000, 2000, 2000]
    with pytest.raises(ValueError, match="empty"):
        mix.render_dialogue([{"gapBeforeMs": 0, "samples": np.zeros(4, dtype=np.int16)}])


def test_mix_sums_offsets_and_limits_the_peak() -> None:
    joined = mix.mix_at_offsets(
        [(0, np.array([1, 2], dtype=np.int16)), (2, np.array([3], dtype=np.int16))]
    )
    assert joined.tolist() == [1, 2, 3]
    overlapped = mix.mix_at_offsets(
        [
            (0, np.array([10, 10, 10], dtype=np.int16)),
            (1, np.array([5, 5], dtype=np.int16)),
        ]
    )
    assert overlapped.tolist() == [10, 15, 15]
    tail = mix.mix_at_offsets(
        [
            (0, np.ones(10, dtype=np.int16)),
            (2, np.full(3, 2, dtype=np.int16)),
        ]
    )
    assert tail.tolist() == [1, 1, 3, 3, 3, 1, 1, 1, 1, 1]
    loud = np.array([30000, 30000, 30000], dtype=np.int16)
    extra = np.array([30000, 30000], dtype=np.int16)
    limited = mix.mix_at_offsets([(0, loud), (1, extra)])
    assert int(limited.max()) <= 32767
    assert limited[1] > limited[0]
    assert limited[2] > limited[0]


def test_exclusive_reference_keeps_the_speaker_who_started_earlier() -> None:
    overlap = score.exclusive_reference_spans(
        [
            {"speaker": "A", "startMs": 0, "endMs": 1000},
            {"speaker": "B", "startMs": 700, "endMs": 1200},
            {"speaker": "A", "startMs": 2000, "endMs": 2500},
        ]
    )
    assert overlap == [(0, 1000, "A"), (1000, 1200, "B"), (2000, 2500, "A")]
    tie = score.exclusive_reference_spans(
        [
            {"speaker": "B", "startMs": 0, "endMs": 800},
            {"speaker": "A", "startMs": 0, "endMs": 500},
        ]
    )
    assert tie == [(0, 500, "A"), (500, 800, "B")]


def test_character_recall_ignores_punctuation_and_sets_the_missing_line() -> None:
    assert score.character_recall("三月五號", "三月五號") == 1
    assert score.character_recall("三月五號", "三月") == 0.5
    assert score.character_recall("對", "") == 0
    assert score.character_recall("對", "對對") == 1
    assert score.character_recall("好，沒問題", "好沒問題") == 1
    assert score.character_recall("ＱＸ４７", "qx47") == 1
    kept = score.score_timeline(
        [_utterance("A", 0, 1000, "一二三四五", 0)],
        [_row("A", 0, 1000, "一")],
    )
    assert kept["utterances"][0]["characterRecall"] == 0.2
    assert kept["utterances"][0]["missing"] is False
    missing = score.score_timeline(
        [_utterance("A", 0, 1000, "對", 0)],
        [_row("A", 0, 1000, "")],
    )
    assert missing["utterances"][0]["missing"] is True


def test_boundary_distance_is_zero_inside_the_turn() -> None:
    assert score.boundary_distance_ms(0, 10, []) is None
    assert score.boundary_distance_ms(0, 10, [5]) == 0
    assert score.boundary_distance_ms(0, 10, [10]) == 0
    assert score.boundary_distance_ms(0, 10, [12]) == 2
    assert score.boundary_distance_ms(100, 200, [40]) == 60
    with pytest.raises(ValueError, match="reversed"):
        score.boundary_distance_ms(10, 0, [1])


def test_length_and_gap_buckets_use_the_planned_edges() -> None:
    assert score.length_bucket(2000) == "short"
    assert score.length_bucket(2001) == "mid"
    assert score.length_bucket(8000) == "mid"
    assert score.length_bucket(8001) == "long"
    assert score.gap_bucket(-1) == "overlap"
    assert score.gap_bucket(0) == "close"
    assert score.gap_bucket(299) == "close"
    assert score.gap_bucket(300) == "near"
    assert score.gap_bucket(799) == "near"
    assert score.gap_bucket(800) == "separated"
    assert score.gap_bucket(1000) == "separated"
    assert score.gap_bucket(0, opening=True) == "opening"


def test_a_merged_row_absorbs_a_short_turn_at_a_boundary() -> None:
    utterances = [
        _utterance("A", 0, 10000, "我們今天討論驗收範圍", 0, "long"),
        _utterance("B", 9700, 10200, "對", -300, "short"),
    ]
    scored = score.score_timeline(
        utterances,
        [_row("A", 0, 10200, "我們今天討論驗收範圍對")],
        boundaries_ms=[10200],
    )
    short = scored["utterances"][1]
    assert short["missing"] is False
    assert short["characterRecall"] == 1
    assert short["absorbed"] is True
    assert short["boundaryDistanceMs"] == 0
    assert short["lengthBucket"] == "short"
    assert short["gapBucket"] == "overlap"
    assert scored["utterances"][0]["boundaryDistanceMs"] == 200
    assert scored["mergedRows"] == 1
    assert scored["absorbedShortTurns"] == 1
    stats = score.summarize([_dialogue(scored)])
    assert stats["missingUtterances"] == 0
    assert stats["shortKeptBoundaryDistanceMedianMs"] == 0
    assert stats["keptBoundaryDistanceMedianMs"] == 100
    assert [(row["length"], row["gap"]) for row in stats["byLengthAndGap"]] == [
        ("short", "overlap"),
        ("long", "opening"),
    ]


def test_a_missing_turn_is_not_absorbed_and_is_measured_from_the_cut() -> None:
    utterances = [
        _utterance("A", 0, 10000, "我們今天討論驗收範圍", 0, "long"),
        _utterance("B", 9700, 10200, "對", -300, "short"),
        _utterance("A", 10300, 20000, "那就照這個範圍去做", 100, "long"),
        _utterance("B", 20100, 20500, "好", 100, "short"),
    ]
    scored = score.score_timeline(
        utterances,
        [
            _row("A", 0, 10200, "我們今天討論驗收範圍"),
            _row("A", 10300, 20500, "那就照這個範圍去做"),
        ],
        boundaries_ms=[10200, 23000],
    )
    lost, far = scored["utterances"][1], scored["utterances"][3]
    assert (lost["missing"], lost["absorbed"]) == (True, False)
    assert (far["missing"], far["absorbed"]) == (True, False)
    stats = score.summarize([_dialogue(scored)])
    assert stats["missingNearBoundary"] == 1
    assert stats["shortMissingFarFromCut"] == 1
    assert stats["shortMissingFarFromCutMedianMs"] == 2500
    assert stats["characters"] == 21
    assert stats["charactersLost"] == 2


def test_cut_losses_mark_a_dropped_stretch_inside_a_turn() -> None:
    utterances = [_utterance("A", 0, 10000, "一二三四五六七八九十", 0, "long")]
    kept = [[True] * 5 + [False] * 5]
    losses = score.cut_losses(utterances, kept, [5000, 10000])
    assert losses[0] == {
        "cutMs": 5000,
        "insideTurn": True,
        "charactersAfter": 5,
        "lostAfter": 5,
        "dropped": True,
    }
    assert losses[1]["insideTurn"] is False
    assert losses[1]["charactersAfter"] == 0
    assert losses[1]["dropped"] is False


def test_row_statistics_count_zero_length_rows_without_speaker() -> None:
    rows = [
        {**_row("A", 0, 900, "範圍"), "words": [{"startMs": 0, "endMs": 900, "text": "範圍"}]},
        {**_row(None, 950, 951, "對"), "words": [{"startMs": 950, "endMs": 950, "text": "對"}]},
        {
            **_row("A", 950, 2000, "方很好"),
            "words": [{"startMs": 950, "endMs": 2000, "text": "方很好"}],
        },
    ]
    assert score.row_statistics(rows) == {
        "rowCount": 3,
        "rowsWithoutSpeaker": 1,
        "zeroLengthRowsWithoutSpeaker": 1,
        "rowsOfAtMostTwoCharacters": 2,
    }
    assert (
        score.row_statistics([_row(None, 0, 10, "一句話")])["zeroLengthRowsWithoutSpeaker"] is None
    )


def test_a_planned_overlap_alone_does_not_merge_separate_rows() -> None:
    utterances = [
        _utterance("A", 0, 10000, "我們今天討論驗收範圍", 0, "long"),
        _utterance("B", 9700, 10200, "對", -300, "short"),
    ]
    scored = score.score_timeline(
        utterances,
        [
            _row("A", 0, 9000, "我們今天討論驗收範圍"),
            _row("B", 9700, 10200, "對"),
        ],
    )
    assert scored["mergedRows"] == 0
    assert scored["absorbedShortTurns"] == 0
    assert scored["utterances"][1]["absorbed"] is False
    assert scored["utterances"][1]["characterRecall"] == 1
    assert scored["utterances"][1]["missing"] is False


def test_word_timed_row_merges_when_its_words_have_two_speakers() -> None:
    utterances = [
        _utterance("A", 0, 900, "範圍", 0, "long"),
        _utterance("B", 1000, 1500, "對", 100, "short"),
    ]
    row = _row("A", 0, 1400, "範圍對")
    row["words"] = [
        {"startMs": 0, "endMs": 800, "text": "範圍"},
        {"startMs": 1000, "endMs": 1400, "text": "對"},
    ]
    scored = score.score_timeline(utterances, [row])
    assert scored["mergedRows"] == 1
    assert scored["utterances"][1]["absorbed"] is True
    assert (
        score.row_reference_speakers({"words": [], "startMs": 0, "endMs": 5000}, utterances)
        == set()
    )


def test_word_speaker_accuracy_maps_labels_and_skips_ties() -> None:
    words = [
        {"startMs": 0, "endMs": 400, "text": "甲"},
        {"startMs": 1100, "endMs": 1400, "text": "乙"},
    ]
    utterances = [
        {"speaker": "A", "startMs": 0, "endMs": 1000},
        {"speaker": "B", "startMs": 1000, "endMs": 1500},
    ]
    mapped = score.word_speaker_accuracy(words, ["S1", "S0"], utterances)
    assert mapped["accuracy"] == 1
    assert mapped["mapping"] == {"S1": "A", "S0": "B"}
    assert score.word_speaker_accuracy(words, ["A", "A"], utterances)["accuracy"] == 0.5
    blank = score.word_speaker_accuracy(words, [None, None], utterances)
    assert blank["accuracy"] == 0
    assert blank["correct"] == 0
    tie_turns = [
        {"speaker": "A", "startMs": 0, "endMs": 1000},
        {"speaker": "B", "startMs": 800, "endMs": 1200},
    ]
    assert score.reference_speaker({"startMs": 800, "endMs": 1000}, tie_turns) is None
    assert score.reference_speaker({"startMs": 900, "endMs": 1100}, tie_turns) == "B"
    tied = score.word_speaker_accuracy(
        [{"startMs": 800, "endMs": 1000, "text": "重"}], ["A"], tie_turns
    )
    assert tied["total"] == 0
    assert tied["uncovered"] == 1
    assert tied["accuracy"] is None


def test_a_zero_length_word_without_speaker_counts_as_wrong() -> None:
    utterances = [
        {"speaker": "A", "startMs": 0, "endMs": 1000},
        {"speaker": "B", "startMs": 1100, "endMs": 1500},
    ]
    words = [
        {"startMs": 0, "endMs": 400, "text": "甲"},
        {"startMs": 600, "endMs": 600, "text": "乙"},
        {"startMs": 1200, "endMs": 1400, "text": "丙"},
    ]
    assert score.reference_speaker(words[1], utterances) == "A"
    assert score.word_owner(words[1], utterances) == 0
    scored = score.word_speaker_accuracy(words, ["S0", None, "S1"], utterances)
    assert (scored["correct"], scored["total"]) == (2, 3)
    assert (scored["zeroLength"], scored["zeroLengthWithoutSpeaker"]) == (1, 1)


def test_assign_row_words_consumes_text_in_order() -> None:
    assigned = score.assign_row_words(
        [{"text": "你好"}, {"text": "對"}],
        [{"text": "你"}, {"text": "好"}, {"text": "對"}],
    )
    assert [word["text"] for word in assigned[0]["words"]] == ["你", "好"]
    assert [word["text"] for word in assigned[1]["words"]] == ["對"]
    with pytest.raises(ValueError, match="does not match"):
        score.assign_row_words([{"text": "你好"}], [{"text": "你"}, {"text": "呀"}])


def test_paired_scoring_does_not_invent_merge_counts() -> None:
    scored = score.score_paired(
        [
            _utterance("A", 0, 500, "對", 0, "short"),
            _utterance("B", 500, 1000, "好", 0, "short"),
        ],
        ["對", "不"],
    )
    assert scored["mergedRows"] is None
    assert scored["shortTurns"] is None
    assert scored["utterances"][0]["characterRecall"] == 1
    assert scored["utterances"][0]["absorbed"] is None
    assert scored["utterances"][1]["missing"] is True
    stats = score.summarize([_dialogue(scored)])
    assert stats["mergedRows"] is None
    assert stats["absorbedShortTurnShare"] is None


def test_manifest_follows_the_dialogue_design() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["voices"]["A"] != manifest["voices"]["B"]
    assert [(row["name"], row["maxMs"]) for row in manifest["lengthBucketsMs"]] == list(
        score.LENGTH_LIMITS
    )
    assert [(row["name"], row["maxMs"]) for row in manifest["gapBucketsMs"]] == list(
        score.GAP_LIMITS
    )
    ids = [dialogue["id"] for dialogue in manifest["dialogues"]]
    assert len(ids) == len(set(ids))
    seen_gaps = set()
    for dialogue in manifest["dialogues"]:
        utterances = dialogue["utterances"]
        assert utterances[0]["gapBeforeMs"] == 0
        for index, utterance in enumerate(utterances):
            assert utterance["speaker"] == ("A" if index % 2 == 0 else "B")
            assert utterance["designLength"] in {"short", "mid", "long"}
            assert utterance["text"]
            if index:
                seen_gaps.add(score.gap_bucket(utterance["gapBeforeMs"]))
    assert seen_gaps == {"overlap", "close", "near", "separated"}
    controls = [dialogue for dialogue in manifest["dialogues"] if dialogue.get("control")]
    assert controls
    for control in controls:
        assert {item["designLength"] for item in control["utterances"]} == {"long"}
        assert all(item["gapBeforeMs"] >= 1000 for item in control["utterances"][1:])


def test_alignment_does_not_credit_a_reply_for_the_same_character_elsewhere() -> None:
    assert score.aligned_recalls(["我們對方很好", "對"], "我們對方很好。") == [1.0, 0.0]
    assert score.aligned_recalls(["我們對方很好", "對"], "我們對方很好對") == [1.0, 1.0]
    assert score.aligned_recalls(["", "好"], "好") == [1.0, 1.0]


def test_time_row_merges_when_it_covers_most_of_a_short_reply() -> None:
    utterances = [
        _utterance("A", 0, 10000, "我們今天討論驗收範圍", 0, "long"),
        _utterance("B", 10100, 10440, "對", 100, "short"),
        _utterance("A", 10600, 20000, "那就照這個範圍去做", 160, "long"),
    ]
    joined = score.score_timeline(utterances, [_row(None, 0, 20000, "對")])
    assert joined["mergedRows"] == 1
    assert joined["utterances"][1]["absorbed"] is True
    split = score.score_timeline(
        utterances,
        [
            _row(None, 0, 10150, "前"),
            _row(None, 10100, 10440, "對"),
            _row(None, 10500, 20000, "後"),
        ],
    )
    assert split["mergedRows"] == 0


def test_turn_causes_report_diarization_cover_and_shared_sentences() -> None:
    utterances = [
        _utterance("A", 0, 1000, "範圍", 0, "long"),
        _utterance("B", 1100, 1500, "對", 100, "short"),
        _utterance("A", 1600, 3000, "照做", 100, "long"),
    ]
    words = [
        {"startMs": 0, "endMs": 900, "text": "範圍", "segment": 0},
        {"startMs": 1100, "endMs": 1400, "text": "對", "segment": 0},
        {"startMs": 1600, "endMs": 2900, "text": "照做", "segment": 1},
    ]
    turns = [
        {"startMs": 0, "endMs": 1550, "speaker": "S0"},
        {"startMs": 1550, "endMs": 3000, "speaker": "S1"},
    ]
    causes = score.turn_causes(utterances, words, ["S0", "S0", "S1"], turns, {"S0": "A"})
    assert causes[1] == {
        "ownedWords": 1,
        "wordsOnRightSpeaker": 0,
        "sharesSentence": True,
        "diarizedShare": 0.0,
    }
    assert causes[0]["diarizedShare"] == 1.0
    assert causes[2]["sharesSentence"] is False
    assert score.word_owner({"startMs": 950, "endMs": 1150}, utterances) is None


def test_compare_conditions_counts_turns_lost_in_a_but_kept_alone() -> None:
    def dialogue(missing: list[bool]) -> dict:
        return {
            "id": "d",
            "utterances": [{"lengthBucket": "short", "missing": flag} for flag in missing],
        }

    rows = score.compare_conditions({"A": [dialogue([True, True])], "C": [dialogue([False, True])]})
    assert rows == [
        {"length": "short", "utterances": 2, "missingA": 2, "missingC": 1, "missingAKeptC": 1}
    ]


def test_reference_turns_split_the_capture_rows_at_each_speaker() -> None:
    utterances = [
        _utterance("A", 0, 1000, "範圍", 0, "long"),
        _utterance("B", 1100, 1500, "對", 100, "short"),
    ]
    result = benchmark.WorkerRunResult(
        segments=(
            benchmark.WorkerSegment(
                order=0,
                text="範圍對",
                start_ms=0,
                end_ms=1400,
                words=(
                    benchmark.WorkerWord(0, 900, "範圍"),
                    benchmark.WorkerWord(1100, 1400, "對"),
                ),
            ),
        ),
        engine="speech-recognition",
        model="synthetic",
        digest="synthetic",
        device="cpu",
        warnings=(),
    )
    rows = benchmark.speaker_rows(result, benchmark.reference_diarization(utterances))
    assert [(row["speaker"], row["text"]) for row in rows] == [("A", "範圍"), ("B", "對")]


def test_window_boundaries_include_edges_overlap_midpoints_and_cuts() -> None:
    windows = [(0, 120_000), (90_000, 210_000), (180_000, 250_000)]
    assert benchmark.window_boundaries(windows, [30_000]) == [
        30_000,
        90_000,
        105_000,
        120_000,
        180_000,
        195_000,
        210_000,
    ]
    assert benchmark.window_boundaries([], []) == []


def _utterance(
    speaker: str,
    start_ms: int,
    end_ms: int,
    text: str,
    gap_ms: int,
    design: str = "short",
) -> dict:
    return {
        "speaker": speaker,
        "startMs": start_ms,
        "endMs": end_ms,
        "text": text,
        "gapBeforeMs": gap_ms,
        "designLength": design,
    }


def _row(speaker: str | None, start_ms: int, end_ms: int, text: str) -> dict:
    return {"speaker": speaker, "startMs": start_ms, "endMs": end_ms, "text": text}


@pytest.mark.parametrize("name", level.TREATMENTS)
def test_level_treatment_keeps_impulse_time_and_partial_final_frame(name):
    try:
        level.check_filters([name])
    except RuntimeError as error:
        pytest.skip(str(error))
    audio = np.zeros(9 * mix.SAMPLE_RATE + 137, dtype=np.float32)
    position = 3 * mix.SAMPLE_RATE + 501
    audio[position] = 0.5
    output = level.treat(audio, name)
    assert output.shape == audio.shape
    assert output.dtype == np.float32
    assert np.argmax(np.abs(output)) == position


def test_level_benchmark_measures_the_runtimes_own_treatment_once(monkeypatch, tmp_path):
    audio = np.ones(16000, dtype=np.float32)
    monkeypatch.setattr(level.speech_level, "raise_quiet_speech", lambda samples: samples / 2)
    np.testing.assert_array_equal(level.treat(audio, "speechnorm"), audio / 2)

    def transcribe(path, **_kwargs):
        assert path.name == "none.wav"
        raised, chunks = level.speech_recognition._raised_chunks(audio)
        np.testing.assert_array_equal(raised, audio / 2)
        np.testing.assert_array_equal(chunks[0][1], audio / 2)
        raise InterruptedError

    with pytest.raises(InterruptedError):
        level.recognize(
            SimpleNamespace(untreated_cuts=False),
            SimpleNamespace(transcribe=transcribe),
            tmp_path,
            [],
            [{"treatment": "speechnorm"}],
        )


def test_window_gain_raises_quiet_speech_without_clipping_or_lifting_room_floor():
    rate = mix.SAMPLE_RATE
    tone = np.sin(2 * np.pi * 220 * np.arange(2 * rate) / rate).astype(np.float32)
    noise = np.random.default_rng(7).normal(0, 0.00025, 20 * rate).astype(np.float32)
    audio = np.concatenate([tone * 0.9, tone * 0.002, noise, tone * 0.002])
    output = level.treat(audio, "gain")
    np.testing.assert_allclose(output[: 2 * rate], tone * 0.9)
    assert np.max(np.abs(output)) < 1
    quiet = slice(2 * rate, 4 * rate)
    assert level.rms(output[quiet]) > 5 * level.rms(audio[quiet])
    floor = output[4 * rate : -2 * rate]
    np.testing.assert_array_equal(floor, noise)
    assert 20 * np.log10(level.rms(floor)) < -70


def test_noise_characters_use_half_open_gaps_and_count_normalized_word_midpoints():
    turns = [_utterance("A", 0, 1000, "甲", 0), _utterance("B", 21000, 22000, "乙", 20000)]
    words = [
        _row(None, 900, 1098, "甲"),
        _row(None, 1000, 1000, "嗯！"),
        _row(None, 2000, 2600, "好 吧"),
        _row(None, 20900, 21100, "乙"),
    ]
    assert level.gap_characters(words, turns) == 3
    assert level.quiet_errors(words, turns) == (0, 1)
    assert level.quiet_errors(words[:-1], turns) == (1, 1)
    assert level.quiet_lost("甲乙", turns) == 0
    assert level.quiet_lost("甲", turns) == 1


def test_level_character_errors_keep_the_edit_breakdown():
    assert level.edits("甲乙丙丁戊己", "乙丙壬戊己庚") == {
        "characters": 6,
        "errors": 3,
        "deletions": 1,
        "insertions": 1,
        "substitutions": 1,
    }


def test_room_echo_follows_the_direct_sound_and_keeps_the_length():
    clip = np.zeros(mix.SAMPLE_RATE, dtype=np.float32)
    clip[100] = 1
    heard = level.in_room(clip)
    assert heard.shape == clip.shape
    assert heard.dtype == np.float32
    np.testing.assert_allclose(heard[:100], 0, atol=1e-6)
    assert np.sum(heard[101:] ** 2) == pytest.approx(1, abs=0.01)


def test_untreated_cuts_are_the_runtimes_when_the_treatment_moves_the_quietest_point(monkeypatch):
    rate = mix.SAMPLE_RATE
    audio = np.tile(np.array([0.2, -0.2], dtype=np.float32), 20 * rate)
    audio[28 * rate : 29 * rate] *= 0.05
    moved = audio.copy()
    moved[32 * rate : 33 * rate] *= 0.01
    monkeypatch.setattr(level.speech_level, "raise_quiet_speech", lambda _audio: moved)
    monkeypatch.setattr(level.speech_recognition, "raise_quiet_speech", lambda _audio: moved)
    treated, chunks = level.treated_chunks(audio, "speechnorm", True)
    runtime, expected = level.speech_recognition._raised_chunks(audio)
    assert treated is runtime is moved
    assert [start for start, _ in chunks] == [start for start, _ in expected]
    for (_, chunk), (_, wanted) in zip(chunks, expected, strict=True):
        np.testing.assert_array_equal(chunk, wanted)
    _, shifted = level.treated_chunks(audio, "speechnorm", False)
    assert shifted[1][0] >= 32 * rate > chunks[1][0]


def test_level_tables_add_up_the_dialogues_before_dividing():
    common = {"recording": "long", "bDb": -20, "treatment": "none", "ADbfs": -22.0}
    rows = [
        {**common, "dialogue": "d1", "errors": 1, "characters": 10},
        {**common, "dialogue": "d2", "errors": 5, "characters": 30},
    ]
    (pool,) = level.pooled(rows)
    assert pool["dialogues"] == 2
    assert pool["ADbfs"] == -22
    assert pool["cer"] == 6 / 40


@pytest.mark.parametrize("db", level.LEVELS)
def test_level_recording_controls_the_voice_ratio_and_room_noise(monkeypatch, db):
    rate = mix.SAMPLE_RATE
    clips = {"A": np.full(rate, 4000, dtype=np.int16), "B": np.full(rate, 7000, dtype=np.int16)}
    monkeypatch.setattr(level.mix, "read_pcm", clips.__getitem__)
    item = {
        "utterances": [_utterance("A", 0, 1000, "甲", 0), _utterance("B", 1100, 2100, "乙", 100)],
        "utterancePaths": ["A", "B"],
    }
    audio, turns = level.recording(item, "long", db)
    assert level.intervals(turns) == [(1000, 21000)]
    assert audio.dtype == np.float32
    assert len(audio) == 22 * rate
    a = level.rms(audio[:rate])
    assert 20 * np.log10(level.rms(audio[-rate:]) / a) == pytest.approx(db, abs=0.25)
    noise = audio[rate:-rate]
    assert 20 * np.log10(level.rms(noise) / a) == pytest.approx(-50, abs=0.1)
    control, _ = level.recording(item, "long", 0)
    np.testing.assert_array_equal(noise, control[rate:-rate])
