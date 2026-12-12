from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest

from capture_runtime._worker_payloads import WorkerRunResult, WorkerSegment, WorkerWord
from capture_runtime.capture.infrastructure.capture_extraction import (
    CaptureExtractionOutcome,
    RecordingWorkerFailure,
    StandaloneRuntimeCaptureExtractor,
)
from capture_runtime.clock import SystemClock
from capture_runtime.config import ExtractionRuntimeConfig
from capture_runtime.constants import RUNTIME_VERSION
from capture_runtime.contracts import (
    CaptureDocument,
    CaptureSource,
    CaptureSpeaker,
    RawCapture,
    RecognitionIssue,
    RecognitionIssueCode,
    TimeLocator,
)
from capture_runtime.diarization.infrastructure.speaker_turns import SpeakerTurn
from capture_runtime.diarization.infrastructure.speaker_worker_result import (
    WorkerDiarizationResult,
)
from capture_runtime.processing_error import SpeechGpuUnavailable
from capture_runtime.provisioning.infrastructure.engine_catalog import EngineCatalogError
from capture_runtime.provisioning.infrastructure.engine_installation import (
    EngineResolutionTimeoutError,
    ExtractionRuntimeUnavailableError,
)
from capture_runtime.structuring.infrastructure.structuring_provider import (
    FakeCaptureStructuringProvider,
)
from capture_runtime.worker_client import InstalledEngine
from capture_runtime.worker_process import WorkerExecutionError

AUDIO = b"RIFF\x00\x00\x00\x00WAVEpayload"


def _report(kwargs: dict[str, Any]) -> None:
    if kwargs.get("on_permille") is not None:
        kwargs["on_permille"](500)
        kwargs["on_permille"](1000)


class _WorkerClient:
    def __init__(self, *, silent: bool = False, hit_limit: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sources: list[Path] = []
        # A recording without speech: no words, and no speaker turns.
        self.silent = silent
        self.hit_limit = hit_limit

    async def run(self, engine: InstalledEngine, **kwargs: Any) -> WorkerRunResult:
        self.calls.append((engine.requirement_id, kwargs["options"]))
        words = (
            WorkerWord(0, 400, " Good"),
            WorkerWord(400, 900, " morning"),
            WorkerWord(1_100, 1_500, " Hello"),
            WorkerWord(1_500, 1_900, " there"),
        )
        with_words = kwargs["options"].get("wordTimestamps") is True
        _report(kwargs)
        return WorkerRunResult(
            segments=()
            if self.silent
            else (
                WorkerSegment(
                    0,
                    "Good morning Hello there",
                    start_ms=0,
                    end_ms=1_900,
                    words=words if with_words else (),
                ),
            ),
            engine="speech-recognition",
            model="tea-asr-1.1",
            digest=f"sha256:{'2' * 64}",
            device="cuda",
            warnings=("Speech recognition generation limit reached in 1 chunk(s).",)
            if self.hit_limit
            else (),
            elapsed_ms=1500,
            stage_ms={"modelLoad": 200, "transcription": 800, "alignerLoad": 100, "alignment": 300},
            recognition_issues=(
                RecognitionIssue(
                    code=RecognitionIssueCode.GENERATION_LIMIT_REACHED,
                    locator=TimeLocator(start_ms=0, end_ms=2_000),
                ),
            )
            if self.hit_limit
            else (),
        )

    async def diarize(self, engine: InstalledEngine, **kwargs: Any) -> WorkerDiarizationResult:
        self.calls.append((engine.requirement_id, kwargs["options"]))
        self.sources.append(kwargs["source_path"])
        _report(kwargs)
        assert kwargs["source_path"].read_bytes() == AUDIO
        turns = (
            ()
            if self.silent
            else (SpeakerTurn(0, 1_000, "SPEAKER_00"), SpeakerTurn(1_000, 2_000, "SPEAKER_01"))
        )
        return WorkerDiarizationResult(
            turns=turns,
            exclusive_turns=turns,
            duration_ms=2_000,
            engine="speaker-diarization",
            model="nvidia-nemotron-3-diarization",
            digest=f"sha256:{'3' * 64}",
            device="cpu",
            warnings=("Diarization GPU fallback: cuda_out_of_memory",),
            elapsed_ms=2400,
            stage_ms={"modelLoad": 300, "inference": 900, "postprocessing": 50},
        )


def _extract(
    tmp_path: Path,
    *,
    installed: set[str],
    identify_speakers: bool,
    require_gpu: bool = False,
    prefer_gpu: bool = True,
    in_catalog: bool = True,
    staged_progress: Any = None,
    speech_recognition_model: str = "auto",
    content_id: str | None = None,
    speech_recognition_variant: str = "auto",
    outcomes: list[CaptureExtractionOutcome] | None = None,
    diarization_times_out: bool = False,
    silent: bool = False,
    expected_terms: list[str] | None = None,
    hit_limit: bool = False,
) -> tuple[RawCapture, _WorkerClient]:
    worker_client = _WorkerClient(silent=silent, hit_limit=hit_limit)

    class EngineManager:
        async def resolve_active_engine(self, requirement_id: str) -> InstalledEngine | None:
            if requirement_id == "speaker-diarization" and not in_catalog:
                raise EngineCatalogError("unknown requirement")
            if requirement_id == "speaker-diarization" and diarization_times_out:
                raise EngineResolutionTimeoutError("active engine resolution timed out")
            if requirement_id not in installed:
                return None
            return InstalledEngine(
                requirement_id=requirement_id,
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / f"{requirement_id}.exe",
                model_dir=tmp_path / "models",
                content_id=content_id if requirement_id == "speech-recognition" else None,
            )

        def choose_content(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("speech launch must not detect a content")

        def installed_content(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("speech launch must not re-read the catalog")

    manager = EngineManager()
    manager.worker_client = worker_client  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        ExtractionRuntimeConfig(
            temp_dir=tmp_path / "temp",
            max_pdf_pages=10,
            max_image_pixels=100_000,
            ocr_render_scale=2,
            max_audio_duration_ms=60_000,
            speech_prefer_gpu=prefer_gpu,
            speech_recognition_model=speech_recognition_model,
            speech_recognition_variant=speech_recognition_variant,
        ),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    source = CaptureSource(
        sha256=hashlib.sha256(AUDIO).hexdigest(),
        file_name="source.wav",
        media_type="audio/wav",
        bytes=len(AUDIO),
    )
    outcome = asyncio.run(
        extractor.extract(
            AUDIO,
            source,
            asyncio.Event(),
            identify_speakers=identify_speakers,
            require_speech_recognition_gpu=require_gpu,
            staged_progress=staged_progress,
            expected_terms=expected_terms,
        )
    )
    if outcomes is not None:
        outcomes.append(outcome)
    return outcome.raw, worker_client


def test_identified_speakers_split_the_transcript_and_get_a_listening_sample(
    tmp_path: Path,
) -> None:
    raw, worker_client = _extract(
        tmp_path, installed={"speech-recognition", "speaker-diarization"}, identify_speakers=True
    )

    assert [
        (item.segment_id, item.locator.start_ms, item.locator.end_ms, item.text, item.speaker)  # type: ignore[union-attr]
        for item in raw.segments
    ] == [
        ("segment-1", 0, 900, "Good morning", "SPEAKER_00"),
        ("segment-2", 1_100, 1_900, "Hello there", "SPEAKER_01"),
    ]
    assert raw.speakers == [
        CaptureSpeaker(speaker_id="SPEAKER_00", sample=TimeLocator(start_ms=0, end_ms=900)),
        CaptureSpeaker(speaker_id="SPEAKER_01", sample=TimeLocator(start_ms=1_100, end_ms=1_900)),
    ]
    assert raw.source_text == "Good morning\nHello there"
    assert raw.diarization_engine is not None
    assert raw.diarization_engine.engine == "speaker-diarization"
    assert raw.extraction_engine.engine == "speech-recognition"
    assert raw.extraction_engine.elapsed_ms == 1500
    assert raw.extraction_engine.stage_ms == {
        "modelLoad": 200,
        "transcription": 800,
        "alignerLoad": 100,
        "alignment": 300,
    }
    assert raw.diarization_engine.elapsed_ms == 2400
    assert raw.diarization_engine.stage_ms == {
        "modelLoad": 300,
        "inference": 900,
        "postprocessing": 50,
    }
    payload = asyncio.run(
        FakeCaptureStructuringProvider(SystemClock()).structure(
            raw, target_language=None, cancel_event=asyncio.Event()
        )
    )
    document = CaptureDocument.model_validate(payload)
    assert document.extraction_engine == raw.extraction_engine
    assert document.diarization_engine == raw.diarization_engine
    assert document.structuring_engine.elapsed_ms is None
    assert document.structuring_engine.stage_ms is None
    assert CaptureDocument.model_validate_json(document.model_dump_json(by_alias=True)) == document
    assert raw.warnings == ["Diarization GPU fallback: cuda_out_of_memory"]
    assert [name for name, _ in worker_client.calls] == [
        "speech-recognition",
        "speaker-diarization",
    ]
    assert worker_client.calls[0][1]["wordTimestamps"] is True
    assert not any(path.exists() for path in worker_client.sources)


def test_diarized_capture_records_only_the_speech_expected_term_count(tmp_path: Path) -> None:
    terms = ["霧禾環", "澄梧塔"]
    raw, worker_client = _extract(
        tmp_path,
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        expected_terms=terms,
    )
    assert worker_client.calls[0][1]["expectedTerms"] == terms
    assert "expectedTerms" not in worker_client.calls[1][1]
    wire = raw.model_dump(mode="json", by_alias=True)
    assert wire["extractionEngine"]["expectedTermCount"] == 2
    assert "expectedTermCount" not in wire["diarizationEngine"]
    assert all(term not in raw.model_dump_json(by_alias=True) for term in terms)


def test_diarized_raw_capture_and_document_preserve_the_recognition_chunk(tmp_path: Path) -> None:
    raw, _ = _extract(
        tmp_path,
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        hit_limit=True,
    )
    payload = asyncio.run(
        FakeCaptureStructuringProvider(SystemClock()).structure(
            raw, target_language=None, cancel_event=asyncio.Event()
        )
    )

    assert raw.recognition_issues == [
        RecognitionIssue(
            code=RecognitionIssueCode.GENERATION_LIMIT_REACHED,
            locator=TimeLocator(start_ms=0, end_ms=2_000),
        ),
    ]
    assert CaptureDocument.model_validate(payload).recognition_issues == raw.recognition_issues
    assert raw.warnings == [
        "Speech recognition generation limit reached in 1 chunk(s).",
        "Diarization GPU fallback: cuda_out_of_memory",
    ]


def test_a_recording_without_speech_has_no_segments_and_no_speakers(tmp_path: Path) -> None:
    raw, worker_client = _extract(
        tmp_path,
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        silent=True,
    )

    assert raw.segments == []
    assert raw.source_text == ""
    assert raw.speakers == []
    assert raw.recognition_issues == []
    assert raw.diarization_engine is not None
    assert raw.diarization_engine.engine == "speaker-diarization"
    assert [name for name, _ in worker_client.calls] == [
        "speech-recognition",
        "speaker-diarization",
    ]


def test_the_speaker_worker_measurement_is_the_recording_length(tmp_path: Path) -> None:
    outcomes: list[CaptureExtractionOutcome] = []
    _extract(
        tmp_path / "speakers",
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        outcomes=outcomes,
    )
    _extract(
        tmp_path / "transcript",
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=False,
        outcomes=outcomes,
    )

    # Only the speaker worker decodes the whole recording and measures it.
    assert [outcome.duration_ms for outcome in outcomes] == [2_000, None]


def test_without_the_request_the_transcript_has_no_speakers(tmp_path: Path) -> None:
    raw, worker_client = _extract(
        tmp_path, installed={"speech-recognition", "speaker-diarization"}, identify_speakers=False
    )

    assert [(item.text, item.speaker) for item in raw.segments] == [
        ("Good morning Hello there", None)
    ]
    assert raw.speakers == []
    assert raw.diarization_engine is None
    assert worker_client.calls == [
        (
            "speech-recognition",
            {"maxDurationMs": 60_000, "preferGpu": True, "allowCpuFallback": True},
        )
    ]


@pytest.mark.parametrize(
    ("content_id", "variant", "sent"),
    [("cpu", "cuda", "cpu"), ("cuda", "cpu", "cuda"), (None, "cuda", None)],
)
def test_one_shot_capture_sends_the_installed_content_and_not_the_variant(
    tmp_path: Path, content_id: str | None, variant: str, sent: str | None
) -> None:
    _raw, worker_client = _extract(
        tmp_path,
        installed={"speech-recognition"},
        identify_speakers=False,
        content_id=content_id,
        speech_recognition_variant=variant,
    )

    options = worker_client.calls[0][1]
    if sent is None:
        assert "content" not in options
    else:
        assert options["content"] == sent
    assert "model" not in options


def test_a_chosen_speech_model_is_sent_to_the_worker(tmp_path: Path) -> None:
    _raw, worker_client = _extract(
        tmp_path,
        installed={"speech-recognition"},
        identify_speakers=False,
        speech_recognition_model="tea-asr-1.1-mini",
    )

    assert worker_client.calls == [
        (
            "speech-recognition",
            {
                "maxDurationMs": 60_000,
                "preferGpu": True,
                "allowCpuFallback": True,
                "model": "tea-asr-1.1-mini",
            },
        )
    ]


@pytest.mark.parametrize("in_catalog", [True, False])
def test_requesting_speakers_without_the_unit_installed_fails_and_names_it(
    tmp_path: Path, in_catalog: bool
) -> None:
    with pytest.raises(ExtractionRuntimeUnavailableError, match="speaker-diarization"):
        _extract(
            tmp_path,
            installed={"speech-recognition"},
            identify_speakers=True,
            in_catalog=in_catalog,
        )


def test_progress_covers_transcription_then_speaker_identification(tmp_path: Path) -> None:
    reported: list[tuple[str, int]] = []

    _extract(
        tmp_path,
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        staged_progress=lambda stage, permille: reported.append((stage, permille)),
    )

    assert reported == [
        ("transcribing", 225),
        ("transcribing", 450),
        ("identifying-speakers", 725),
        ("identifying-speakers", 1000),
    ]


def test_only_recognition_requires_gpu_for_speakers(tmp_path: Path) -> None:
    _, client = _extract(
        tmp_path,
        installed={"speech-recognition", "speaker-diarization"},
        identify_speakers=True,
        require_gpu=True,
        prefer_gpu=False,
        content_id="cuda",
    )
    (_, recognition), (_, diarization) = client.calls
    assert recognition["requireSpeechRecognitionGpu"] is True
    assert recognition["preferGpu"] is True and recognition["allowCpuFallback"] is False
    assert "requireSpeechRecognitionGpu" not in diarization
    assert diarization["preferGpu"] is False and diarization["allowCpuFallback"] is True


@pytest.mark.parametrize("case", ["cpu", "unavailable", "generic"])
def test_strict_recording_failure_uses_only_the_worker_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def fail(*args: Any, **kwargs: Any) -> None:
        assert case != "cpu", "CPU content must be rejected before launch"
        code = SpeechGpuUnavailable.CODE if case == "unavailable" else "worker_failed"
        raise WorkerExecutionError("speech_recognition_gpu_unavailable", code=code)

    monkeypatch.setattr(_WorkerClient, "run", fail)
    expected = RecordingWorkerFailure if case == "generic" else SpeechGpuUnavailable
    with pytest.raises(expected) as raised:
        _extract(
            tmp_path,
            installed={"speech-recognition", "speaker-diarization"},
            identify_speakers=True,
            require_gpu=True,
            content_id="cpu" if case == "cpu" else "cuda",
        )
    assert raised.value.code == (
        "speech_recognition_worker_failed" if case == "generic" else SpeechGpuUnavailable.CODE
    )
