from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "speech_benchmark.py"
spec = importlib.util.spec_from_file_location("speech_benchmark", MODULE_PATH)
assert spec is not None and spec.loader is not None
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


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
