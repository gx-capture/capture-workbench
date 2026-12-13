from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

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
    stretches = _load("speech_unrecognized_stretches")
finally:
    sys.path.remove(str(SCRIPTS))


def test_frame_energy_scales_with_gain_and_ignores_incomplete_frame() -> None:
    samples = np.repeat(np.array([0, 2, 8000, 8000], dtype=np.int16), 320)
    levels = stretches.frame_energy(np.append(samples, np.int16(100)))
    assert levels.tolist() == [0, 2, 8000, 8000]
    for gain in (1, 0.1):
        assert stretches.active_frames(levels * gain).tolist() == [False, False, True, True]
    assert not stretches.active_frames(np.zeros(100)).any()


def test_word_margins_split_stretches_even_for_a_moment() -> None:
    words = [{"startMs": 1100, "endMs": 1100}, {"startMs": 2300, "endMs": 2900}]
    assert stretches.stretches(np.ones(200, dtype=bool), words, 1000, 70) == [
        (0, 1000),
        (1200, 2200),
        (3000, 4000),
    ]


def test_stretches_find_local_energy_and_preserve_share_when_combining_windows() -> None:
    active = np.zeros(200, dtype=bool)
    active[70:95] = True
    assert stretches.stretches(active, [], 1000, 50) == [(900, 1900)]
    assert stretches.stretches(active, [], 1000, 70) == []
    assert stretches.stretches(active, [], 1500, 50) == []


def test_overlapping_and_adjacent_windows_combine_when_the_share_holds() -> None:
    for frames in ([1, 1, 1, 1, 1], [1, 1, 0, 0, 0, 0, 1, 1]):
        active = np.array(frames, dtype=bool)
        assert stretches.stretches(active, [], 80, 50) == [(0, len(frames) * 20)]


def test_turn_stretches_use_the_union_of_speakers_and_ignore_silence() -> None:
    turns = [
        {"startMs": 1000, "endMs": 3000, "speaker": "A"},
        {"startMs": 2500, "endMs": 5000, "speaker": "B"},
        {"startMs": 8000, "endMs": 9900, "speaker": "A"},
    ]
    words = [{"startMs": 1100, "endMs": 1500}, {"startMs": 9000, "endMs": 9000}]
    assert stretches.turn_stretches(turns, words, 12000, 1000) == [(1600, 5000)]
    assert stretches.turn_stretches(turns, words, 12000, 900) == [(1600, 5000), (8000, 8900)]
    assert stretches.turn_stretches([], words, 12000, 900) == []


def test_sounds_with_alarm_count_each_sound_once() -> None:
    sounds = [(1000, 5000), (9000, 13000), (20000, 24000)]
    alarms = [(900, 1001), (3000, 4000), (13000, 20000)]
    assert stretches.sounds_with_alarm(alarms, sounds) == 1


def test_alarm_on_an_inserted_sound_is_false_even_beside_a_loss() -> None:
    lost = [(1000, 3000)]
    alarms = [(3500, 7000)]
    length = 20 * mix.SAMPLE_RATE
    assert stretches.matching(alarms, lost, length, 2000)["misses"] == 0
    result = stretches.matching(alarms, lost, length, 2000, [(3500, 7500)])
    assert result["trueStarts"] == 2500 * stretches.SAMPLES_PER_MS
    assert result["misses"] == result["sounds"] == result["soundsWithAlarm"] == 1
    assert not result["alarms"][0]["true"] and not result["alarms"][0]["true5s"]


def test_lost_parts_follow_normalized_row_order_and_stay_within_turns() -> None:
    dialogue = {
        "utterances": [
            {"startMs": 0, "endMs": 4000, "text": "A, bcd!"},
            {"startMs": 4000, "endMs": 4300, "text": "e"},
        ],
        "rows": [
            {"startMs": 3000, "endMs": 4000, "text": "d"},
            {"startMs": 0, "endMs": 1000, "text": "a"},
        ],
    }
    assert stretches.lost_parts(dialogue) == [(1000, 3000), (4000, 4300)]


def test_matching_counts_shared_time_once_and_recall_once_per_loss() -> None:
    lost = [(0, 2000), (3200, 3600), (3300, 3600), (5000, 6000)]
    alarms = [(0, 1000), (1500, 2500), (3000, 4000)]
    result = stretches.matching(alarms, lost, 16000 * 60, 1000)
    assert [a["strict"] for a in result["alarms"]] == [True, True, False]
    assert result["alarms"][2]["lostMs"] == 400
    assert result["shortParts"] == 1
    summary = stretches.summarize([{**result, "shortReplies": 1}])
    assert summary["missesStrict"] == 1
    assert summary["recallStrict"] == 0.5
    assert summary["precisionStrict"] == 2 / 3
    assert summary["recall"] == summary["precision"] == 1
    assert summary["alarmsPerHour"] == 180


def test_touching_and_overlapping_short_losses_count_as_one_loss() -> None:
    lost = [(0, 400), (400, 800), (700, 1000)]
    result = stretches.matching([], lost, 2 * mix.SAMPLE_RATE, 1000)
    assert result["eligible"] == 1 and result["shortParts"] == 0


@pytest.mark.parametrize("minimum, starts", [(1000, 23), (2000, 21)])
def test_distance_includes_boundaries_and_chance_weights_valid_starts(
    minimum: int, starts: int
) -> None:
    lost = [(0, 1000), (4000, 5000), (19000, 20000), (10000, 10999)]
    alarms = [(7000, 10000), (10001, 14000), (11000, 13999)]
    result = stretches.matching(alarms, lost, 20 * mix.SAMPLE_RATE, minimum)
    assert [a["true"] for a in result["alarms"]] == [True, False, False]
    assert [a["true5s"] for a in result["alarms"]] == [True, True, False]
    empty = stretches.matching([], [], 5 * mix.SAMPLE_RATE, minimum)
    rows = [{**r, "shortReplies": 0} for r in (result, empty)]
    summary = stretches.summarize(rows)
    assert summary["eligible"] == 3
    assert summary["recall"] == summary["precision"] == 1 / 3
    assert summary["recall5s"] == summary["precision5s"] == 2 / 3
    # At 2 s, starts in [0, 7] and [17-N, 20-N] hit. At 5 s they cover 10 + 6 s.
    assert summary["chance"] == 10 / starts
    assert summary["chance5s"] == 16 / starts


def test_chance_includes_starts_before_the_tolerance_window() -> None:
    for minimum, chance in ((1000, 6 / 9), (2000, 7 / 8)):
        # A loss at 4–5 s lets an alarm start anywhere from 2-N to 7 s.
        result = stretches.matching([], [(4000, 5000)], 10 * mix.SAMPLE_RATE, minimum)
        assert stretches.summarize([{**result, "shortReplies": 0}])["chance"] == chance


@pytest.mark.parametrize("kind", stretches.INSERTED_KINDS)
def test_inserted_sounds_preserve_speech_and_shift_all_clocks(kind: str) -> None:
    turns = [{"startMs": i * 1000, "endMs": (i + 1) * 1000} for i in range(7)]
    dialogue = {
        "utterances": turns,
        "rows": [turns[2], turns[3], turns[6]],
        "words": [{"startMs": 3000, "endMs": 3000}, {"startMs": 5900, "endMs": 6020}, turns[6]],
    }
    rate = mix.SAMPLE_RATE
    samples = np.repeat(np.arange(1, 8), rate)
    audio, shifted = stretches.inserted_sounds(samples, dialogue, kind)
    again, _ = stretches.inserted_sounds(samples, dialogue, kind)
    np.testing.assert_array_equal(audio, again)
    assert len(audio) == 17 * rate
    for start in (3, 11):
        pause = audio[start * rate : (start + 5) * rate]
        assert not pause[: rate // 2].any() and not pause[-rate // 2 :].any()
        sound = pause[rate // 2 : -rate // 2]
        assert all(np.any(chunk) for chunk in np.split(sound, 4))
    recovered = np.concatenate([audio[: 3 * rate], audio[8 * rate : 11 * rate], audio[16 * rate :]])
    np.testing.assert_array_equal(recovered, np.repeat(np.arange(1, 8), rate))
    assert shifted["sounds"] == [(3500, 7500), (11500, 15500)]
    assert shifted["utterances"][2]["endMs"] == 3000
    assert shifted["utterances"][3]["startMs"] == 8000
    assert [r["endMs"] for r in shifted["rows"]] == [3000, 9000, 17000]
    assert shifted["words"][0] == {"startMs": 8000, "endMs": 8000}
    assert shifted["words"][1] == {"startMs": 10900, "endMs": 11000}
    assert shifted["words"][2] == {"startMs": 16000, "endMs": 16020}
    assert shifted["words"][3]["startMs"] == 16000
    assert dialogue["words"][0]["startMs"] == 3000
    assert turns[6]["endMs"] == 7000
    if kind == "hum":
        active = stretches.active_frames(stretches.frame_energy(audio))
        assert stretches.stretches(active, shifted["utterances"], 3000, 70)
    if kind == "breathing":
        power = abs(np.fft.rfft(sound)) ** 2
        hz = np.fft.rfftfreq(len(sound), 1 / rate)
        assert power[(hz < 280) | (hz > 3420)].sum() < 0.01 * power.sum()
        levels = stretches.frame_energy(sound)
        modulation = abs(np.fft.rfft(levels - levels.mean()))
        assert 2 <= modulation.argmax() / 4 <= 6


def test_repeated_cut_splits_rows_and_clean_losses_once_and_preserves_points() -> None:
    turns = [{"startMs": i * 500, "endMs": i * 500 + 1000} for i in range(6)]
    rows = [_row(None, 3200, 4000, "ab"), _row(None, 3500, 3500, "c")]
    dialogue = {"utterances": turns, "rows": rows, "lost": [(3000, 4000)]}
    audio, shifted = stretches.inserted_sounds(np.ones(4 * mix.SAMPLE_RATE), dialogue, "tone")
    assert len(audio) == 9 * mix.SAMPLE_RATE
    assert shifted["sounds"] == [(4000, 8000)]
    assert shifted["lost"] == [(3000, 3500), (8500, 9000)]
    assert shifted["rows"] == [
        _row(None, 3200, 3500, ""),
        _row(None, 8500, 9000, "ab"),
        _row(None, 8500, 8500, "c"),
    ]
    active = np.zeros(450, dtype=bool)
    active[200:400] = True
    assert stretches.stretches(active, shifted["rows"], 4000, 100) == shifted["sounds"]
    speakers = [{"startMs": 4000, "endMs": 8000}]
    assert stretches.turn_stretches(speakers, shifted["rows"], 9000, 4000) == shifted["sounds"]


def test_inserted_pause_waits_for_overlapping_turn_and_keeps_loss_duration() -> None:
    turns = [
        {"startMs": start, "endMs": end, "text": "a"}
        for start, end in [(0, 1000), (1000, 2000), (2000, 3000), (2700, 4000), (4000, 5000)]
    ]
    dialogue = {"utterances": turns, "rows": [], "words": None}
    _, shifted = stretches.inserted_sounds(np.ones(5 * mix.SAMPLE_RATE), dialogue, "tone")
    assert stretches.lost_parts(shifted)[-2:] == [(2700, 4000), (9000, 10000)]
    assert shifted["words"] is None


def test_variants_use_target_snr_and_keep_gap_sounds_out_of_speech() -> None:
    samples = np.ones(32000)
    turns = [{"startMs": 0, "endMs": 500}, {"startMs": 1500, "endMs": 2000}]
    mixes = dict(stretches.variants(samples, turns))
    for name, audio in stretches.variants(samples, turns):
        np.testing.assert_array_equal(mixes[name], audio)
    for snr in (10, 20):
        noise = mixes[f"SNR {snr} dB"] - samples
        assert np.mean(noise**2) == pytest.approx(10 ** (-snr / 10))
    for name in ("clicks", "hum", "tone"):
        changed = mixes[name] != samples
        assert not changed[:8000].any() and not changed[24000:].any()
        assert changed[8000:24000].any()
        assert np.mean((mixes[name][8000:24000] - 1) ** 2) == pytest.approx(1)


def test_stretch_report_keeps_row_proxy_separate_and_excludes_isolated_clips(
    tmp_path: Path,
) -> None:
    mix.write_json(tmp_path / "audio-index.json", {"manifestSha256": "fixture"})
    mix.write_pcm(tmp_path / "example.wav", np.ones(32000, dtype=np.int16))
    turn = {"text": "ab", "startMs": 0, "endMs": 2000, "missing": False, "durationMs": 2000}
    dialogue = {
        "id": "example",
        "utterances": [turn],
        "rows": [turn],
        "words": [{"startMs": 1500, "endMs": 1500}],
        "turns": [turn],
    }
    without_words = {**dialogue, "words": None, "turns": None}
    report = {
        "manifestSha256": "fixture",
        "model": "fixture",
        "conditions": {
            "A": {"dialogues": [dialogue]},
            "B": {"dialogues": [without_words]},
            "C": {"dialogues": [without_words]},
            "D": {"dialogues": [dialogue]},
        },
    }
    measured = stretches.measure(report, tmp_path)
    energy = [s for s in measured["settings"] if s["detector"] == "energy"]
    turns = [s for s in measured["settings"] if s["detector"] == "turns"]
    assert len(energy) == 3 * 13 * 5 * 2
    assert {(s["condition"], s["variant"]) for s in turns} == {("A", "clean"), ("D", "clean")}
    table = stretches.markdown(measured)
    assert table.count("Chance 2 s | Chance 5 s") == 5
    assert table.count("changed audio") == 2
    assert "| energy 50% | 5 |" in table
    clean = [s for s in energy if s["variant"] == "clean" and s["minimumMs"] == 1000]
    assert {s["condition"] for s in clean if s["falseAlarms"]} == {"A", "D"}
    assert all(s["recall"] is None for s in clean)
    proxy = [s for s in clean if s["condition"] == "B"]
    assert all(s["timing"] == "rows" and s["precision"] is None for s in proxy)


def test_written_variants_get_their_own_turns_and_reject_another_manifest(tmp_path: Path) -> None:
    audio_dir, output_dir = tmp_path / "audio", tmp_path / "variants"
    audio_dir.mkdir()
    output_dir.mkdir()
    mix.write_json(audio_dir / "audio-index.json", {"manifestSha256": "fixture"})
    mix.write_pcm(audio_dir / "example.wav", np.full(48000, 100, dtype=np.int16))
    turns = [
        {"text": "a", "startMs": s, "endMs": s + 1000, "missing": False, "durationMs": 1000}
        for s in (0, 1000, 2000)
    ]
    dialogue = {"id": "example", "utterances": turns, "rows": turns, "words": turns}
    report = {
        "manifestSha256": "fixture",
        "model": "fixture",
        "conditions": {"A": {"dialogues": [{**dialogue, "turns": turns}]}},
    }
    stretches.write_variants(report, audio_dir, output_dir)
    index = json.loads((output_dir / "audio-index.json").read_text(encoding="utf-8"))
    assert index["kind"] == "dialogue" and len(index["dialogues"]) == 12
    written = mix.read_pcm(output_dir / "example--inserted-hum.wav")
    assert len(written) == 8 * mix.SAMPLE_RATE

    heard = {"turns": [{"startMs": 0, "endMs": 6000, "speaker": "SPEAKER_00"}]}
    diarization = {
        "manifestSha256": "fixture",
        "dialogues": {"example--inserted-hum": heard, "example--inserted-tone": {"turns": []}},
    }
    settings = stretches.measure(report, audio_dir, diarization)["settings"]
    hits = {
        s["variant"]: (s["soundsWithAlarm"], s["sounds"], len(s["alarms"]))
        for s in settings
        if s["detector"] == "turns" and s["minimumMs"] == 2000
    }
    assert hits == {"clean": (0, 0, 0), "inserted hum": (1, 1, 1), "inserted tone": (0, 1, 0)}
    with pytest.raises(ValueError, match="different manifests"):
        stretches.measure(report, audio_dir, {**diarization, "manifestSha256": "other"})


def _dialogue(scored: dict) -> dict:
    return {**scored, "wordSpeakerCorrect": None, "wordSpeakerTotal": None}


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
