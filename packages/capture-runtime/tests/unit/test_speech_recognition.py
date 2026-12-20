from __future__ import annotations

import errno
import gc
import sys
import wave
from array import array
from pathlib import Path

import av
import numpy as np
import pytest

from capture_runtime.processing_error import (
    SpeechGpuUnavailable,
    SpeechRecognitionMemoryExhausted,
)
from capture_runtime.speech.domain.transcript.models import UnfinishedChunk
from capture_runtime.speech.infrastructure import speech_recognition as speech
from capture_runtime.speech.infrastructure.progressive_audio import DecodedAudioWindow
from capture_runtime.speech.infrastructure.progressive_speech import (
    SpeechRecognitionWindowTranscriber,
)
from capture_runtime.speech.infrastructure.speech_level import raise_quiet_speech
from tests.speech_model_fakes import FakeModels, OutOfMemoryError, _Ids, adapter


def test_adapter_restores_two_pauses_for_words_segments_chunks_and_progress(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.hit_limit = lambda _samples: True
    fake.transcript = "甲。乙。丙。"
    fake.alignment = [
        {"text": char, "start_time": start, "end_time": start + 0.2}
        for char, start in zip("甲乙丙", [0.1, 1.6, 3.1], strict=True)
    ]
    sound = np.ones(16000, dtype=np.float32)
    audio = np.r_[sound, np.zeros(32000), sound, np.zeros(48000), sound]
    progress = []
    recognizer = adapter(
        tmp_path,
        fake,
        audio=audio,
        word_timestamps=True,
        progress_reporter=lambda done, total: progress.append((done, total)),
    )
    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert len(fake.recognition_audio[0]) == 64000
    assert fake.alignment_audio[0] is fake.recognition_audio[0]
    assert result.duration_ms == 8000
    expected = [(100, 300), (3100, 3300), (7100, 7300)]
    assert [(s.start_ms, s.end_ms) for s in result.segments] == expected
    assert [(w.start_ms, w.end_ms) for s in result.segments for w in s.words] == expected
    assert result.unfinished_chunks == (UnfinishedChunk(False, 0, 8000),)
    assert progress == [(4000, 8000), (8000, 8000)]


def test_cut_and_progress_after_a_long_pause_use_original_time(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.hit_limit = lambda samples: samples < 10 * speech.SAMPLE_RATE
    monkeypatch.setattr(speech, "_quiet_point", lambda *_: 30 * speech.SAMPLE_RATE)
    audio = np.r_[np.ones(16000), np.zeros(20 * 16000), np.ones(33 * 16000)]
    progress = []
    recognizer = adapter(
        tmp_path,
        fake,
        audio=audio,
        progress_reporter=lambda done, total: progress.append((done, total)),
    )
    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert result.segments[1].start_ms == 49500
    assert result.unfinished_chunks == (UnfinishedChunk(False, 49500, 54000),)
    assert progress == [(24750, 54000), (27000, 54000), (51750, 54000), (54000, 54000)]


def test_both_models_hear_raised_speech_cut_where_the_recording_is_quiet(tmp_path, monkeypatch):
    # The recording is quietest at 28 s. After the level is raised, it is quietest at 32 s.
    audio = np.tile(np.array([0.2, -0.2], dtype=np.float32), 20 * 16000)
    audio[28 * 16000 : 29 * 16000] *= 0.05
    audio[32 * 16000 : 33 * 16000] *= 0.1
    before = audio.copy()

    def raise_level(samples):
        raised = samples.copy()
        raised[28 * 16000 : 29 * 16000] *= 20
        return raised

    monkeypatch.setattr(speech, "raise_quiet_speech", raise_level)
    fake = FakeModels(monkeypatch)
    adapter(tmp_path, fake, audio=audio).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    heard = fake.recognition_audio
    assert 28 * 16000 <= len(heard[0]) < 29 * 16000
    np.testing.assert_array_equal(np.concatenate(heard), raise_level(audio))
    for aligned, recognized in zip(fake.alignment_audio, heard, strict=True):
        assert aligned is recognized
    np.testing.assert_array_equal(audio, before)


def test_a_dithered_pause_is_shortened_before_quiet_speech_is_raised(tmp_path, monkeypatch):
    # Raised first, the single steps of the dither would no longer count as silence.
    tone = 0.05 * np.sin(np.arange(1, 16001) / 5).astype(np.float32)
    dither = np.tile(np.array([1, -1], dtype=np.float32) / 32768, 16000)
    fake = FakeModels(monkeypatch)
    result = adapter(tmp_path, fake, audio=np.r_[tone, dither, tone]).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    (heard,) = fake.recognition_audio
    np.testing.assert_array_equal(heard, raise_quiet_speech(np.r_[tone, dither[:8000], tone]))
    assert np.max(np.abs(heard)) > 0.5
    assert result.duration_ms == 4000


def test_missing_speech_filter_fails_the_probe(tmp_path, monkeypatch):
    filters = av.filter.filters_available - {"speechnorm"}
    monkeypatch.setattr(av.filter, "filters_available", filters)
    probe = adapter(tmp_path, FakeModels(monkeypatch)).probe()
    assert not probe.ready
    assert "speechnorm" in probe.detail


def test_retry_at_splice_maps_the_two_chunk_edges_to_opposite_sides(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.hit_limit = lambda _samples: True
    monkeypatch.setattr(speech, "_quiet_point", lambda samples, *_: len(samples) // 2)
    sound = np.ones(76000, dtype=np.float32)
    monkeypatch.setattr(speech, "raise_quiet_speech", lambda samples: samples * 0.5)
    audio = np.r_[sound, np.zeros(40000), sound]
    fake.transcript = "甲乙"
    fake.alignment = [
        {"text": "甲", "start_time": 0, "end_time": 0.2},
        {"text": "乙", "start_time": 5.1, "end_time": 5.2},
    ]
    result = adapter(tmp_path, fake, audio=audio, word_timestamps=True).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [len(chunk) for chunk in fake.recognition_audio] == [160000, 80000, 80000]
    # The halves are raised once, with the recording.
    whole, left, right = fake.recognition_audio
    np.testing.assert_array_equal(np.concatenate([left, right]), whole)
    assert whole[0] == 0.5
    for aligned, request in zip(fake.alignment_audio, fake.recognition_audio[1:], strict=True):
        assert aligned is request
    assert result.warning == "Speech recognition generation limit reached in 2 chunk(s)."
    assert result.unfinished_chunks == (
        UnfinishedChunk(False, 0, 5000),
        UnfinishedChunk(False, 7000, 12000),
    )
    last = result.segments[0].words[-1]
    assert (last.start_ms, last.end_ms) == (5000, 5000)
    assert result.segments[1].start_ms == 7000


def test_duration_limit_precedes_shortening(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    audio = np.zeros(121 * speech.SAMPLE_RATE, dtype=np.float32)
    audio[0] = 0.25
    with pytest.raises(ValueError, match="duration exceeds"):
        adapter(tmp_path, fake, audio=audio).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )
    assert not fake.loads("asr")


def test_silent_recording_keeps_duration_without_inference(tmp_path, monkeypatch):
    audio = np.zeros(60 * speech.SAMPLE_RATE, dtype=np.float32)
    fake = FakeModels(monkeypatch)
    stages = []
    recognizer = adapter(tmp_path, fake, audio=audio, stage_reporter=stages.append)
    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert result.segments == () and result.duration_ms == 60000
    assert (result.device, result.model) == ("cuda", "tea-asr-1.1")
    assert result.digest == recognizer._model_digest("primary")
    assert "speech-output-empty" in stages
    assert not fake.loads("asr") and not fake.loads("aligner")


def test_a_silent_recording_can_be_cancelled_and_refuses_a_missing_required_gpu(
    tmp_path, monkeypatch
):
    fake = FakeModels(monkeypatch)
    audio = np.zeros(speech.SAMPLE_RATE, dtype=np.float32)
    calls = iter([False, True])
    recognizer = adapter(tmp_path, fake, audio=audio)
    with pytest.raises(InterruptedError):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: next(calls))
    assert not recognizer._digests
    fake.cuda = False
    with pytest.raises(SpeechGpuUnavailable):
        adapter(tmp_path, fake, audio=audio, require_gpu=True).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )


def test_a_silent_window_names_the_device_that_recognized_the_windows_before_it(
    tmp_path, monkeypatch
):
    fake = FakeModels(monkeypatch)
    recognizer = adapter(tmp_path, fake)
    silence = np.zeros(16000, dtype=np.float32)
    windows = iter([np.ones(16000, dtype=np.float32), silence, silence])
    monkeypatch.setattr(recognizer, "_decoder", lambda *_a, **_kw: next(windows))
    fake.failures[("asr", "inference")] = OutOfMemoryError("CUDA out of memory")
    transcriber = SpeechRecognitionWindowTranscriber(recognizer, temp_dir=tmp_path)
    heard = transcriber.transcribe(DecodedAudioWindow(0, 1000, b"first"))
    silent = transcriber.transcribe(DecodedAudioWindow(1000, 2000, b"second"))
    assert heard.extraction_engine.device == silent.extraction_engine.device == "cpu"

    next_capture = recognizer.transcribe(tmp_path / "silent.wav", should_cancel=lambda: False)
    assert next_capture.device == "cuda"


def test_a_sentence_across_long_removed_silence_ends_at_the_silence(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.transcript = "甲，乙丙丁。"
    fake.alignment = [
        {"text": char, "start_time": start, "end_time": start + 0.1}
        for char, start in zip("甲乙丙丁", [0.1, 0.8, 1.6, 1.8], strict=True)
    ]
    sound = np.ones(16000, dtype=np.float32)

    def segments(seconds, level=0):
        audio = np.r_[sound, np.full(round(seconds * 16000), level), sound]
        result = adapter(tmp_path, fake, audio=audio, word_timestamps=True).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )
        assert [w.text for s in result.segments for w in s.words] == ["甲，", "乙", "丙", "丁。"]
        return [(s.start_ms, s.end_ms, s.text) for s in result.segments]

    # From the end of 乙 to the start of 丙 the pause is 200 ms longer than the silence.
    assert speech.MAX_PAUSE_IN_SENTENCE_MS == 5000
    assert segments(4.8) == [(100, 6200, "甲，乙丙丁。")]
    assert segments(4.801) == [(100, 900, "甲，乙"), (5901, 6201, "丙丁。")]
    # Nothing was removed from room noise, so its sentence stays whole.
    fake.alignment[2].update(start_time=7.6, end_time=7.7)
    fake.alignment[3].update(start_time=7.8, end_time=7.9)
    assert segments(6, 2 / 32768) == [(100, 7900, "甲，乙丙丁。")]

    # A word that the split leaves alone and that has no length still gets a row of 1 ms.
    fake.transcript = "甲，乙。"
    fake.alignment = [
        {"text": "甲", "start_time": 0.1, "end_time": 0.3},
        {"text": "乙", "start_time": 1.6, "end_time": 1.6},
    ]

    def rows(after=sound):
        audio = np.r_[sound, np.zeros(60 * 16000), after]
        result = adapter(tmp_path, fake, audio=audio, word_timestamps=True).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )
        last = result.segments[-1].words[0]
        return [(s.start_ms, s.end_ms) for s in result.segments], (last.start_ms, last.end_ms)

    assert rows() == ([(100, 300), (61100, 61101)], (61100, 61100))
    fake.alignment[1].update(start_time=2.5, end_time=2.5)
    assert rows() == ([(100, 300), (61999, 62000)], (62000, 62000))

    # So does a sentence of one word that starts in the pause before the last sample.
    fake.transcript = "乙。"
    fake.alignment = [{"text": "乙", "start_time": 1.1, "end_time": 2}]
    assert rows(sound[:1]) == ([(60999, 61000)], (61000, 61000))


@pytest.mark.parametrize(
    ("last_end", "rows"), [(10.6, ["甲乙丙丁戊己庚辛"]), (10.601, ["甲乙丙丁戊", "己庚辛"])]
)
def test_a_sentence_longer_than_a_chunk_ends_at_its_widest_pause(
    tmp_path, monkeypatch, last_end, rows
):
    fake = FakeModels(monkeypatch)
    fake.transcript = "甲乙丙丁戊己庚辛"
    fake.alignment = [
        {"text": char, "start_time": index * 1.5 + 0.1, "end_time": index * 1.5 + 0.9}
        for index, char in enumerate(fake.transcript)
    ]
    fake.alignment[-1]["end_time"] = last_end
    pauses = [3.9, 4, 4, 4, 4.1, 4, 4, 4]
    audio = np.concatenate([np.r_[np.ones(16000), np.zeros(round(p * 16000))] for p in pauses])
    result = adapter(tmp_path, fake, audio=audio).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert speech.MAX_CHUNK_MS == 35_000
    assert [segment.text for segment in result.segments] == rows


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_processing_times_use_milliseconds_on_the_result_device(tmp_path, monkeypatch, device):
    fake = FakeModels(monkeypatch)
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(speech.time, "perf_counter", lambda: next(clock))
    result = adapter(tmp_path, fake, prefer_gpu=device == "cuda").transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert result.device == device
    assert result.stage_ms == {
        "modelLoad": 5000,
        "transcription": 5000,
        "alignerLoad": 5000,
        "alignment": 5000,
    }
    assert result.elapsed_ms == 45000


@pytest.mark.parametrize("engine", ["asr", "aligner"])
def test_cpu_fallback_time_includes_the_failed_gpu_attempt(tmp_path, monkeypatch, engine):
    fake = FakeModels(monkeypatch)
    fake.failures[(engine, "inference")] = RuntimeError("CUDA out of memory")
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(speech.time, "perf_counter", lambda: next(clock))
    result = adapter(tmp_path, fake).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert result.device == "cpu"
    assert result.stage_ms == {
        "modelLoad": 5000,
        "transcription": 5000,
        "alignerLoad": 5000,
        "alignment": 5000,
    }
    assert result.elapsed_ms == (60000 if engine == "asr" else 80000)


@pytest.mark.parametrize("terms", [None, [], ["霧禾環"]])
def test_transcription_time_includes_all_chunks_and_split_retries(tmp_path, monkeypatch, terms):
    fake = FakeModels(monkeypatch)
    elapsed = [0.0]
    monkeypatch.setattr(speech.time, "perf_counter", lambda: elapsed[0])
    monkeypatch.setattr(speech, "_quiet_point", lambda _a, left, right: (left + right) // 2)

    def generation_time(samples):
        elapsed[0] += 0.125
        return samples > speech.SAMPLE_RATE * 5

    fake.runaway = generation_time
    result = adapter(tmp_path, fake, audio=[0.25] * (speech.SAMPLE_RATE * 40)).transcribe(
        tmp_path / "source.wav",
        should_cancel=lambda: False,
        expected_terms=terms,
    )
    calls = sum(event[0] == "generate" for event in fake.events)
    assert calls > 2
    assert result.stage_ms["transcription"] == calls * 125
    assert result.elapsed_ms == calls * 125
    # No terms, or an empty list, leaves the request exactly as without the option.
    options = {"prompt": "錄音中可能出現的專有名詞：霧禾環"} if terms else {}
    assert fake.transcription_options == [options] * calls


def test_loader_preserves_tea_tokenizer_and_local_architecture(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.transcript = "你好！台灣。"
    fake.alignment = [
        {"text": char, "start_time": i * 0.2, "end_time": i * 0.2}
        for i, char in enumerate("你好台灣")
    ]
    stages = []
    recognizer = adapter(tmp_path, fake, word_timestamps=True, stage_reporter=stages.append)

    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert [x.text for x in result.segments] == ["你好！", "台灣。"]
    assert "".join(w.text for s in result.segments for w in s.words) == fake.transcript
    assert result.segments[0].words[0].start_ms == result.segments[0].words[0].end_ms == 0
    assert (result.model, result.device) == ("tea-asr-1.1", "cuda")
    assert fake.loads("asr")[0][3]["dtype"] == "bfloat16"
    assert any(e[:2] == ("tokenizer", str(tmp_path / "primary")) for e in fake.events)
    for e in fake.events:
        if e[0] in {"processor", "tokenizer", "load"}:
            options = e[-1]
            assert options["local_files_only"] is True
            assert options["trust_remote_code"] is False
            assert "token" not in options
    assert all(speech.sanitize_worker_stage(stage) == stage for stage in stages)


def test_models_stay_loaded_for_the_next_window(tmp_path, monkeypatch):
    # A streaming capture transcribes 120 s windows; 0.7.1 reloaded both models for each.
    fake = FakeModels(monkeypatch)
    recognizer = adapter(tmp_path, fake)

    for _ in range(3):
        result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert (result.model, result.device) == ("tea-asr-1.1", "cuda")
    assert len(fake.loads("asr")) == 1
    assert len(fake.loads("aligner")) == 1
    assert result.stage_ms is not None and set(result.stage_ms) >= {"modelLoad", "alignerLoad"}


@pytest.mark.parametrize("require_gpu", [False, True])
def test_the_recognizer_makes_room_when_the_aligner_does_not_fit_beside_it(
    tmp_path, monkeypatch, require_gpu
):
    # A required GPU keeps both models on CUDA; making room is not a CPU fallback.
    fake = FakeModels(monkeypatch)
    recognizer = adapter(tmp_path, fake, require_gpu=require_gpu)
    attempts = []

    def aligner_fits_alone():
        if fake.loads("aligner") and not attempts:
            attempts.append("first")
            fake.failures[("aligner", "transfer")] = OutOfMemoryError("CUDA out of memory")
        elif len(fake.loads("aligner")) > 1:
            gc.collect()
            assert all(ref() is None or ref().engine != "asr" for ref in fake.gpu_models)
            fake.failures.pop(("aligner", "transfer"), None)

    fake.on_load = aligner_fits_alone
    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert (result.model, result.device) == ("tea-asr-1.1", "cuda")
    assert len(fake.loads("aligner")) == 2
    assert ("empty_cache",) in fake.events


def _alive(fake: FakeModels, engine: str) -> tuple[bool, bool]:
    return fake.alive(engine, "model"), fake.alive(engine, "processor")


@pytest.mark.parametrize("device", ["cuda", "cpu"])
@pytest.mark.parametrize(("one_model_resident", "kept"), [(False, True), (True, False)])
def test_only_a_one_model_adapter_frees_the_other_model_before_each_load(
    tmp_path, monkeypatch, one_model_resident, kept, device
):
    # #515: on Windows the GPU memory of both models counts against the worker's commit
    # charge. The one-shot worker exits after the run; a session keeps both for its next window.
    fake = FakeModels(monkeypatch)
    recognizer = adapter(
        tmp_path, fake, one_model_resident=one_model_resident, prefer_gpu=device == "cuda"
    )
    # What of the other engine is still alive when a model loads: (model, processor).
    recognizer_at_aligner_load = []
    aligner_at_recognizer_load = []
    freed_before_aligner = []

    def on_load():
        if fake.events[-1][1] == "aligner":
            recognizer_at_aligner_load.append(_alive(fake, "asr"))
        else:
            aligner_at_recognizer_load.append(_alive(fake, "aligner"))

    def empty_cache():
        if not fake.loads("aligner") and fake.loads("asr"):
            freed_before_aligner.append(not fake.alive("asr", "model"))

    fake.on_load = on_load
    recognizer._torch.cuda.empty_cache = empty_cache
    for _ in range(2):
        result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert (result.model, result.device) == ("tea-asr-1.1", device)
    if kept:
        # A session loads each model once and keeps both.
        assert recognizer_at_aligner_load == [(True, True)]
        assert aligner_at_recognizer_load == [(False, False)]
    else:
        # A one-model adapter swaps them on every run; nothing of the other one stays.
        assert recognizer_at_aligner_load == [(False, False), (False, False)]
        assert aligner_at_recognizer_load == [(False, False), (False, False)]
    if device == "cuda":
        # The GPU cache is emptied after the recognizer is gone and before the aligner loads.
        assert any(freed_before_aligner) is not kept
    assert fake.devices("asr") == fake.devices("aligner") == [device] * (1 if kept else 2)


def test_the_one_model_choice_survives_the_in_process_gpu_override(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)

    assert adapter(tmp_path, fake, one_model_resident=True).requiring_gpu().one_model_resident
    assert not adapter(tmp_path, fake).requiring_gpu().one_model_resident


def test_a_one_model_aligner_out_of_memory_falls_back_to_the_cpu_without_another_gpu_load(
    tmp_path, monkeypatch
):
    # Nothing else is resident to drop, so the GPU is not retried; the CPU fallback is unchanged.
    fake = FakeModels(monkeypatch)
    fake.failures[("aligner", "transfer")] = OutOfMemoryError("CUDA out of memory")
    recognizer = adapter(tmp_path, fake, one_model_resident=True)

    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert fake.devices("aligner") == ["cuda", "cpu"]
    assert fake.devices("asr") == ["cuda", "cpu"]
    assert (result.device, result.warning) == (
        "cpu",
        "Speech recognition GPU fallback: OutOfMemoryError",
    )
    gc.collect()
    assert all(ref() is None for ref in fake.gpu_models)


def test_a_one_model_aligner_out_of_memory_on_a_required_gpu_is_gpu_unavailable(
    tmp_path, monkeypatch
):
    fake = FakeModels(monkeypatch)
    fake.failures[("aligner", "transfer")] = OutOfMemoryError("CUDA out of memory")
    recognizer = adapter(tmp_path, fake, one_model_resident=True, require_gpu=True)

    with pytest.raises(SpeechGpuUnavailable):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert fake.devices("aligner") == ["cuda"]
    assert "cpu" not in fake.devices("asr")


_ALIGNER = speech.ALIGNER_LOAD_COMMIT_RESERVE_BYTES
_RECOGNIZER = speech.RECOGNIZER_LOAD_COMMIT_RESERVE_BYTES


@pytest.mark.parametrize("device", ["cuda", "cpu"])
@pytest.mark.parametrize(
    ("readings", "recognizer_kept", "aligner_kept"),
    [
        # Ample, or not read (None, outside Windows): both stay, as before.
        ([_RECOGNIZER], True, True),
        ([None], True, True),
        # Enough for the aligner beside the recognizer.
        ([_ALIGNER], True, True),
        # Too little for the aligner: the recognizer goes, and on the next window the
        # recognizer reloads beside the aligner only when its larger reserve is free.
        ([_ALIGNER - 1, _RECOGNIZER], False, True),
        ([_ALIGNER - 1, _RECOGNIZER - 1, _ALIGNER - 1], False, False),
    ],
)
def test_a_session_frees_the_other_model_before_a_load_only_when_free_commit_is_low(
    tmp_path, monkeypatch, readings, recognizer_kept, aligner_kept, device
):
    # #515: a session keeps both models for its next window. It frees the other model
    # before a load only when the system's free commit is below that model's reserve.
    fake = FakeModels(monkeypatch)
    remaining = list(readings)

    def available_commit():
        return remaining.pop(0)

    session = adapter(
        tmp_path, fake, available_commit=available_commit, prefer_gpu=device == "cuda"
    )
    recognizer_at_aligner_load = []
    aligner_at_recognizer_load = []

    def on_load():
        if fake.events[-1][1] == "aligner":
            recognizer_at_aligner_load.append(_alive(fake, "asr"))
        else:
            aligner_at_recognizer_load.append(_alive(fake, "aligner"))

    fake.on_load = on_load
    first = session.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    second = session.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert first.segments == second.segments
    assert (second.model, second.device) == ("tea-asr-1.1", device)
    # Every reading was taken: one before each load beside the other model.
    assert remaining == []
    # The first load has nothing to free; the aligner loads beside the recognizer only
    # when it was kept.
    assert recognizer_at_aligner_load[0] == ((True, True) if recognizer_kept else (False, False))
    assert aligner_at_recognizer_load[0] == (False, False)
    if recognizer_kept:
        assert len(fake.devices("asr")) == len(fake.devices("aligner")) == 1
    else:
        # The recognizer reloads on the next window, beside the aligner only if it stayed.
        assert aligner_at_recognizer_load[1] == ((True, True) if aligner_kept else (False, False))
        assert len(fake.devices("asr")) == 2
        assert len(fake.devices("aligner")) == (1 if aligner_kept else 2)


def test_a_one_model_adapter_does_not_read_the_free_commit(tmp_path, monkeypatch):
    # The one-shot worker always holds one model at a time (#628).
    fake = FakeModels(monkeypatch)

    def available_commit():
        raise AssertionError("a one-model adapter does not read the free commit")

    one_shot = adapter(tmp_path, fake, one_model_resident=True, available_commit=available_commit)
    for _ in range(2):
        one_shot.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert fake.devices("asr") == fake.devices("aligner") == ["cuda", "cuda"]


def _windows_error(number: int) -> OSError:
    error = OSError(None, "synthetic")
    error.winerror = number  # type: ignore[attr-defined]
    return error


_MEMORY_FAILURES = {
    "commit limit in a Rust library's message": lambda: OSError(
        "The paging file is too small for this operation to complete. (os error 1455)"
    ),
    "commit limit": lambda: _windows_error(1455),
    "not enough memory": lambda: _windows_error(8),
    "out of memory": lambda: _windows_error(14),
    "errno": lambda: OSError(errno.ENOMEM, "synthetic"),
    "allocation": lambda: MemoryError(),
    "wrapped": lambda: _wrapped(MemoryError()),
}


def _wrapped(cause: BaseException) -> RuntimeError:
    try:
        raise RuntimeError("synthetic loader failure") from cause
    except RuntimeError as error:
        return error


@pytest.mark.parametrize("one_model_resident", [False, True])
@pytest.mark.parametrize("stage", [("aligner", "load"), ("asr", "load")])
@pytest.mark.parametrize("failure", sorted(_MEMORY_FAILURES))
def test_a_failure_that_ran_out_of_memory_is_memory_exhausted(
    tmp_path, monkeypatch, failure, stage, one_model_resident
):
    if (
        sys.platform != "win32"
        and "errno" not in failure
        and failure
        not in {
            "allocation",
            "wrapped",
        }
    ):
        pytest.skip("Windows error numbers are read on Windows only")
    fake = FakeModels(monkeypatch)
    fake.failures[stage] = _MEMORY_FAILURES[failure]()
    recognizer = adapter(tmp_path, fake, one_model_resident=one_model_resident)

    with pytest.raises(SpeechRecognitionMemoryExhausted) as caught:
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert caught.value.code == "speech_recognition_memory_exhausted"
    assert caught.value.retryable is True
    assert caught.value.__cause__ is fake.failures[stage]


@pytest.mark.parametrize("require_gpu", [False, True])
@pytest.mark.parametrize(
    "failure_factory",
    [
        lambda: OutOfMemoryError("CUDA out of memory"),
        lambda: RuntimeError("CUDA error: out of memory"),
    ],
)
def test_a_gpu_out_of_memory_without_a_cpu_fallback_is_memory_exhausted_unless_gpu_is_required(
    tmp_path, monkeypatch, require_gpu, failure_factory
):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = failure_factory()
    recognizer = adapter(tmp_path, fake, allow_cpu_fallback=False, require_gpu=require_gpu)

    # A required GPU keeps its own code; otherwise the run had no fallback and ran out of memory.
    expected = SpeechGpuUnavailable if require_gpu else SpeechRecognitionMemoryExhausted
    with pytest.raises(expected) as caught:
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    if not require_gpu:
        assert caught.value.code == "speech_recognition_memory_exhausted"


def test_runtime_cuda_oom_with_cpu_fallback_on_still_falls_back_to_cpu(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = RuntimeError("CUDA error: out of memory")
    recognizer = adapter(tmp_path, fake, allow_cpu_fallback=True, require_gpu=False)

    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert result.device == "cpu"
    assert result.warning == "Speech recognition GPU fallback: RuntimeError"


@pytest.mark.parametrize(
    "error",
    [
        OSError("The system cannot find the file specified. (os error 2)"),
        OSError(errno.ENOEXEC, "synthetic"),
        OSError(errno.EFAULT, "synthetic"),
        PermissionError(13, "synthetic"),
        RuntimeError("synthetic"),
        ValueError("synthetic"),
    ],
)
def test_other_failures_are_not_memory_exhausted(tmp_path, monkeypatch, error):
    fake = FakeModels(monkeypatch)
    fake.failures[("aligner", "load")] = error
    recognizer = adapter(tmp_path, fake)

    with pytest.raises(type(error)) as caught:
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    assert caught.value is error


@pytest.mark.parametrize("engine", ["asr", "aligner"])
def test_cuda_failure_retries_the_same_checkpoint_on_cpu(tmp_path, monkeypatch, engine):
    # 2026-11-04: a GPU failure uses CPU. The checkpoint stays TEA-ASR 1.1.
    fake = FakeModels(monkeypatch)
    fake.failures[(engine, "inference")] = RuntimeError("CUDA out of memory private/path")
    audio = np.tile(np.array([0.002, -0.002], dtype=np.float32), 8000)
    recognizer = adapter(tmp_path, fake, audio=audio)
    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    gpu, cpu = fake.recognition_audio
    assert gpu.base is cpu.base is not None  # Raised once, for both attempts.
    np.testing.assert_array_equal(gpu, cpu)
    assert np.max(np.abs(cpu)) > np.max(np.abs(audio))
    assert [Path(e[2]).name for e in fake.loads("asr")] == ["primary", "primary"]
    assert fake.devices("asr") == ["cuda", "cpu"]
    assert fake.loads("asr")[-1][3]["dtype"] == "float32"
    assert (result.model, result.device) == ("tea-asr-1.1", "cpu")
    assert len(result.segments) == 1
    assert result.warning == "Speech recognition GPU fallback: RuntimeError"
    gc.collect()
    assert all(ref() is None for ref in fake.gpu_models)


@pytest.mark.parametrize(
    ("model", "prefer_gpu", "folder", "device", "reported"),
    [
        (None, True, "primary", "cuda", "tea-asr-1.1"),
        (None, False, "primary", "cpu", "tea-asr-1.1"),
        ("tea-asr-1.1-mini", True, "fallback", "cuda", "tea-asr-1.1-mini"),
        ("tea-asr-1.1-mini", False, "fallback", "cpu", "tea-asr-1.1-mini"),
        ("tea-asr-1.1", True, "primary", "cuda", "tea-asr-1.1"),
        ("tea-asr-1.1", False, "primary", "cpu", "tea-asr-1.1"),
    ],
)
def test_a_chosen_model_runs_on_either_device(
    tmp_path, monkeypatch, model, prefer_gpu, folder, device, reported
):
    fake = FakeModels(monkeypatch)
    result = adapter(tmp_path, fake, model=model, prefer_gpu=prefer_gpu).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(e[2]).name for e in fake.loads("asr")] == [folder]
    assert fake.devices("asr") == [device]
    assert (result.model, result.device) == (reported, device)
    on_cpu = adapter(tmp_path / "on-cpu", FakeModels(monkeypatch), model=reported, prefer_gpu=False)
    expected = on_cpu.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert result.digest == expected.digest


@pytest.mark.parametrize(
    ("model", "folder"), [("tea-asr-1.1-mini", "fallback"), ("tea-asr-1.1", "primary")]
)
def test_a_cuda_failure_retries_the_chosen_model_on_the_cpu(tmp_path, monkeypatch, model, folder):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = RuntimeError("CUDA out of memory")
    result = adapter(tmp_path, fake, model=model).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(e[2]).name for e in fake.loads("asr")] == [folder, folder]
    assert fake.devices("asr") == ["cuda", "cpu"]
    assert (result.model, result.device) == (model, "cpu")
    assert result.warning == "Speech recognition GPU fallback: RuntimeError"


def test_an_unknown_model_is_rejected(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="model is invalid"):
        adapter(tmp_path, FakeModels(monkeypatch), model="primary")


@pytest.mark.parametrize(
    "error",
    [ValueError("invalid input"), RuntimeError("broken checkpoint"), InterruptedError("cancelled")],
)
def test_non_device_errors_never_retry(tmp_path, monkeypatch, error):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = error
    with pytest.raises(type(error), match=str(error)):
        adapter(tmp_path, fake).transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert fake.devices("asr") == ["cuda"]


def test_explicit_cpu_does_not_probe_cuda_and_strict_cuda_never_falls_back(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch, cuda=False)
    result = adapter(tmp_path, fake, prefer_gpu=False).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert ("probe",) not in fake.events
    assert (result.model, result.device) == ("tea-asr-1.1", "cpu")
    with pytest.raises(speech.EngineRuntimeUnavailableError, match="CUDA"):
        adapter(tmp_path, fake, allow_cpu_fallback=False).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )


def test_no_cuda_uses_the_primary_checkpoint_without_a_gpu_attempt(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch, cuda=False)
    result = adapter(tmp_path, fake).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(event[2]).name for event in fake.loads("asr")] == ["primary"]
    assert fake.devices("asr") == ["cpu"]
    assert (result.model, result.device) == ("tea-asr-1.1", "cpu")
    assert result.warning is None


def test_cpu_failure_is_not_retried(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = RuntimeError("CUDA out of memory")
    fake.cpu_failures["asr"] = RuntimeError("CPU failed")
    with pytest.raises(RuntimeError, match="CPU failed"):
        adapter(tmp_path, fake).transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert fake.devices("asr") == ["cuda", "cpu"]


def test_token_generation_cancellation_and_callback_failure_never_retry(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    recognizer = adapter(tmp_path, fake)
    with pytest.raises(InterruptedError):
        recognizer.transcribe(
            tmp_path / "source.wav",
            should_cancel=lambda: any(e[0] == "request" for e in fake.events),
        )
    assert fake.devices("asr") == ["cuda"]
    fake.events.clear()

    def fail_progress(*_):
        raise RuntimeError("CUDA out of memory from callback")

    recognizer = adapter(tmp_path, fake, progress_reporter=fail_progress)
    with pytest.raises(RuntimeError, match="callback"):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert fake.devices("asr") == ["cuda"]


def test_chinese_is_forced_for_recognition_and_alignment(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.language = "English"  # what auto-detection might have reported
    adapter(tmp_path, fake).transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert next(e for e in fake.events if e[0] == "request")[1] == "zh"
    assert next(e for e in fake.events if e[0] == "align_request")[1] == "zh"


@pytest.mark.parametrize(
    ("language", "aligned_as"),
    [("en", "en"), ("yue", "yue"), ("ja", None), ("ko", None)],
)
def test_a_named_spoken_language_is_forced_for_recognition(
    tmp_path, monkeypatch, language, aligned_as
):
    # The aligner would need nagisa or soynlp for Japanese or Korean words; the worker
    # ships neither, so those align with the default split.
    fake = FakeModels(monkeypatch)
    adapter(tmp_path, fake).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False, language=language
    )
    assert next(e for e in fake.events if e[0] == "request")[1] == language
    assert next(e for e in fake.events if e[0] == "align_request")[1] == aligned_as


@pytest.mark.parametrize(
    ("language", "written"), [("ja", "会議の天気"), ("zh", "會議の天氣"), ("en", "會議の天氣")]
)
def test_only_a_japanese_transcript_takes_japanese_kanji_forms(
    tmp_path, monkeypatch, language, written
):
    # TEA-ASR learned Taiwan Mandarin and keeps old kanji forms when it transcribes Japanese.
    fake = FakeModels(monkeypatch)
    fake.transcript = "會議の天氣"
    result = adapter(tmp_path, fake, word_timestamps=True).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False, language=language
    )
    assert result.segments
    for segment in result.segments:
        assert segment.text == written
        assert "".join(word.text for word in segment.words) == written


def test_chunk_splitting_covers_audio_and_loop_retry_is_bounded(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    monkeypatch.setattr(speech, "_quiet_point", lambda _a, left, right: (left + right + 1) // 2)
    audio = [0.0] * (speech.SAMPLE_RATE * 65)
    chunks = speech._split_audio(audio)
    assert [
        (start // speech.SAMPLE_RATE, len(chunk) // speech.SAMPLE_RATE) for start, chunk in chunks
    ] == [(0, 30), (30, 30), (60, 5)]
    assert sum(len(chunk) for _, chunk in chunks) == len(audio)
    fake.runaway = lambda samples: True
    result = adapter(tmp_path, fake, audio=[0.25] * (speech.SAMPLE_RATE * 20)).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [e[2] for e in fake.events if e[0] == "request"] == [
        320000,
        160000,
        80000,
        80000,
        160000,
        80000,
        80000,
    ]
    assert result.warning == "Speech recognition generation limit reached in 4 chunk(s)."
    assert result.unfinished_chunks == tuple(
        UnfinishedChunk(True, start_ms, start_ms + 5_000) for start_ms in range(0, 20_000, 5_000)
    )
    assert len(result.segments) == 4
    assert [s.start_ms for s in result.segments] == [0, 5000, 10000, 15000]


def test_a_repeating_generation_stops_early_and_halves_its_chunk(tmp_path, monkeypatch):
    # 0.7.1 generated one character 564 times (20 s) before halving a 25 s chunk.
    fake = FakeModels(monkeypatch)
    monkeypatch.setattr(speech, "_quiet_point", lambda _a, left, right: (left + right) // 2)
    fake.runaway = lambda samples: samples > speech.SAMPLE_RATE * 15
    result = adapter(tmp_path, fake, audio=[0.25] * (speech.SAMPLE_RATE * 20)).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )

    requests = [e[2] for e in fake.events if e[0] == "request"]
    assert requests[0] == 320000 and len(requests) == 3 and sum(requests[1:]) == 320000
    assert fake.generated == [speech.LOOP_REPEATS, 3, 3]
    assert result.warning is None
    assert result.unfinished_chunks == ()
    assert len(result.segments) == 2


def test_a_pattern_must_repeat_many_times_to_stop_a_generation():
    loop = speech._LoopStop()
    tokens = []
    stopped_at = None
    # Speech such as "對對對對" repeats a little; a loop repeats until stopped.
    for index, token in enumerate([5, 5, 5, 5, 6, 7] + [8, 9, 10] * 40):
        tokens.append(token)
        if loop(_Ids(tokens)):
            stopped_at = index + 1
            break
    assert stopped_at == 6 + 3 * speech.LOOP_REPEATS
    assert loop.stopped


def test_quiet_point_and_short_tail_padding(tmp_path, monkeypatch):
    audio = np.ones(speech.SAMPLE_RATE * 3, dtype=np.float32)
    audio[16000:17600] = 0
    assert speech._quiet_point(audio, 0, len(audio)) == 16000
    fake = FakeModels(monkeypatch)
    result = adapter(tmp_path, fake, audio=np.ones(1600, dtype=np.float32)).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert next(e for e in fake.events if e[0] == "request")[2] == 8000
    assert result.duration_ms == 100
    assert all(w.end_ms <= 100 for s in result.segments for w in s.words)


def test_silent_transcription_keeps_provenance_and_digest_covers_aligner(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    fake.transcript = ""
    stages: list[str] = []
    first = adapter(tmp_path, fake, stage_reporter=stages.append).transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert first.segments == ()
    # Without speech the transcription ends, and says so, instead of failing.
    assert "speech-output-empty" in stages
    assert "speech-transcription-complete" not in stages
    assert first.digest.startswith("sha256:")
    recognizer = adapter(tmp_path, fake)
    (tmp_path / "aligner/config.json").write_bytes(b"different aligner")
    second = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert first.digest != second.digest
    assert second.segments == ()


def test_models_are_hashed_once_per_worker_beside_the_model_load(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    hashed = []

    def digest(files):
        hashed.append([label for label, _path in files])
        return "sha256:" + "d" * 64

    monkeypatch.setattr(speech, "labelled_files_digest", digest)
    recognizer = adapter(tmp_path, fake)
    results = [
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
        for _ in range(2)
    ]

    assert [result.digest for result in results] == ["sha256:" + "d" * 64] * 2
    assert len(hashed) == 1
    assert {Path(path).parts[0] for path in hashed[0]} == {
        "primary",
        "primary-architecture",
        "aligner",
    }


def test_a_failed_model_hash_fails_the_capture_and_is_retried(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    calls = []

    def digest(files):
        calls.append(list(files))
        if len(calls) == 1:
            raise FileNotFoundError("primary/model.safetensors")
        return "sha256:" + "e" * 64

    monkeypatch.setattr(speech, "labelled_files_digest", digest)
    recognizer = adapter(tmp_path, fake)
    with pytest.raises(FileNotFoundError):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)

    result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert result.digest == "sha256:" + "e" * 64
    assert len(calls) == 2


@pytest.mark.parametrize("bf16,expected", [(True, "bfloat16"), (False, "float16")])
def test_dtype_selection(monkeypatch, bf16, expected):
    fake = FakeModels(monkeypatch, bf16=bf16)
    assert speech._asr_dtype("auto", "cuda", fake._torch()) == expected
    assert speech._asr_dtype("float16", "cpu", fake._torch()) == "float32"


def test_decoder_reads_pcm_and_enforces_duration_and_cancellation(tmp_path):
    source = tmp_path / "audio.wav"
    samples = array("h", [-32768, 0, 32767] * 16000)
    with wave.open(str(source), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(samples.tobytes())
    audio = speech.decode_audio(source, max_duration_ms=3000, should_cancel=lambda: False)
    assert len(audio) == 48000
    assert list(audio[:3]) == [-1, 0, 32767 / 32768]
    with pytest.raises(ValueError, match="duration"):
        speech.decode_audio(source, max_duration_ms=1000, should_cancel=lambda: False)
    with pytest.raises(InterruptedError):
        speech.decode_audio(source, max_duration_ms=3000, should_cancel=lambda: True)


def test_missing_companion_assets_fail_before_model_loading(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    recognizer = adapter(tmp_path, fake)
    (tmp_path / "primary-architecture/processor_config.json").unlink()
    assert recognizer.probe().assets_ready is False
    with pytest.raises(speech.EngineRuntimeUnavailableError, match="primary-architecture"):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert not fake.loads("asr")


def test_progress_failure_preserves_the_original_exception(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    failure = RuntimeError("CUDA out of memory in a user callback")

    def progress(*_):
        raise failure

    with pytest.raises(RuntimeError) as raised:
        adapter(tmp_path, fake, progress_reporter=progress).transcribe(
            tmp_path / "source.wav", should_cancel=lambda: False
        )
    assert raised.value is failure
    assert fake.devices("asr") == ["cuda"]


def test_cuda_content_keeps_the_primary_checkpoint_on_cpu_without_a_gpu(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch, cuda=False)
    result = adapter(tmp_path, fake, content="cuda").transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(event[2]).name for event in fake.loads("asr")] == ["primary"]
    assert fake.devices("asr") == ["cpu"]
    assert (result.model, result.device) == ("tea-asr-1.1", "cpu")
    assert result.warning is None


def test_cuda_content_retries_the_same_checkpoint_after_a_classified_cuda_error(
    tmp_path, monkeypatch
):
    fake = FakeModels(monkeypatch)
    fake.failures[("asr", "inference")] = RuntimeError("CUDA out of memory")
    result = adapter(tmp_path, fake, content="cuda").transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(event[2]).name for event in fake.loads("asr")] == ["primary", "primary"]
    assert fake.devices("asr") == ["cuda", "cpu"]
    assert (result.model, result.device) == ("tea-asr-1.1", "cpu")
    assert result.warning == "Speech recognition GPU fallback: RuntimeError"


def test_cpu_content_auto_reports_mini_on_cpu(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    result = adapter(tmp_path, fake, content="cpu").transcribe(
        tmp_path / "source.wav", should_cancel=lambda: False
    )
    assert [Path(event[2]).name for event in fake.loads("asr")] == ["fallback"]
    assert fake.devices("asr") == ["cpu"]
    assert ("probe",) not in fake.events
    assert (result.model, result.device) == ("tea-asr-1.1-mini", "cpu")
    assert result.warning is None


@pytest.mark.parametrize("cuda_present", [True, False])
def test_cpu_content_stays_on_cpu_when_gpu_is_preferred_and_fallback_is_disallowed(
    tmp_path, monkeypatch, cuda_present
):
    fake = FakeModels(monkeypatch, cuda=cuda_present)
    result = adapter(
        tmp_path,
        fake,
        content="cpu",
        prefer_gpu=True,
        allow_cpu_fallback=False,
    ).transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert ("probe",) not in fake.events
    assert fake.devices("asr") == ["cpu"]
    assert (result.model, result.device) == ("tea-asr-1.1-mini", "cpu")
    assert result.warning is None


def test_cpu_content_rejects_the_primary_model_before_any_load(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    with pytest.raises(speech.EngineRuntimeUnavailableError, match="^model not installed$"):
        adapter(tmp_path, fake, content="cpu", model="tea-asr-1.1")
    assert not fake.loads("asr")
    assert not fake.loads("aligner")


def test_cpu_content_explicit_mini_loads_mini(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    result = adapter(
        tmp_path, fake, content="cpu", model="tea-asr-1.1-mini", prefer_gpu=True
    ).transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert [Path(event[2]).name for event in fake.loads("asr")] == ["fallback"]
    assert fake.devices("asr") == ["cpu"]
    assert (result.model, result.device) == ("tea-asr-1.1-mini", "cpu")


def test_an_unknown_content_is_rejected(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    with pytest.raises(ValueError, match="content is invalid"):
        adapter(tmp_path, fake, content="gpu")
    assert not fake.loads("asr")


def test_cpu_content_probe_does_not_require_the_primary_checkpoint(tmp_path, monkeypatch):
    recognizer = adapter(tmp_path, FakeModels(monkeypatch), content="cpu")
    for folder in ("primary", "primary-architecture"):
        for item in (tmp_path / folder).iterdir():
            item.unlink()
    probe = recognizer.probe()
    assert probe.assets_ready is True
    assert probe.ready is True
    assert "primary" not in (probe.detail or "")

    (tmp_path / "fallback" / "model.safetensors").unlink()
    missing = recognizer.probe()
    assert missing.assets_ready is False
    assert "fallback/model.safetensors" in missing.detail


@pytest.mark.parametrize("content", [None, "cuda"])
def test_cuda_and_legacy_probes_fail_when_the_primary_checkpoint_is_absent(
    tmp_path, monkeypatch, content
):
    recognizer = adapter(tmp_path, FakeModels(monkeypatch), content=content)
    (tmp_path / "primary" / "model.safetensors").unlink()
    probe = recognizer.probe()
    assert probe.assets_ready is False
    assert probe.ready is False
    assert "primary/model.safetensors" in probe.detail


@pytest.mark.parametrize("failure", ["hidden", "load", "inference", "model"])
def test_required_gpu_never_attempts_cpu(tmp_path, monkeypatch, failure):
    fake = FakeModels(monkeypatch, cuda=failure != "hidden")
    if failure == "model":
        fake.failures[("asr", "inference")] = ValueError("broken model")
    elif failure != "hidden":
        fake.failures[("asr", failure)] = RuntimeError("CUDA out of memory")
    recognizer = adapter(tmp_path, fake, content="cuda", prefer_gpu=False, require_gpu=True)
    with pytest.raises(ValueError if failure == "model" else SpeechGpuUnavailable):
        recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
    assert "cpu" not in fake.devices("asr")
    assert len(fake.loads("asr")) <= 1


def test_in_process_gpu_override_is_local(tmp_path, monkeypatch):
    fake = FakeModels(monkeypatch)
    original = adapter(tmp_path, fake, prefer_gpu=False)
    for recognizer, expected in [(original.requiring_gpu(), "cuda"), (original, "cpu")]:
        result = recognizer.transcribe(tmp_path / "source.wav", should_cancel=lambda: False)
        assert result.device == expected
    assert original.allow_cpu_fallback and not original.prefer_gpu
