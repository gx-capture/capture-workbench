"""Separately packaged TEA-ASR worker."""

# Imports are deliberately staged below so the packaged worker can report the
# exact failing import boundary before loading heavyweight model dependencies.
# ruff: noqa: E402, I001

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any

# Both the session and one-shot entry points run here after child sanitization.
_device_check = os.environ.get("CAPTURE_TEST_SPEECH_DEVICE_CHECK")
if _device_check == "hide-gpu":
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"


def _device_count() -> int:
    return int(importlib.import_module("torch").cuda.device_count())


def _sample_device(event: str) -> None:
    if _device_check in {"observe", "hide-gpu"}:
        with (Path(os.environ["TEMP"]) / "speech-device-check.txt").open(
            "a", encoding="ascii"
        ) as stream:
            stream.write(event + "\n")


from capture_runtime.constants import RECORDING_MAX_SOURCE_BYTES

from capture_runtime.worker_stage_policy import (
    sanitize_worker_stage,
    speech_import_os_failure_stage,
    speech_import_stage,
)

if TYPE_CHECKING:
    from capture_runtime.worker_contracts import WorkerRequest as WorkerRequestModel

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

STAGE_PREFIX = "capture-worker-stage:"
_WORKER_STAGES: list[str] = []


def _report_stage(stage: str) -> None:
    safe_stage = sanitize_worker_stage(stage)
    if safe_stage is None:
        return
    if safe_stage.endswith("gpu-fallback"):
        _sample_device("fallback")
    _WORKER_STAGES.append(safe_stage)
    del _WORKER_STAGES[:-16]
    sys.stderr.write(f"{STAGE_PREFIX}{safe_stage}\n")
    sys.stderr.flush()


def _last_worker_stage() -> str:
    return _WORKER_STAGES[-1] if _WORKER_STAGES else ""


def _heartbeat_stage() -> str:
    """What a session heartbeat tells the host: the model is loading, or speech is transcribed."""

    last = _last_worker_stage()
    return "loading-model" if "model-load" in last and last.endswith("-start") else "transcribing"


def _report_import_os_failure(module: str, error: OSError) -> None:
    _report_stage(speech_import_os_failure_stage(module, error))


_report_stage("worker-entry-start")


def _import_capture_runtime() -> tuple[Any, Any, Any, Any]:
    _report_stage("python-import-engine-adapters-start")
    try:
        from capture_runtime.speech.infrastructure.speech_recognition import TeaAsrAdapter
    except ModuleNotFoundError:
        _report_stage("python-import-engine-adapters-module-missing")
        raise
    except ImportError:
        _report_stage("python-import-engine-adapters-dependency-failed")
        raise
    except OSError as error:
        _report_import_os_failure("engine-adapters", error)
        raise
    except BaseException:
        _report_stage("python-import-engine-adapters-failed")
        raise
    _report_stage("python-import-engine-adapters-complete")

    _report_stage("python-import-worker-contracts-start")
    try:
        from capture_runtime.worker_contracts import WorkerRequest
    except ModuleNotFoundError:
        _report_stage("python-import-worker-contracts-module-missing")
        raise
    except ImportError:
        _report_stage("python-import-worker-contracts-dependency-failed")
        raise
    except OSError as error:
        _report_import_os_failure("worker-contracts", error)
        raise
    except BaseException:
        _report_stage("python-import-worker-contracts-failed")
        raise
    _report_stage("python-import-worker-contracts-complete")

    _report_stage("python-import-worker-server-start")
    try:
        from capture_runtime.workers.server import permille_reporter, serve
    except ModuleNotFoundError:
        _report_stage("python-import-worker-server-module-missing")
        raise
    except ImportError:
        _report_stage("python-import-worker-server-dependency-failed")
        raise
    except OSError as error:
        _report_import_os_failure("worker-server", error)
        raise
    except BaseException:
        _report_stage("python-import-worker-server-failed")
        raise
    _report_stage("python-import-worker-server-complete")
    return TeaAsrAdapter, WorkerRequest, serve, permille_reporter


TeaAsrAdapter, WorkerRequest, serve, permille_reporter = _import_capture_runtime()
_report_stage("python-import-capture-runtime-complete")


_SPEECH_CONTENTS = frozenset({"cuda", "cpu"})


# Instrument only test workers. Count attempts at the adapter boundary, including
# cached models, so a failed CPU retry cannot disappear from the evidence.
if _device_check in {"observe", "hide-gpu"}:

    from capture_runtime.speech.infrastructure.speech_recognition import (
        TeaAsrAdapter as _SpeechAdapter,
    )

    class _ObservedAdapter(_SpeechAdapter):
        def _recognition_device(self) -> str:
            _sample_device(f"selection={_device_count()}")
            return super()._recognition_device()

        def _attempt(self, audio: Any, device: str, *args: Any, **kwargs: Any) -> Any:
            _sample_device(f"attempt={device}")
            return super()._attempt(audio, device, *args, **kwargs)

    TeaAsrAdapter = _ObservedAdapter


def _content_option(options: dict[str, Any]) -> str | None:
    """The installed content, when the runtime sent one.

    Omitting the key is a legacy single content and keeps today's CUDA rules.
    An unknown id is not CUDA: a truncated install must not be reinterpreted.
    """

    if "content" not in options:
        return None
    content = options["content"]
    if not isinstance(content, str) or content not in _SPEECH_CONTENTS:
        raise ValueError("Speech recognition content is invalid")
    return content


def _session_content() -> str | None:
    raw = os.environ.get("CAPTURE_SESSION_SPEECH_CONTENT")
    if raw is None:
        return None
    if raw not in _SPEECH_CONTENTS:
        raise ValueError("Speech recognition content is invalid")
    return raw


def _import_speech_runtime() -> None:
    for module in ("torch", "transformers", "librosa", "numpy", "av"):
        _report_stage(speech_import_stage(module, "start"))
        importlib.import_module(module)
        _report_stage(speech_import_stage(module, "complete"))


def _payload(request: WorkerRequestModel, expected: set[str]) -> dict[str, Any]:
    if set(request.payload) != expected:
        raise ValueError("Speech recognition worker payload fields are invalid")
    return request.payload


def _probe(request: WorkerRequestModel) -> dict[str, Any]:
    if _device_check == "observe":
        # A CPU pack rejects strict captures before launching a recognition job.
        _sample_device(f"probe={_device_count()}")
    base_fields = {"requirementId", "artifactVersion", "modelPath"}
    payload_fields = frozenset(request.payload)
    if payload_fields not in {frozenset(base_fields), frozenset(base_fields | {"options"})}:
        raise ValueError("Speech recognition worker payload fields are invalid")
    payload = request.payload
    if payload["requirementId"] != "speech-recognition":
        raise ValueError("Speech recognition requirementId is invalid")
    options = payload.get("options", {})
    if not isinstance(options, dict) or set(options) - {"preferGpu", "content"}:
        raise ValueError("Speech recognition probe options are invalid")
    prefer_gpu = options.get("preferGpu", True)
    if not isinstance(prefer_gpu, bool):
        raise ValueError("Speech recognition probe preferGpu is invalid")
    content = _content_option(options)
    model_value = payload["modelPath"]
    if model_value is None:
        import importlib.util

        ready = all(
            importlib.util.find_spec(item) is not None
            for item in ("torch", "transformers", "librosa", "numpy", "av")
        )
        return {
            "ready": ready,
            "codeReady": ready,
            "assetsReady": False,
            "detail": (
                "Speech recognition worker code is ready."
                if ready
                else "Speech recognition worker dependencies are unavailable."
            ),
            "device": None,
        }
    if not isinstance(model_value, str):
        raise ValueError("Speech recognition modelPath is invalid")
    model_path = Path(model_value)
    if not model_path.is_absolute() or not model_path.is_dir():
        raise ValueError("Speech recognition modelPath must be an existing absolute directory")
    adapter = TeaAsrAdapter(
        model_path,
        primary_model="primary",
        fallback_model="fallback",
        primary_provenance_model="tea-asr-1.1",
        fallback_provenance_model="tea-asr-1.1-mini",
        prefer_gpu=prefer_gpu,
        content=content,
        max_duration_ms=8 * 60 * 60 * 1000,
        stage_reporter=_report_stage,
    )
    probe = adapter.probe()
    if content == "cpu":
        device = "cpu"
    else:
        device = "cuda" if prefer_gpu and adapter.cuda_available() else "cpu"
    return {
        "ready": probe.ready,
        "codeReady": probe.code_ready,
        "assetsReady": probe.assets_ready,
        "detail": probe.detail,
        "device": device,
    }


def _run_expected_terms(value: object, language: str | None) -> list[str] | None:
    from pydantic import ValidationError

    from capture_runtime.contracts import EXPECTED_TERMS_ADAPTER

    try:
        terms = EXPECTED_TERMS_ADAPTER.validate_python(value)
    except ValidationError:
        raise ValueError("Speech recognition expected terms are invalid.") from None
    if terms is not None and language not in (None, "zh"):
        raise ValueError("Speech recognition expected terms require Chinese.")
    return terms


def _run(request: WorkerRequestModel, cancellation: Event, progress: Any = None) -> dict[str, Any]:
    payload = _payload(
        request,
        {
            "requirementId",
            "artifactVersion",
            "modelPath",
            "sourcePath",
            "mediaType",
            "options",
        },
    )
    if payload["requirementId"] != "speech-recognition":
        raise ValueError("Speech recognition requirementId is invalid")
    source_value = payload["sourcePath"]
    model_value = payload["modelPath"]
    options = payload["options"]
    if not isinstance(source_value, str) or not isinstance(model_value, str):
        raise ValueError("Speech recognition source/model path is invalid")
    source = Path(source_value)
    model_path = Path(model_value)
    if (
        not source.is_absolute()
        or not source.is_file()
        or not 0 < source.stat().st_size <= RECORDING_MAX_SOURCE_BYTES
        or not model_path.is_absolute()
        or not model_path.is_dir()
        or not isinstance(options, dict)
    ):
        raise ValueError("Speech recognition run paths/options are invalid")
    max_duration_ms = options.get("maxDurationMs")
    prefer_gpu = options.get("preferGpu")
    require_gpu = options.get("requireSpeechRecognitionGpu", False)
    allow_cpu_fallback = options.get("allowCpuFallback", True)
    word_timestamps = options.get("wordTimestamps", False)
    language = options.get("language")
    # Without "model" TEA-ASR-1.1 runs on either device. Without "content" the
    # installed unit is the legacy pack, which follows the same rule.
    model = options.get("model")
    content = _content_option(options)
    from capture_runtime.contracts import SPOKEN_LANGUAGES

    language_valid = "language" not in options or (
        isinstance(language, str) and language in SPOKEN_LANGUAGES
    )
    model_valid = "model" not in options or (
        isinstance(model, str) and model in ("tea-asr-1.1", "tea-asr-1.1-mini")
    )
    if (
        set(options)
        - {
            "maxDurationMs",
            "preferGpu",
            "allowCpuFallback",
            "requireSpeechRecognitionGpu",
            "wordTimestamps",
            "language",
            "expectedTerms",
            "model",
            "content",
        }
        or not isinstance(max_duration_ms, int)
        or isinstance(max_duration_ms, bool)
        or max_duration_ms <= 0
        or not isinstance(prefer_gpu, bool)
        or not isinstance(require_gpu, bool)
        or not isinstance(allow_cpu_fallback, bool)
        or not isinstance(word_timestamps, bool)
        or not language_valid
        or not model_valid
    ):
        raise ValueError("Speech recognition run options are invalid")
    expected_terms = _run_expected_terms(options.get("expectedTerms"), language)
    adapter = TeaAsrAdapter(
        model_path,
        primary_model="primary",
        fallback_model="fallback",
        primary_provenance_model="tea-asr-1.1",
        fallback_provenance_model="tea-asr-1.1-mini",
        model=model,
        content=content,
        prefer_gpu=prefer_gpu,
        max_duration_ms=max_duration_ms,
        require_gpu=require_gpu,
        allow_cpu_fallback=allow_cpu_fallback,
        word_timestamps=word_timestamps,
        stage_reporter=_report_stage,
        progress_reporter=None if progress is None else permille_reporter(progress),
    )
    _import_speech_runtime()
    result = adapter.transcribe(
        source, should_cancel=cancellation.is_set, language=language, expected_terms=expected_terms
    )

    def words(item: Any) -> dict[str, Any]:
        if not word_timestamps:
            return {}
        return {
            "words": [
                {"startMs": word.start_ms, "endMs": word.end_ms, "text": word.text}
                for word in item.words
            ]
        }

    return {
        "segments": [
            {
                "order": index,
                "text": item.text,
                "page": None,
                "startMs": item.start_ms,
                "endMs": item.end_ms,
                **words(item),
            }
            for index, item in enumerate(result.segments)
        ],
        "provenance": {
            "engine": "speech-recognition",
            "model": result.model,
            "digest": result.digest,
            "device": result.device,
            "elapsedMs": result.elapsed_ms,
            "stageMs": result.stage_ms,
        },
        "warnings": [result.warning] if result.warning else [],
        "recognitionIssues": [
            issue.model_dump(mode="json", by_alias=True) for issue in result.recognition_issues
        ],
    }


def handle(
    request: WorkerRequestModel,
    cancellation: Event,
    progress: Any,
) -> dict[str, Any]:
    if request.operation == "probe":
        return _probe(request)
    if request.operation == "run":
        return _run(request, cancellation, progress)
    raise ValueError("unsupported Speech recognition operation")


def prepare(request: WorkerRequestModel) -> None:
    if request.operation == "run":
        _import_speech_runtime()


def _session() -> None:
    from capture_runtime.speech.infrastructure.progressive_audio import ProgressiveAudioSession
    from capture_runtime.speech.infrastructure.progressive_speech import (
        ProgressiveSpeechWorkerBackend,
        SpeechRecognitionWindowTranscriber,
    )
    from capture_runtime.workers.speech_session_server import serve_session

    model_path = Path(os.environ.get("CAPTURE_SESSION_MODEL_PATH", ""))
    temp_dir = Path(os.environ.get("CAPTURE_SESSION_TEMP_DIR", ""))
    if not model_path.is_absolute() or not model_path.is_dir() or not temp_dir.is_absolute():
        raise ValueError("Speech recognition session paths are invalid")
    # One adapter for the worker's life: a warm worker serves several captures
    # with its models loaded.
    adapter = TeaAsrAdapter(
        model_path,
        primary_model="primary",
        fallback_model="fallback",
        primary_provenance_model="tea-asr-1.1",
        fallback_provenance_model="tea-asr-1.1-mini",
        model=os.environ.get("CAPTURE_SESSION_SPEECH_MODEL") or None,
        content=_session_content(),
        require_gpu=os.environ.get("CAPTURE_SESSION_REQUIRE_SPEECH_RECOGNITION_GPU") == "1",
        prefer_gpu=os.environ.get("CAPTURE_SESSION_PREFER_GPU", "1") == "1",
        allow_cpu_fallback=os.environ.get("CAPTURE_SESSION_ALLOW_CPU_FALLBACK", "1") == "1",
        max_duration_ms=8 * 60 * 60 * 1000,
        stage_reporter=_report_stage,
    )
    _import_speech_runtime()

    def new_session(metadata: dict[str, Any]) -> ProgressiveAudioSession:
        return ProgressiveAudioSession(
            transcriber=SpeechRecognitionWindowTranscriber(
                adapter,
                temp_dir=temp_dir,
                language=metadata.get("spokenLanguage"),
                expected_terms=metadata.get("expectedTerms"),
            ),
        )

    serve_session(
        ProgressiveSpeechWorkerBackend(new_session),
        failure_context=_last_worker_stage,
        stage=_heartbeat_stage,
    )


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "session":
        _session()
    else:
        serve(handle, prepare=prepare)
