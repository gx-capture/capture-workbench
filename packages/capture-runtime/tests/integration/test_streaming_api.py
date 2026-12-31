from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from capture_runtime.app import create_app
from capture_runtime.capture.domain.size_policy import DOCUMENT_MAX_UPLOAD_BYTES
from capture_runtime.capture.infrastructure.capture_extraction import (
    CaptureExtractionOutcome,
    OcrExtractionFailure,
    StandaloneRuntimeCaptureExtractor,
)
from capture_runtime.capture.infrastructure.capture_worker_client import WorkerClient
from capture_runtime.capture.infrastructure.source_sniffing import SniffedSource
from capture_runtime.capture.infrastructure.streaming_repository import StreamingRecordNotFoundError
from capture_runtime.clock import SystemClock
from capture_runtime.config import RuntimeSettings
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contract_set import SCHEMA_DIALECT
from capture_runtime.contracts import (
    CaptureBlock,
    CaptureDocument,
    CaptureEngine,
    CaptureEventType,
    CaptureSourceKind,
    CaptureSpeaker,
    CaptureStatus,
    OcrPageScope,
    OpenIngestion,
    OperationFailure,
    PageLocator,
    RawCapture,
    RawCaptureSegment,
    StartCapture,
    StructuringMode,
    TimeLocator,
)
from capture_runtime.ocr.infrastructure.ocr_execution_proof import (
    AcceptanceOcrExecutionEvidenceSink,
    InMemoryOcrExecutionEvidenceSink,
)
from capture_runtime.ocr.infrastructure.ocr_projection import OcrPageInput, OcrPipeline
from capture_runtime.structuring.infrastructure.ollama import RuntimeUnavailableError
from capture_runtime.structuring.infrastructure.structuring_provider import (
    FakeCaptureStructuringProvider,
)
from capture_runtime.worker_client import InstalledEngine
from capture_runtime.worker_contracts import WorkerResponse
from tests.conftest import TOKEN


@pytest.fixture(autouse=True)
def _stub_legacy_pdf_manifest_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep marker-only service tests independent of PDFium source geometry."""

    original = StandaloneRuntimeCaptureExtractor._pdf_page_raster_dimensions

    def dimensions(
        extractor: StandaloneRuntimeCaptureExtractor,
        content: bytes,
        cancel_event: asyncio.Event,
        page_numbers: tuple[int, ...],
    ) -> tuple[tuple[int, int], ...]:
        if content.startswith(b"%PDF-1.7") and b"1 0 obj" not in content:
            extractor._checkpoint(cancel_event)
            return tuple((60, 40) for _ in page_numbers)
        return original(extractor, content, cancel_event, page_numbers)

    monkeypatch.setattr(
        StandaloneRuntimeCaptureExtractor,
        "_pdf_page_raster_dimensions",
        dimensions,
    )


def _source() -> bytes:
    return b"abcdef"


@pytest.mark.parametrize("terminal", ["success", "cancel", "invalid"])
def test_pdf_page_progress_reaches_http_before_worker_terminal(
    client: TestClient, tmp_path, monkeypatch, terminal: str
) -> None:
    first_page = threading.Event()
    release = threading.Event()
    provenance = {
        "status": "resolved",
        "engine": "text-recognition",
        "model": "pp-ocrv6-medium",
        "modelDigest": "sha256:" + "a" * 64,
        "device": "directml",
        "profileId": "ocr-pipeline-v1",
        "profileSpecSha256": "b" * 64,
    }

    class PausedProcess:
        async def request(self, _executable, _operation, payload, *, progress_handler, **kwargs):
            manifest = payload["options"]["pageManifest"]
            progress_handler(
                {
                    "type": "ocr-header",
                    "pageCount": len(manifest),
                    "pages": manifest,
                    "provenance": provenance,
                }
            )
            pages = [
                {
                    **item,
                    "status": "recognized",
                    "text": f"private page {item['page']}",
                    "boxes": [],
                    "regionConfidences": [],
                    "unwrittenLines": [],
                    "confidence": None,
                    "failure": None,
                }
                for item in manifest
            ]
            progress_handler({"type": "ocr-page", "page": pages[0]})
            first_page.set()
            assert await asyncio.to_thread(release.wait, 10)
            # Even a late worker frame must not publish after cancellation.
            progress_handler({"type": "ocr-page", "page": pages[1]})
            final_pages = pages if terminal != "invalid" else pages[:1]
            return WorkerResponse(
                request_id="paused-ocr",
                ok=True,
                error=None,
                result={
                    "pages": final_pages,
                    "provenance": provenance,
                    "warnings": [],
                    "segments": [
                        {
                            "order": index,
                            "text": page["text"],
                            "page": page["page"],
                            "startMs": None,
                            "endMs": None,
                        }
                        for index, page in enumerate(final_pages)
                    ],
                },
            )

    async def resolve_engine(requirement_id):
        return InstalledEngine(
            requirement_id=requirement_id,
            artifact_version="test",
            executable=tmp_path / "worker",
            model_dir=tmp_path,
        )

    async def compute_selection(**kwargs):
        return SimpleNamespace(
            execution_plan=SimpleNamespace(to_dict=lambda: {"mode": "cpu-fallback"})
        )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        client.app.state.settings.extraction,
        engine_manager=SimpleNamespace(
            worker_client=WorkerClient(process=PausedProcess()),
            resolve_active_engine=resolve_engine,
            ocr_compute_selection=compute_selection,
        ),
    )
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 2)
    service = client.app.state.streaming_capture_service
    service._extractor = extractor
    capture_id = _start_pdf_capture(
        client, b"%PDF-1.7 paused pages", "paused-pages", structuring_mode="host"
    )
    try:
        assert first_page.wait(10)
        current = client.get(f"/v2/captures/{capture_id}").json()
        assert current["status"] == "extracting"
        assert current["progress"] == pytest.approx(0.45)
        assert (current["pagesDone"], current["pagesTotal"]) == (1, 2)
        assert current["durationMs"] is None and current["coveredUntilMs"] is None
        assert current["partialRevision"] == 0
        unavailable = client.get(f"/v2/captures/{capture_id}/raw")
        assert unavailable.status_code == 409
        assert unavailable.json() == {
            "error": {
                "code": "raw_unavailable",
                "message": "Raw extraction is not available yet.",
            }
        }
        checkpoints = [
            event
            for event in service.events_use_case.execute(capture_id, after_sequence=0)
            if event.event_type.value == "checkpoint"
        ]
        # The page count arrives before the first page, then each page moves it.
        assert [event.progress for event in checkpoints] == [0.0, 0.45]
        assert [(event.pages_done, event.pages_total) for event in checkpoints] == [
            (0, 2),
            (1, 2),
        ]
        assert all(not event.segments for event in checkpoints)
        assert "private page" not in checkpoints[0].model_dump_json()
        if terminal == "cancel":
            client.post(f"/v2/captures/{capture_id}/cancel").raise_for_status()
            sequence = service.get_capture(capture_id).last_event_sequence
        release.set()
        expected = {
            "success": CaptureStatus.AWAITING_STRUCTURING,
            "invalid": CaptureStatus.FAILED,
            "cancel": CaptureStatus.CANCELLED,
        }[terminal]
        _wait_for_capture_status(service, capture_id, expected)
        # Wait for the service task as well as the public terminal status.
        for _ in range(200):
            if capture_id not in service._tasks:
                break
            time.sleep(0.01)
        if terminal == "cancel":
            assert service.get_capture(capture_id).last_event_sequence == sequence
        elif terminal == "success":
            raw = client.get(f"/v2/captures/{capture_id}/raw").json()
            assert [segment["text"] for segment in raw["segments"]] == [
                "private page 1",
                "private page 2",
            ]
            final = client.get(f"/v2/captures/{capture_id}").json()
            assert (final["pagesDone"], final["pagesTotal"]) == (2, 2)
            pages = [
                (event.pages_done, event.pages_total)
                for event in service.events_use_case.execute(capture_id, after_sequence=0)
                if event.pages_total is not None
            ]
            assert pages == [(0, 2), (1, 2), (2, 2)]
        else:
            assert client.get(f"/v2/captures/{capture_id}/raw").status_code == 409
    finally:
        release.set()


def _open(client: TestClient) -> tuple[str, str]:
    source = _source()
    response = client.post(
        "/v2/ingestions",
        json={
            "kind": "recording",
            "clientRequestId": "api-stream-open-1",
            "fileName": "sample.mp3",
            "mediaType": "audio/mpeg",
            "totalBytes": len(source),
            "sourceSha256": hashlib.sha256(source).hexdigest(),
        },
        headers={"X-Idempotency-Key": "api-stream-open-1"},
    )
    assert response.status_code == 201, response.text
    return response.json()["ingestionId"], hashlib.sha256(source).hexdigest()


def _seed_host_capture(
    client: TestClient,
    *,
    structuring_mode: StructuringMode = StructuringMode.HOST,
    kind: CaptureSourceKind = CaptureSourceKind.RECORDING,
) -> tuple[str, dict[str, object]]:
    repository = client.app.state.streaming_repository
    source = b"host-stream"
    source_sha256 = hashlib.sha256(source).hexdigest()
    pdf = kind is CaptureSourceKind.PDF
    ingestion = repository.create_ingestion(
        OpenIngestion(
            kind=kind,
            client_request_id=f"host-ingestion-{uuid4()}",
            file_name="sample.pdf" if pdf else "sample.mp3",
            media_type="application/pdf" if pdf else "audio/mpeg",
            total_bytes=len(source),
            source_sha256=source_sha256,
        )
    )
    repository.append_chunk(
        ingestion.ingestion_id,
        chunk_index=0,
        byte_offset=0,
        data=source,
        sha256=source_sha256,
        max_chunk_bytes=4 * 1024 * 1024,
        declared_total_bytes=len(source),
    )
    repository.finalize_ingestion(
        ingestion.ingestion_id,
        total_bytes=len(source),
        sha256=source_sha256,
    )
    operation = repository.create_capture(
        StartCapture(
            client_request_id=f"host-capture-{uuid4()}",
            ingestion_id=ingestion.ingestion_id,
            structuring_mode=structuring_mode,
        )
    )
    assert operation.source is not None
    created_at = datetime(2026, 8, 13, tzinfo=UTC)
    segment = RawCaptureSegment(
        segment_id="segment-1",
        order=0,
        locator=TimeLocator(start_ms=0, end_ms=1_000),
        text="host words",
    )
    extraction_engine = CaptureEngine(
        engine="speech-recognition",
        model="test-model",
        digest=f"sha256:{'a' * 64}",
        device="cpu",
    )
    raw = RawCapture(
        source=operation.source,
        segments=[segment],
        source_text=segment.text,
        extraction_engine=extraction_engine,
        created_at=created_at,
    )
    repository.write_raw(operation.capture_id, raw)
    repository.mark_awaiting_structuring(operation.capture_id)
    structuring_engine = CaptureEngine(
        engine="host-provider",
        model="test-model",
        digest=f"sha256:{'b' * 64}",
    )
    candidate = CaptureDocument(
        source=raw.source,
        raw_segments=raw.segments,
        blocks=[
            CaptureBlock(
                block_id="block-1",
                order=0,
                type="transcript",
                source_segment_id=segment.segment_id,
                locator=segment.locator,
                source_text=segment.text,
                target_text="host words translated",
            )
        ],
        source_text=raw.source_text,
        target_text="host words translated",
        extraction_engine=raw.extraction_engine,
        structuring_engine=structuring_engine,
        created_at=created_at,
        completed_at=created_at + timedelta(seconds=1),
    )
    return operation.capture_id, candidate.model_dump(mode="json", by_alias=True)


def _start_pdf_capture(
    client: TestClient,
    source: bytes,
    prefix: str,
    *,
    page_numbers: list[int] | None = None,
    structuring_mode: str = "host",
) -> str:
    started = client.post(
        "/v2/captures",
        json={
            "clientRequestId": f"{prefix}-capture",
            "ingestionId": _finalized_pdf_ingestion(client, source, prefix),
            "structuringMode": structuring_mode,
            **({"pdfPageNumbers": page_numbers} if page_numbers is not None else {}),
        },
        headers={"X-Idempotency-Key": f"{prefix}-capture"},
    )
    assert started.status_code == 202, started.text
    return started.json()["captureId"]


def _finalized_pdf_ingestion(client: TestClient, source: bytes, prefix: str) -> str:
    digest = hashlib.sha256(source).hexdigest()
    opened = client.post(
        "/v2/ingestions",
        json={
            "clientRequestId": f"{prefix}-open",
            "kind": "pdf",
            "fileName": f"{prefix}.pdf",
            "mediaType": "application/pdf",
            "totalBytes": len(source),
            "sourceSha256": digest,
        },
        headers={"X-Idempotency-Key": f"{prefix}-open"},
    )
    assert opened.status_code == 201, opened.text
    ingestion_id = opened.json()["ingestionId"]
    uploaded = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=source,
        headers={
            "Content-Range": f"bytes 0-{len(source) - 1}/{len(source)}",
            "Digest": f"sha-256={digest}",
            "X-Idempotency-Key": f"{prefix}-chunk-0",
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    finalized = client.post(
        f"/v2/ingestions/{ingestion_id}/finalize",
        json={"totalBytes": len(source), "sha256": digest},
    )
    assert finalized.status_code == 200, finalized.text
    return ingestion_id


def _wait_for_capture_status(service, capture_id: str, expected: CaptureStatus) -> None:
    for _ in range(100):
        if service.get_capture(capture_id).status is expected:
            return
        time.sleep(0.01)
    assert service.get_capture(capture_id).status is expected


def _wait_for_proof_artifact(root) -> None:
    for _ in range(100):
        if (root / "ocr-device-proof-v1.json").is_file():
            return
        time.sleep(0.01)
    assert (root / "ocr-device-proof-v1.json").is_file()


class _PrivateExecutionProof:
    def validate_digest(self) -> None:
        return None

    def to_dict(self) -> dict[str, str]:
        return {"executionSha256": "0" * 64}


class _HostProofExtractor:
    def __init__(self, text: str, *, with_projection: bool = False) -> None:
        self._text = text
        self._with_projection = with_projection

    def sniff(self, _content: bytes) -> SniffedSource:
        return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

    async def extract(
        self, _content, source, cancel_event, *, pdf_page_numbers=None, ocr_progress=None
    ):
        del cancel_event, pdf_page_numbers
        segment = RawCaptureSegment(
            segment_id="host-proof-page-1",
            order=0,
            locator=PageLocator(page=1),
            text=self._text,
        )
        engine = CaptureEngine(
            engine="text-recognition",
            model="test-ocr-model",
            digest="sha256:" + "1" * 64,
            device="directml",
        )
        projection = (
            OcrPipeline(runtime_version=RUNTIME_VERSION).build(
                capture_id=source.sha256,
                source=source,
                provenance=engine,
                created_at=datetime.now(UTC),
                pages=[
                    OcrPageInput(
                        page=1,
                        text=segment.text,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    )
                ],
            )
            if self._with_projection
            else None
        )
        return CaptureExtractionOutcome(
            raw=RawCapture(
                source=source,
                segments=[segment],
                source_text=segment.text,
                extraction_engine=engine,
                created_at=datetime.now(UTC),
            ),
            ocr_projection=projection,
            _execution_proof=_PrivateExecutionProof(),  # type: ignore[arg-type]
        )


class _GatedHostProofExtractor(_HostProofExtractor):
    """Hold extraction before the runtime can persist validated OCR output."""

    def __init__(self, text: str) -> None:
        super().__init__(text, with_projection=True)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.stopping = threading.Event()
        self.allow_shutdown = threading.Event()
        self.allow_shutdown.set()
        self.finished = threading.Event()

    async def extract(
        self, content, source, cancel_event, *, pdf_page_numbers=None, ocr_progress=None
    ):
        self.entered.set()
        try:
            while not self.release.is_set():
                if cancel_event.is_set():
                    raise asyncio.CancelledError
                await asyncio.sleep(0)
            return await super().extract(
                content,
                source,
                cancel_event,
                pdf_page_numbers=pdf_page_numbers,
            )
        finally:
            self.stopping.set()
            while not self.allow_shutdown.is_set():
                await asyncio.sleep(0)
            self.finished.set()


def test_readiness_advertises_every_capture_capability_in_one_document(
    client: TestClient,
) -> None:
    response = client.get("/v2/health/ready")

    assert response.status_code == 200
    assert response.json()["capabilities"] == {
        "captureKinds": ["pdf", "image", "recording"],
        "structuringModes": ["runtime", "host"],
        "supportsCancellation": True,
        "supportsRawDiagnostics": True,
        "maxUploadBytes": 50 * 1024 * 1024,
        "maxChunkBytes": 4 * 1024 * 1024,
        "checkpointIntervalMs": 300_000,
        "heartbeatIntervalMs": 5_000,
        "stallTimeoutMs": 90_000,
        "supportsProgressiveRecording": True,
    }
    assert client.get("/v2/streaming/health/ready").status_code == 404


def test_readiness_keeps_ocr_available_without_progressive_decoder(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(
        "capture_runtime.capture.application.streaming_capture_service.progressive_decoder_ready",
        lambda: False,
    )

    response = client.get("/v2/health/ready")

    assert response.status_code == 200
    capabilities = response.json()["capabilities"]
    assert capabilities["captureKinds"] == ["pdf", "image", "recording"]
    assert capabilities["supportsProgressiveRecording"] is False


def test_open_ingestion_and_start_capture_require_matching_idempotency_headers(
    client: TestClient,
) -> None:
    source = _source()
    request = {
        "kind": "recording",
        "clientRequestId": "required-open-key",
        "fileName": "sample.mp3",
        "mediaType": "audio/mpeg",
        "totalBytes": len(source),
        "sourceSha256": hashlib.sha256(source).hexdigest(),
    }

    assert client.post("/v2/ingestions", json=request).status_code == 422
    mismatch = client.post(
        "/v2/ingestions",
        json=request,
        headers={"X-Idempotency-Key": "different-key"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "idempotency_conflict"


def test_v2_raw_capture_route_returns_the_strict_runtime_payload(client: TestClient) -> None:
    capture_id, _candidate = _seed_host_capture(client)

    response = client.get(f"/v2/captures/{capture_id}/raw")

    assert response.status_code == 200, response.text
    raw = client.app.state.streaming_repository.read_raw(capture_id)
    assert response.json() == raw.model_dump(mode="json", by_alias=True)
    assert response.json()["sourceText"] == "host words"
    assert response.json()["segments"][0]["segmentId"] == "segment-1"


def test_v2_raw_capture_route_returns_not_found_for_unknown_capture(client: TestClient) -> None:
    response = client.get(f"/v2/captures/{uuid4()}/raw")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "capture_not_found",
            "message": "Streaming capture was not found.",
        }
    }


def test_pdf_page_scope_crosses_start_route_and_extractor_to_raw_route(
    client: TestClient,
    monkeypatch,
) -> None:
    calls: list[tuple[int, ...] | None] = []
    service = client.app.state.streaming_capture_service

    class ScopedExtractor:
        def sniff(self, _content: bytes) -> SniffedSource:
            return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

        async def extract(
            self,
            _content: bytes,
            capture_source,
            _cancel_event,
            *,
            pdf_page_numbers: tuple[int, ...] | None = None,
            ocr_progress=None,
        ) -> CaptureExtractionOutcome:
            calls.append(pdf_page_numbers)
            assert pdf_page_numbers == (1,)
            segment = RawCaptureSegment(
                segment_id="page-1",
                order=0,
                locator={"kind": "page", "page": 1},
                text="page one",
            )
            return CaptureExtractionOutcome(
                raw=RawCapture(
                    source=capture_source,
                    segments=[segment],
                    source_text=segment.text,
                    extraction_engine=CaptureEngine(
                        engine="text-recognition",
                        model="test-model",
                        digest="sha256:" + "a" * 64,
                        device="directml",
                    ),
                    ocr_page_scope=OcrPageScope(
                        source_page_count=46,
                        requested_page_numbers=[1],
                        processed_page_numbers=[1],
                    ),
                    created_at=datetime.now(UTC),
                )
            )

    monkeypatch.setattr(service, "_extractor", ScopedExtractor())
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 canonical source",
        "scoped-pdf",
        page_numbers=[1],
    )

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    raw = client.get(f"/v2/captures/{capture_id}/raw")

    assert raw.status_code == 200, raw.text
    assert calls == [(1,)]
    assert raw.json()["ocrPageScope"] == {
        "sourcePageCount": 46,
        "requestedPageNumbers": [1],
        "processedPageNumbers": [1],
    }


def test_pdf_page_scope_omission_uses_legacy_all_page_extractor_path(
    client: TestClient,
    monkeypatch,
) -> None:
    calls: list[str] = []
    service = client.app.state.streaming_capture_service

    class LegacyExtractor:
        def sniff(self, _content: bytes) -> SniffedSource:
            return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

        async def extract(
            self,
            _content: bytes,
            capture_source,
            _cancel_event,
            *,
            ocr_progress=None,
        ) -> CaptureExtractionOutcome:
            calls.append("all-pages")
            segments = [
                RawCaptureSegment(
                    segment_id=f"page-{page}",
                    order=page - 1,
                    locator={"kind": "page", "page": page},
                    text=f"page {page}",
                )
                for page in range(1, 4)
            ]
            return CaptureExtractionOutcome(
                raw=RawCapture(
                    source=capture_source,
                    segments=segments,
                    source_text="\n".join(segment.text for segment in segments),
                    extraction_engine=CaptureEngine(
                        engine="text-recognition",
                        model="test-model",
                        digest="sha256:" + "a" * 64,
                        device="directml",
                    ),
                    ocr_page_scope=OcrPageScope(
                        source_page_count=3,
                        requested_page_numbers=[1, 2, 3],
                        processed_page_numbers=[1, 2, 3],
                    ),
                    created_at=datetime.now(UTC),
                )
            )

    monkeypatch.setattr(service, "_extractor", LegacyExtractor())
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 canonical source",
        "legacy-all-pages-pdf",
    )

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    raw = client.get(f"/v2/captures/{capture_id}/raw")

    assert raw.status_code == 200, raw.text
    assert calls == ["all-pages"]
    assert raw.json()["ocrPageScope"] == {
        "sourcePageCount": 3,
        "requestedPageNumbers": [1, 2, 3],
        "processedPageNumbers": [1, 2, 3],
    }


_OCR_PROVENANCE = {
    "status": "resolved",
    "engine": "text-recognition",
    "model": "pp-ocrv6-medium",
    "modelDigest": "sha256:" + "a" * 64,
    "device": "directml",
    "profileId": "ocr-pipeline-v1",
    "profileSpecSha256": "b" * 64,
}


def _source_page_worker_extractor(
    client: TestClient,
    tmp_path,
    monkeypatch,
    *,
    source_page_count: int,
    max_pdf_pages: int,
    requests: list[dict[str, object]],
) -> StandaloneRuntimeCaptureExtractor:
    """An extractor whose fake OCR worker reads each manifest page by its number."""

    class SourcePageProcess:
        async def request(self, _executable, _operation, payload, *, progress_handler, **kwargs):
            options = payload["options"]
            requests.append(options)
            manifest = options["pageManifest"]
            progress_handler(
                {
                    "type": "ocr-header",
                    "pageCount": len(manifest),
                    "pages": manifest,
                    "provenance": _OCR_PROVENANCE,
                }
            )
            pages = [
                {
                    **item,
                    "status": "recognized",
                    "text": f"text of source page {item['page']}",
                    "boxes": [],
                    "regionConfidences": [],
                    "unwrittenLines": [],
                    "confidence": None,
                    "failure": None,
                }
                for item in manifest
            ]
            for page in pages:
                progress_handler({"type": "ocr-page", "page": page})
            return WorkerResponse(
                request_id="source-page-ocr",
                ok=True,
                error=None,
                result={
                    "pages": pages,
                    "provenance": _OCR_PROVENANCE,
                    "warnings": [],
                    "segments": [
                        {
                            "order": index,
                            "text": page["text"],
                            "page": page["page"],
                            "startMs": None,
                            "endMs": None,
                        }
                        for index, page in enumerate(pages)
                    ],
                },
            )

    async def resolve_engine(requirement_id):
        return InstalledEngine(
            requirement_id=requirement_id,
            artifact_version="test",
            executable=tmp_path / "worker",
            model_dir=tmp_path,
        )

    async def compute_selection(**kwargs):
        return SimpleNamespace(
            execution_plan=SimpleNamespace(to_dict=lambda: {"mode": "cpu-fallback"})
        )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        dataclasses.replace(client.app.state.settings.extraction, max_pdf_pages=max_pdf_pages),
        engine_manager=SimpleNamespace(
            worker_client=WorkerClient(process=SourcePageProcess()),
            resolve_active_engine=resolve_engine,
            ocr_compute_selection=compute_selection,
        ),
    )
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: source_page_count)
    return extractor


def test_non_contiguous_pdf_page_selection_keeps_source_page_numbers_end_to_end(
    client: TestClient, tmp_path, monkeypatch
) -> None:
    """Pages 3, 7, 8 and 20 of a 46-page PDF, past a page limit of 4, keep their numbers."""

    requests: list[dict[str, object]] = []
    service = client.app.state.streaming_capture_service
    service._extractor = _source_page_worker_extractor(
        client,
        tmp_path,
        monkeypatch,
        source_page_count=46,
        max_pdf_pages=4,
        requests=requests,
    )
    selection = [3, 7, 8, 20]

    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 selected source pages",
        "selected-source-pages",
        page_numbers=selection,
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)

    assert len(requests) == 1
    assert requests[0]["pageNumbers"] == selection
    assert requests[0]["maxPages"] == 4
    assert [item["page"] for item in requests[0]["pageManifest"]] == selection
    raw = client.get(f"/v2/captures/{capture_id}/raw")
    assert raw.status_code == 200, raw.text
    assert raw.json()["ocrPageScope"] == {
        "sourcePageCount": 46,
        "requestedPageNumbers": selection,
        "processedPageNumbers": selection,
    }
    assert [
        (segment["segmentId"], segment["locator"]["page"], segment["text"])
        for segment in raw.json()["segments"]
    ] == [(f"page-{page}", page, f"text of source page {page}") for page in selection]
    ocr = client.get(f"/v2/captures/{capture_id}/ocr")
    assert ocr.status_code == 200, ocr.text
    assert ocr.json()["status"] == "completed"
    assert ocr.json()["processedPageCount"] == 4
    assert [page["page"] for page in ocr.json()["pages"]] == selection
    assert [page["text"] for page in ocr.json()["pages"]] == [
        f"text of source page {page}" for page in selection
    ]
    events = service.events_use_case.execute(capture_id, after_sequence=0)
    checkpoints = [event for event in events if event.event_type.value == "checkpoint"]
    # Progress counts the selected pages: 1 of 4 is a quarter of extraction,
    # after a first checkpoint that only says how many pages there are.
    assert [event.progress for event in checkpoints[:5]] == pytest.approx(
        [0.0, 0.225, 0.45, 0.675, 0.9]
    )
    assert [
        (event.pages_done, event.pages_total) for event in events if event.pages_total is not None
    ] == [(0, 4), (1, 4), (2, 4), (3, 4), (4, 4)]
    operation = client.get(f"/v2/captures/{capture_id}").json()
    assert (operation["pagesDone"], operation["pagesTotal"]) == (4, 4)


def test_all_page_capture_still_rejects_a_source_past_the_page_limit(
    client: TestClient, tmp_path, monkeypatch
) -> None:
    requests: list[dict[str, object]] = []
    service = client.app.state.streaming_capture_service
    service._extractor = _source_page_worker_extractor(
        client,
        tmp_path,
        monkeypatch,
        source_page_count=46,
        max_pdf_pages=4,
        requests=requests,
    )

    capture_id = _start_pdf_capture(client, b"%PDF-1.7 long source", "long-all-pages")
    _wait_for_capture_status(service, capture_id, CaptureStatus.FAILED)

    assert requests == []
    assert service.get_capture(capture_id).error.code == "ocr_source_preflight_failed"


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ([3, 47], "includes page 47, but the PDF has 46 pages"),
        ([1, 2, 3, 4, 5], "has 5 pages; limit is 4"),
    ],
)
def test_pdf_page_selection_the_source_cannot_satisfy_fails_typed_without_ocr(
    client: TestClient, tmp_path, monkeypatch, selection: list[int], message: str
) -> None:
    requests: list[dict[str, object]] = []
    service = client.app.state.streaming_capture_service
    service._extractor = _source_page_worker_extractor(
        client,
        tmp_path,
        monkeypatch,
        source_page_count=46,
        max_pdf_pages=4,
        requests=requests,
    )

    capture_id = _start_pdf_capture(
        client, b"%PDF-1.7 unsatisfiable selection", "unsatisfiable", page_numbers=selection
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.FAILED)

    assert requests == []
    failure = client.get(f"/v2/captures/{capture_id}").json()["error"]
    assert failure["code"] == "invalid_pdf_page_selection"
    assert failure["retryable"] is False
    assert message in failure["message"]
    ocr = client.get(f"/v2/captures/{capture_id}/ocr")
    assert ocr.status_code == 200, ocr.text
    assert ocr.json()["pages"] == []
    assert ocr.json()["failure"]["code"] == "invalid_pdf_page_selection"


@pytest.mark.parametrize("selection", [[], [0], [3, 3], [7, 3], list(range(1, 502))])
def test_start_route_rejects_a_pdf_page_selection_that_is_not_ascending_source_pages(
    client: TestClient, selection: list[int]
) -> None:
    ingestion_id = _finalized_pdf_ingestion(
        client, b"%PDF-1.7 invalid selection", f"invalid-selection-{len(selection)}"
    )

    response = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "invalid-selection-capture",
            "ingestionId": ingestion_id,
            "structuringMode": "host",
            "pdfPageNumbers": selection,
        },
        headers={"X-Idempotency-Key": "invalid-selection-capture"},
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("terms", [["霧禾環" * 22], [" 霧禾環", "霧禾環"]])
def test_start_route_does_not_echo_invalid_expected_terms(
    client: TestClient, terms: list[str]
) -> None:
    response = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "invalid-expected-terms",
            "ingestionId": "unused",
            "structuringMode": "host",
            "expectedTerms": terms,
        },
        headers={"X-Idempotency-Key": "invalid-expected-terms"},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"]["issues"][0]["location"][:2] == ["body", "expectedTerms"]
    assert "霧禾環" not in json.dumps(response.json(), ensure_ascii=False)


def test_ocr_route_requires_bearer_authentication(client: TestClient) -> None:
    response = client.get(
        "/v2/captures/unauthorized/ocr",
        headers={"Authorization": "Bearer invalid-token"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_ocr_route_returns_not_found_for_unknown_capture(client: TestClient) -> None:
    response = client.get("/v2/captures/does-not-exist/ocr")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "capture_not_found"


def test_ocr_route_returns_conflict_while_projection_is_pending(client: TestClient) -> None:
    capture_id, _candidate = _seed_host_capture(client)

    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ocr_unavailable"


def test_authenticated_ocr_route_returns_ordered_page_projection(client: TestClient) -> None:
    capture_id, _candidate = _seed_host_capture(client, kind=CaptureSourceKind.PDF)
    repository = client.app.state.streaming_repository
    operation = repository.get_capture(capture_id)
    assert operation.source is not None
    engine = CaptureEngine(
        engine="text-recognition",
        model="pp-ocrv6-medium",
        digest="sha256:" + "c" * 64,
        device="directml",
    )
    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).build(
        capture_id=capture_id,
        source=operation.source,
        provenance=engine,
        created_at=datetime.now(UTC),
        pages=[
            OcrPageInput(
                page=1,
                text="page one",
                raster_width=100,
                raster_height=80,
                raster_scale=2,
                boxes=((4, 5, 20, 10),),
                region_confidences=(0.91,),
            ),
            OcrPageInput(
                page=2,
                text="",
                raster_width=100,
                raster_height=80,
                raster_scale=2,
            ),
        ],
    )
    repository.write_ocr_projection(capture_id, projection)

    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 200, response.text
    assert response.json()["schemaVersion"] == "3"
    assert [page["page"] for page in response.json()["pages"]] == [1, 2]
    assert response.json()["pages"][1]["status"] == "empty"
    assert response.json()["pages"][0]["boxes"][0] == {
        "polygon": [
            {"x": 4.0, "y": 5.0},
            {"x": 24.0, "y": 5.0},
            {"x": 24.0, "y": 15.0},
            {"x": 4.0, "y": 15.0},
        ],
        "text": "page one",
        "confidence": 0.91,
    }


def test_failed_capture_exposes_readable_typed_ocr_projection(client: TestClient) -> None:
    capture_id, _candidate = _seed_host_capture(client, kind=CaptureSourceKind.PDF)
    repository = client.app.state.streaming_repository
    repository.fail_capture(
        capture_id,
        OperationFailure(
            code="ocr_worker_failed",
            message="OCR worker failed.",
            stage="ocr",
            retryable=True,
        ),
    )

    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "failed"
    assert payload["failure"]["code"] == "ocr_worker_failed"
    assert payload["pages"] == []


def test_failed_recording_has_no_ocr_projection_and_keeps_an_old_one(
    client: TestClient,
) -> None:
    capture_id, _candidate = _seed_host_capture(client)
    repository = client.app.state.streaming_repository
    service = client.app.state.streaming_capture_service
    service._fail_as_registered(capture_id, "extraction_failed", "Capture extraction failed.")
    ocr_path = repository.root / "captures" / capture_id / "ocr.json"
    assert not ocr_path.exists()

    response = client.get(f"/v2/captures/{capture_id}/ocr")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "ocr_unavailable"
    assert not ocr_path.exists()

    # A 0.10.x runtime wrote a failed projection for a recording; it stays as it was.
    operation = repository.get_capture(capture_id)
    old = OcrPipeline(runtime_version=RUNTIME_VERSION).failed(
        capture_id=capture_id,
        source=operation.source,
        failure=OperationFailure(code="progressive_failed", message="Old failure."),
        created_at=operation.updated_at,
    )
    ocr_path.write_text(old.model_dump_json(by_alias=True), encoding="utf-8")
    before = ocr_path.read_bytes()
    response = client.get(f"/v2/captures/{capture_id}/ocr")
    assert response.status_code == 409, response.text
    assert ocr_path.read_bytes() == before


def test_historical_document_failure_reads_its_current_code(client: TestClient) -> None:
    capture_id, _candidate = _seed_host_capture(client, kind=CaptureSourceKind.PDF)
    repository = client.app.state.streaming_repository
    repository.fail_capture(
        capture_id,
        OperationFailure(code="extraction_failed", message="Capture extraction failed."),
    )
    directory = repository.root / "captures" / capture_id
    operation = repository.get_capture(capture_id)
    old = OcrPipeline(runtime_version=RUNTIME_VERSION).failed(
        capture_id=capture_id,
        source=operation.source,
        failure=OperationFailure(code="extraction_failed", message="Capture extraction failed."),
        created_at=operation.updated_at,
    )
    files = {
        "metadata.json": directory / "metadata.json",
        "events.jsonl": directory / "events.jsonl",
    }
    # Spell the stored failure the way a 0.10.x runtime did.
    for path in files.values():
        path.write_bytes(path.read_bytes().replace(b'"extraction_failed"', b'"progressive_failed"'))
    (directory / "ocr.json").write_bytes(
        old.model_dump_json(by_alias=True)
        .replace('"extraction_failed"', '"streaming_source_unavailable"')
        .encode()
    )
    files["ocr.json"] = directory / "ocr.json"
    before = {name: path.read_bytes() for name, path in files.items()}
    assert b"progressive_failed" in before["metadata.json"]

    repository.initialize()
    assert client.get(f"/v2/captures/{capture_id}").json()["error"]["code"] == "extraction_failed"
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert '"extraction_failed"' in events.text and "progressive_failed" not in events.text
    ocr = client.get(f"/v2/captures/{capture_id}/ocr")
    assert ocr.status_code == 200, ocr.text
    assert ocr.json()["failure"]["code"] == "ingestion_source_unavailable"
    assert {name: path.read_bytes() for name, path in files.items()} == before


def _store_failure_as_an_older_runtime_did(
    client: TestClient,
    kind: CaptureSourceKind,
    failure: OperationFailure,
    stored_code: str,
) -> tuple[str, dict[str, Path]]:
    """Fail a capture, then spell its failure in metadata and events with `stored_code`."""
    capture_id, _candidate = _seed_host_capture(client, kind=kind)
    repository = client.app.state.streaming_repository
    repository.fail_capture(capture_id, failure)
    directory = repository.root / "captures" / capture_id
    files = {name: directory / name for name in ("metadata.json", "events.jsonl")}
    for path in files.values():
        stored = path.read_bytes()
        assert f'"{failure.code}"'.encode() in stored
        path.write_bytes(stored.replace(f'"{failure.code}"'.encode(), f'"{stored_code}"'.encode()))
    return capture_id, files


def _capture_and_event_failures(
    client: TestClient, capture_id: str
) -> tuple[dict[str, object], list[dict[str, object]]]:
    capture = client.get(f"/v2/captures/{capture_id}")
    assert capture.status_code == 200, capture.text
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    payloads = [
        json.loads(line.removeprefix("data: "))
        for line in events.text.splitlines()
        if line.startswith("data: ")
    ]
    return capture.json()["error"], [event["error"] for event in payloads if event.get("error")]


def test_a_0_11_ocr_capture_without_text_reads_as_an_extraction_failure(
    client: TestClient,
) -> None:
    # 0.11.x failed an OCR capture whose pages were all empty; it completes now.
    stored_failure = {
        "code": "ocr_no_text",
        "message": "OCR produced no text.",
        "stage": "extraction",
        "retryable": False,
    }
    current_failure = OperationFailure.model_validate(
        {**stored_failure, "code": "extraction_failed"}
    )
    capture_id, files = _store_failure_as_an_older_runtime_did(
        client, CaptureSourceKind.PDF, current_failure, "ocr_no_text"
    )
    repository = client.app.state.streaming_repository
    operation = repository.get_capture(capture_id)
    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).failed(
        capture_id=capture_id,
        source=operation.source,
        failure=current_failure,
        created_at=operation.updated_at,
    )
    files["ocr.json"] = repository.root / "captures" / capture_id / "ocr.json"
    files["ocr.json"].write_bytes(
        projection.model_dump_json(by_alias=True)
        .replace('"extraction_failed"', '"ocr_no_text"')
        .encode()
    )
    before = {name: path.read_bytes() for name, path in files.items()}
    assert all(b'"ocr_no_text"' in stored for stored in before.values())

    repository.initialize()
    expected = {**stored_failure, "code": "extraction_failed"}
    capture_error, event_errors = _capture_and_event_failures(client, capture_id)
    assert capture_error == expected
    assert event_errors == [expected]
    ocr = client.get(f"/v2/captures/{capture_id}/ocr")
    assert ocr.status_code == 200, ocr.text
    assert ocr.json()["failure"] == expected
    assert {name: path.read_bytes() for name, path in files.items()} == before


@pytest.mark.parametrize(
    "stored_code",
    [
        # 0.11.x, after a whole recording without speech.
        "extraction_no_text",
        # 0.10.x, for the same case.
        "progressive_no_text_at_sample",
    ],
)
def test_a_stored_recording_without_speech_reads_as_an_extraction_failure(
    client: TestClient, stored_code: str
) -> None:
    stored_failure = {
        "code": stored_code,
        "message": "No speech was heard in the audio.",
        "stage": "checkpoint",
        "retryable": False,
    }
    capture_id, files = _store_failure_as_an_older_runtime_did(
        client,
        CaptureSourceKind.RECORDING,
        OperationFailure.model_validate({**stored_failure, "code": "extraction_failed"}),
        stored_code,
    )
    before = {name: path.read_bytes() for name, path in files.items()}

    client.app.state.streaming_repository.initialize()
    expected = {**stored_failure, "code": "extraction_failed"}
    assert _capture_and_event_failures(client, capture_id) == (expected, [expected])
    assert {name: path.read_bytes() for name, path in files.items()} == before


@pytest.mark.parametrize(
    ("kind", "expected"),
    [(CaptureSourceKind.PDF, None), (CaptureSourceKind.RECORDING, 0)],
)
def test_a_0_10_document_partial_reads_without_media_time(
    client: TestClient, kind: CaptureSourceKind, expected: int | None
) -> None:
    capture_id, _candidate = _seed_host_capture(client, kind=kind)
    repository = client.app.state.streaming_repository
    operation = repository.get_capture(capture_id)
    path = repository.root / "captures" / capture_id / "partial.json"
    # 0.10.x wrote 0 on every partial, documents included.
    path.write_text(
        json.dumps(
            {
                "protocolVersion": "2",
                "captureId": capture_id,
                "source": operation.source.model_dump(mode="json", by_alias=True),
                "revision": 1,
                "coveredUntilMs": 0,
                "segments": [],
                "sourceText": "",
                "extractionEngine": None,
                "updatedAt": operation.updated_at.isoformat(),
            }
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()
    response = client.get(f"/v2/captures/{capture_id}/partial")
    assert response.status_code == 200, response.text
    if expected is None:
        assert "coveredUntilMs" not in response.json()
    else:
        assert response.json()["coveredUntilMs"] == expected
    assert path.read_bytes() == before


def test_historical_ocr_failure_metadata_and_events_remain_readable(client: TestClient) -> None:
    capture_id, _ = _seed_host_capture(client)
    repository = client.app.state.streaming_repository
    repository.fail_capture(
        capture_id,
        OperationFailure(
            code="dml_provider_unavailable",
            message="WindowsML OCR provider was unavailable.",
            stage="ocr",
        ),
    )
    directory = repository.root / "captures" / capture_id
    before = {
        path: path.read_bytes()
        for path in (directory / "metadata.json", directory / "events.jsonl")
    }
    repository.initialize()
    response = client.get(f"/v2/captures/{capture_id}")
    assert response.status_code == 200, response.text
    assert response.json()["error"]["code"] == "dml_provider_unavailable"
    assert response.json()["error"]["message"] == "WindowsML OCR provider was unavailable."
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    assert "dml_provider_unavailable" in events.text
    assert {path: path.read_bytes() for path in before} == before


def test_worker_failure_persists_complete_ocr_projection_before_get_route(
    client: TestClient,
) -> None:
    source = b"%PDF-1.7 worker failure fixture"
    digest = hashlib.sha256(source).hexdigest()
    service = client.app.state.streaming_capture_service

    class FailingExtractor:
        def sniff(self, _content: bytes) -> SniffedSource:
            return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

        async def extract(
            self, _content: bytes, capture_source, _cancel_event, *, ocr_progress=None
        ) -> CaptureExtractionOutcome:
            failure = OperationFailure(
                code="ocr_worker_timeout",
                message="OCR worker timed out before completing all pages.",
                stage="extraction",
                retryable=True,
            )
            projection = OcrPipeline(runtime_version=RUNTIME_VERSION).failed(
                capture_id=capture_source.sha256,
                source=capture_source,
                provenance=CaptureEngine(
                    engine="text-recognition",
                    model="pp-ocrv6-medium",
                    digest="sha256:" + "c" * 64,
                    device="directml",
                ),
                failure=failure,
                created_at=datetime.now(UTC),
                pages=[
                    OcrPageInput(
                        page=1,
                        text="completed page",
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                    OcrPageInput(
                        page=2,
                        text="",
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                        failure=failure,
                    ),
                ],
            )
            raise OcrExtractionFailure(failure=failure, projection=projection)

    service._extractor = FailingExtractor()  # type: ignore[assignment]
    opened = client.post(
        "/v2/ingestions",
        json={
            "clientRequestId": "api-stream-pdf-failure-open-1",
            "kind": "pdf",
            "fileName": "failure.pdf",
            "mediaType": "application/pdf",
            "totalBytes": len(source),
            "sourceSha256": digest,
        },
        headers={"X-Idempotency-Key": "api-stream-pdf-failure-open-1"},
    )
    assert opened.status_code == 201, opened.text
    ingestion_id = opened.json()["ingestionId"]
    uploaded = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=source,
        headers={
            "Content-Range": f"bytes 0-{len(source) - 1}/{len(source)}",
            "Digest": f"sha-256={digest}",
            "X-Idempotency-Key": "api-stream-pdf-failure-chunk-0",
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    finalized = client.post(
        f"/v2/ingestions/{ingestion_id}/finalize",
        json={"totalBytes": len(source), "sha256": digest},
    )
    assert finalized.status_code == 200, finalized.text
    started = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "api-stream-pdf-failure-capture-1",
            "ingestionId": ingestion_id,
            "structuringMode": "host",
        },
        headers={"X-Idempotency-Key": "api-stream-pdf-failure-capture-1"},
    )
    assert started.status_code == 202, started.text
    capture_id = started.json()["captureId"]

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    assert "event: failed" in events.text
    projection = client.get(f"/v2/captures/{capture_id}/ocr")
    assert projection.status_code == 200, projection.text
    payload = projection.json()
    assert [page["page"] for page in payload["pages"]] == [1, 2]
    assert [page["status"] for page in payload["pages"]] == ["recognized", "failed"]
    assert payload["failure"]["code"] == "ocr_worker_timeout"


def test_runtime_unavailable_persists_manifest_complete_projection_for_get_route(
    client: TestClient, monkeypatch
) -> None:
    class MissingRuntimeManager:
        worker_client = object()

        async def resolve_active_engine(self, _requirement_id: str) -> None:
            return None

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        client.app.state.settings.extraction,
        engine_manager=MissingRuntimeManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 3)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    client.app.state.streaming_capture_service._extractor = extractor
    source = b"%PDF-1.7 runtime unavailable after three-page manifest"
    capture_id = _start_pdf_capture(client, source, "runtime-unavailable")

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    assert "event: failed" in events.text
    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["processedPageCount"] == 3
    assert [page["page"] for page in payload["pages"]] == [1, 2, 3]
    assert [page["status"] for page in payload["pages"]] == ["failed"] * 3
    assert all(
        page["raster"]
        == {
            "width": 120,
            "height": 80,
            "scale": 2.0,
            "coordinateSystem": "pixel",
        }
        for page in payload["pages"]
    )
    assert payload["provenance"]["status"] == "unavailable"
    assert payload["provenance"]["reason"] == "model_unavailable"
    assert payload["failure"]["code"] == "ocr_runtime_unavailable"


@pytest.mark.parametrize("completion_fails", [True, False])
def test_runtime_completion_publishes_only_after_successful_completion(
    client: TestClient, monkeypatch, tmp_path, completion_fails: bool
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )

    class PrivateProof:
        def validate_digest(self) -> None:
            return None

        def to_dict(self) -> dict[str, str]:
            return {"executionSha256": "0" * 64}

    class SuccessfulExtractor:
        def sniff(self, _content: bytes) -> SniffedSource:
            return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

        async def extract(
            self, content, source, cancel_event, *, pdf_page_numbers=None, ocr_progress=None
        ):
            del content, cancel_event, pdf_page_numbers
            segment = RawCaptureSegment(
                segment_id="page-1",
                order=0,
                locator=PageLocator(page=1),
                text="proof-backed page",
            )
            engine = CaptureEngine(
                engine="text-recognition",
                model="test-ocr-model",
                digest="sha256:" + "1" * 64,
                device="directml",
            )
            raw = RawCapture(
                source=source,
                segments=[segment],
                source_text=segment.text,
                extraction_engine=engine,
                created_at=datetime.now(UTC),
            )
            projection = OcrPipeline(runtime_version=RUNTIME_VERSION).build(
                capture_id=source.sha256,
                source=source,
                provenance=engine,
                created_at=datetime.now(UTC),
                pages=[
                    OcrPageInput(
                        page=1,
                        text=segment.text,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    )
                ],
            )
            return CaptureExtractionOutcome(
                raw=raw,
                ocr_projection=projection,
                _execution_proof=PrivateProof(),  # type: ignore[arg-type]
            )

    service._extractor = SuccessfulExtractor()

    completion_calls = 0

    def fail_completion(_capture_id: str) -> None:
        nonlocal completion_calls
        completion_calls += 1
        raise RuntimeError("synthetic completion persistence failure")

    if completion_fails:
        monkeypatch.setattr(service.repository, "complete_capture", fail_completion)
    source = b"%PDF-1.7 completion persistence failure"
    capture_id = _start_pdf_capture(
        client,
        source,
        "proof-completion-failure",
        structuring_mode="runtime",
    )

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    if completion_fails:
        assert "event: failed" in events.text
        assert completion_calls == 1
        assert not (root / "ocr-device-proof-v1.json").exists()
        assert not list(root.glob(".ocr-device-proof-*.tmp"))
    else:
        assert "event: completed" in events.text
        assert completion_calls == 0
        assert (root / "ocr-device-proof-v1.json").is_file()
        assert not list(root.glob(".ocr-device-proof-*.tmp"))


def _host_proof_candidate(raw: RawCapture) -> CaptureDocument:
    segment = raw.segments[0]
    return CaptureDocument(
        source=raw.source,
        raw_segments=raw.segments,
        blocks=[
            CaptureBlock(
                block_id="block-1",
                order=0,
                type="transcript",
                source_segment_id=segment.segment_id,
                locator=segment.locator,
                source_text=segment.text,
                target_text="host words translated",
            )
        ],
        source_text=raw.source_text,
        target_text="host words translated",
        extraction_engine=raw.extraction_engine,
        structuring_engine=CaptureEngine(
            engine="host-provider",
            model="test-model",
            digest="sha256:" + "b" * 64,
        ),
        created_at=raw.created_at,
        completed_at=raw.created_at + timedelta(seconds=1),
    )


def test_host_proof_publishes_before_successful_host_commit(client: TestClient, tmp_path) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-host-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )

    service._extractor = _HostProofExtractor("host proof page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host pending proof",
        "host-pending-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    _wait_for_proof_artifact(root)

    raw = service.repository.read_raw(capture_id)
    candidate = _host_proof_candidate(raw)
    committed = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        json=candidate.model_dump(mode="json", by_alias=True),
        headers={"X-Idempotency-Key": "host-proof-commit"},
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["status"] == "completed"
    _wait_for_proof_artifact(root)
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


def test_host_ocr_success_publishes_execution_proof_at_awaiting_structuring_once(
    client: TestClient,
) -> None:
    service = client.app.state.streaming_capture_service
    sink = InMemoryOcrExecutionEvidenceSink()
    service._execution_evidence_sink = sink
    structurer_calls = 0

    class ForbiddenStructurer:
        async def structure(self, *_args, **_kwargs):
            nonlocal structurer_calls
            structurer_calls += 1
            raise AssertionError("host OCR must not invoke the runtime structurer")

    service._structurer = ForbiddenStructurer()  # type: ignore[assignment]
    service._extractor = _HostProofExtractor("host OCR awaiting page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host OCR awaiting proof",
        "host-ocr-awaiting-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)

    raw = service.repository.read_raw(capture_id)
    assert raw.source_text == "host OCR awaiting page"
    projection = client.get(f"/v2/captures/{capture_id}/ocr")
    assert projection.status_code == 200, projection.text
    assert projection.json()["status"] == "completed"
    assert structurer_calls == 0
    assert len(sink.proofs) == 1
    assert sink.proofs[0][0] == capture_id

    cancelled = client.post(f"/v2/captures/{capture_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    deleted = client.delete(f"/v2/captures/{capture_id}")
    assert deleted.status_code == 204, deleted.text
    assert len(sink.proofs) == 1


def test_failed_host_ocr_never_publishes_success_execution_proof(client: TestClient) -> None:
    service = client.app.state.streaming_capture_service
    sink = InMemoryOcrExecutionEvidenceSink()
    service._execution_evidence_sink = sink
    source = b"%PDF-1.7 host OCR failure proof"

    class FailingExtractor:
        def sniff(self, _content: bytes) -> SniffedSource:
            return SniffedSource(CaptureSourceKind.PDF, "application/pdf")

        async def extract(self, _content, capture_source, _cancel_event, *, ocr_progress=None):
            failure = OperationFailure(
                code="ocr_worker_failed",
                message="OCR worker failed.",
                stage="extraction",
                retryable=True,
            )
            projection = OcrPipeline(runtime_version=RUNTIME_VERSION).failed(
                capture_id=capture_source.sha256,
                source=capture_source,
                provenance=CaptureEngine(
                    engine="text-recognition",
                    model="test-ocr-model",
                    digest="sha256:" + "1" * 64,
                    device="directml",
                ),
                failure=failure,
                created_at=datetime.now(UTC),
                pages=[],
            )
            raise OcrExtractionFailure(failure=failure, projection=projection)

    service._extractor = FailingExtractor()  # type: ignore[assignment]
    capture_id = _start_pdf_capture(
        client,
        source,
        "host-ocr-failure-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.FAILED)

    assert sink.proofs == []


@pytest.mark.parametrize("failure_point", ["raw", "projection", "transition"])
def test_host_ocr_checkpoint_requires_persistence_and_transition(
    client: TestClient, monkeypatch, failure_point: str
) -> None:
    service = client.app.state.streaming_capture_service
    sink = InMemoryOcrExecutionEvidenceSink()
    service._execution_evidence_sink = sink
    service._extractor = _HostProofExtractor(
        f"host OCR {failure_point} failure", with_projection=True
    )

    if failure_point == "raw":

        def fail_raw(_capture_id: str, _raw) -> None:
            raise RuntimeError("synthetic raw persistence failure")

        monkeypatch.setattr(service.repository, "write_raw", fail_raw)
    elif failure_point == "projection":
        original_write_projection = service.repository.write_ocr_projection
        projection_calls = 0

        def fail_projection(capture_id: str, projection) -> None:
            nonlocal projection_calls
            projection_calls += 1
            if projection_calls == 1:
                raise RuntimeError("synthetic OCR projection persistence failure")
            original_write_projection(capture_id, projection)

        monkeypatch.setattr(service.repository, "write_ocr_projection", fail_projection)
    else:

        def fail_transition(_capture_id: str) -> None:
            raise RuntimeError("synthetic awaiting_structuring transition failure")

        monkeypatch.setattr(service.repository, "mark_awaiting_structuring", fail_transition)

    capture_id = _start_pdf_capture(
        client,
        f"%PDF-1.7 host OCR {failure_point} failure".encode(),
        f"host-ocr-{failure_point}-failure",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.FAILED)

    assert sink.proofs == []


def test_cancel_before_host_ocr_checkpoint_publishes_no_execution_proof(
    client: TestClient,
) -> None:
    service = client.app.state.streaming_capture_service
    sink = InMemoryOcrExecutionEvidenceSink()
    service._execution_evidence_sink = sink
    extractor = _GatedHostProofExtractor("host OCR cancelled before checkpoint")
    service._extractor = extractor
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host OCR cancel before checkpoint",
        "host-ocr-cancel-before-checkpoint",
        structuring_mode="host",
    )

    assert extractor.entered.wait(timeout=5)
    assert service.get_capture(capture_id).status is CaptureStatus.EXTRACTING
    cancelled = client.post(f"/v2/captures/{capture_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert extractor.finished.wait(timeout=5)

    assert sink.proofs == []


@pytest.mark.parametrize("by_request", [False, True])
def test_delete_before_host_ocr_checkpoint_publishes_no_execution_proof(
    client: TestClient, by_request: bool
) -> None:
    service = client.app.state.streaming_capture_service
    sink = InMemoryOcrExecutionEvidenceSink()
    service._execution_evidence_sink = sink
    extractor = _GatedHostProofExtractor("host OCR deleted before checkpoint")
    service._extractor = extractor
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host OCR delete before checkpoint",
        "host-ocr-delete-before-checkpoint",
        structuring_mode="host",
    )

    assert extractor.entered.wait(timeout=5)
    assert service.get_capture(capture_id).status is CaptureStatus.EXTRACTING
    headers = {"X-Idempotency-Key": "host-ocr-delete-before-checkpoint-capture"}
    path = f"/v2/captures/{capture_id}"
    extractor.allow_shutdown.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            client.delete,
            _BY_REQUEST if by_request else path,
            headers=headers if by_request else {},
        )
        try:
            assert extractor.stopping.wait(timeout=5)
            assert not wait([pending], timeout=0.1).done
        finally:
            extractor.allow_shutdown.set()
        deleted = pending.result(timeout=5)
    assert deleted.status_code == 204, deleted.text
    assert extractor.finished.is_set()
    assert client.get(path).status_code == 404
    assert client.get(_BY_REQUEST, headers=headers).status_code == 404

    assert sink.proofs == []


def test_host_proof_commit_persistence_failure_preserves_checkpoint_artifact(
    client: TestClient, monkeypatch, tmp_path
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-host-commit-failure-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )
    service._extractor = _HostProofExtractor("host commit failure page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host commit failure proof",
        "host-commit-failure-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    candidate = _host_proof_candidate(service.repository.read_raw(capture_id))
    _wait_for_proof_artifact(root)

    def fail_commit(_capture_id: str, **_kwargs):
        raise RuntimeError("synthetic host commit persistence failure")

    monkeypatch.setattr(service.repository, "commit_host_result", fail_commit)
    with pytest.raises(RuntimeError, match="persistence failure"):
        service.commit_host_result_use_case.execute(
            capture_id, candidate, idempotency_key="host-commit-failure"
        )

    _wait_for_proof_artifact(root)
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


def test_host_proof_pull_session_keeps_checkpoint_artifact_before_final_batch_commit(
    client: TestClient, tmp_path
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-host-session-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )
    service._extractor = _HostProofExtractor("host pull session page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host pull session proof",
        "host-pull-session-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    _wait_for_proof_artifact(root)

    opened = client.post(
        f"/v2/captures/{capture_id}/structure/session",
        json={
            "targetLanguage": "fr",
            "profileId": "qwen3.5-0.8b-structure-v1",
            "providerCapability": {
                "provider": {
                    "engine": "ollama",
                    "model": "qwen3.5-0.8b-structure-v1",
                    "digest": "sha256:" + "b" * 64,
                },
                "schemaDialect": SCHEMA_DIALECT,
            },
            "schemaDialect": SCHEMA_DIALECT,
        },
        headers={"X-Idempotency-Key": "host-pull-session-proof-request"},
    )
    assert opened.status_code == 201, opened.text
    batch = client.get(f"/v2/captures/{capture_id}/structure/session/batches/0")
    assert batch.status_code == 200, batch.text
    batch_payload = batch.json()
    submitted = client.put(
        f"/v2/captures/{capture_id}/structure/session/batches/0",
        json={
            "batchDigest": batch_payload["batchDigest"],
            "blocks": [
                {
                    "sourceSegmentId": batch_payload["sourceSegmentIds"][0],
                    "type": "transcript",
                    "targetText": "host session translation",
                }
            ],
        },
        headers={"X-Idempotency-Key": "host-pull-session-proof-batch"},
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "completed"
    _wait_for_proof_artifact(root)
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


def test_host_proof_pull_session_validation_failure_keeps_checkpoint_artifact(
    client: TestClient, tmp_path
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-host-session-invalid-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )
    service._extractor = _HostProofExtractor("host invalid session page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host invalid session proof",
        "host-invalid-session-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    _wait_for_proof_artifact(root)

    request = {
        "targetLanguage": "fr",
        "profileId": "qwen3.5-0.8b-structure-v1",
        "providerCapability": {
            "provider": {
                "engine": "ollama",
                "model": "qwen3.5-0.8b-structure-v1",
                "digest": "sha256:" + "b" * 64,
            },
            "schemaDialect": SCHEMA_DIALECT,
        },
        "schemaDialect": SCHEMA_DIALECT,
    }
    opened = client.post(
        f"/v2/captures/{capture_id}/structure/session",
        json=request,
        headers={"X-Idempotency-Key": "host-invalid-session-request"},
    )
    assert opened.status_code == 201, opened.text
    batch = client.get(f"/v2/captures/{capture_id}/structure/session/batches/0")
    assert batch.status_code == 200, batch.text
    invalid = client.put(
        f"/v2/captures/{capture_id}/structure/session/batches/0",
        json={
            "batchDigest": batch.json()["batchDigest"],
            "blocks": [
                {
                    "sourceSegmentId": "not-a-raw-segment",
                    "type": "transcript",
                    "targetText": "invalid session output",
                }
            ],
        },
        headers={"X-Idempotency-Key": "host-invalid-session-batch"},
    )
    assert invalid.status_code == 422, invalid.text
    assert (root / "ocr-device-proof-v1.json").is_file()
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


def test_host_proof_validation_failure_preserves_checkpoint_artifact(
    client: TestClient, tmp_path
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / "acceptance-host-invalid-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )

    service._extractor = _HostProofExtractor("host invalid page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 host invalid proof",
        "host-invalid-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    _wait_for_proof_artifact(root)
    raw = service.repository.read_raw(capture_id)
    invalid = _host_proof_candidate(raw).model_copy(
        update={"source": raw.source.model_copy(update={"sha256": "0" * 64})}
    )

    response = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        json=invalid.model_dump(mode="json", by_alias=True),
        headers={"X-Idempotency-Key": "host-invalid-commit"},
    )
    assert response.status_code == 422, response.text
    assert service.get_capture(capture_id).status is CaptureStatus.FAILED
    assert (root / "ocr-device-proof-v1.json").is_file()
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


@pytest.mark.parametrize("action", ["failure", "cancel", "delete", "shutdown"])
def test_host_proof_abort_paths_do_not_duplicate_checkpoint_artifact(
    client: TestClient, tmp_path, action: str
) -> None:
    service = client.app.state.streaming_capture_service
    root = tmp_path / f"acceptance-host-{action}-run"
    root.mkdir()
    service._execution_evidence_sink = AcceptanceOcrExecutionEvidenceSink(
        root, preauthorized_root=root
    )

    service._extractor = _HostProofExtractor(f"host {action} page", with_projection=True)
    capture_id = _start_pdf_capture(
        client,
        f"%PDF-1.7 host {action} proof".encode(),
        f"host-{action}-proof",
        structuring_mode="host",
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    _wait_for_proof_artifact(root)

    if action == "failure":
        response = client.post(
            f"/v2/captures/{capture_id}/structure/failure",
            json={"code": "host_provider_failed", "message": "synthetic"},
            headers={"X-Idempotency-Key": "host-failure"},
        )
        assert response.status_code == 200, response.text
    elif action == "cancel":
        response = client.post(f"/v2/captures/{capture_id}/cancel")
        assert response.status_code == 200, response.text
    elif action == "delete":
        response = client.delete(f"/v2/captures/{capture_id}")
        assert response.status_code == 204, response.text
    else:
        asyncio.run(service.shutdown())

    assert (root / "ocr-device-proof-v1.json").is_file()
    assert not list(root.glob(".ocr-device-proof-*.tmp"))


def test_manifest_preflight_failure_is_typed_without_fabricated_pages(
    client: TestClient, monkeypatch
) -> None:
    class MissingRuntimeManager:
        worker_client = object()

        async def resolve_active_engine(self, _requirement_id: str) -> None:
            return None

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        client.app.state.settings.extraction,
        engine_manager=MissingRuntimeManager(),  # type: ignore[arg-type]
    )

    def fail_manifest(*_args, **_kwargs):
        raise ValueError("malformed source")

    monkeypatch.setattr(extractor, "_ocr_pdf_page_manifest", fail_manifest)
    client.app.state.streaming_capture_service._extractor = extractor
    source = b"%PDF-1.7 source manifest cannot be built"
    capture_id = _start_pdf_capture(client, source, "manifest-preflight-failure")

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    assert "event: failed" in events.text
    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["processedPageCount"] == 0
    assert payload["pages"] == []
    assert payload["failure"]["code"] == "ocr_source_preflight_failed"
    assert payload["provenance"]["status"] == "unavailable"


@pytest.mark.parametrize("mode", ["runtime", "host"])
def test_empty_pdf_capture_http_result_always_contains_a_document(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from capture_runtime.testing.deterministic_extractor import DeterministicCaptureExtractor

    class EmptyExtractor(DeterministicCaptureExtractor):
        def _fixture_text(self, *_args: object) -> str:
            return " \t\n"

    service = client.app.state.streaming_capture_service
    monkeypatch.setattr(service, "_extractor", EmptyExtractor(SystemClock()))
    capture_id = _start_pdf_capture(
        client, b"%PDF-1.7 blank source", "empty-pdf", structuring_mode=mode
    )
    _wait_for_capture_status(service, capture_id, CaptureStatus.COMPLETED)
    response = client.get(f"/v2/captures/{capture_id}/result")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["operation"]["status"] == "completed"
    assert payload["raw"]["segments"] == []
    assert payload["result"]["schemaVersion"] == "2"
    assert payload["result"]["rawSegments"] == payload["result"]["blocks"] == []
    assert payload["result"]["sourceText"] == payload["result"]["targetText"] == ""
    assert payload["result"]["structuringEngine"] is None
    events = service.repository.read_events(capture_id, after_sequence=0)
    assert all(event.stage != "awaiting_structuring" for event in events)


def test_streaming_service_persists_all_empty_ocr_projection_as_completed(
    client: TestClient,
) -> None:
    capture_id, _candidate = _seed_host_capture(client, kind=CaptureSourceKind.PDF)
    repository = client.app.state.streaming_repository
    operation = repository.get_capture(capture_id)
    assert operation.source is not None
    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).build(
        capture_id=capture_id,
        source=operation.source,
        provenance=CaptureEngine(
            engine="text-recognition",
            model="pp-ocrv6-medium",
            digest="sha256:" + "c" * 64,
            device="directml",
        ),
        created_at=datetime.now(UTC),
        pages=[
            OcrPageInput(
                page=1,
                text="",
                raster_width=120,
                raster_height=80,
                raster_scale=2,
            ),
            OcrPageInput(
                page=2,
                text="",
                raster_width=120,
                raster_height=80,
                raster_scale=2,
            ),
        ],
    )
    assert projection.failure is None
    assert projection.status.value == "completed"
    repository.write_ocr_projection(capture_id, projection)

    response = client.get(f"/v2/captures/{capture_id}/ocr")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["failure"] is None
    assert [page["status"] for page in payload["pages"]] == ["empty", "empty"]


def test_streaming_api_accepts_ordered_chunks_replays_sse_and_rejects_partial_before_worker(
    client: TestClient,
) -> None:
    ingestion_id, source_sha256 = _open(client)
    started = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "api-stream-capture-1",
            "ingestionId": ingestion_id,
            "structuringMode": "host",
            "startPolicy": "eager",
        },
        headers={"X-Idempotency-Key": "api-stream-capture-1"},
    )
    assert started.status_code == 202, started.text
    capture_id = started.json()["captureId"]
    assert started.json()["status"] == "waiting_input"

    first = b"abc"
    first_response = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=first,
        headers={
            "Content-Range": "bytes 0-2/6",
            "Digest": f"sha-256={hashlib.sha256(first).hexdigest()}",
            "X-Idempotency-Key": "api-stream-chunk-0",
        },
    )
    assert first_response.status_code == 200, first_response.text
    assert first_response.json()["nextOffset"] == 3

    duplicate = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=first,
        headers={
            "Content-Range": "bytes 0-2/6",
            "Digest": f"sha-256={hashlib.sha256(first).hexdigest()}",
            "X-Idempotency-Key": "api-stream-chunk-0-retry",
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["nextOffset"] == 3

    second = b"def"
    second_response = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/1",
        content=second,
        headers={
            "Content-Range": "bytes 3-5/6",
            "Digest": f"sha-256={hashlib.sha256(second).hexdigest()}",
            "X-Idempotency-Key": "api-stream-chunk-1",
        },
    )
    assert second_response.status_code == 200, second_response.text

    finalized = client.post(
        f"/v2/ingestions/{ingestion_id}/finalize",
        json={"totalBytes": 6, "sha256": source_sha256},
    )
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["status"] == "ready"
    assert finalized.json()["kind"] == "recording"

    capture = client.get(f"/v2/captures/{capture_id}")
    assert capture.status_code == 200
    assert capture.json()["status"] == "failed"
    assert capture.json()["kind"] == "recording"
    assert capture.json()["source"]["sha256"] == source_sha256

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200
    assert events.headers["content-type"].startswith("text/event-stream")
    assert [line for line in events.text.splitlines() if line.startswith("id: ")] == [
        "id: 1",
        "id: 2",
        "id: 3",
        "id: 4",
        "id: 5",
    ]
    assert "event: accepted" in events.text
    assert events.text.count("event: input_checkpoint") == 3
    assert TOKEN not in events.text

    replay = client.get(
        f"/v2/captures/{capture_id}/events",
        headers={"Last-Event-ID": "2"},
    )
    assert [line for line in replay.text.splitlines() if line.startswith("id: ")] == [
        "id: 3",
        "id: 4",
        "id: 5",
    ]

    partial = client.get(f"/v2/captures/{capture_id}/partial")
    assert partial.status_code == 409
    assert partial.json()["error"]["code"] == "partial_unavailable"


@pytest.mark.parametrize("historical", [False, True])
def test_streaming_api_processes_pdf_ocr_through_the_same_v2_sse_lifecycle(
    client: TestClient,
    historical: bool,
) -> None:
    source = b"%PDF-1.7\nCAPTURE_TEXT:ocr text from a PDF page"
    digest = hashlib.sha256(source).hexdigest()
    opened = client.post(
        "/v2/ingestions",
        json={
            "clientRequestId": "api-stream-pdf-open-1",
            "kind": "pdf",
            "fileName": "sample.pdf",
            "mediaType": "application/pdf",
            "totalBytes": len(source),
            "sourceSha256": digest,
        },
        headers={"X-Idempotency-Key": "api-stream-pdf-open-1"},
    )
    assert opened.status_code == 201, opened.text
    ingestion_id = opened.json()["ingestionId"]

    uploaded = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=source,
        headers={
            "Content-Range": f"bytes 0-{len(source) - 1}/{len(source)}",
            "Digest": f"sha-256={digest}",
            "X-Idempotency-Key": "api-stream-pdf-chunk-0",
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    finalized = client.post(
        f"/v2/ingestions/{ingestion_id}/finalize",
        json={"totalBytes": len(source), "sha256": digest},
    )
    assert finalized.status_code == 200, finalized.text
    assert finalized.json()["kind"] == "pdf"

    started = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "api-stream-pdf-capture-1",
            "ingestionId": ingestion_id,
            "structuringMode": "runtime",
            "startPolicy": "eager",
        },
        headers={"X-Idempotency-Key": "api-stream-pdf-capture-1"},
    )
    assert started.status_code == 202, started.text
    capture_id = started.json()["captureId"]

    events = client.get(f"/v2/captures/{capture_id}/events")
    assert events.status_code == 200, events.text
    assert "event: segment" in events.text
    assert "event: completed" in events.text
    completed = client.get(f"/v2/captures/{capture_id}").json()
    assert completed["status"] == "completed", completed
    assert completed["kind"] == "pdf"
    result = client.get(f"/v2/captures/{capture_id}/result")
    assert result.status_code == 200, result.text
    assert result.json()["raw"]["sourceText"] == "ocr text from a PDF page"
    if not historical:
        # A document has no media time: the partial leaves the key out.
        partial = client.get(f"/v2/captures/{capture_id}/partial")
        assert partial.status_code == 200, partial.text
        assert "coveredUntilMs" not in partial.json()
        stored_partial = (
            client.app.state.streaming_repository.root / "captures" / capture_id / "partial.json"
        )
        assert "coveredUntilMs" not in json.loads(stored_partial.read_bytes())
        return

    repository = client.app.state.streaming_repository
    directory = repository.root / "captures" / capture_id
    raw = RawCapture.model_validate(result.json()["raw"])
    repository.write_ocr_projection(
        capture_id,
        OcrPipeline(runtime_version=RUNTIME_VERSION).build(
            capture_id=capture_id,
            source=raw.source,
            provenance=CaptureEngine(
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest="sha256:" + "a" * 64,
                device="directml",
            ),
            created_at=raw.created_at,
            pages=[
                OcrPageInput(
                    page=1,
                    text=raw.source_text,
                    raster_width=100,
                    raster_height=80,
                    raster_scale=2,
                    boxes=((4, 5, 20, 10),),
                    region_confidences=(0.91,),
                )
            ],
        ),
    )
    for filename in ("raw.json", "result.json", "partial.json", "ocr.json"):
        path = directory / filename
        payload = json.loads(path.read_bytes())
        if filename == "ocr.json":
            payload["pageCount"] = payload.pop("processedPageCount")
            payload["contractSha256"] = payload.pop("contractSetSha256")
            for projection in (payload, *payload["pages"]):
                projection["provenance"].update(
                    engine="windowsml-ocr",
                    model="pp-ocrv6-medium-windowsml",
                    device="windowsml-dml",
                    profileId="capture-workbench-ocr-pipeline-v1",
                )
        else:
            payload["extractionEngine"].update(
                engine="windowsml-ocr", model="deterministic-windowsml-v1"
            )
            if filename != "partial.json":
                payload["recognitionIssues"] = []
                payload.pop("suggestedRequirementIds", None)
                payload["suggestedUnits"] = [
                    "windowsml-ocr",
                    "ollama-runtime",
                    "capture-ollama-model",
                ]
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    before = {path: path.read_bytes() for path in directory.iterdir() if path.is_file()}
    repository.initialize()
    assert client.get(f"/v2/captures/{capture_id}").json() == completed
    assert "event: completed" in client.get(f"/v2/captures/{capture_id}/events").text
    for route in ("raw", "partial", "ocr", "result"):
        response = client.get(f"/v2/captures/{capture_id}/{route}")
        assert response.status_code == 200, response.text
        payload = response.json()
        stored = json.loads(before[directory / f"{route}.json"])
        if route == "ocr":
            for projection in (payload, *payload["pages"]):
                identity = projection["provenance"]
                assert (identity["engine"], identity["model"], identity["device"]) == (
                    "text-recognition",
                    "pp-ocrv6-medium",
                    "directml",
                )
            assert payload["provenance"]["modelDigest"] == stored["provenance"]["modelDigest"]
            assert payload["processedPageCount"] == stored["pageCount"]
            assert payload["contractSetSha256"] == stored["contractSha256"]
            assert "pageCount" not in payload
            assert "contractSha256" not in payload
        else:
            documents = (payload["raw"], payload["result"]) if route == "result" else (payload,)
            for document in documents:
                identity = document["extractionEngine"]
                assert (identity["engine"], identity["model"], identity["device"]) == (
                    "text-recognition",
                    "deterministic-ocr-v1",
                    "fake",
                )
                assert "suggestedUnits" not in document
                if route != "partial":
                    assert "recognitionIssues" not in document
                    assert document["suggestedRequirementIds"] == [
                        "text-recognition",
                        "structuring-runtime",
                        "structuring-model",
                    ]
            assert (
                documents[-1]["extractionEngine"]["digest"] == stored["extractionEngine"]["digest"]
            )
    assert {path: path.read_bytes() for path in before} == before

    # Neither schema wrote an old key beside a current one, or one old key alone.
    ocr_path = directory / "ocr.json"
    historical_ocr = json.loads(before[ocr_path])
    for mixed in (
        {**historical_ocr, "processedPageCount": historical_ocr["pageCount"]},
        {key: value for key, value in historical_ocr.items() if key != "contractSha256"}
        | {"contractSetSha256": historical_ocr["contractSha256"]},
        {key: value for key, value in historical_ocr.items() if key != "contractSha256"},
    ):
        ocr_path.write_text(json.dumps(mixed, indent=2), encoding="utf-8")
        mixed_bytes = ocr_path.read_bytes()
        rejected = client.get(f"/v2/captures/{capture_id}/ocr")
        assert rejected.status_code != 200, rejected.text
        assert ocr_path.read_bytes() == mixed_bytes
    ocr_path.write_bytes(before[ocr_path])


def test_streaming_api_rejects_gap_checksum_and_invalid_cursor(client: TestClient) -> None:
    ingestion_id, _ = _open(client)
    data = b"abc"
    total_conflict = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=data,
        headers={
            "Content-Range": "bytes 0-2/99",
            "Digest": f"sha-256={hashlib.sha256(data).hexdigest()}",
            "X-Idempotency-Key": "api-stream-total-conflict",
        },
    )
    assert total_conflict.status_code == 409
    assert total_conflict.json()["error"]["code"] == "chunk_total_conflict"

    # An end at or past the total is a malformed range, whatever its size.
    for content_range, body in (("bytes 4-6/6", data), ("bytes 0-5/3", b"abcdef")):
        out_of_range = client.put(
            f"/v2/ingestions/{ingestion_id}/chunks/0",
            content=body,
            headers={
                "Content-Range": content_range,
                "Digest": f"sha-256={hashlib.sha256(body).hexdigest()}",
                "X-Idempotency-Key": "api-stream-out-of-range",
            },
        )
        assert out_of_range.status_code == 422, out_of_range.text
        assert out_of_range.json()["error"]["code"] == "invalid_chunk_headers"

    gap = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/1",
        content=data,
        headers={
            "Content-Range": "bytes 0-2/6",
            "Digest": f"sha-256={hashlib.sha256(data).hexdigest()}",
            "X-Idempotency-Key": "api-stream-gap",
        },
    )
    assert gap.status_code == 409
    assert gap.json()["error"]["code"] == "chunk_out_of_order"

    checksum = client.put(
        f"/v2/ingestions/{ingestion_id}/chunks/0",
        content=data,
        headers={
            "Content-Range": "bytes 0-2/6",
            "Digest": "sha-256=" + "0" * 64,
            "X-Idempotency-Key": "api-stream-checksum",
        },
    )
    assert checksum.status_code == 409
    assert checksum.json()["error"]["code"] == "chunk_checksum_mismatch"

    started = client.post(
        "/v2/captures",
        json={
            "clientRequestId": "api-stream-capture-cursor",
            "ingestionId": ingestion_id,
            "structuringMode": "host",
            "startPolicy": "eager",
        },
        headers={"X-Idempotency-Key": "api-stream-capture-cursor"},
    )
    assert started.status_code == 202
    invalid_cursor = client.get(
        f"/v2/captures/{started.json()['captureId']}/events",
        headers={"Last-Event-ID": "not-a-number"},
    )
    assert invalid_cursor.status_code == 422
    assert invalid_cursor.json()["error"]["code"] == "invalid_event_cursor"

    cancelled = client.post(f"/v2/captures/{started.json()['captureId']}/cancel")
    assert cancelled.status_code == 200

    assert (
        json.loads(
            client.get(f"/v2/captures/{started.json()['captureId']}/events")
            .text.split("data: ")[1]
            .split("\n", 1)[0]
        )["protocolVersion"]
        == "2"
    )


def test_streaming_api_allows_ingestion_cleanup(client: TestClient) -> None:
    ingestion_id, _ = _open(client)

    deleted = client.delete(f"/v2/ingestions/{ingestion_id}")

    assert deleted.status_code == 204
    assert client.get(f"/v2/ingestions/{ingestion_id}").status_code == 404


def test_v2_host_commit_and_failure_routes_preserve_terminal_semantics(
    client: TestClient,
) -> None:
    capture_id, candidate = _seed_host_capture(client)
    commit_headers = {"X-Idempotency-Key": "v2-host-commit-1"}

    committed = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        headers=commit_headers,
        json=candidate,
    )

    assert committed.status_code == 200, committed.text
    assert committed.json()["status"] == "completed"
    assert client.get(f"/v2/captures/{capture_id}/result").json()["result"]["targetText"] == (
        "host words translated"
    )
    repeated = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        headers=commit_headers,
        json=candidate,
    )
    assert repeated.status_code == 200
    conflict = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        headers={"X-Idempotency-Key": "v2-host-commit-2"},
        json=candidate,
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"

    failed_id, _ = _seed_host_capture(client)
    failed = client.post(
        f"/v2/captures/{failed_id}/structure/failure",
        headers={"X-Idempotency-Key": "v2-host-failure-1"},
        json={"code": "host_model_failed", "message": "Host model did not respond."},
    )

    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "failed"
    assert failed.json()["error"] == {
        "code": "host_model_failed",
        "message": "Host model did not respond.",
        "stage": "structuring",
        "retryable": False,
    }
    assert client.get(f"/v2/captures/{failed_id}/result").status_code == 409


def test_a_host_reported_failure_keeps_its_code_even_a_retired_runtime_code(
    client: TestClient,
) -> None:
    capture_id, _ = _seed_host_capture(client)
    # The host chooses its codes; one may equal a code the runtime retired.
    reported = client.post(
        f"/v2/captures/{capture_id}/structure/failure",
        headers={"X-Idempotency-Key": "host-failure-retired-code"},
        json={"code": "progressive_failed", "message": "Host model stopped."},
    )
    assert reported.status_code == 200, reported.text

    def failure_codes() -> tuple[str, list[str]]:
        capture = client.get(f"/v2/captures/{capture_id}").json()
        events = client.get(f"/v2/captures/{capture_id}/events").text
        failed = [
            json.loads(line.removeprefix("data: "))
            for line in events.splitlines()
            if line.startswith("data: ") and '"error"' in line
        ]
        return capture["error"]["code"], [
            event["error"]["code"] for event in failed if event["error"]
        ]

    assert failure_codes() == ("progressive_failed", ["progressive_failed"])
    metadata = (
        client.app.state.streaming_repository.root / "captures" / capture_id / "metadata.json"
    )
    before = metadata.read_bytes()
    client.app.state.streaming_repository.initialize()
    assert failure_codes() == ("progressive_failed", ["progressive_failed"])
    assert metadata.read_bytes() == before


def test_historical_host_commit_replays_with_new_recommendation_field(client: TestClient) -> None:
    capture_id, candidate = _seed_host_capture(client)
    headers = {"X-Idempotency-Key": "historical-host-commit"}
    route = f"/v2/captures/{capture_id}/structure/commit"
    committed = client.post(route, headers=headers, json=candidate)
    assert committed.status_code == 200, committed.text

    repository = client.app.state.streaming_repository
    directory = repository.root / "captures" / capture_id
    metadata_path = directory / "metadata.json"
    result_path = directory / "result.json"
    metadata = json.loads(metadata_path.read_bytes())
    result = json.loads(result_path.read_bytes())
    old_candidate = CaptureDocument.model_validate(candidate).model_dump(mode="json", by_alias=True)
    for payload in (result, old_candidate):
        payload["suggestedUnits"] = payload.pop("suggestedRequirementIds")
    metadata["commitFingerprint"] = hashlib.sha256(
        json.dumps(
            old_candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    result_path.write_text(json.dumps(result), encoding="utf-8")
    before = {path: path.read_bytes() for path in (metadata_path, result_path)}

    repository.initialize()
    replay = client.post(route, headers=headers, json=candidate)
    assert replay.status_code == 200, replay.text
    assert replay.json() == committed.json()
    invalid = client.post(
        route,
        headers=headers,
        json={**candidate, "suggestedRequirementIds": ["structuring-model"]},
    )
    assert invalid.status_code == 409
    assert {path: path.read_bytes() for path in before} == before


def test_interrupted_host_commit_preserves_historical_result(client: TestClient) -> None:
    capture_id, candidate = _seed_host_capture(client)
    repository = client.app.state.streaming_repository
    directory = repository.root / "captures" / capture_id
    result_path = directory / "result.json"
    result = CaptureDocument.model_validate(candidate).model_dump(mode="json", by_alias=True)
    result["suggestedUnits"] = result.pop("suggestedRequirementIds")
    result_path.write_text(json.dumps(result), encoding="utf-8")
    before = result_path.read_bytes()

    repository.initialize()
    committed = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        headers={"X-Idempotency-Key": "interrupted-host-commit"},
        json=candidate,
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["status"] == "completed"
    assert result_path.read_bytes() == before


def test_v2_host_commit_invalid_candidate_fails_the_capture(client: TestClient) -> None:
    capture_id, candidate = _seed_host_capture(client)
    invalid = {**candidate, "source": {**candidate["source"], "sha256": "0" * 64}}

    response = client.post(
        f"/v2/captures/{capture_id}/structure/commit",
        headers={"X-Idempotency-Key": "v2-host-invalid-1"},
        json=invalid,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_structure"
    operation = client.get(f"/v2/captures/{capture_id}").json()
    assert operation["status"] == "failed"
    assert operation["error"]["code"] == "structuring_invalid_output"
    assert client.get(f"/v2/captures/{capture_id}/partial").status_code == 409


_PROVIDER_UNAVAILABLE = "The structuring provider is unavailable."
_PROVIDER_SECRET = "super-secret-token"


class _UnavailableStructurer:
    engine_identity = None

    def __init__(self) -> None:
        self.calls = 0

    async def structure(self, _raw, *, target_language, cancel_event):
        del target_language, cancel_event
        self.calls += 1
        raise RuntimeUnavailableError(
            f"provider {_PROVIDER_SECRET} at http://127.0.0.1:11434/private"
        )


def _assert_requirement_unavailable(response) -> None:
    assert response.status_code == 503, response.text
    assert response.json() == {
        "error": {
            "code": "requirement_unavailable",
            "message": _PROVIDER_UNAVAILABLE,
        }
    }
    assert _PROVIDER_SECRET not in response.text
    assert "11434" not in response.text


def _assert_awaiting_structuring(client: TestClient, capture_id: str) -> None:
    operation = client.get(f"/v2/captures/{capture_id}").json()
    assert operation["status"] == "awaiting_structuring"
    assert operation["status"] != "structuring"
    assert not operation.get("error")


def test_structure_route_retries_after_the_provider_is_unavailable(client: TestClient) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)
    unavailable = _UnavailableStructurer()
    service._structurer = unavailable  # type: ignore[assignment]

    rejected = client.post(f"/v2/captures/{capture_id}/structure")

    _assert_requirement_unavailable(rejected)
    assert unavailable.calls == 1
    _assert_awaiting_structuring(client, capture_id)

    service._structurer = FakeCaptureStructuringProvider(service._clock)  # type: ignore[assignment]
    structured = client.post(f"/v2/captures/{capture_id}/structure")
    assert structured.status_code == 200, structured.text
    assert structured.json()["targetText"] == "host words"
    assert client.get(f"/v2/captures/{capture_id}").json()["status"] == "completed"


def test_structure_route_reports_a_missing_provider_as_requirement_unavailable(
    client: TestClient,
) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)
    service._structurer = None

    rejected = client.post(f"/v2/captures/{capture_id}/structure")

    _assert_requirement_unavailable(rejected)
    _assert_awaiting_structuring(client, capture_id)

    service._structurer = FakeCaptureStructuringProvider(service._clock)  # type: ignore[assignment]
    structured = client.post(f"/v2/captures/{capture_id}/structure")
    assert structured.status_code == 200, structured.text
    assert client.get(f"/v2/captures/{capture_id}").json()["status"] == "completed"


_STRUCTURING_INVALID = "Structuring output failed strict schema or provenance validation."
_PROVIDER_LEAK = "provider-secret-output-9f3c"
_CAPTURE_CANCELLED = "The capture was cancelled."


def _assert_structuring_invalid(response) -> None:
    assert response.status_code == 422, response.text
    assert response.json() == {
        "error": {
            "code": "structuring_invalid_output",
            "message": _STRUCTURING_INVALID,
        }
    }
    assert _PROVIDER_LEAK not in response.text
    assert "issues" not in response.text


def _complete_structure_with_fake_provider(client: TestClient, capture_id: str) -> None:
    service = client.app.state.streaming_capture_service
    service._structurer = FakeCaptureStructuringProvider(service._clock)  # type: ignore[assignment]
    structured = client.post(f"/v2/captures/{capture_id}/structure")
    assert structured.status_code == 200, structured.text
    assert structured.json()["targetText"] == "host words"
    assert client.get(f"/v2/captures/{capture_id}").json()["status"] == "completed"


class _InvalidOutputStructurer:
    engine_identity = None

    async def structure(self, _raw, *, target_language, cancel_event):
        del target_language, cancel_event
        return "{" + _PROVIDER_LEAK


class _MismatchedProvenance(FakeCaptureStructuringProvider):
    @property
    def engine_identity(self) -> CaptureEngine:
        return CaptureEngine(
            engine="other-structurer",
            model=_PROVIDER_LEAK,
            digest=f"sha256:{'c' * 64}",
            device="fake",
        )


def test_structure_route_releases_when_provider_output_is_invalid(client: TestClient) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)
    service._structurer = _InvalidOutputStructurer()  # type: ignore[assignment]

    rejected = client.post(f"/v2/captures/{capture_id}/structure")

    _assert_structuring_invalid(rejected)
    _assert_awaiting_structuring(client, capture_id)
    _complete_structure_with_fake_provider(client, capture_id)


def test_structure_route_releases_when_provider_provenance_does_not_match(
    client: TestClient,
) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)
    service._structurer = _MismatchedProvenance(service._clock)  # type: ignore[assignment]

    rejected = client.post(f"/v2/captures/{capture_id}/structure")

    _assert_structuring_invalid(rejected)
    _assert_awaiting_structuring(client, capture_id)
    _complete_structure_with_fake_provider(client, capture_id)


def test_structure_attempt_that_is_itself_cancelled_gives_the_capture_back(
    client: TestClient,
) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)

    class _NeverFinishes:
        engine_identity = None

        def __init__(self) -> None:
            self.entered = asyncio.Event()

        async def structure(self, _raw, *, target_language, cancel_event):
            del target_language, cancel_event
            self.entered.set()
            await asyncio.Event().wait()

    async def abandon_the_request() -> None:
        structurer = _NeverFinishes()
        service._structurer = structurer  # type: ignore[assignment]
        attempt = asyncio.create_task(service.structure(capture_id))
        await asyncio.wait_for(structurer.entered.wait(), timeout=5)
        # No cancel request: the request ends the way it does when the client
        # goes away or the runtime stops.
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt

    asyncio.run(abandon_the_request())

    _assert_awaiting_structuring(client, capture_id)
    _complete_structure_with_fake_provider(client, capture_id)


def test_structure_route_cancel_while_the_provider_is_working(client: TestClient) -> None:
    service = client.app.state.streaming_capture_service
    capture_id, _candidate = _seed_host_capture(client, structuring_mode=StructuringMode.RUNTIME)
    entered = threading.Event()

    class _WaitingStructurer:
        engine_identity = None

        async def structure(self, _raw, *, target_language, cancel_event):
            del target_language
            entered.set()
            await cancel_event.wait()
            raise asyncio.CancelledError

    service._structurer = _WaitingStructurer()  # type: ignore[assignment]
    outcome: dict[str, object] = {}

    def post_structure() -> None:
        try:
            outcome["response"] = client.post(f"/v2/captures/{capture_id}/structure")
        except (Exception, asyncio.CancelledError) as error:
            outcome["error"] = error

    worker = threading.Thread(target=post_structure, daemon=True)
    worker.start()
    try:
        assert entered.wait(timeout=5)
        # Through the route, as a client does: the cancel event belongs to the
        # application's event loop and is not woken from another thread.
        cancelled = client.post(f"/v2/captures/{capture_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
    finally:
        worker.join(timeout=5)
    assert not worker.is_alive()
    response = outcome.get("response")
    assert response is not None, outcome.get("error")
    assert response.status_code == 409, response.text
    assert response.json() == {
        "error": {
            "code": "invalid_capture_state",
            "message": _CAPTURE_CANCELLED,
        }
    }
    operation = client.get(f"/v2/captures/{capture_id}").json()
    assert operation["status"] == "cancelled"
    assert operation["status"] != "structuring"


class _ProgressReportingExtractor(_HostProofExtractor):
    async def extract(
        self, content, source, cancel_event, *, pdf_page_numbers=None, ocr_progress=None
    ):
        assert ocr_progress is not None
        ocr_progress(1, 2)
        return await super().extract(
            content, source, cancel_event, pdf_page_numbers=pdf_page_numbers
        )


def test_page_progress_persistence_failure_does_not_fail_ocr(
    client: TestClient, monkeypatch
) -> None:
    service = client.app.state.streaming_capture_service
    service._extractor = _ProgressReportingExtractor("progress write failure page")
    append_event = service.repository.append_event
    failed_writes: list[float | None] = []

    def failing_checkpoint(capture_id, *, event_type, stage, **kwargs):
        if event_type.value == "checkpoint" and stage == "extracting":
            failed_writes.append(kwargs.get("progress"))
            raise OSError("events.jsonl is locked")
        return append_event(capture_id, event_type=event_type, stage=stage, **kwargs)

    monkeypatch.setattr(service.repository, "append_event", failing_checkpoint)
    capture_id = _start_pdf_capture(
        client,
        b"%PDF-1.7 progress write failure",
        "progress-write-failure",
        structuring_mode="host",
    )

    _wait_for_capture_status(service, capture_id, CaptureStatus.AWAITING_STRUCTURING)
    assert failed_writes == [pytest.approx(0.45)]
    assert service.repository.read_raw(capture_id).source_text == "progress write failure page"


def test_a_transcript_longer_than_one_event_is_published_in_several(client: TestClient) -> None:
    repository = client.app.state.streaming_repository
    service = client.app.state.streaming_capture_service
    content = b"long-recording"
    digest = hashlib.sha256(content).hexdigest()
    ingestion = repository.create_ingestion(
        OpenIngestion(
            kind="recording",
            client_request_id=f"long-ingestion-{uuid4()}",
            file_name="sample.mp3",
            media_type="audio/mpeg",
            total_bytes=len(content),
            source_sha256=digest,
        )
    )
    repository.append_chunk(
        ingestion.ingestion_id,
        chunk_index=0,
        byte_offset=0,
        data=content,
        sha256=digest,
        max_chunk_bytes=4 * 1024 * 1024,
        declared_total_bytes=len(content),
    )
    repository.finalize_ingestion(ingestion.ingestion_id, total_bytes=len(content), sha256=digest)
    operation = repository.create_capture(
        StartCapture(
            client_request_id=f"long-capture-{uuid4()}",
            ingestion_id=ingestion.ingestion_id,
            structuring_mode=StructuringMode.HOST,
            identify_speakers=True,
        )
    )
    assert operation.source is not None
    segments = [
        RawCaptureSegment(
            segment_id=f"segment-{index + 1}",
            order=index,
            locator=TimeLocator(start_ms=index * 10, end_ms=index * 10 + 10),
            text=f"line {index}",
            speaker="SPEAKER_00",
        )
        for index in range(2_300)
    ]
    engine = CaptureEngine(
        engine="speech-recognition", model="test-model", digest=f"sha256:{'a' * 64}", device="cpu"
    )
    raw = RawCapture(
        source=operation.source,
        segments=segments,
        source_text="\n".join(segment.text for segment in segments),
        extraction_engine=engine,
        diarization_engine=CaptureEngine(
            engine="speaker-diarization", model="m", digest=f"sha256:{'b' * 64}", device="cpu"
        ),
        speakers=[CaptureSpeaker(speaker_id="SPEAKER_00")],
        created_at=datetime(2026, 8, 13, tzinfo=UTC),
    )
    requested: list[bool] = []

    class Extractor:
        def sniff(self, _content: bytes) -> SimpleNamespace:
            return SimpleNamespace(kind=CaptureSourceKind.RECORDING, media_type="audio/mpeg")

        async def extract(self, *_args: object, **options: object) -> SimpleNamespace:
            requested.append(options.get("identify_speakers") is True)
            return SimpleNamespace(
                raw=raw, ocr_projection=None, _execution_proof=None, duration_ms=23_000
            )

    service._extractor = Extractor()

    asyncio.run(
        service._extract_finalized_source(
            operation.capture_id,
            operation.source,
            CaptureSourceKind.RECORDING,
            repository.source_path(operation.ingestion_id),
            asyncio.Event(),
        )
    )

    assert requested == [True]
    counts = [
        len(event.segments)
        for event in repository.read_events(operation.capture_id, after_sequence=0)
        if event.event_type is CaptureEventType.SEGMENT
    ]
    assert counts == [1_000, 1_000, 300]
    partial = repository.read_partial(operation.capture_id)
    assert len(partial.segments) == 2_300
    # The completed batch recording covers the length the worker measured.
    assert partial.covered_until_ms == 23_000
    stored = repository.root / "captures" / operation.capture_id / "partial.json"
    assert json.loads(stored.read_bytes())["coveredUntilMs"] == 23_000


def test_streaming_api_source_size_policy_open_boundaries_and_rejection(
    settings_factory: Callable[..., RuntimeSettings],
) -> None:
    sixty_mib = 60 * 1024 * 1024
    fifty_mib = DOCUMENT_MAX_UPLOAD_BYTES
    settings = settings_factory(CAPTURE_MAX_UPLOAD_BYTES=str(sixty_mib))
    app_data_dir = Path(settings.app_data_dir)
    ingestions_root = app_data_dir / "jobs" / "streaming" / "ingestions"

    with TestClient(
        create_app(settings),
        base_url=f"http://127.0.0.1:{settings.port}",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        # 1. Audio: limit is 60 MiB
        audio_ok = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-audio-limit-ok",
                "fileName": "audio.mp3",
                "mediaType": "audio/mpeg",
                "kind": "recording",
                "totalBytes": sixty_mib,
            },
            headers={"X-Idempotency-Key": "open-audio-limit-ok"},
        )
        assert audio_ok.status_code == 201, audio_ok.text

        audio_rejected = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-audio-limit-exceeded",
                "fileName": "audio.mp3",
                "mediaType": "audio/mpeg",
                "kind": "recording",
                "totalBytes": sixty_mib + 1,
            },
            headers={"X-Idempotency-Key": "open-audio-limit-exceeded"},
        )
        assert audio_rejected.status_code == 422
        assert audio_rejected.json()["error"]["code"] == "validation_error"
        msg = audio_rejected.json()["error"]["message"]
        assert "size limit" in msg.lower()
        assert "audio.mp3" not in msg
        assert "/" not in msg and "\\" not in msg
        # No directory created for the rejected ingestion
        assert not (ingestions_root / "open-audio-limit-exceeded").exists()

        # Retry with same clientRequestId and valid size succeeds
        audio_retry = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-audio-limit-exceeded",
                "fileName": "audio.mp3",
                "mediaType": "audio/mpeg",
                "kind": "recording",
                "totalBytes": sixty_mib,
            },
            headers={"X-Idempotency-Key": "open-audio-limit-exceeded"},
        )
        assert audio_retry.status_code == 201, audio_retry.text

        # 2. PDF: limit is min(60 MiB, 50 MiB) = 50 MiB
        pdf_ok = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-pdf-limit-ok",
                "fileName": "doc.pdf",
                "mediaType": "application/pdf",
                "kind": "pdf",
                "totalBytes": fifty_mib,
            },
            headers={"X-Idempotency-Key": "open-pdf-limit-ok"},
        )
        assert pdf_ok.status_code == 201, pdf_ok.text

        pdf_rejected = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-pdf-limit-exceeded",
                "fileName": "doc.pdf",
                "mediaType": "application/pdf",
                "kind": "pdf",
                "totalBytes": fifty_mib + 1,
            },
            headers={"X-Idempotency-Key": "open-pdf-limit-exceeded"},
        )
        assert pdf_rejected.status_code == 422
        assert pdf_rejected.json()["error"]["code"] == "validation_error"
        pdf_msg = pdf_rejected.json()["error"]["message"]
        assert "size limit" in pdf_msg.lower()
        assert "doc.pdf" not in pdf_msg
        assert "/" not in pdf_msg and "\\" not in pdf_msg
        assert not (ingestions_root / "open-pdf-limit-exceeded").exists()

        pdf_retry = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-pdf-limit-exceeded",
                "fileName": "doc.pdf",
                "mediaType": "application/pdf",
                "kind": "pdf",
                "totalBytes": fifty_mib,
            },
            headers={"X-Idempotency-Key": "open-pdf-limit-exceeded"},
        )
        assert pdf_retry.status_code == 201, pdf_retry.text

        # 3. Image: limit is min(60 MiB, 50 MiB) = 50 MiB
        image_ok = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-image-limit-ok",
                "fileName": "pic.png",
                "mediaType": "image/png",
                "kind": "image",
                "totalBytes": fifty_mib,
            },
            headers={"X-Idempotency-Key": "open-image-limit-ok"},
        )
        assert image_ok.status_code == 201, image_ok.text

        image_rejected = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-image-limit-exceeded",
                "fileName": "pic.png",
                "mediaType": "image/png",
                "kind": "image",
                "totalBytes": fifty_mib + 1,
            },
            headers={"X-Idempotency-Key": "open-image-limit-exceeded"},
        )
        assert image_rejected.status_code == 422
        assert image_rejected.json()["error"]["code"] == "validation_error"
        img_msg = image_rejected.json()["error"]["message"]
        assert "size limit" in img_msg.lower()
        assert "pic.png" not in img_msg
        assert "/" not in img_msg and "\\" not in img_msg
        assert not (ingestions_root / "open-image-limit-exceeded").exists()

        image_retry = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "open-image-limit-exceeded",
                "fileName": "pic.png",
                "mediaType": "image/png",
                "kind": "image",
                "totalBytes": fifty_mib,
            },
            headers={"X-Idempotency-Key": "open-image-limit-exceeded"},
        )
        assert image_retry.status_code == 201, image_retry.text


def test_streaming_api_chunk_zero_audio_sniffing_and_cleanup(
    settings_factory: Callable[..., RuntimeSettings],
) -> None:
    sixty_mib = 60 * 1024 * 1024
    declared_total = DOCUMENT_MAX_UPLOAD_BYTES + 1000
    settings = settings_factory(CAPTURE_MAX_UPLOAD_BYTES=str(sixty_mib))
    app_data_dir = Path(settings.app_data_dir)

    with TestClient(
        create_app(settings),
        base_url=f"http://127.0.0.1:{settings.port}",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        # Open audio source with totalBytes > 50 MiB
        opened = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "audio-forged-pdf-open",
                "fileName": "memo.wav",
                "mediaType": "audio/wav",
                "kind": "recording",
                "totalBytes": declared_total,
            },
            headers={"X-Idempotency-Key": "audio-forged-pdf-open"},
        )
        assert opened.status_code == 201, opened.text
        ingestion_id = opened.json()["ingestionId"]
        ingestion_dir = app_data_dir / "jobs" / "streaming" / "ingestions" / ingestion_id

        # Chunk 0 contains PDF header: rejected at chunk 0
        pdf_chunk = b"%PDF-1.7 disguise in chunk 0"
        chunk_response = client.put(
            f"/v2/ingestions/{ingestion_id}/chunks/0",
            content=pdf_chunk,
            headers={
                "Content-Range": f"bytes 0-{len(pdf_chunk) - 1}/{declared_total}",
                "Digest": f"sha-256={hashlib.sha256(pdf_chunk).hexdigest()}",
                "X-Idempotency-Key": "audio-forged-chunk-0",
            },
        )
        assert chunk_response.status_code == 409
        assert chunk_response.json()["error"]["code"] == "chunk_rejected"

        # The rejected chunk is not stored.
        source_bin = ingestion_dir / "source.bin"
        assert source_bin.read_bytes() == b""

        # Same declared total with genuine audio signature is accepted
        valid_opened = client.post(
            "/v2/ingestions",
            json={
                "clientRequestId": "audio-genuine-wav-open",
                "fileName": "real.wav",
                "mediaType": "audio/wav",
                "kind": "recording",
                "totalBytes": declared_total,
            },
            headers={"X-Idempotency-Key": "audio-genuine-wav-open"},
        )
        assert valid_opened.status_code == 201, valid_opened.text
        valid_ingestion_id = valid_opened.json()["ingestionId"]
        valid_dir = app_data_dir / "jobs" / "streaming" / "ingestions" / valid_ingestion_id

        wav_header = (
            b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x44\xac\x00\x00"
            b"\x88\x58\x01\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        )
        valid_chunk = client.put(
            f"/v2/ingestions/{valid_ingestion_id}/chunks/0",
            content=wav_header,
            headers={
                "Content-Range": f"bytes 0-{len(wav_header) - 1}/{declared_total}",
                "Digest": f"sha-256={hashlib.sha256(wav_header).hexdigest()}",
                "X-Idempotency-Key": "audio-genuine-chunk-0",
            },
        )
        assert valid_chunk.status_code == 200, valid_chunk.text
        valid_source_bin = valid_dir / "source.bin"
        assert valid_source_bin.exists()
        assert valid_source_bin.read_bytes() == wav_header


def test_streaming_api_readiness_reports_configured_max_upload_bytes(
    settings_factory: Callable[..., RuntimeSettings],
) -> None:
    custom_limit = 77 * 1024 * 1024
    settings = settings_factory(CAPTURE_MAX_UPLOAD_BYTES=str(custom_limit))
    with TestClient(
        create_app(settings),
        base_url=f"http://127.0.0.1:{settings.port}",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        ready = client.get("/v2/health/ready")
        assert ready.status_code == 200, ready.text
        assert ready.json()["capabilities"]["maxUploadBytes"] == custom_limit


_BY_REQUEST = "/v2/captures/by-client-request-id"


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_capture_request_header_validation_and_unknown_key(client: TestClient, method: str) -> None:
    unauthorized = client.request(
        method,
        _BY_REQUEST,
        headers={"Authorization": "Bearer invalid-token", "X-Idempotency-Key": "unknown"},
    )
    assert unauthorized.status_code == 401
    for headers in ({}, {"X-Idempotency-Key": ""}, {"X-Idempotency-Key": "x" * 129}):
        response = client.request(method, _BY_REQUEST, headers=headers)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
    unknown = client.request(method, _BY_REQUEST, headers={"X-Idempotency-Key": "x" * 128})
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "capture_not_found"


def test_recover_lost_start_after_terminal_ingestion_cleanup(client: TestClient) -> None:
    source = b"%PDF-1.7 recovery"
    original = _finalized_pdf_ingestion(client, source, "original")
    key = "host/request?1"
    headers = {"X-Idempotency-Key": key}
    body = {
        "clientRequestId": key,
        "ingestionId": original,
        "structuringMode": "host",
        # Invalid for a PDF, giving a deterministic terminal failure.
        "expectedTerms": ["private-term"],
    }
    assert client.post("/v2/captures", json=body, headers=headers).status_code == 202
    found = client.get(_BY_REQUEST, headers=headers)
    assert found.status_code == 200
    capture_id = found.json()["captureId"]
    _wait_for_capture_status(
        client.app.state.streaming_capture_service, capture_id, CaptureStatus.FAILED
    )
    terminal = client.get(f"/v2/captures/{capture_id}").json()
    assert client.delete(f"/v2/ingestions/{original}").status_code == 204
    replay = {**body, "requireSpeechRecognitionGpu": False}
    assert client.post("/v2/captures", json=replay, headers=headers).json() == terminal

    replacement = _finalized_pdf_ingestion(client, source, "original")
    retry = {**replay, "ingestionId": replacement}
    conflict = client.post("/v2/captures", json=retry, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "capture_ingestion_mismatch"
    recovered = client.get(_BY_REQUEST, headers=headers)
    assert recovered.json() == terminal
    assert "private-term" not in recovered.text
    assert "expectedTerms" not in recovered.text

    for change in (
        {"structuringMode": "runtime"},
        {"targetLanguage": "en"},
        {"spokenLanguage": "zh"},
        {"expectedTerms": ["another-term"]},
        {"identifySpeakers": True},
        {"requireSpeechRecognitionGpu": True},
        {"pdfPageNumbers": [1]},
    ):
        rejected = client.post("/v2/captures", json={**retry, **change}, headers=headers)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "idempotency_conflict"

    changed_name = _finalized_pdf_ingestion(client, source, "renamed")
    assert client.delete(f"/v2/ingestions/{replacement}").status_code == 204
    changed_bytes = _finalized_pdf_ingestion(client, b"%PDF-1.7 RECOVERY", "original")
    for change in (
        {"ingestionId": changed_name},
        {"ingestionId": changed_bytes},
        {"ingestionId": replacement},
    ):
        rejected = client.post("/v2/captures", json={**retry, **change}, headers=headers)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "idempotency_conflict"

    deleted = client.delete(_BY_REQUEST, headers=headers)
    assert deleted.status_code == 204 and deleted.content == b""
    assert client.get(_BY_REQUEST, headers=headers).status_code == 404
    assert client.delete(_BY_REQUEST, headers=headers).status_code == 404
    assert client.get(f"/v2/captures/{capture_id}").status_code == 404


def test_delete_by_request_keeps_original_target_across_worker_wait(client: TestClient) -> None:
    service = client.app.state.streaming_capture_service
    repository = service.repository
    ingestion_id, _ = _open(client)
    request = StartCapture(
        client_request_id="reused", ingestion_id=ingestion_id, structuring_mode=StructuringMode.HOST
    )
    original = repository.create_capture(request).capture_id
    repository.create_capture(request.model_copy(update={"client_request_id": "shared"}))

    async def race() -> str:
        stopping = asyncio.Event()
        release = asyncio.Event()

        async def worker() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                stopping.set()
                await release.wait()

        service._tasks[original] = asyncio.create_task(worker())
        deletion = asyncio.create_task(service.delete_capture_by_client_request_id("reused"))
        try:
            await asyncio.wait_for(stopping.wait(), timeout=5)
            repository.delete_capture(original)
            replacement = repository.create_capture(request).capture_id
        finally:
            release.set()
            service._tasks.pop(original, None)
        with pytest.raises(StreamingRecordNotFoundError):
            await asyncio.wait_for(deletion, timeout=5)
        return replacement

    replacement = asyncio.run(race())
    assert replacement != original
    found = client.get(_BY_REQUEST, headers={"X-Idempotency-Key": "reused"})
    assert found.json()["captureId"] == replacement
    assert client.get(f"/v2/captures/{replacement}").status_code == 200


def test_delete_by_request_preserves_shared_upload_and_releases_key(client: TestClient) -> None:
    ingestion_id, _ = _open(client)

    def start(key: str) -> str:
        response = client.post(
            "/v2/captures",
            json={"clientRequestId": key, "ingestionId": ingestion_id, "structuringMode": "host"},
            headers={"X-Idempotency-Key": key},
        )
        assert response.status_code == 202
        return response.json()["captureId"]

    first = start("first")
    second = start("second")
    headers = {"X-Idempotency-Key": "first"}
    assert client.delete(_BY_REQUEST, headers=headers).status_code == 204
    assert client.get(f"/v2/captures/{second}").status_code == 200
    new = start("first")
    assert new != first
    assert client.get(_BY_REQUEST, headers=headers).json()["captureId"] == new
    assert client.delete(_BY_REQUEST, headers=headers).status_code == 204
    assert client.delete(f"/v2/captures/{second}").status_code == 204
    assert client.get(f"/v2/ingestions/{ingestion_id}").status_code == 404
