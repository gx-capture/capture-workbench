"""Keep the shared wire samples equal to what the runtime models serialize.

The client SDKs decode `tests/fixtures/speaker-wire-samples.json` in their own
tests, so a field the runtime adds must be accepted by every SDK.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from capture_runtime.contracts import (
    CaptureBlock,
    CaptureDocument,
    CaptureEngine,
    CaptureEvent,
    CaptureEventType,
    CaptureOperation,
    CaptureSource,
    CaptureSourceKind,
    CaptureSpeaker,
    CaptureStatus,
    RawCapture,
    RawCaptureSegment,
    RecognitionIssue,
    RecognitionIssueCode,
    RuntimeInstallation,
    RuntimeInstallationStatus,
    RuntimeRequirement,
    RuntimeRequirements,
    RuntimeRequirementStatus,
    TimeLocator,
    project_source_text,
)
from capture_runtime.structuring.infrastructure.contracts import StructuringValidationError
from capture_runtime.structuring.infrastructure.structuring import (
    structure_capture,
    validate_structuring_candidate,
)

SAMPLES = Path(__file__).parents[1] / "fixtures" / "speaker-wire-samples.json"
CREATED = datetime(2026, 10, 13, 8, 0, tzinfo=UTC)


def _engine(
    name: str, model: str, digit: str, device: str, *, expected_term_count: int | None = None
) -> CaptureEngine:
    return CaptureEngine(
        engine=name,
        model=model,
        digest=f"sha256:{digit * 64}",
        device=device,
        expected_term_count=expected_term_count,
    )


def _raw(*, speakers: bool) -> RawCapture:
    labels = ("SPEAKER_00", None) if speakers else (None, None)
    segments = [
        RawCaptureSegment(
            segment_id=f"segment-{index + 1}",
            order=index,
            locator=TimeLocator(start_ms=index * 1_000, end_ms=(index + 1) * 1_000),
            text=text,
            speaker=labels[index],
            speaker_overlap=speakers and index == 1,
        )
        for index, text in enumerate(("Good morning", "Hello there"))
    ]
    return RawCapture(
        source=CaptureSource(
            sha256="a" * 64, file_name="meeting.wav", media_type="audio/wav", bytes=32_000
        ),
        segments=segments,
        source_text=project_source_text(segments),
        extraction_engine=_engine(
            "speech-recognition",
            "tea-asr-1.1",
            "b",
            "cuda",
            expected_term_count=2 if speakers else None,
        ),
        diarization_engine=(
            _engine("speaker-diarization", "nvidia-nemotron-3-diarization", "c", "cpu")
            if speakers
            else None
        ),
        speakers=(
            [
                CaptureSpeaker(
                    speaker_id="SPEAKER_00", sample=TimeLocator(start_ms=0, end_ms=1_000)
                ),
                CaptureSpeaker(speaker_id="SPEAKER_01", display_name="王小明"),
            ]
            if speakers
            else []
        ),
        suggested_requirement_ids=[] if speakers else ["vertical-japanese-reader"],
        warnings=["Speech recognition generation limit reached in 2 chunk(s)."] if speakers else [],
        recognition_issues=[
            RecognitionIssue(
                code=RecognitionIssueCode.GENERATION_LIMIT_REACHED,
                locator=TimeLocator(start_ms=0, end_ms=2_000),
            ),
            RecognitionIssue(code=RecognitionIssueCode.REPETITION_STOPPED, locator=None),
        ]
        if speakers
        else [],
        created_at=CREATED,
    )


def wire_samples() -> dict[str, Any]:
    raw = _raw(speakers=True)
    blocks = [
        CaptureBlock(
            block_id=f"block-{segment.order + 1}",
            order=segment.order,
            type="transcript",
            source_segment_id=segment.segment_id,
            locator=segment.locator,
            source_text=segment.text,
            target_text=segment.text,
        )
        for segment in raw.segments
    ]
    document = CaptureDocument(
        source=raw.source,
        raw_segments=raw.segments,
        blocks=blocks,
        source_text=raw.source_text,
        target_text="\n".join(block.target_text for block in blocks),
        extraction_engine=raw.extraction_engine,
        diarization_engine=raw.diarization_engine,
        speakers=raw.speakers,
        suggested_requirement_ids=raw.suggested_requirement_ids,
        structuring_engine=_engine("host", "deterministic", "d", "cpu"),
        warnings=raw.warnings,
        recognition_issues=raw.recognition_issues,
        created_at=CREATED,
        completed_at=CREATED,
    )
    requirements = RuntimeRequirements(
        items=[
            RuntimeRequirement(
                requirement_id="speaker-diarization",
                kind="speaker-diarization",
                display_name="Speaker identification",
                status=RuntimeRequirementStatus.UNAVAILABLE,
                required_for=["recording"],
                install_strategy="runtime-catalog",
                optional=True,
                detail="No downloadable model is published for this runtime release.",
            ),
            RuntimeRequirement(
                requirement_id="speech-recognition",
                kind="speech-recognition",
                display_name="Speech recognition",
                status=RuntimeRequirementStatus.INSTALLABLE,
                required_for=["recording"],
                install_strategy="runtime-catalog",
                optional=True,
                download_bytes=10_480_000_000,
            ),
        ]
    )
    installation = RuntimeInstallation(
        installation_id="installation-1",
        requirement_id="speech-recognition",
        status=RuntimeInstallationStatus.RUNNING,
        progress=0.3,
        created_at=CREATED,
        updated_at=CREATED,
        download_bytes=10_480_000_000,
        downloaded_bytes=2_950_000_000,
    )
    document_operation = CaptureOperation(
        capture_id="capture-document",
        ingestion_id="ingestion-document",
        kind=CaptureSourceKind.PDF,
        status=CaptureStatus.EXTRACTING,
        progress=0.675,
        partial_revision=0,
        last_event_sequence=11,
        created_at=CREATED,
        updated_at=CREATED,
        pages_total=12,
        pages_done=9,
    )
    recording_operation = CaptureOperation(
        capture_id="capture-audio",
        ingestion_id="ingestion-audio",
        kind=CaptureSourceKind.RECORDING,
        status=CaptureStatus.EXTRACTING,
        progress=0.3,
        partial_revision=3,
        last_event_sequence=8,
        created_at=CREATED,
        updated_at=CREATED,
        duration_ms=2_490_000,
        covered_until_ms=724_000,
    )
    page_event = CaptureEvent(
        event_id="capture-document/11",
        sequence=11,
        capture_id="capture-document",
        kind=CaptureSourceKind.PDF,
        event_type=CaptureEventType.CHECKPOINT,
        stage="extracting",
        progress=0.675,
        created_at=CREATED,
        pages_done=9,
        pages_total=12,
    )
    return {
        name: model.model_dump(mode="json", by_alias=True)
        for name, model in (
            ("rawCapture", raw),
            ("rawCaptureWithoutSpeakers", _raw(speakers=False)),
            ("captureDocument", document),
            ("runtimeRequirements", requirements),
            ("runtimeInstallation", installation),
            ("documentCaptureOperation", document_operation),
            ("recordingCaptureOperation", recording_operation),
            ("documentCaptureEvent", page_event),
        )
    }


def test_shared_wire_samples_match_the_runtime_models() -> None:
    assert json.loads(SAMPLES.read_text(encoding="utf-8")) == wire_samples()


@pytest.mark.parametrize(
    "issue",
    [
        {"code": "gpu_fallback", "locator": None},
        {"code": "repetition_stopped"},
        {"code": "repetition_stopped", "locator": {"kind": "page", "page": 1}},
        {"code": "generation_limit_reached", "locator": {"startMs": 1_000, "endMs": 1_000}},
    ],
)
def test_recognition_issue_rejects_invalid_codes_and_locators(issue: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RecognitionIssue.model_validate(issue)


@pytest.mark.parametrize(
    ("model", "sample"),
    [(RawCapture, "rawCapture"), (CaptureDocument, "captureDocument")],
)
def test_recognition_issues_default_to_empty_and_are_bounded(model, sample) -> None:
    payload = wire_samples()[sample]
    issues = payload.pop("recognitionIssues")
    assert model.model_validate(payload).recognition_issues == []
    with pytest.raises(ValidationError, match="recognitionIssues"):
        model.model_validate({**payload, "recognitionIssues": [issues[0]] * 1_001})


def test_structuring_preserves_the_raw_recognition_issues() -> None:
    samples = wire_samples()
    raw = samples["rawCapture"]
    document = samples["captureDocument"]

    assert (
        validate_structuring_candidate(document, raw)["recognitionIssues"]
        == (raw["recognitionIssues"])
    )
    with pytest.raises(StructuringValidationError) as error:
        validate_structuring_candidate({**document, "recognitionIssues": []}, raw)
    assert error.value.issues == [
        {"location": ["recognitionIssues"], "message": "must equal raw capture"}
    ]


@pytest.mark.parametrize("end_ms", [1_000, 500])
@pytest.mark.parametrize("invalid", ["rawCapture", "captureDocument"])
def test_structuring_rejects_recognition_issue_ranges_that_do_not_end_after_they_start(
    end_ms: int, invalid: str
) -> None:
    samples = wire_samples()
    issues = [
        samples["rawCapture"]["recognitionIssues"][0],
        {
            "code": "repetition_stopped",
            "locator": {"kind": "time", "startMs": 1_000, "endMs": end_ms},
        },
    ]
    samples[invalid]["recognitionIssues"] = issues
    raw, document = samples["rawCapture"], samples["captureDocument"]

    with pytest.raises(StructuringValidationError) as error:
        validate_structuring_candidate(document, raw)
    assert [issue["location"] for issue in error.value.issues] == [
        ["recognitionIssues", "1", "locator"]
    ]
    if invalid == "rawCapture":

        def unused_generation(*_: object) -> bytes:
            raise AssertionError("the raw capture is rejected before structuring")

        with pytest.raises(StructuringValidationError, match="RawCapture"):
            asyncio.run(
                structure_capture(raw, llm_generate=unused_generation, structuring_engine={})
            )


if __name__ == "__main__":
    SAMPLES.write_text(
        json.dumps(wire_samples(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
