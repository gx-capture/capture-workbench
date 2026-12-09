from __future__ import annotations

import importlib.util
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
MODULE_PATH = SCRIPTS / "speech_benchmark.py"
sys.path.insert(0, str(SCRIPTS))
try:
    spec = importlib.util.spec_from_file_location("speech_benchmark", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    benchmark = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = benchmark
    spec.loader.exec_module(benchmark)
finally:
    sys.path.remove(str(SCRIPTS))


def test_normalize_folds_width_and_case_and_drops_spaces_and_punctuation() -> None:
    assert benchmark.normalize("霧舟， Ｑｖ－１２。\tMiXa\n") == "霧舟qv12mixa"


def test_recall_counts_exact_occurrences_and_prefers_the_longest_match() -> None:
    pattern = benchmark.term_pattern(["霧舟", "霧舟灣", "XQ20"])
    result = benchmark.score_clip("霧舟灣、霧舟灣，XQ20", "霧舟灣和霧舟與ＸＱ－２０", pattern)
    assert result["referenceTermOccurrences"] == 3
    assert result["recalledTermOccurrences"] == 2
    assert result["falseInsertionsByTerm"] == {"霧舟": 1}


def test_insertions_count_repeated_absent_terms_and_ignore_present_terms() -> None:
    pattern = benchmark.term_pattern(["霧舟", "XQ20"])
    positive = benchmark.score_clip("先談霧舟", "先談霧舟、霧舟和XQ20", pattern)
    negative = benchmark.score_clip("先談五週", "先談霧舟與霧舟", pattern)
    assert positive["falseInsertionsByTerm"] == {"xq20": 1}
    assert negative["falseInsertionsByTerm"] == {"霧舟": 2}
    rows = [
        {**positive, "kind": "positive", "recognitionMs": 10, "warning": None},
        {**negative, "kind": "negative", "recognitionMs": 20, "warning": "limit"},
    ]
    stats = benchmark.aggregate(rows, prompt_length=5)
    assert stats["falseInsertions"] == {
        "positive": {"occurrences": 1, "affectedClips": 1, "clips": 1},
        "negative": {"occurrences": 2, "affectedClips": 1, "clips": 1},
    }
    assert stats["extraRepeats"] == {"occurrences": 1, "affectedClips": 1, "clips": 2}
    assert stats["clipsWithWarning"] == 1
    assert stats["outsideTermCerByKind"]["negative"] == 5 / 4
    assert stats["recognitionMedianMs"] == 15
    assert stats["recognitionTotalMs"] == 30


def test_outside_term_cer_charges_what_replaced_a_term_to_the_term() -> None:
    pattern = benchmark.term_pattern(["霧舟", "XQ20"])
    result = benchmark.score_clip("今天談霧舟，再對帳", "今天談 XQ20 再核帳", pattern)
    assert result["outsideTermReferenceCharacters"] == 6
    assert result["outsideTermEdits"] == 1
    right = benchmark.score_clip("今天談霧舟再對帳", "今天談霧舟再核帳", pattern)
    wrong = benchmark.score_clip("今天談霧舟再對帳", "今天談無周之再核帳", pattern)
    assert right["outsideTermEdits"] == wrong["outsideTermEdits"] == 1
    assert (right["termEdits"], wrong["termEdits"]) == (0, 3)
    assert wrong["termReferenceCharacters"] == 2
    rows = [{**wrong, "kind": "positive", "recognitionMs": 1, "warning": None}]
    assert benchmark.aggregate(rows, prompt_length=0)["termSpanCer"] == 3 / 2


def test_outside_term_cer_counts_term_insertions_in_plain_text() -> None:
    pattern = benchmark.term_pattern(["霧舟"])
    result = benchmark.score_clip("先談五週", "先談霧舟", pattern)
    assert result["outsideTermReferenceCharacters"] == 4
    assert result["outsideTermEdits"] == 2


def test_repeats_of_a_spoken_term_count_beyond_the_reference() -> None:
    pattern = benchmark.term_pattern(["霧舟"])
    result = benchmark.score_clip("先談霧舟", "先談霧舟霧舟霧舟", pattern)
    assert result["recalledTermOccurrences"] == 1
    assert result["falseInsertionsByTerm"] == {}
    assert result["extraRepeatsByTerm"] == {"霧舟": 2}


def test_reports_are_written_once(tmp_path: Path) -> None:
    path = tmp_path / "speech-benchmark.md"
    benchmark.write_once(path, "first")
    with pytest.raises(FileExistsError):
        benchmark.write_once(path, "second")
    assert path.read_text(encoding="utf-8") == "first"


def test_term_lists_are_nested_reproducible_and_keep_every_expected_term() -> None:
    expected = [f"QX{i}" for i in range(12)]
    distractors = [f"霧舟{i}" for i in range(188)]
    lists = benchmark.build_term_lists(expected, distractors)
    assert lists == benchmark.build_term_lists(expected, distractors)
    assert list(lists) == [12, 50, 200]
    assert all(len(terms) == len(set(terms)) == size for size, terms in lists.items())
    assert set(lists[12]) == set(expected) < set(lists[50]) < set(lists[200])
    assert set(lists[200]) == set(expected + distractors)
    assert lists[12] != expected


def test_term_lists_reject_normalized_duplicates_and_insufficient_distractors() -> None:
    expected = [f"QX{i}" for i in range(12)]
    with pytest.raises(ValueError, match="unique"):
        benchmark.build_term_lists(expected, ["ＱＸ－０"])
    with pytest.raises(ValueError, match="200"):
        benchmark.build_term_lists(expected, [])


def test_processor_only_adds_prompt_for_prompted_requests() -> None:
    processor = Mock()
    get_prompt = Mock(side_effect=[None, "霧舟"])
    wrapped = benchmark.PromptProcessor(processor, get_prompt)
    wrapped.apply_transcription_request(audio="sample", language="zh")
    processor.apply_transcription_request.assert_called_once_with(audio="sample", language="zh")
    wrapped.apply_transcription_request(audio="sample", language="zh")
    processor.apply_transcription_request.assert_called_with(
        audio="sample", language="zh", prompt="霧舟"
    )


def test_corpus_has_repeated_expected_terms_and_clean_negative_controls() -> None:
    path = MODULE_PATH.with_name("speech_benchmark_expected_terms.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    expected = manifest["expectedTerms"]
    distractors = manifest["distractors"]
    benchmark.build_term_lists(expected, distractors)
    pattern = benchmark.term_pattern([*expected, *distractors])
    coverage = Counter()
    for clip in manifest["clips"]:
        text = benchmark.normalize(clip["text"])
        matches = pattern.findall(text)
        if clip["kind"] == "positive":
            assert 1 <= len(matches) <= 2
            assert 8 <= len(pattern.sub("", text)) <= 25
        else:
            assert not matches
        coverage.update(matches)
    assert set(coverage) == set(map(benchmark.normalize, expected))
    assert min(coverage.values()) >= 2


confidence = benchmark.token_confidence


class ScoreRow:
    """One row of generation scores, with the tensor methods the recorder uses."""

    def __init__(self, values: list[float]) -> None:
        self.values = values

    def detach(self) -> ScoreRow:
        return self

    def float(self) -> ScoreRow:
        return self

    def max(self) -> float:
        return max(self.values)

    def argmax(self) -> int:
        return self.values.index(max(self.values))

    def exp(self) -> ScoreRow:
        return ScoreRow([math.exp(value) for value in self.values])

    def sum(self) -> float:
        return sum(self.values)

    def __sub__(self, other: float) -> ScoreRow:
        return ScoreRow([value - other for value in self.values])

    def __getitem__(self, index: int) -> float:
        return self.values[index]


class IdRow:
    def __init__(self, values: list[int]) -> None:
        self.values = values

    def tolist(self) -> list[int]:
        return list(self.values)


class Sequences:
    def __init__(self, values: list[int]) -> None:
        self.values = values
        self.shape = (1, len(values))
        self.ndim = 2

    def __getitem__(self, index: object) -> IdRow:
        columns = index[1] if isinstance(index, tuple) else slice(None)
        return IdRow(self.values[columns])


class GenerateOutput:
    def __init__(self, values: list[int], rows: list[ScoreRow]) -> None:
        self.sequences = Sequences(values)
        self.scores = [[row] for row in rows]


class InputIds:
    def __init__(self, length: int) -> None:
        self.shape = (1, length)


SPLIT = confidence.REPLACEMENT_CHARACTER


class PieceTokenizer:
    """Concatenates token pieces like a byte-level decoder.

    A piece ending in SPLIT carries the first bytes of a character that a later
    piece completes; until then the decode ends in U+FFFD. `special` ids are
    dropped when `skip_special_tokens` is set.
    """

    def __init__(self, pieces: dict[int, str], special: frozenset[int] = frozenset()) -> None:
        self.pieces = pieces
        self.special = special

    def decode(self, ids: list[int], skip_special_tokens: bool = False) -> str:
        kept = [i for i in ids if not (skip_special_tokens and i in self.special)]
        joined = "".join(self.pieces[token_id] for token_id in kept)
        body = joined.rstrip(SPLIT)
        return body.replace(SPLIT, "") + joined[len(body) :][:1]


class RecordingModel:
    def __init__(self, outputs: list[GenerateOutput]) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict[str, object]] = []

    def generate(self, *_args: object, **kwargs: object) -> GenerateOutput:
        self.calls.append(dict(kwargs))
        return self.outputs.pop(0)


def softmax_at(values: list[float], index: int) -> float:
    weights = [math.exp(value - max(values)) for value in values]
    return weights[index] / sum(weights)


def test_a_misheard_term_character_carries_its_token_probability() -> None:
    generation = confidence.KeptGeneration(
        ("language Chinese<asr_text>", "謝", "名單", "來了", ""),
        (0.01, 0.99, 0.2, 0.9, 0.95),
        "謝名單來了",
    )
    report = confidence.clip_token_confidence(
        "謝洺單來了", "謝名單來了", {0, 1, 2}, [generation], 4000, benchmark.normalize
    )
    assert report["mappingFailed"] is False
    assert report["hasError"] is True
    assert report["minimumProbability"] == 0.2
    assert [
        (item["character"], item["probability"], item["wrong"], item["termSpan"])
        for item in report["characters"]
    ] == [
        ("謝", 0.99, False, True),
        ("名", 0.2, True, True),
        ("單", 0.2, False, True),
        ("來", 0.9, False, False),
        ("了", 0.9, False, False),
    ]


def test_a_character_split_into_byte_tokens_takes_their_lowest_probability() -> None:
    tokenizer = PieceTokenizer({1: "麻", 2: SPLIT, 3: "煩", 4: "甲" + SPLIT, 5: "乙"})
    assert confidence.token_pieces(tokenizer, [1, 2, 3], [0.9, 0.4, 0.8]) == (
        ["麻", "煩"],
        [0.9, 0.4],
    )
    # 甲 is complete when its token is decoded; only 乙 depends on both tokens.
    # (A lower probability on the token that starts 乙 still reaches 乙.)
    assert confidence.token_pieces(tokenizer, [4, 5], [0.99, 0.2]) == (["甲", "乙"], [0.99, 0.2])
    assert confidence.token_pieces(tokenizer, [4, 5], [0.3, 0.9]) == (["甲", "乙"], [0.3, 0.3])

    class Rewriting:
        def decode(self, ids: list[int], skip_special_tokens: bool = False) -> str:
            return "Z" if len(ids) >= 2 else "A"

    assert confidence.token_pieces(Rewriting(), [1, 2], [0.9, 0.9]) is None


def test_text_is_located_only_at_the_end_never_inside_the_end_of_turn_marker() -> None:
    tokenizer = PieceTokenizer(
        {1: "language English<asr_text>", 2: "end", 3: "<|im_end|>"}, special=frozenset({3})
    )

    def report(token_ids: list[int], probabilities: list[float]) -> dict[str, Any]:
        pieces = confidence.token_pieces(tokenizer, token_ids, probabilities)
        assert pieces is not None
        generation = confidence.KeptGeneration(tuple(pieces[0]), tuple(pieces[1]), "end")
        return confidence.clip_token_confidence(
            "end", "end", set(), [generation], 1000, benchmark.normalize
        )

    spoken = report([1, 2, 3], [0.5, 0.6, 0.99])
    assert [item["probability"] for item in spoken["characters"]] == [0.6, 0.6, 0.6]
    assert report([1, 3], [0.5, 0.99])["mappingFailed"] is True


def test_split_chunks_map_onto_the_hypothesis_without_its_punctuation() -> None:
    generations = [
        confidence.KeptGeneration(("language ", "甲", "，", "\n"), (0.05, 0.7, 0.1, 0.3), "甲，"),
        confidence.KeptGeneration(("language ", "乙"), (0.06, 0.4), "乙"),
    ]
    report = confidence.clip_token_confidence(
        "甲乙", "甲 乙", set(), generations, 1000, benchmark.normalize
    )
    assert [item["probability"] for item in report["characters"]] == [0.7, 0.4]
    other = confidence.clip_token_confidence(
        "甲乙", "甲丙", set(), generations, 1000, benchmark.normalize
    )
    assert other["mappingFailed"] is True
    assert other["characters"] is None
    assert other["hasError"] is True
    failed = [confidence.KeptGeneration.failure("甲乙")]
    assert confidence.clip_token_confidence(
        "甲乙", "甲乙", set(), failed, 1000, benchmark.normalize
    )["mappingFailed"]


def test_error_labels_count_the_same_edits_as_the_alignment() -> None:
    cases = [
        ("今天談霧舟，再對帳", "今天談 XQ20 再核帳", ["霧舟", "XQ20"]),
        ("先談五週", "先談霧舟", ["霧舟"]),
        ("謝洺單來了", "謝名單來了", ["謝洺單"]),
        ("ab", "axb", ["ab"]),
        ("abXYc", "abc", ["XY"]),
    ]
    for reference, hypothesis, terms in cases:
        pattern = benchmark.term_pattern(terms)
        ref, hyp = benchmark.normalize(reference), benchmark.normalize(hypothesis)
        positions = benchmark.reference_term_positions(reference, pattern)
        labels = confidence.label_hypothesis_characters(ref, hyp, positions)
        outside = sum(item.wrong and not item.term_span for item in labels.characters)
        outside += labels.deletions - labels.term_span_deletions
        term_edits = sum(item.wrong and item.term_span for item in labels.characters)
        term_edits += labels.term_span_deletions
        assert outside == benchmark.outside_term_edits(ref, hyp, positions)
        assert term_edits == benchmark.outside_term_edits(ref, hyp, set()) - outside


def test_roc_auc_ranks_known_scores_with_ties_and_needs_both_classes() -> None:
    assert confidence.roc_auc([0.1, 0.4, 0.35, 0.8], [False, False, True, True]) == 0.75
    assert confidence.roc_auc([1, 2, 2, 3], [False, True, False, True]) == 0.875
    assert confidence.roc_auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == 0
    assert confidence.roc_auc([0.4, 0.6], [True, True]) is None


def test_thresholds_flag_probabilities_below_the_cutoff() -> None:
    characters = [
        {"probability": 0.4, "wrong": True},
        {"probability": 0.6, "wrong": True},
        {"probability": 0.8, "wrong": False},
        {"probability": 0.95, "wrong": False},
    ]
    rows = confidence.threshold_metrics(characters, (0.5, 0.9), 30_000)
    assert [
        (row["precision"], row["recall"], row["flaggedCharacters"], row["flaggedPerMinute"])
        for row in rows
    ] == [(1, 0.5, 1, 2), (pytest.approx(2 / 3), 1, 3, 6)]


def _scored(probability: float, wrong: bool, term_span: bool) -> dict[str, Any]:
    return {"character": "字", "probability": probability, "wrong": wrong, "termSpan": term_span}


def _clip(characters: list[dict[str, Any]] | None, deletions: int = 0) -> dict[str, Any]:
    probabilities = [float(item["probability"]) for item in characters or []]
    return {
        "mappingFailed": characters is None,
        "durationMs": 60_000,
        "deletions": deletions,
        "termSpanDeletions": 0,
        "hasError": deletions > 0 or any(item["wrong"] for item in characters or []),
        "meanLogProbability": (
            sum(map(math.log, probabilities)) / len(probabilities) if probabilities else None
        ),
        "minimumProbability": min(probabilities) if probabilities else None,
        "characters": characters,
    }


def test_summary_ranks_errors_and_leaves_out_unmapped_clips() -> None:
    clips = [
        _clip([_scored(0.4, True, True), _scored(0.6, True, False), _scored(0.95, False, False)]),
        _clip([_scored(0.99, False, False), _scored(0.5, False, True)]),
        _clip(None, deletions=9),
    ]
    summary = confidence.summarize_token_confidence(clips)
    assert (summary["mappedClips"], summary["unmappedClips"], summary["deletions"]) == (2, 1, 0)
    assert (summary["characters"], summary["wrongCharacters"]) == (5, 2)
    assert summary["characterRocAuc"] == pytest.approx(5 / 6)
    assert summary["termErrorsAgainstOtherTextRocAuc"] == 1
    assert summary["withinTermRocAuc"] == 1
    assert summary["clipMinimumRocAuc"] == 1
    assert summary["thresholds"][0]["flaggedPerMinute"] == 0.5
    assert summary["wrongQuantiles"]["median"] == pytest.approx(0.5)


def test_only_the_generation_the_adapter_decoded_keeps_its_probabilities() -> None:
    recorder = confidence.TokenScoreRecorder()
    retried = GenerateOutput([9, 9, 0], [ScoreRow([2.0, 0.0])])
    kept = GenerateOutput([9, 9, 1, 0], [ScoreRow([0.0, 2.0]), ScoreRow([1.5, 0.0])])
    model = RecordingModel([retried, kept])
    scored = confidence.ScoredModel(model, recorder)
    assert scored.generate(input_ids=InputIds(2), do_sample=False) is retried.sequences
    assert scored.generate(input_ids=InputIds(2), do_sample=False) is kept.sequences
    assert model.calls[0] == {
        "input_ids": model.calls[0]["input_ids"],
        "do_sample": False,
        "output_scores": True,
        "return_dict_in_generate": True,
    }

    processor = Mock()
    processor.tokenizer = PieceTokenizer({1: "謝", 0: "名單"})
    processor.decode.return_value = [{"transcription": "謝名單"}]
    wrapped = benchmark.PromptProcessor(processor, lambda: None, recorder)
    assert wrapped.decode(Sequences([1, 0]), return_format="parsed") == [
        {"transcription": "謝名單"}
    ]
    stored = recorder.take()
    assert len(stored) == 1
    assert stored[0].token_texts == ("謝", "名單")
    assert stored[0].probabilities == (
        pytest.approx(softmax_at([0.0, 2.0], 1)),
        pytest.approx(softmax_at([1.5, 0.0], 0)),
    )
    assert recorder.take() == []


def test_scores_of_another_token_are_refused() -> None:
    recorder = confidence.TokenScoreRecorder()
    recorder.record_generate(
        GenerateOutput([9, 0], [ScoreRow([0.0, 5.0])]), {"input_ids": InputIds(1)}
    )
    recorder.record_decode(Sequences([0]), PieceTokenizer({0: "甲"}), [{"transcription": "甲"}])
    assert recorder.take()[0].failed is True


def test_decode_without_token_scores_forwards_unchanged() -> None:
    processor = Mock()
    processor.decode.return_value = "text"
    wrapped = benchmark.PromptProcessor(processor, lambda: None)
    assert wrapped.decode("ids", return_format="parsed") == "text"
    processor.decode.assert_called_once_with("ids", return_format="parsed")


def test_markdown_adds_token_confidence_only_when_it_was_measured() -> None:
    aggregate = {
        "promptCharacters": 0,
        "termRecall": 0.5,
        "falseInsertions": {"positive": {"occurrences": 0}, "negative": {"occurrences": 1}},
        "extraRepeats": {"occurrences": 0},
        "outsideTermCerByKind": {"positive": 0.01, "negative": None},
        "termSpanCer": None,
        "clipsWithWarning": 0,
        "recognitionMedianMs": 10,
        "recognitionTotalMs": 20,
    }
    report: dict[str, object] = {
        "model": "tea-asr-1.1",
        "device": "cuda",
        "clipCount": 3,
        "manifestClipCount": 3,
        "promptLeadIn": "",
        "conditions": {0: {"aggregate": aggregate}},
    }
    assert "Token confidence" not in benchmark.markdown(report)

    clips = [
        _clip([_scored(0.4, True, True), _scored(0.95, False, False)]),
        _clip([_scored(0.99, False, False)]),
        _clip(None),
    ]
    report["conditions"] = {
        0: {"aggregate": aggregate, "tokenConfidence": confidence.summarize_token_confidence(clips)}
    }
    report["tokenScoreMethod"] = "Scores rank errors."
    text = benchmark.markdown(report)
    assert "Scores rank errors." in text
    assert "| 0 | 2 | 1 | 0 | 1.000 | 1.000 | — | 1.000 | 1.000 | 0 | 0 |" in text
