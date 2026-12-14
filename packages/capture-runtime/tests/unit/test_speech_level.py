import numpy as np
import pytest

from capture_runtime.speech.infrastructure import speech_level as level


def test_a_click_stays_on_its_sample_in_a_partial_last_second():
    audio = np.zeros(16000 + 137, dtype=np.float32)
    audio[-51] = 0.5
    output = level.raise_quiet_speech(audio)
    assert output.shape == audio.shape
    assert output.dtype == np.float32
    assert np.argmax(np.abs(output)) == len(audio) - 51


def test_quiet_speech_rises_and_loud_speech_stays_within_full_scale():
    tone = np.sin(2 * np.pi * 200 * np.arange(32000) / 16000).astype(np.float32)
    audio = np.concatenate([tone * 0.02, tone])
    before = audio.copy()
    output = level.raise_quiet_speech(audio)
    np.testing.assert_array_equal(output, level.raise_quiet_speech(audio))
    np.testing.assert_array_equal(audio, before)
    assert np.max(np.abs(output[:32000])) == pytest.approx(0.4, abs=0.01)
    assert np.max(np.abs(output[32000:])) == pytest.approx(0.95, abs=0.01)


@pytest.mark.parametrize("size", [0, 1, 2, 100, 16000])
def test_audio_of_any_length_and_silence_keep_their_length(size):
    assert len(level.raise_quiet_speech(np.full(size, 0.03, dtype=np.float32))) == size
    silence = np.zeros(size, dtype=np.float32)
    np.testing.assert_array_equal(level.raise_quiet_speech(silence), silence)
