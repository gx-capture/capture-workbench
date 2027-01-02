from __future__ import annotations

from pathlib import Path
from threading import Event

import av.filter
import pytest

import capture_runtime.workers.speech_recognition_main as speech_main
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.processing_error import SpeechGpuUnavailable, SpeechRecognitionMemoryExhausted
from capture_runtime.provisioning.infrastructure.engine_content_selection import (
    speech_content_allows_model,
)
from capture_runtime.speech.infrastructure import speech_recognition as speech_backend
from capture_runtime.speech.infrastructure.speech_recognition import TeaAsrAdapter
from capture_runtime.speech.infrastructure.speech_worker_result import parse_run_result
from capture_runtime.worker_contracts import WorkerRequest
from capture_runtime.worker_probe import EngineRuntimeUnavailableError
from tests.speech_model_fakes import AUDIO, FakeModels, model_tree


def _request(
    model_root: Path,
    source: Path,
    *,
    prefer_gpu: bool,
    allow_cpu_fallback: bool | None = None,
    model: object = None,
    content: object = None,
    word_timestamps: bool = False,
    high_accuracy: bool | None = None,
) -> WorkerRequest:
    """``high_accuracy`` None: the optional unit is installed, except on the cpu content."""
    options: dict[str, object] = {
        "maxDurationMs": 60_000,
        "preferGpu": prefer_gpu,
    }
    if allow_cpu_fallback is not None:
        options["allowCpuFallback"] = allow_cpu_fallback
    if model is not None:
        options["model"] = model
    if content is not None:
        options["content"] = content
    if word_timestamps:
        options["wordTimestamps"] = True
    payload: dict[str, object] = {
        "requirementId": "speech-recognition",
        "artifactVersion": RUNTIME_VERSION,
        "modelPath": str(model_root),
        "sourcePath": str(source),
        "mediaType": "audio/wav",
        "options": options,
    }
    if high_accuracy if high_accuracy is not None else content != "cpu":
        # model_tree puts TEA-ASR-1.1 in the same folder, which stands for its unit.
        payload["highAccuracyModelPath"] = str(model_root)
    return WorkerRequest(
        request_id="speech-recognition-worker-test", operation="run", payload=payload
    )


def _probe_request(*, options: object, model_path: Path | None = None) -> WorkerRequest:
    return WorkerRequest(
        request_id="speech-recognition-worker-probe-test",
        operation="probe",
        payload={
            "requirementId": "speech-recognition",
            "artifactVersion": RUNTIME_VERSION,
            "modelPath": None if model_path is None else str(model_path),
            "options": options,
        },
    )


def test_worker_code_probe_accepts_prefer_gpu_install_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(speech_main.importlib.util, "find_spec", lambda _name: object())
    result = speech_main._probe(_probe_request(options={"preferGpu": True}))

    assert result["ready"] is True
    assert result["codeReady"] is True
    assert result["assetsReady"] is False
    assert result["device"] is None


def test_worker_code_probe_needs_the_filter_that_raises_quiet_speech(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(speech_main.importlib.util, "find_spec", lambda _name: object())
    filters = av.filter.filters_available - {"speechnorm"}
    monkeypatch.setattr(av.filter, "filters_available", filters)
    result = speech_main._probe(_probe_request(options={"preferGpu": True}))
    assert (result["ready"], result["codeReady"]) == (False, False)


@pytest.mark.parametrize("options", [{"unexpected": True}, {"preferGpu": 1}, None])
def test_worker_code_probe_rejects_invalid_options(options: object) -> None:
    with pytest.raises(ValueError, match="Speech recognition probe"):
        speech_main._probe(_probe_request(options=options))


def _run_with_factory(
    monkeypatch: pytest.MonkeyPatch,
    request: WorkerRequest,
    *,
    fail_cuda: bool,
    fake: FakeModels | None = None,
    hit_limit: bool = False,
) -> tuple[dict[str, object], list[tuple[str, str]], list[dict[str, object]]]:
    calls: list[tuple[str, str]] = []
    constructors: list[dict[str, object]] = []

    fake = fake if fake is not None else FakeModels(monkeypatch)
    fake.hit_limit = lambda _samples: hit_limit
    if fail_cuda:
        fake.failures[("asr", "inference")] = RuntimeError("CUDA out of memory")

    class TestAdapter(TeaAsrAdapter):
        def __init__(self, model_path: Path, **kwargs: object) -> None:
            constructors.append(kwargs)
            super().__init__(
                model_path,
                torch_module=fake._torch(),
                transformers_module=fake._transformers(),
                decoder=lambda *_a, **_k: AUDIO,
                **kwargs,
            )

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", TestAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    result = speech_main._run(request, Event())
    calls = [
        (Path(event[2]).name, "cuda" if i == 0 else "cpu")
        for i, event in enumerate(fake.loads("asr"))
    ]
    return result, calls, constructors


def test_worker_reports_actual_gpu_model_name_for_primary_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(
        "capture_runtime.speech.infrastructure.speech_recognition.time.perf_counter",
        lambda: next(clock),
    )
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    result, calls, constructors = _run_with_factory(
        monkeypatch,
        _request(model_root, source, prefer_gpu=True),
        fail_cuda=False,
    )

    assert calls == [("primary", "cuda")]
    # The one-shot worker exits after this run, so it keeps one model at a time (#515).
    assert constructors[0]["one_model_resident"] is True
    assert result["provenance"] == {
        "engine": "speech-recognition",
        "model": "tea-asr-1.1",
        "device": "cuda",
        "digest": result["provenance"]["digest"],
        "elapsedMs": 45000,
        "stageMs": {
            "modelLoad": 5000,
            "transcription": 5000,
            "alignerLoad": 5000,
            "alignment": 5000,
        },
    }


@pytest.mark.parametrize("pack", ["cpu", "cuda"])
@pytest.mark.parametrize("with_terms", [False, True])
def test_one_pass_worker_prompts_speech_recognition_with_speaker_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pack: str, with_terms: bool
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(model_root, source, prefer_gpu=True, content=pack)
    options = request.payload["options"]
    options["wordTimestamps"] = True
    if with_terms:
        options["expectedTerms"] = ["霧禾環", "澄梧塔"]
    fake = FakeModels(monkeypatch)

    result, _, _ = _run_with_factory(monkeypatch, request, fail_cuda=False, fake=fake)

    assert result["provenance"]["device"] == pack
    assert "words" in result["segments"][0]
    assert fake.transcription_options == [
        {"prompt": "錄音中可能出現的專有名詞：霧禾環、澄梧塔"} if with_terms else {}
    ]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"expectedTerms": "霧禾環"}, "expected terms are invalid"),
        ({"expectedTerms": ["霧禾環", 7]}, "expected terms are invalid"),
        ({"expectedTerms": ["霧禾環", ""]}, "expected terms are invalid"),
        ({"expectedTerms": []}, "expected terms are invalid"),
        ({"expectedTerms": ["霧禾環" * 10_000]}, "expected terms are invalid"),
        ({"expectedTerms": ["霧禾環"], "language": "ja"}, "expected terms require Chinese"),
        ({"expectedTerms": ["霧禾環"], "unexpected": True}, "run options are invalid"),
    ],
)
def test_one_pass_worker_rejects_invalid_options_without_echoing_terms(
    tmp_path: Path, options: dict[str, object], message: str
) -> None:
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(tmp_path, source, prefer_gpu=False, content="cpu")
    request.payload["options"].update(options)

    with pytest.raises(ValueError, match=message) as error:
        speech_main._run(request, Event())

    assert "霧禾環" not in str(error.value)


def test_one_pass_worker_reports_the_chunk_count_with_word_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    payload, _, _ = _run_with_factory(
        monkeypatch,
        _request(model_root, source, prefer_gpu=True, word_timestamps=True),
        fail_cuda=False,
        hit_limit=True,
    )

    result = parse_run_result(payload)
    assert result.segments[0].words
    assert result.warnings == ("Speech recognition generation limit reached in 1 chunk(s).",)


def test_worker_reports_actual_cpu_model_name_after_gpu_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    result, calls, _constructors = _run_with_factory(
        monkeypatch,
        _request(model_root, source, prefer_gpu=True),
        fail_cuda=True,
    )

    assert calls == [("primary", "cuda"), ("primary", "cpu")]
    assert result["provenance"]["model"] == "tea-asr-1.1"
    assert result["provenance"]["device"] == "cpu"
    assert result["warnings"] == ["Speech recognition GPU fallback: RuntimeError"]


@pytest.mark.parametrize("fail_cuda", [False, True])
def test_worker_runs_the_chosen_model_on_the_gpu_and_after_a_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_cuda: bool
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    result, calls, constructors = _run_with_factory(
        monkeypatch,
        _request(model_root, source, prefer_gpu=True, model="tea-asr-1.1-mini"),
        fail_cuda=fail_cuda,
    )

    assert constructors[0]["model"] == "tea-asr-1.1-mini"
    assert [folder for folder, _ in calls] == ["fallback"] * (2 if fail_cuda else 1)
    assert result["provenance"]["model"] == "tea-asr-1.1-mini"
    assert result["provenance"]["device"] == ("cpu" if fail_cuda else "cuda")


@pytest.mark.parametrize("model", ["primary", "auto", 1, ["tea-asr-1.1"]])
def test_worker_rejects_an_unknown_model(tmp_path: Path, model: object) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    with pytest.raises(ValueError, match="run options are invalid"):
        speech_main._run(_request(model_root, source, prefer_gpu=True, model=model), Event())


@pytest.mark.parametrize(
    ("chosen", "required", "require_gpu"),
    [
        (None, None, False),
        ("tea-asr-1.1-mini", "0", False),
        (None, "1", True),
        ("tea-asr-1.1-mini", "1", True),
    ],
)
def test_session_worker_runs_the_model_the_runtime_chose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chosen: str | None,
    required: str | None,
    require_gpu: bool,
) -> None:
    constructors: list[dict[str, object]] = []

    class RecordingAdapter:
        def __init__(self, _model_path: Path, **kwargs: object) -> None:
            constructors.append(kwargs)

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", RecordingAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    monkeypatch.setattr(
        "capture_runtime.workers.speech_session_server.serve_session", lambda *_a, **_k: None
    )
    if required is None:
        monkeypatch.delenv("CAPTURE_SESSION_REQUIRE_SPEECH_RECOGNITION_GPU", raising=False)
    else:
        monkeypatch.setenv("CAPTURE_SESSION_REQUIRE_SPEECH_RECOGNITION_GPU", required)
    monkeypatch.setenv("CAPTURE_SESSION_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_TEMP_DIR", str(tmp_path))
    if chosen is None:
        monkeypatch.delenv("CAPTURE_SESSION_SPEECH_MODEL", raising=False)
    else:
        monkeypatch.setenv("CAPTURE_SESSION_SPEECH_MODEL", chosen)

    speech_main._session()

    assert constructors[0]["require_gpu"] is require_gpu
    assert constructors[0]["model"] == chosen
    # Without the words, a whole sentence at a window border is lost or repeated.
    assert constructors[0]["word_timestamps"] is True
    # A session keeps both models loaded for its next window.
    assert "one_model_resident" not in constructors[0]


def test_worker_strict_cuda_failure_does_not_run_cpu_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    # Without the CPU fallback the GPU's out-of-memory error ends the run as memory
    # exhaustion (#515); the CUDA error stays its cause for the diagnostic log.
    with pytest.raises(SpeechRecognitionMemoryExhausted) as caught:
        _run_with_factory(
            monkeypatch,
            _request(
                model_root,
                source,
                prefer_gpu=True,
                allow_cpu_fallback=False,
            ),
            fail_cuda=True,
        )
    assert "CUDA out of memory" in str(caught.value.__cause__)


def test_worker_cpu_content_loads_mini_on_cpu_even_when_fallback_is_disallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    result, calls, constructors = _run_with_factory(
        monkeypatch,
        _request(
            model_root,
            source,
            prefer_gpu=True,
            allow_cpu_fallback=False,
            content="cpu",
        ),
        fail_cuda=False,
    )

    assert constructors[0]["content"] == "cpu"
    assert constructors[0]["allow_cpu_fallback"] is False
    assert [folder for folder, _device in calls] == ["fallback"]
    assert result["provenance"]["model"] == "tea-asr-1.1-mini"
    assert result["provenance"]["device"] == "cpu"
    assert result["warnings"] == []


def test_worker_cpu_content_does_not_substitute_mini_for_the_primary_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    with pytest.raises(EngineRuntimeUnavailableError, match="^model not installed$"):
        _run_with_factory(
            monkeypatch,
            _request(model_root, source, prefer_gpu=True, model="tea-asr-1.1", content="cpu"),
            fail_cuda=False,
        )


@pytest.mark.parametrize("content", ["gpu", "primary", 1])
def test_worker_rejects_an_unknown_content(tmp_path: Path, content: object) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    with pytest.raises(ValueError, match="content is invalid"):
        speech_main._run(_request(model_root, source, prefer_gpu=True, content=content), Event())


def _asset_probe(
    monkeypatch: pytest.MonkeyPatch, model_root: Path, content: str
) -> dict[str, object]:
    monkeypatch.setattr(speech_backend.importlib.util, "find_spec", lambda _name: object())

    def cuda_available(self: object) -> bool:
        raise AssertionError("content probe must not be what decides CUDA")

    if content == "cpu":
        monkeypatch.setattr(speech_main.TeaAsrAdapter, "cuda_available", cuda_available)
    else:
        monkeypatch.setattr(speech_main.TeaAsrAdapter, "cuda_available", lambda _self: False)
    return speech_main._probe(
        _probe_request(options={"preferGpu": True, "content": content}, model_path=model_root)
    )


def test_worker_probe_of_a_cpu_content_ignores_a_missing_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    for folder in ("primary", "primary-architecture"):
        for item in (model_root / folder).iterdir():
            item.unlink()

    result = _asset_probe(monkeypatch, model_root, "cpu")

    assert result["assetsReady"] is True
    assert result["ready"] is True
    assert result["device"] == "cpu"


@pytest.mark.parametrize("content", ["cpu", "cuda"])
def test_worker_probe_of_every_content_is_ready_without_the_high_accuracy_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    # TEA-ASR-1.1 is the optional unit (#274): the speech pack is mini and the aligner.
    model_root = tmp_path / "models"
    model_tree(model_root)
    for folder in ("primary", "primary-architecture"):
        for item in (model_root / folder).iterdir():
            item.unlink()
        (model_root / folder).rmdir()

    result = _asset_probe(monkeypatch, model_root, content)

    assert (result["assetsReady"], result["ready"]) == (True, True)


def test_worker_probe_of_a_cuda_content_fails_without_mini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    (model_root / "fallback" / "model.safetensors").unlink()

    result = _asset_probe(monkeypatch, model_root, "cuda")

    assert result["assetsReady"] is False
    assert result["ready"] is False
    assert "fallback/model.safetensors" in str(result["detail"])


def _mini_tree(root: Path) -> None:
    """The speech pack alone: mini, its architecture folder and the aligner."""

    model_tree(root)
    for folder in ("primary", "primary-architecture"):
        for item in (root / folder).iterdir():
            item.unlink()
        (root / folder).rmdir()


@pytest.mark.parametrize("content", [None, "cuda"])
def test_auto_runs_mini_on_the_gpu_without_the_high_accuracy_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    model_root = tmp_path / "models"
    _mini_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")

    result, calls, constructors = _run_with_factory(
        monkeypatch,
        _request(model_root, source, prefer_gpu=True, content=content, high_accuracy=False),
        fail_cuda=False,
    )

    assert calls == [("fallback", "cuda")]
    assert constructors[0]["high_accuracy_models_dir"] is None
    provenance = result["provenance"]
    assert (provenance["model"], provenance["device"]) == ("tea-asr-1.1-mini", "cuda")


def test_auto_runs_the_high_accuracy_model_from_its_own_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "speech"
    _mini_tree(pack)
    unit = tmp_path / "high-accuracy"
    model_tree(unit)
    for folder in ("fallback", "fallback-architecture", "aligner"):
        for item in (unit / folder).iterdir():
            item.unlink()
        (unit / folder).rmdir()
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(pack, source, prefer_gpu=True, content="cuda", high_accuracy=False)
    request.payload["highAccuracyModelPath"] = str(unit)

    result, calls, _constructors = _run_with_factory(monkeypatch, request, fail_cuda=False)

    assert calls == [("primary", "cuda")]
    assert (result["provenance"]["model"], result["provenance"]["device"]) == (
        "tea-asr-1.1",
        "cuda",
    )


def test_the_high_accuracy_model_keeps_its_digest_in_its_own_unit(tmp_path: Path) -> None:
    # Provenance names the same files whether TEA-ASR-1.1 sits beside mini or in its unit.
    together = tmp_path / "together"
    model_tree(together)
    unit = tmp_path / "unit"
    pack = tmp_path / "pack"
    model_tree(unit)
    _mini_tree(pack)

    def digest(models: Path, high_accuracy: Path) -> str:
        adapter = TeaAsrAdapter(
            models, high_accuracy_models_dir=high_accuracy, prefer_gpu=False, max_duration_ms=1
        )
        return adapter._model_digest("primary")

    assert digest(pack, unit) == digest(together, together)


@pytest.mark.parametrize(
    "value", ["relative/path", 7, "missing"], ids=["relative", "not-text", "missing"]
)
def test_worker_rejects_an_invalid_high_accuracy_model_path(tmp_path: Path, value: object) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(model_root, source, prefer_gpu=True, content="cuda", high_accuracy=False)
    request.payload["highAccuracyModelPath"] = (
        str(tmp_path / "missing") if value == "missing" else value
    )

    with pytest.raises(ValueError, match="high-accuracy model path is invalid"):
        speech_main._run(request, Event())


def test_worker_refuses_the_high_accuracy_model_with_the_cpu_content(tmp_path: Path) -> None:
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(model_root, source, prefer_gpu=True, content="cpu", high_accuracy=True)

    with pytest.raises(ValueError, match="high-accuracy model path is invalid"):
        speech_main._run(request, Event())


@pytest.mark.parametrize("installed", [False, True])
def test_session_worker_passes_the_high_accuracy_unit_it_was_started_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    constructors: list[dict[str, object]] = []

    class RecordingAdapter:
        def __init__(self, _model_path: Path, **kwargs: object) -> None:
            constructors.append(kwargs)

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", RecordingAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    monkeypatch.setattr(
        "capture_runtime.workers.speech_session_server.serve_session", lambda *_a, **_k: None
    )
    monkeypatch.setenv("CAPTURE_SESSION_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_SPEECH_CONTENT", "cuda")
    if installed:
        monkeypatch.setenv("CAPTURE_SESSION_HIGH_ACCURACY_MODEL_PATH", str(tmp_path))
    else:
        monkeypatch.delenv("CAPTURE_SESSION_HIGH_ACCURACY_MODEL_PATH", raising=False)

    speech_main._session()

    assert constructors[0]["high_accuracy_models_dir"] == (tmp_path if installed else None)


@pytest.mark.parametrize("raw", [None, "cpu", "cuda"])
def test_session_worker_uses_the_installed_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str | None
) -> None:
    constructors: list[dict[str, object]] = []

    class RecordingAdapter:
        def __init__(self, _model_path: Path, **kwargs: object) -> None:
            constructors.append(kwargs)

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", RecordingAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    monkeypatch.setattr(
        "capture_runtime.workers.speech_session_server.serve_session", lambda *_a, **_k: None
    )
    monkeypatch.setenv("CAPTURE_SESSION_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_TEMP_DIR", str(tmp_path))
    monkeypatch.delenv("CAPTURE_SESSION_SPEECH_MODEL", raising=False)
    if raw is None:
        monkeypatch.delenv("CAPTURE_SESSION_SPEECH_CONTENT", raising=False)
    else:
        monkeypatch.setenv("CAPTURE_SESSION_SPEECH_CONTENT", raw)

    speech_main._session()

    assert constructors[0]["content"] == raw


def test_session_worker_rejects_an_unknown_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    constructors: list[dict[str, object]] = []

    class RecordingAdapter:
        def __init__(self, _model_path: Path, **kwargs: object) -> None:
            constructors.append(kwargs)

    monkeypatch.setattr(speech_main, "TeaAsrAdapter", RecordingAdapter)
    monkeypatch.setattr(speech_main, "_import_speech_runtime", lambda: None)
    monkeypatch.setenv("CAPTURE_SESSION_MODEL_PATH", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("CAPTURE_SESSION_SPEECH_CONTENT", "mps")

    with pytest.raises(ValueError, match="content is invalid"):
        speech_main._session()
    assert constructors == []


@pytest.mark.parametrize("installed", [False, True], ids=["pack-only", "with-high-accuracy"])
@pytest.mark.parametrize("content", [None, "cuda", "cpu"])
@pytest.mark.parametrize("model", ["auto", "tea-asr-1.1", "tea-asr-1.1-mini"])
def test_a_content_allows_a_model_exactly_when_the_worker_loads_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str | None,
    model: str,
    installed: bool,
) -> None:
    # The runtime rule and TeaAsrAdapter choose independently. This pins them:
    # allowed means the adapter loads a checkpoint; refused means it raises
    # before that load. prefer_gpu is false so device selection is not the signal.
    model_root = tmp_path / "models"
    model_tree(model_root)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
    request = _request(
        model_root,
        source,
        prefer_gpu=False,
        model=None if model == "auto" else model,
        content=content,
        # The runtime never sends the unit with the cpu content.
        high_accuracy=installed and content != "cpu",
    )

    if not speech_content_allows_model(content, model, high_accuracy_installed=installed):
        with pytest.raises(EngineRuntimeUnavailableError, match="^model not installed$"):
            _run_with_factory(monkeypatch, request, fail_cuda=False)
        return

    _result, calls, _constructors = _run_with_factory(monkeypatch, request, fail_cuda=False)
    assert calls


@pytest.mark.parametrize("available", [False, True])
def test_required_gpu_worker_reports_only_device_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, available: bool
) -> None:
    model_tree(tmp_path)
    source = tmp_path / "fixture.wav"
    source.write_bytes(b"RIFF00000000WAVE")
    request = _request(tmp_path, source, prefer_gpu=False, content="cuda", word_timestamps=True)
    request.payload["options"]["requireSpeechRecognitionGpu"] = True
    fake = FakeModels(monkeypatch, cuda=available)
    with pytest.raises(SpeechGpuUnavailable):
        _run_with_factory(monkeypatch, request, fail_cuda=available, fake=fake)
    assert fake.devices("asr") == (["cuda"] if available else [])


@pytest.mark.parametrize("mode", ["observe", "hide-gpu"])
def test_frozen_worker_ignores_device_check(monkeypatch, mode, tmp_path):
    import os
    import runpy
    import sys

    from capture_runtime.config import worker_child_environment

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")
    monkeypatch.setenv("CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN", "1")
    monkeypatch.setenv("CAPTURE_TEST_SPEECH_DEVICE_CHECK", mode)
    for base in (None, {}):
        child = worker_child_environment(base)
        assert "CAPTURE_TEST_SPEECH_DEVICE_CHECK" not in child
        assert "CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN" not in child
        assert "CUDA_VISIBLE_DEVICES" not in child
    worker = runpy.run_path(speech_main.__file__)
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "2"
    assert worker["TeaAsrAdapter"] is TeaAsrAdapter
    assert not (tmp_path / "speech-device-check.txt").exists()
