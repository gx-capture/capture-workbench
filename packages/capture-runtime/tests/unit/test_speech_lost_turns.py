from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    lost = importlib.import_module("speech_lost_turns")
finally:
    sys.path.remove(str(SCRIPTS))


@pytest.mark.parametrize("pause", [200, 500, 1000, 1500, 2000, 3000, 5000])
def test_only_the_gap_changes(pause: int) -> None:
    parts = [np.full(16000, value, dtype=np.float32) for value in (0.25, -0.5)]
    clean = lost.mix(parts, pause, False)
    noisy = lost.mix(parts, pause, True)
    assert len(clean) == 32000 + pause * 16
    np.testing.assert_array_equal(clean[:16000], parts[0])
    np.testing.assert_array_equal(clean[-16000:], parts[1])
    assert not clean[16000:-16000].any()
    np.testing.assert_array_equal(noisy, lost.mix(parts, pause, True))
    np.testing.assert_array_equal(np.r_[noisy[:16000], noisy[-16000:]], np.concatenate(parts))
    power = np.mean(noisy[16000:-16000] ** 2) / np.mean(np.concatenate(parts) ** 2)
    assert 10 * np.log10(power) == pytest.approx(-50)


def test_verdict_uses_one_alignment_and_strict_threshold() -> None:
    turns = lost.verdicts(["甲乙", "丙丁", "戊己庚辛壬"], "甲，乙戊")
    assert [turn["characterRecall"] for turn in turns] == [1, 0, 0.2]
    assert [turn["missing"] for turn in turns] == [False, True, False]
    repeated = lost.verdicts(["甲", "甲"], "甲")
    assert sum(turn["missing"] for turn in repeated) == 1


def test_discarded_parent_and_blank_half_do_not_consume_sentences() -> None:
    trace = lost.Trace(SimpleNamespace(_resident=None), np.zeros(12))
    trace.cursor = 12
    trace.chunks = [{"raw": "甲乙"}, {"parsed": " "}, {"parsed": "乙"}]
    trace.aligned("乙", ["乙"])
    trace.finish(SimpleNamespace(segments=[SimpleNamespace(words=["乙"], text="乙")]))
    assert "final" not in trace.chunks[0]
    assert trace.chunks[1]["final"] == ""
    assert trace.chunks[2]["final"] == "乙"


def test_control_keeps_the_original_chunk_timeline() -> None:
    decoder = lost.BoundaryDecoder(exact_silence=True)
    audio = np.r_[0.25, np.zeros(16000), -0.25]
    assert decoder.timeline(audio).samples is audio
    assert len(lost.BoundaryDecoder().timeline(audio).samples) == 8002
