from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    script = importlib.import_module("speech_completeness")
finally:
    sys.path.remove(str(SCRIPTS))


def _rows(*texts: str) -> list[dict[str, object]]:
    return [{"startMs": 0, "endMs": 1, "text": text} for text in texts]


def test_a_missing_turn_and_a_repeated_one_show_in_different_numbers() -> None:
    texts = ["甲乙丙丁戊", "己庚辛壬癸"]
    complete = script.completeness(texts, _rows("甲乙丙丁戊。", "己庚，辛壬癸。"))
    assert complete == {
        "characters": 10,
        "keptShare": 1.0,
        "missingTurns": [],
        "extraCharacters": 0,
        "repeatedCharacters": 0,
        "rows": 2,
    }
    lost = script.completeness(texts, _rows("己庚辛壬癸"))
    assert (lost["keptShare"], lost["missingTurns"], lost["extraCharacters"]) == (0.5, [1], 0)
    repeated = script.completeness(texts, _rows("甲乙丙丁戊", "甲乙丙丁戊", "己庚辛壬癸"))
    assert (repeated["keptShare"], repeated["missingTurns"]) == (1.0, [])
    assert repeated["extraCharacters"] == 5


def test_nearby_excess_repetition_is_distinct_from_other_extra_characters() -> None:
    phrase = "abcdefghijk"
    texts = [phrase, "xyz"]
    other = script.completeness(texts, _rows(phrase, "q" * len(phrase), "xyz"))
    repeated = script.completeness(texts, _rows(phrase, phrase, "xyz"))
    allowed = script.completeness([phrase, phrase, "xyz"], _rows(phrase, phrase, "xyz"))

    assert other["extraCharacters"] == repeated["extraCharacters"] == len(phrase)
    assert (other.get("repeatedCharacters"), repeated.get("repeatedCharacters")) == (0, len(phrase))
    assert allowed["repeatedCharacters"] == 0
    run = {"recording": "dialogue", "path": "windows", "seconds": 0, **repeated}
    report = {"model": "test", "runs": [run]}
    assert "| 11 | 11 |" in script.markdown(report)


def test_measure_refuses_an_existing_report_of_either_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "report.json"
    table = output.with_suffix(".md")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "speech_completeness.py",
            "measure",
            "--recording",
            str(tmp_path / "recording.wav"),
            "--model-dir",
            str(tmp_path),
            "--output",
            str(output),
        ],
    )
    monkeypatch.setattr(script, "measure", lambda _args: {"model": "test", "runs": []})

    for existing, new in ((table, output), (output, table)):
        existing.write_text("keep this report", encoding="utf-8")
        with pytest.raises(SystemExit) as error:
            script.main()
        assert error.value.code == 2
        assert existing.read_text(encoding="utf-8") == "keep this report"
        assert not new.exists()
        existing.unlink()


def test_parts_keep_their_speech_and_order_between_random_pauses() -> None:
    quiet = np.zeros(800, dtype=np.int16)
    parts = [
        np.concatenate([quiet, np.full(1600, level, dtype=np.int16), quiet])
        for level in (1000, -2000)
    ]
    joined = script.join_parts(parts, (100, 300), seed=7, noise=False)
    np.testing.assert_array_equal(joined[joined != 0], np.repeat([1000, -2000], 1600))
    assert 3200 + 2 * 1600 <= len(joined) < 3200 + 2 * 4800
    np.testing.assert_array_equal(joined, script.join_parts(parts, (100, 300), seed=7, noise=False))
    noisy = script.join_parts(parts, (100, 300), seed=7, noise=True)
    assert len(noisy) == len(joined)
    assert np.abs(noisy[:1600]).max() < 200


def test_dialogue_texts_leave_out_the_speaker(tmp_path: Path) -> None:
    dialogue = tmp_path / "dialogue.txt"
    dialogue.write_bytes("A|第一句。\r\nB|第二句。\r\n".encode("utf-8-sig"))
    assert script.dialogue_texts(dialogue) == ["第一句。", "第二句。"]


def test_tea_asr_1_1_comes_from_the_optional_unit_only_when_its_folder_is_given() -> None:
    unit = Path("high-accuracy")
    given = argparse.Namespace(high_accuracy_model_dir=unit)
    absent = argparse.Namespace(high_accuracy_model_dir=None)

    assert script.adapter_options(given) == {"high_accuracy_models_dir": unit}
    # An earlier release's adapter has no such argument: none is passed.
    assert script.adapter_options(absent) == {}
