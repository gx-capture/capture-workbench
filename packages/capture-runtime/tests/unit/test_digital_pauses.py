from __future__ import annotations

import numpy as np
import pytest

from capture_runtime.speech.infrastructure.digital_pauses import (
    SAMPLE_RATE,
    shorten_digital_pauses,
)


def test_shortening_preserves_pause_edges_and_every_other_sample():
    step = 1 / 32768
    gap = np.r_[np.full(4000, step), np.zeros(8001), np.full(4000, -step)]
    sound = np.r_[2 * step, np.zeros(8000), -2 * step]
    audio = np.r_[gap, sound, gap, sound, gap].astype(np.float32)
    before = audio.tobytes()
    timeline = shorten_digital_pauses(audio)
    kept = np.r_[gap[:4000], gap[-4000:]]
    expected = np.r_[kept, sound, kept, sound, kept].astype(np.float32)
    assert timeline.samples.tobytes() == expected.tobytes()
    assert audio.tobytes() == before
    assert timeline.original(len(expected), end=True) == len(audio)


def test_half_second_and_room_noise_keep_the_original_object():
    audio = np.r_[0.2, np.zeros(8000), np.full(32000, 2 / 32768)]
    timeline = shorten_digital_pauses(audio)
    assert timeline.samples is audio
    assert not timeline.cuts


def test_time_map_preserves_order_and_both_sides_of_random_pauses():
    rng = np.random.default_rng(570)
    for _ in range(15):
        lengths = rng.integers(8001, 64000, size=12)
        audio = np.concatenate([np.r_[0.2, np.zeros(n)] for n in lengths])
        timeline = shorten_digital_pauses(audio)
        source = 0
        for index, length in enumerate(lengths):
            cut = index * 8001 + 4001
            assert timeline.original(cut, end=True) == source + 4001
            assert timeline.original(cut) == source + 1 + length - 4000
            source += 1 + length
        size = len(timeline.samples)
        probes = sorted([0, size, *timeline.cuts, *rng.integers(0, size, 100).tolist()])
        for end in (False, True):
            mapped = [timeline.original(i, end=end) for i in probes]
            assert mapped == sorted(mapped)
            assert mapped[0] == 0 and mapped[-1] == len(audio)


def test_a_pause_across_scan_blocks_is_one_pause():
    audio = np.zeros(95 * SAMPLE_RATE, dtype=np.float32)
    audio[0] = audio[4 * SAMPLE_RATE] = audio[-1] = 0.25
    timeline = shorten_digital_pauses(audio)
    assert len(timeline.cuts) == 2
    assert len(timeline.samples) == 3 + 2 * 8000
    assert timeline.duration_ms == 95_000


@pytest.mark.parametrize("length", [100, 8000, 16000, 25 * SAMPLE_RATE])
def test_audio_without_any_sound_is_silent(length):
    timeline = shorten_digital_pauses(np.full(length, 1 / 32768, dtype=np.float32))
    assert timeline.silent
    assert timeline.duration_ms == round(length / 16)


def test_word_at_or_across_a_splice_never_covers_removed_silence():
    timeline = shorten_digital_pauses(np.r_[np.ones(4000), np.zeros(24000)])
    assert timeline.word_times(0.5, 0.5, chunk_end=0.5) == (500, 500)
    assert timeline.word_times(0.6, 0.7, chunk_end=0.5) == (500, 500)
    assert timeline.word_times(0.4, 0.5, chunk_end=0.75) == (400, 500)
    assert timeline.word_times(0.4, 0.6, chunk_end=0.75) == (400, 500)
    assert timeline.word_times(0.5, 0.5, chunk_end=0.75) == (1500, 1500)
    assert timeline.word_times(0.5, 0.6, chunk_end=0.75) == (1500, 1600)


def test_a_word_that_starts_inside_a_pause_belongs_to_the_side_with_sound():
    minute, second = np.zeros(60 * SAMPLE_RATE), np.ones(SAMPLE_RATE)
    leading = shorten_digital_pauses(np.r_[minute, second])
    assert leading.word_times(0.16, 0.8, chunk_end=1.5) == (60000, 60300)
    both = shorten_digital_pauses(np.r_[second, minute, second])
    assert both.word_times(1.1, 1.7, chunk_end=2.5) == (61000, 61200)
    # A word with sound before the pause stays there, however far the aligner stretches it.
    assert both.word_times(0.9, 1.7, chunk_end=2.5) == (900, 1250)
    # So does a word without any sound.
    assert both.word_times(1.1, 1.4, chunk_end=2.5) == (1100, 1250)
    assert leading.word_times(0.1, 0.4, chunk_end=1.5) == (100, 250)
