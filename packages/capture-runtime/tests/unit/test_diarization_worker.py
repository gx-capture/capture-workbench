from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from typing import Any

import pytest

import capture_runtime.workers.diarization_main as diarization_main
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.diarization.infrastructure.speaker_diarization import (
    DIARIZATION_REQUIRED_FILES,
    SpeakerDiarizationResult,
)
from capture_runtime.diarization.infrastructure.speaker_turns import SpeakerTurn
from capture_runtime.worker_contracts import WorkerRequest, WorkerResponse
from capture_runtime.worker_stage_policy import WORKER_STAGE_PATTERN, sanitize_worker_stage


def _request(tmp_path: Path, operation: Any = "run", **overrides: Any) -> WorkerRequest:
    model = tmp_path / "model"
    for relative in DIARIZATION_REQUIRED_FILES:
        (model / relative).parent.mkdir(parents=True, exist_ok=True)
        (model / relative).write_bytes(b"fixture")
    source = tmp_path / "source.wav"
    source.write_bytes(b"fixture")
    payload: dict[str, Any] = {
        "requirementId": "speaker-diarization",
        "artifactVersion": RUNTIME_VERSION,
        "modelPath": str(model),
        "options": {"preferGpu": False},
    }
    if operation == "run":
        payload |= {
            "sourcePath": str(source),
            "mediaType": "audio/wav",
            "options": {"maxDurationMs": 60_000, "preferGpu": False},
        }
    payload |= overrides
    return WorkerRequest(request_id="diarization-test", operation=operation, payload=payload)


def test_run_returns_both_timelines_with_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[dict[str, Any]] = []

    class Adapter:
        def __init__(self, model_dir: Path, **options: Any) -> None:
            created.append({"model_dir": model_dir, **options})

        def diarize(self, source: Path, *, should_cancel: Any) -> SpeakerDiarizationResult:
            assert source == tmp_path / "source.wav"
            assert should_cancel() is False
            return SpeakerDiarizationResult(
                turns=(SpeakerTurn(0, 900, "SPEAKER_00"), SpeakerTurn(700, 1_500, "SPEAKER_01")),
                exclusive_turns=(SpeakerTurn(0, 700, "SPEAKER_00"),),
                duration_ms=1_500,
                device="cpu",
                model="nvidia-nemotron-3-diarization",
                digest="sha256:" + "0" * 64,
                warning="Diarization GPU fallback: cuda_out_of_memory",
                elapsed_ms=1200,
                stage_ms={"modelLoad": 100, "inference": 600, "postprocessing": 20},
            )

    monkeypatch.setattr(diarization_main, "NemotronDiarizationAdapter", Adapter)
    request = _request(
        tmp_path,
        options={
            "maxDurationMs": 60_000,
            "preferGpu": True,
            "allowCpuFallback": False,
        },
    )

    result = diarization_main.handle(request, Event(), None)

    assert result == {
        "turns": [
            {"startMs": 0, "endMs": 900, "speaker": "SPEAKER_00"},
            {"startMs": 700, "endMs": 1_500, "speaker": "SPEAKER_01"},
        ],
        "exclusiveTurns": [{"startMs": 0, "endMs": 700, "speaker": "SPEAKER_00"}],
        "durationMs": 1_500,
        "provenance": {
            "engine": "speaker-diarization",
            "model": "nvidia-nemotron-3-diarization",
            "digest": "sha256:" + "0" * 64,
            "device": "cpu",
            "elapsedMs": 1200,
            "stageMs": {"modelLoad": 100, "inference": 600, "postprocessing": 20},
        },
        "warnings": ["Diarization GPU fallback: cuda_out_of_memory"],
    }
    assert created[0]["prefer_gpu"] is True
    assert created[0]["allow_cpu_fallback"] is False
    assert created[0]["max_duration_ms"] == 60_000


@pytest.mark.parametrize(
    "overrides",
    [
        {"requirementId": "speech-recognition"},
        {"modelPath": "relative/model"},
        {"sourcePath": "relative/source.wav"},
        {"options": {"preferGpu": False}},
        {"options": {"maxDurationMs": 0, "preferGpu": False}},
        {"options": {"maxDurationMs": 1, "preferGpu": 1}},
        {"options": {"maxDurationMs": 1, "preferGpu": False, "unexpected": 1}},
        {"unexpected": True},
    ],
)
def test_run_rejects_invalid_requests_before_loading_a_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any]
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("adapter must not be created")

    monkeypatch.setattr(diarization_main, "NemotronDiarizationAdapter", refuse)

    with pytest.raises(ValueError, match="Diarization"):
        diarization_main.handle(_request(tmp_path, **overrides), Event(), None)


def test_probe_reports_model_readiness_and_the_device_it_would_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        diarization_main.NemotronDiarizationAdapter, "cuda_available", lambda self: True
    )
    monkeypatch.setattr(
        "capture_runtime.diarization.infrastructure.speaker_diarization.importlib.util.find_spec",
        lambda _name: object(),
    )
    request = _request(tmp_path, "probe", options={"preferGpu": True})

    ready = diarization_main.handle(request, Event(), None)
    (tmp_path / "model" / "config.json").unlink()
    missing = diarization_main.handle(request, Event(), None)

    assert (ready["ready"], ready["device"]) == (True, "cuda")
    assert (missing["ready"], missing["codeReady"], missing["assetsReady"]) == (False, True, False)


def test_unknown_operation_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unsupported"):
        diarization_main.handle(_request(tmp_path, "preflight"), Event(), None)


def test_worker_process_answers_a_probe_over_the_json_lines_protocol(tmp_path: Path) -> None:
    request = _request(tmp_path, "probe")

    completed = subprocess.run(
        [sys.executable, "-m", "capture_runtime.workers.diarization_main"],
        input=(json.dumps(request.to_dict()) + "\n").encode(),
        capture_output=True,
        shell=False,
        check=False,
    )

    response = WorkerResponse.from_dict(json.loads(completed.stdout.decode("utf-8")))
    assert completed.returncode == 0
    assert response.ok and response.result is not None
    assert response.result["assetsReady"] is True
    assert response.result["ready"] is response.result["codeReady"]
    stages = WORKER_STAGE_PATTERN.findall(completed.stderr.decode("utf-8"))
    assert stages[0] == "worker-entry-start"
    assert all(sanitize_worker_stage(stage) == stage for stage in stages)


def test_worker_environment_is_offline_and_survives_a_missing_user_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "USERNAME"):
        monkeypatch.delenv(name, raising=False)

    diarization_main._prepare_environment()

    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert getpass.getuser()


def test_worker_imports_native_runtime_with_sanitized_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    imported: list[str] = []
    stages: list[str] = []
    monkeypatch.setattr(diarization_main, "_prepare_environment", lambda: None)
    monkeypatch.setattr(diarization_main.importlib, "import_module", imported.append)
    monkeypatch.setattr(diarization_main, "_report_stage", stages.append)

    diarization_main._import_diarization_runtime()

    assert imported == ["av", "torch", "transformers", "librosa"]
    assert stages[-2:] == [
        "python-import-transformers-start",
        "python-import-transformers-complete",
    ]
    assert all(sanitize_worker_stage(stage) == stage for stage in stages)


def test_code_probe_before_any_model_exists_reports_only_the_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(diarization_main.importlib.util, "find_spec", lambda _name: object())
    request = WorkerRequest(
        request_id="diarization-code-probe",
        operation="probe",
        payload={
            "requirementId": "speaker-diarization",
            "artifactVersion": RUNTIME_VERSION,
            "modelPath": None,
        },
    )

    result = diarization_main.handle(request, Event(), None)

    assert (result["ready"], result["codeReady"], result["assetsReady"]) == (True, True, False)
    assert result["device"] is None
