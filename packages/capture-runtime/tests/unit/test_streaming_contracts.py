from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from capture_runtime.capture.infrastructure.streaming import (
    InMemoryStreamingIngestionAdapter,
    StreamingIngestionError,
)
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEvent,
    CaptureEventType,
    CaptureOperation,
    CaptureSource,
    CaptureSourceKind,
    CaptureStatus,
    OcrPageScope,
    OpenIngestion,
    PartialCapture,
    RawCaptureSegment,
    ReportStructuringFailure,
    StartCapture,
    StructuringMode,
)

SOURCE = CaptureSource(
    sha256="0" * 64,
    file_name="sample.mp3",
    media_type="audio/mpeg",
    bytes=6,
)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _request() -> OpenIngestion:
    return OpenIngestion(
        kind="recording",
        client_request_id="stream-request-1",
        file_name=SOURCE.file_name,
        media_type=SOURCE.media_type,
        total_bytes=SOURCE.bytes,
        source_sha256=hashlib.sha256(b"abcdef").hexdigest(),
    )


def test_v2_contracts_use_camel_case_and_preserve_sealed_segment_projection() -> None:
    segment = RawCaptureSegment(
        segment_id="segment-1",
        order=0,
        locator={"kind": "time", "startMs": 0, "endMs": 1000},
        text="first sentence",
    )
    partial = PartialCapture(
        capture_id="capture-1",
        source=SOURCE,
        revision=1,
        covered_until_ms=600_000,
        segments=[segment],
        source_text="first sentence",
        extraction_engine=CaptureEngine(
            engine="speech-recognition",
            model="test-model",
            digest="sha256:" + "1" * 64,
            device="cuda",
        ),
        updated_at=NOW,
    )
    event = CaptureEvent(
        kind="recording",
        event_id="capture-1/1",
        sequence=1,
        capture_id="capture-1",
        event_type=CaptureEventType.SEGMENT,
        stage="extracting",
        partial_revision=1,
        covered_until_ms=600_000,
        segments=[segment],
        created_at=NOW,
    )

    assert partial.model_dump(by_alias=True)["coveredUntilMs"] == 600_000
    assert event.model_dump(by_alias=True)["eventType"] == "segment"
    assert event.model_dump(by_alias=True)["segments"][0]["locator"]["startMs"] == 0


def test_pdf_page_scope_keeps_source_page_numbers_and_survives_wire_aliases() -> None:
    request = StartCapture(
        client_request_id="capture-request-1",
        ingestion_id="ingestion-1",
        structuring_mode=StructuringMode.RUNTIME,
        pdf_page_numbers=[3, 7, 8, 20],
    )
    scope = OcrPageScope(
        source_page_count=46,
        requested_page_numbers=[3, 7, 8, 20],
        processed_page_numbers=[3, 7, 8, 20],
    )

    assert request.model_dump(by_alias=True)["pdfPageNumbers"] == [3, 7, 8, 20]
    assert scope.model_dump(by_alias=True) == {
        "sourcePageCount": 46,
        "requestedPageNumbers": [3, 7, 8, 20],
        "processedPageNumbers": [3, 7, 8, 20],
    }
    # The prefix callers already send keeps working.
    prefix = StartCapture(
        client_request_id="capture-request-2",
        ingestion_id="ingestion-1",
        structuring_mode=StructuringMode.RUNTIME,
        pdf_page_numbers=[1],
    )
    assert prefix.pdf_page_numbers == [1]
    # A selection reads only some pages of a source longer than the page limit.
    long_source = OcrPageScope(
        source_page_count=1_200,
        requested_page_numbers=[2, 1_199],
        processed_page_numbers=[2, 1_199],
    )
    assert long_source.source_page_count == 1_200

    legacy_request = StartCapture(
        client_request_id="legacy-capture-request-1",
        ingestion_id="ingestion-1",
        structuring_mode=StructuringMode.RUNTIME,
    )
    assert legacy_request.pdf_page_numbers is None
    assert "pdfPageNumbers" not in legacy_request.model_dump(by_alias=True, exclude_none=True)

    with pytest.raises(ValueError, match="processed PDF pages"):
        OcrPageScope(
            source_page_count=46,
            requested_page_numbers=[1],
            processed_page_numbers=[1, 2],
        )
    with pytest.raises(ValueError, match="must exist in the source"):
        OcrPageScope(
            source_page_count=19,
            requested_page_numbers=[3, 20],
            processed_page_numbers=[3, 20],
        )
    with pytest.raises(ValueError, match="ascending without duplicates"):
        OcrPageScope(
            source_page_count=46,
            requested_page_numbers=[7, 3],
            processed_page_numbers=[7, 3],
        )


@pytest.mark.parametrize(
    "pages",
    [[], [0], [-1], [3, 3], [7, 3], list(range(1, 502))],
)
def test_pdf_page_selection_rejects_pages_that_are_not_ascending_source_pages(
    pages: list[int],
) -> None:
    with pytest.raises(ValueError):
        StartCapture(
            client_request_id="capture-request-1",
            ingestion_id="ingestion-1",
            structuring_mode=StructuringMode.RUNTIME,
            pdf_page_numbers=pages,
        )


def test_pdf_page_selection_accepts_500_pages_spread_over_a_longer_source() -> None:
    pages = list(range(2, 1_001, 2))
    request = StartCapture.model_validate(
        {
            "clientRequestId": "capture-request-1",
            "ingestionId": "ingestion-1",
            "structuringMode": "runtime",
            "pdfPageNumbers": pages,
        }
    )

    assert request.pdf_page_numbers == pages


@pytest.mark.parametrize(
    "terms",
    [
        "霧禾環",
        [],
        [f"霧禾環{index}" for index in range(21)],
        ["霧" * 65],
        ["　 "],
        ["霧禾環", "霧禾環"],
        [" 霧禾環"],
        ["霧禾環 "],
        ["　霧禾環"],
        ["霧" * 64 + " "],
        ["霧禾環", 7],
        ["霧禾環\n澄梧塔"],
        ["霧禾環\u2028澄梧塔"],
        ["霧禾環\x7f"],
    ],
)
def test_expected_terms_reject_invalid_lists_without_echoing_the_input(terms: object) -> None:
    with pytest.raises(ValidationError) as error:
        StartCapture.model_validate(
            {
                "clientRequestId": "request",
                "ingestionId": "ingestion",
                "structuringMode": "host",
                "expectedTerms": terms,
            }
        )
    assert error.value.errors()[0]["loc"][0] == "expectedTerms"
    assert "霧禾環" not in str(error.value)
    assert "霧" * 64 not in str(error.value)


@pytest.mark.parametrize(
    "terms",
    [
        ["霧禾環", "澄梧塔"],
        ["霧" * 64],
        ["霧" * 65],
        [""],
        ["霧禾環", "霧禾環"],
        # Not a final line break: Python's `$` also matches before one, unlike the
        # ECMA-262 regex dialect JSON Schema patterns use.
        ["霧禾環\n澄梧塔"],
        ["\x00霧禾環"],
        ["霧禾環\x85澄梧塔"],
        ["霧禾環" + chr(0x2029)],
    ],
)
def test_expected_terms_schema_states_the_rule_the_model_runs(terms: list[str]) -> None:
    request = {"clientRequestId": "request", "ingestionId": "ingestion", "structuringMode": "host"}
    payload = {**request, "expectedTerms": terms}
    schema_accepts = Draft202012Validator(StartCapture.model_json_schema()).is_valid(payload)
    try:
        StartCapture.model_validate(payload)
    except ValidationError:
        model_accepts = False
    else:
        model_accepts = True
    assert schema_accepts is model_accepts


def test_expected_terms_are_kept_as_sent_in_order_and_may_be_omitted_or_null() -> None:
    request = {"clientRequestId": "request", "ingestionId": "ingestion", "structuringMode": "host"}
    terms = ["澄梧塔", "霧" * 64, "霧 禾環", *(f"霧禾環{index}" for index in range(17))]
    parsed = StartCapture.model_validate({**request, "expectedTerms": terms})
    assert parsed.expected_terms == terms
    assert parsed.model_dump(by_alias=True)["expectedTerms"] == terms
    assert "澄梧塔" not in repr(parsed)
    assert StartCapture.model_validate(request).expected_terms is None
    assert StartCapture.model_validate({**request, "expectedTerms": None}).expected_terms is None


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "2"])
def test_expected_term_count_is_a_positive_integer(count: object) -> None:
    with pytest.raises(ValidationError):
        CaptureEngine.model_validate(
            {
                "engine": "speech-recognition",
                "model": "fixture-speech",
                "digest": "sha256:" + "a" * 64,
                "expectedTermCount": count,
            }
        )


def test_partial_capture_rejects_non_projection_text() -> None:
    with pytest.raises(ValueError, match="exact partial segment projection"):
        PartialCapture(
            capture_id="capture-1",
            source=SOURCE,
            revision=1,
            covered_until_ms=600_000,
            segments=[
                {
                    "segmentId": "segment-1",
                    "order": 0,
                    "locator": {"kind": "time", "startMs": 0, "endMs": 1000},
                    "text": "first sentence",
                }
            ],
            source_text="tampered",
            updated_at=NOW,
        )


def test_v2_host_failure_contract_defaults_protocol_and_rejects_runtime_fields() -> None:
    failure = ReportStructuringFailure(
        code="host_model_failed",
        message="Host model did not respond.",
    )

    assert failure.model_dump(by_alias=True) == {
        "protocolVersion": "2",
        "code": "host_model_failed",
        "message": "Host model did not respond.",
    }
    with pytest.raises(ValueError):
        ReportStructuringFailure(
            code="host_model_failed",
            message="Host model did not respond.",
            retryable=True,
        )


def test_memory_ingestion_accepts_ordered_idempotent_chunks_and_finalizes() -> None:
    async def scenario() -> None:
        adapter = InMemoryStreamingIngestionAdapter(now=NOW)
        opened = await adapter.open(_request())

        first = b"abc"
        first_sha = hashlib.sha256(first).hexdigest()
        after_first = await adapter.append(
            opened.ingestion_id,
            chunk_index=0,
            byte_offset=0,
            data=first,
            sha256=first_sha,
        )
        duplicate = await adapter.append(
            opened.ingestion_id,
            chunk_index=0,
            byte_offset=0,
            data=first,
            sha256=first_sha,
        )
        assert after_first == duplicate

        second = b"def"
        await adapter.append(
            opened.ingestion_id,
            chunk_index=1,
            byte_offset=3,
            data=second,
            sha256=hashlib.sha256(second).hexdigest(),
        )
        finalized = await adapter.finalize(
            opened.ingestion_id,
            total_bytes=6,
            sha256=hashlib.sha256(b"abcdef").hexdigest(),
        )
        assert finalized.status.value == "ready"
        assert finalized.next_offset == 6
        assert finalized.finalized_sha256 == hashlib.sha256(b"abcdef").hexdigest()

    asyncio.run(scenario())


def test_memory_ingestion_rejects_gap_checksum_and_conflicting_retry() -> None:
    async def scenario() -> None:
        adapter = InMemoryStreamingIngestionAdapter(now=NOW)
        opened = await adapter.open(_request())

        with pytest.raises(StreamingIngestionError, match="Chunks must be appended") as gap:
            await adapter.append(
                opened.ingestion_id,
                chunk_index=1,
                byte_offset=0,
                data=b"abc",
                sha256=hashlib.sha256(b"abc").hexdigest(),
            )
        assert gap.value.code == "chunk_out_of_order"

        with pytest.raises(StreamingIngestionError) as checksum:
            await adapter.append(
                opened.ingestion_id,
                chunk_index=0,
                byte_offset=0,
                data=b"abc",
                sha256="0" * 64,
            )
        assert checksum.value.code == "chunk_checksum_mismatch"

        digest = hashlib.sha256(b"abc").hexdigest()
        await adapter.append(
            opened.ingestion_id,
            chunk_index=0,
            byte_offset=0,
            data=b"abc",
            sha256=digest,
        )
        with pytest.raises(StreamingIngestionError) as conflict:
            await adapter.append(
                opened.ingestion_id,
                chunk_index=0,
                byte_offset=0,
                data=b"xyz",
                sha256=hashlib.sha256(b"xyz").hexdigest(),
            )
        assert conflict.value.code == "chunk_conflict"

    asyncio.run(scenario())


def _operation(kind: CaptureSourceKind, **progress: int) -> CaptureOperation:
    return CaptureOperation.model_validate(
        {
            "captureId": "capture-1",
            "ingestionId": "ingestion-1",
            "kind": kind.value,
            "status": "extracting",
            "partialRevision": 0,
            "lastEventSequence": 1,
            "createdAt": NOW.isoformat(),
            "updatedAt": NOW.isoformat(),
            **progress,
        }
    )


def _event(kind: CaptureSourceKind, **progress: int) -> CaptureEvent:
    return CaptureEvent.model_validate(
        {
            "eventId": "capture-1/1",
            "sequence": 1,
            "captureId": "capture-1",
            "kind": kind.value,
            "eventType": "checkpoint",
            "stage": "extracting",
            "createdAt": NOW.isoformat(),
            **progress,
        }
    )


@pytest.mark.parametrize("build", [_operation, _event])
@pytest.mark.parametrize("kind", [CaptureSourceKind.PDF, CaptureSourceKind.IMAGE])
def test_document_captures_report_pages_done_out_of_pages_total(build, kind) -> None:
    progress = build(kind, pagesDone=9, pagesTotal=12)

    assert (progress.pages_done, progress.pages_total) == (9, 12)
    assert progress.model_dump(mode="json", by_alias=True)["pagesDone"] == 9
    assert build(kind, pagesDone=12, pagesTotal=12).pages_done == 12


@pytest.mark.parametrize("build", [_operation, _event])
@pytest.mark.parametrize(
    ("kind", "progress", "message"),
    [
        (CaptureSourceKind.PDF, {"pagesDone": 3}, "set together"),
        (CaptureSourceKind.PDF, {"pagesTotal": 3}, "set together"),
        (CaptureSourceKind.PDF, {"pagesDone": 4, "pagesTotal": 3}, "cannot exceed"),
        (CaptureSourceKind.PDF, {"pagesDone": 0, "pagesTotal": 0}, "greater than or equal to 1"),
        (CaptureSourceKind.RECORDING, {"pagesDone": 1, "pagesTotal": 2}, "document captures"),
        (CaptureSourceKind.PDF, {"durationMs": 1_000}, "recordings"),
        (CaptureSourceKind.IMAGE, {"durationMs": 1_000}, "recordings"),
    ],
)
def test_capture_progress_fields_are_paired_and_kind_bound(build, kind, progress, message) -> None:
    with pytest.raises(ValueError, match=message):
        build(kind, **progress)


def test_audio_operations_report_duration_and_covered_time() -> None:
    operation = _operation(
        CaptureSourceKind.RECORDING, durationMs=2_490_000, coveredUntilMs=724_000
    )

    wire = operation.model_dump(mode="json", by_alias=True)
    assert (wire["durationMs"], wire["coveredUntilMs"]) == (2_490_000, 724_000)
    assert wire["pagesDone"] is None and wire["pagesTotal"] is None
    with pytest.raises(ValueError, match="recordings"):
        _operation(CaptureSourceKind.PDF, coveredUntilMs=1_000)


def test_audio_events_report_duration_beside_covered_time() -> None:
    event = _event(CaptureSourceKind.RECORDING, durationMs=2_490_000, coveredUntilMs=724_000)

    assert (event.duration_ms, event.covered_until_ms) == (2_490_000, 724_000)


def test_terminal_operation_rules_still_hold_with_progress_fields() -> None:
    with pytest.raises(ValueError, match="completedAt"):
        CaptureOperation(
            capture_id="capture-1",
            ingestion_id="ingestion-1",
            kind=CaptureSourceKind.PDF,
            status=CaptureStatus.COMPLETED,
            partial_revision=1,
            last_event_sequence=3,
            created_at=NOW,
            updated_at=NOW,
            pages_done=2,
            pages_total=2,
        )


def test_speech_recognition_gpu_requirement_is_a_strict_optional_boolean() -> None:
    body = {"clientRequestId": "capture", "ingestionId": "upload", "structuringMode": "host"}
    default = StartCapture.model_validate(body)
    assert default.require_speech_recognition_gpu is False
    assert default == StartCapture.model_validate({**body, "requireSpeechRecognitionGpu": False})
    strict = StartCapture.model_validate({**body, "requireSpeechRecognitionGpu": True})
    assert strict != default
    assert strict.model_dump(by_alias=True)["requireSpeechRecognitionGpu"] is True
    for invalid in (None, 0, 1, "false", "true", [], {}):
        with pytest.raises(ValidationError):
            StartCapture.model_validate({**body, "requireSpeechRecognitionGpu": invalid})
