from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from capture_runtime_client import (
    CAPTURE_CONTRACT_SET_SHA256,
    CAPTURE_DOCUMENT_SCHEMA_SHA256,
    CAPTURE_RUNTIME_VERSION,
    CaptureAuthenticationError,
    CaptureOcrProjection,
    CaptureOperation,
    CaptureProtocolError,
    CaptureRecoveryError,
    CaptureRemoteError,
    CaptureRuntimeClient,
    CaptureRuntimeCompatibilityError,
    CaptureRuntimeError,
    CaptureUpload,
    InMemoryRuntimeTransport,
    RuntimeReady,
    validate_loopback_base_url,
)
from capture_runtime_client.contracts import CaptureDocument

SHARED_PERSPECTIVE_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "packages/capture-runtime/tests/fixtures/ocr-projection-v3-perspective.json"
)
SHARED_REFERENCED_INVALID_CORPUS_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "packages/capture-runtime/tests/fixtures/ocr-projection-v3-referenced-invalid-corpus.json"
)
SHARED_UNWRITTEN_LINES_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "packages/capture-runtime/tests/fixtures/ocr-unwritten-lines.json"
)
SHARED_PAGE_SELECTION_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "packages/capture-runtime/tests/fixtures/ocr-page-selection-v3.json"
)


def _shared_page_selection() -> dict[str, object]:
    fixture = json.loads(SHARED_PAGE_SELECTION_FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(fixture, dict)
    projection = fixture["projection"]
    projection["contractSetSha256"] = CAPTURE_CONTRACT_SET_SHA256
    projection["runtimeVersion"] = CAPTURE_RUNTIME_VERSION
    return fixture


def _shared_perspective_payload() -> dict[str, object]:
    payload = json.loads(SHARED_PERSPECTIVE_FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    payload["contractSetSha256"] = CAPTURE_CONTRACT_SET_SHA256
    payload["runtimeVersion"] = CAPTURE_RUNTIME_VERSION
    return payload


def _shared_referenced_invalid_corpus() -> list[dict[str, object]]:
    corpus = json.loads(SHARED_REFERENCED_INVALID_CORPUS_FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(corpus, dict)
    cases = corpus.get("cases")
    assert isinstance(cases, list)
    assert all(isinstance(case, dict) for case in cases)
    return cases


def _apply_referenced_invalid_mutation(
    payload: dict[str, object], invalid: dict[str, object]
) -> None:
    path = invalid["path"]
    assert isinstance(path, list) and all(isinstance(part, str) for part in path)
    parent = payload
    for part in path[:-1]:
        value = parent[part]
        assert isinstance(value, dict)
        parent = value
    field = path[-1]
    assert isinstance(field, str)
    if invalid["operation"] == "remove":
        parent.pop(field)
    else:
        parent[field] = invalid["value"]


def test_client_reads_an_empty_completed_document_and_enforces_structuring_provenance() -> None:
    now = "2026-11-30T00:00:00Z"
    source = {"fileName": "empty.png", "mediaType": "image/png", "bytes": 1, "sha256": "a" * 64}
    engine = {"engine": "text-recognition", "model": "test", "digest": "sha256:" + "b" * 64}
    raw = {
        "schemaVersion": "2",
        "diagnosticOnly": True,
        "source": source,
        "segments": [],
        "sourceText": "",
        "extractionEngine": engine,
        "createdAt": now,
    }
    document = {
        "schemaVersion": "2",
        "source": source,
        "rawSegments": [],
        "blocks": [],
        "sourceText": "",
        "targetText": "",
        "extractionEngine": engine,
        "structuringEngine": None,
        "createdAt": now,
        "completedAt": now,
    }
    operation = {
        "protocolVersion": "2",
        "captureId": "cap",
        "ingestionId": "ingestion",
        "kind": "image",
        "status": "completed",
        "partialRevision": 1,
        "lastEventSequence": 1,
        "source": source,
        "createdAt": now,
        "updatedAt": now,
        "completedAt": now,
    }
    client = CaptureRuntimeClient(
        transport=_transport(
            {
                ("GET", "/v2/captures/cap/result"): lambda request: httpx.Response(
                    200,
                    json={"operation": operation, "raw": raw, "result": document},
                    request=request,
                )
            }
        )
    )
    terminal = client.get_result("cap")
    assert terminal.operation.status.value == "completed"
    assert terminal.result.raw_segments == terminal.result.blocks == []
    assert terminal.result.source_text == terminal.result.target_text == ""
    assert terminal.result.structuring_engine is None
    with pytest.raises(ValidationError):
        CaptureDocument.model_validate({**document, "structuringEngine": engine})
    segment = {
        "segmentId": "s1",
        "order": 0,
        "locator": {"kind": "page", "page": 1},
        "text": "text",
    }
    block = {
        "blockId": "b1",
        "order": 0,
        "sourceSegmentId": "s1",
        "type": "paragraph",
        "locator": segment["locator"],
        "sourceText": "text",
        "targetText": "text",
    }
    with pytest.raises(ValidationError):
        CaptureDocument.model_validate(
            {
                **document,
                "rawSegments": [segment],
                "blocks": [block],
                "sourceText": "text",
                "targetText": "text",
            }
        )


def test_packaged_contract_set_hash_matches_runtime_asset() -> None:
    runtime_asset = (
        Path(__file__).resolve().parents[2]
        / "capture-runtime"
        / "src"
        / "capture_runtime"
        / "assets"
    )
    runtime_bundle = (runtime_asset / "contract-set.json").read_bytes()
    runtime_digest = (runtime_asset / "contract-set.sha256").read_text(encoding="ascii").strip()
    packaged = files("capture_runtime_client.private.assets")
    packaged_bundle = packaged.joinpath("contract-set.json").read_bytes()
    packaged_digest = packaged.joinpath("contract-set.sha256").read_text(encoding="ascii").strip()
    assert hashlib.sha256(runtime_bundle).hexdigest() == runtime_digest
    assert packaged_bundle == runtime_bundle
    assert packaged_digest == runtime_digest == CAPTURE_CONTRACT_SET_SHA256


def test_python_project_declares_the_packaged_contract_set_hash() -> None:
    project = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert (
        project["tool"]["capture_runtime_client"]["contract_set_sha256"]
        == CAPTURE_CONTRACT_SET_SHA256
    )


def test_bundled_contract_set_includes_speech_recognition_memory_exhausted() -> None:
    bundle = json.loads(
        files("capture_runtime_client.private.assets")
        .joinpath("contract-set.json")
        .read_text(encoding="utf-8")
    )
    assert {
        "code": "speech_recognition_memory_exhausted",
        "message": "Speech recognition ran out of memory.",
    } in bundle["failureCodes"]


def _ready(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "ready": True,
        "service": "capture-runtime",
        "apiVersion": "2.0",
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "captureDocumentSchemaVersion": "2",
        "capabilities": {
            "captureKinds": ["pdf"],
            "structuringModes": ["host"],
            "supportsCancellation": True,
            "supportsRawDiagnostics": True,
            "maxUploadBytes": 100,
            "maxChunkBytes": 1_048_576,
            "checkpointIntervalMs": 500,
            "heartbeatIntervalMs": 1_000,
            "stallTimeoutMs": 5_000,
            "supportsProgressiveRecording": True,
        },
    }
    payload.update(overrides)
    return payload


def _discovery_routes() -> dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]]:
    packaged = files("capture_runtime_client.private.assets")
    bundle = packaged.joinpath("contract-set.json").read_bytes()
    digest = hashlib.sha256(bundle).hexdigest()
    href = f"/meta/v2/contracts/sha256/{digest}"
    index = {
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetVersion": "2",
        "surfaces": [{"id": "v2"}],
        "sha256": digest,
        "href": href,
    }
    return {
        ("GET", "/v2/health/ready"): lambda request: httpx.Response(
            200, json=_ready(), request=request
        ),
        ("GET", "/meta/v2/contracts"): lambda request: httpx.Response(
            200, json=index, request=request
        ),
        ("GET", href): lambda request: httpx.Response(
            200,
            content=bundle,
            headers={"X-Contract-SHA256": digest, "ETag": f'"{digest}"'},
            request=request,
        ),
    }


def _transport(
    routes: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]],
) -> InMemoryRuntimeTransport:
    return InMemoryRuntimeTransport({**_discovery_routes(), **routes})


@pytest.mark.parametrize("page_numbers", [[1, 2], [2], [3, 7, 8, 20], range(2, 1001, 2)])
def test_capture_upload_accepts_and_freezes_ascending_source_pages(
    page_numbers: Sequence[int],
) -> None:
    upload = CaptureUpload(
        "scan.pdf",
        b"pdf-bytes",
        "pdf",
        media_type="application/pdf",
        pdf_page_numbers=page_numbers,
    )

    assert upload.pdf_page_numbers == tuple(page_numbers)


@pytest.mark.parametrize(
    "page_numbers",
    [(), (0,), (3, 3), (7, 3), (True,), (1.0,), "12", tuple(range(1, 502))],
)
def test_capture_upload_rejects_pages_that_are_not_ascending_source_pages(
    page_numbers: Sequence[int],
) -> None:
    with pytest.raises(ValueError, match="ascending order without duplicates|1 to 500"):
        CaptureUpload(
            "scan.pdf",
            b"pdf-bytes",
            "pdf",
            media_type="application/pdf",
            pdf_page_numbers=page_numbers,
        )


def test_start_capture_sends_a_non_contiguous_pdf_page_selection() -> None:
    content = b"pdf-bytes"
    digest = hashlib.sha256(content).hexdigest()

    def ingestion(
        request: httpx.Request,
        *,
        received: int,
        next_chunk: int,
        status: str = "open",
        finalized: str | None = None,
    ) -> httpx.Response:
        return httpx.Response(
            201 if next_chunk == 0 else 200,
            json={
                "protocolVersion": "2",
                "kind": "pdf",
                "ingestionId": "ingestion-1",
                "status": status,
                "fileName": "scan.pdf",
                "mediaType": "application/pdf",
                "totalBytes": len(content),
                "receivedBytes": received,
                "contiguousBytes": received,
                "nextChunkIndex": next_chunk,
                "nextOffset": received,
                "sourceSha256": digest,
                "finalizedSha256": finalized,
                "expiresAt": "2026-01-01T00:00:00+00:00",
            },
            request=request,
        )

    def start(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["pdfPageNumbers"] == [3, 7, 8, 20]
        assert payload["structuringMode"] == "runtime"
        return httpx.Response(
            202,
            json={
                "protocolVersion": "2",
                "captureId": "capture-1",
                "ingestionId": "ingestion-1",
                "kind": "pdf",
                "status": "extracting",
                "progress": 0.0,
                "partialRevision": 0,
                "lastEventSequence": 0,
                "source": None,
                "error": None,
                "createdAt": "2026-01-01T00:00:00+00:00",
                "updatedAt": "2026-01-01T00:00:00+00:00",
                "completedAt": None,
            },
            request=request,
        )

    transport = _transport(
        {
            ("POST", "/v2/ingestions"): lambda request: ingestion(
                request, received=0, next_chunk=0
            ),
            ("PUT", "/v2/ingestions/ingestion-1/chunks/0"): lambda request: ingestion(
                request, received=len(content), next_chunk=1
            ),
            ("POST", "/v2/ingestions/ingestion-1/finalize"): lambda request: ingestion(
                request,
                received=len(content),
                next_chunk=1,
                status="ready",
                finalized=digest,
            ),
            ("POST", "/v2/captures"): start,
        }
    )

    operation = CaptureRuntimeClient(transport=transport).start_capture(
        CaptureUpload(
            "scan.pdf",
            content,
            "pdf",
            media_type="application/pdf",
            pdf_page_numbers=(3, 7, 8, 20),
        ),
        client_request_id="request-page-1",
    )

    assert operation.capture_id == "capture-1"


def test_upload_path_forwards_the_structuring_mode_and_readiness_chunk_size(
    tmp_path: Path,
) -> None:
    content = b"0123456789abcdefghijklmnopqrstuvwxy"
    digest = hashlib.sha256(content).hexdigest()
    ranges: list[str] = []
    started: list[dict[str, object]] = []

    def ingestion(request: httpx.Request, *, received: int, status: str = "open") -> httpx.Response:
        return httpx.Response(
            201 if received == 0 else 200,
            json={
                "protocolVersion": "2",
                "kind": "pdf",
                "ingestionId": "ingestion-1",
                "status": status,
                "fileName": "scan.pdf",
                "mediaType": "application/pdf",
                "totalBytes": len(content),
                "receivedBytes": received,
                "contiguousBytes": received,
                "nextChunkIndex": len(ranges),
                "nextOffset": received,
                "sourceSha256": digest,
                "finalizedSha256": digest if status == "ready" else None,
                "expiresAt": "2026-01-01T00:00:00+00:00",
            },
            request=request,
        )

    def chunk(request: httpx.Request) -> httpx.Response:
        content_range = request.headers["content-range"]
        ranges.append(content_range)
        return ingestion(request, received=int(content_range.split("-")[1].split("/")[0]) + 1)

    def start(request: httpx.Request) -> httpx.Response:
        started.append(json.loads(request.content))
        return httpx.Response(
            202,
            json={
                "protocolVersion": "2",
                "captureId": "capture-1",
                "ingestionId": "ingestion-1",
                "kind": "pdf",
                "status": "extracting",
                "partialRevision": 0,
                "lastEventSequence": 0,
                "createdAt": "2026-01-01T00:00:00+00:00",
                "updatedAt": "2026-01-01T00:00:00+00:00",
            },
            request=request,
        )

    small_chunks = _ready()
    capabilities = small_chunks["capabilities"]
    assert isinstance(capabilities, dict)
    small_chunks["capabilities"] = {**capabilities, "maxChunkBytes": 16}
    transport = _transport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=small_chunks, request=request
            ),
            ("POST", "/v2/ingestions"): lambda request: ingestion(request, received=0),
            ("PUT", "/v2/ingestions/ingestion-1/chunks/0"): chunk,
            ("PUT", "/v2/ingestions/ingestion-1/chunks/1"): chunk,
            ("PUT", "/v2/ingestions/ingestion-1/chunks/2"): chunk,
            ("POST", "/v2/ingestions/ingestion-1/finalize"): lambda request: ingestion(
                request, received=len(content), status="ready"
            ),
            ("POST", "/v2/captures"): start,
        }
    )
    source = tmp_path / "scan.pdf"
    source.write_bytes(content)

    CaptureRuntimeClient(transport=transport).upload_path(
        source,
        source_kind="pdf",
        client_request_id="request-host",
        media_type="application/pdf",
        structuring_mode="host",
    )

    assert ranges == ["bytes 0-15/35", "bytes 16-31/35", "bytes 32-34/35"]
    assert started[0]["structuringMode"] == "host"


@pytest.mark.parametrize(
    ("spoken_language", "expected_terms"),
    [(None, None), ("ja", None), ("zh", ["霧禾環", "澄梧塔"])],
)
def test_start_capture_forwards_recording_options_when_given(
    spoken_language: str | None,
    expected_terms: list[str] | None,
) -> None:
    content = b"audio-bytes"
    digest = hashlib.sha256(content).hexdigest()
    sent: list[dict[str, object]] = []

    def ingestion(request: httpx.Request, *, received: int, status: str = "open") -> httpx.Response:
        return httpx.Response(
            201 if received == 0 else 200,
            json={
                "protocolVersion": "2",
                "kind": "recording",
                "ingestionId": "ingestion-1",
                "status": status,
                "fileName": "listening.mp3",
                "mediaType": "audio/mpeg",
                "totalBytes": len(content),
                "receivedBytes": received,
                "contiguousBytes": received,
                "nextChunkIndex": 1 if received else 0,
                "nextOffset": received,
                "sourceSha256": digest,
                "finalizedSha256": digest if status == "ready" else None,
                "expiresAt": "2026-01-01T00:00:00+00:00",
            },
            request=request,
        )

    def start(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            202,
            json={
                "protocolVersion": "2",
                "captureId": "capture-1",
                "ingestionId": "ingestion-1",
                "kind": "recording",
                "status": "extracting",
                "progress": 0.0,
                "partialRevision": 0,
                "lastEventSequence": 0,
                "source": None,
                "error": None,
                "createdAt": "2026-01-01T00:00:00+00:00",
                "updatedAt": "2026-01-01T00:00:00+00:00",
                "completedAt": None,
            },
            request=request,
        )

    transport = _transport(
        {
            ("POST", "/v2/ingestions"): lambda request: ingestion(request, received=0),
            ("PUT", "/v2/ingestions/ingestion-1/chunks/0"): lambda request: ingestion(
                request, received=len(content)
            ),
            ("POST", "/v2/ingestions/ingestion-1/finalize"): lambda request: ingestion(
                request, received=len(content), status="ready"
            ),
            ("POST", "/v2/captures"): start,
        }
    )

    CaptureRuntimeClient(transport=transport).start_capture(
        CaptureUpload(
            "listening.mp3",
            content,
            "recording",
            media_type="audio/mpeg",
            spoken_language=spoken_language,
            expected_terms=expected_terms,
        ),
        client_request_id="request-language-1",
    )

    assert sent[0].get("spokenLanguage") == spoken_language
    assert ("spokenLanguage" in sent[0]) is (spoken_language is not None)
    assert sent[0].get("expectedTerms") == expected_terms
    assert ("expectedTerms" in sent[0]) is (expected_terms is not None)


def _ocr_projection(*, status: str = "completed") -> dict[str, object]:
    engine = {
        "status": "resolved",
        "engine": "text-recognition",
        "model": "pp-ocrv6-medium",
        "modelDigest": f"sha256:{'a' * 64}",
        "device": "directml",
        "profileId": "ocr-pipeline-v1",
        "profileSpecSha256": "b" * 64,
    }
    source = {
        "sha256": "b" * 64,
        "fileName": "scan.pdf",
        "mediaType": "application/pdf",
        "bytes": 1024,
    }
    if status == "failed":
        return {
            "apiVersion": "2.0",
            "schemaVersion": "3",
            "captureId": "cap",
            "status": "failed",
            "pages": [],
            "processedPageCount": 0,
            "runtimeVersion": CAPTURE_RUNTIME_VERSION,
            "contractSetSha256": CAPTURE_CONTRACT_SET_SHA256,
            "source": None,
            "provenance": engine,
            "warnings": [],
            "failure": {
                "code": "ocr_unavailable",
                "message": "PaddleOCR is not available.",
                "stage": "ocr",
                "retryable": True,
            },
            "createdAt": "2026-01-01T00:00:00+00:00",
        }
    return {
        "apiVersion": "2.0",
        "schemaVersion": "3",
        "captureId": "cap",
        "status": "completed",
        "source": source,
        "processedPageCount": 1,
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetSha256": CAPTURE_CONTRACT_SET_SHA256,
        "pages": [
            {
                "page": 1,
                "status": "recognized",
                "raster": {
                    "width": 1200,
                    "height": 1600,
                    "scale": 2,
                    "coordinateSystem": "pixel",
                },
                "text": "第一頁 法律文件",
                "boxes": [
                    {
                        "polygon": [
                            {"x": 10.5, "y": 20.25},
                            {"x": 310.75, "y": 12.5},
                            {"x": 320, "y": 80.5},
                            {"x": 5, "y": 90},
                        ],
                        "text": "蝚砌???瘜??辣",
                        "confidence": 0.98,
                    }
                ],
                "confidence": 0.98,
                "provenance": engine,
                "failure": None,
            }
        ],
        "provenance": engine,
        "warnings": [],
        "failure": None,
        "createdAt": "2026-01-01T00:00:00+00:00",
    }


def test_loopback_transport_and_handshake() -> None:
    def operation(path: str, **overrides: object) -> dict[str, object]:
        value: dict[str, object] = {
            "path": path,
            "method": "GET",
            "surface": "v2",
            "body": {"kind": "none"},
            "requiredHeaders": [],
            "idempotency": {"mode": "none", "header": None},
            "responseStatusCodes": [200],
        }
        value.update(overrides)
        return value

    bundle = {
        "contractSetVersion": "2",
        "schemaDialect": "https://json-schema.org/draft/2020-12/schema",
        "surfaces": [{"id": "v2"}],
        "schemas": [{"name": "CaptureDocument", "schemaSha256": CAPTURE_DOCUMENT_SCHEMA_SHA256}],
        "operations": [
            operation("/v2/health/ready"),
            operation(
                "/v2/captures",
                method="POST",
                body={"kind": "json"},
                requiredHeaders=["X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
            operation("/v2/runtime/requirements"),
            operation(
                "/v2/runtime/installations",
                method="POST",
                requiredHeaders=["X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
            operation("/v2/runtime/structuring-model-options"),
            operation(
                "/v2/runtime/structuring-model-installations",
                method="POST",
                requiredHeaders=["X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
            operation(
                "/v2/ingestions/{ingestion_id}/chunks/{chunk_index}",
                method="PUT",
                body={"kind": "binary"},
                requiredHeaders=["Content-Range", "Digest", "X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
            operation(
                "/v2/captures/{capture_id}/events",
                mediaType="text/event-stream",
                optionalHeaders=["Last-Event-ID"],
                streaming={"kind": "sse", "lastEventIdHeader": "Last-Event-ID"},
            ),
            operation("/v2/captures/{capture_id}/raw"),
            operation(
                "/v2/captures/{capture_id}/ocr",
                responseSchema="CaptureOcrProjection",
            ),
            operation("/v2/captures/{capture_id}/result"),
            operation(
                "/v2/captures/{capture_id}/structure/session",
                method="POST",
                body={"kind": "json"},
                requiredHeaders=["X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
            operation(
                "/v2/captures/{capture_id}/structure/session/batches/{batch_index}",
                method="GET",
            ),
            operation(
                "/v2/captures/{capture_id}/structure/session/batches/{batch_index}",
                method="PUT",
                body={"kind": "json"},
                requiredHeaders=["X-Idempotency-Key"],
                idempotency={"mode": "required", "header": "X-Idempotency-Key"},
            ),
        ],
        "problems": [],
        "failureCodes": [],
        "invariants": [],
    }
    bundle_bytes = json.dumps(bundle, separators=(",", ":"), sort_keys=True).encode()
    digest = hashlib.sha256(bundle_bytes).hexdigest()
    index = {
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetVersion": "2",
        "surfaces": [{"id": "v2"}],
        "sha256": digest,
        "href": f"/meta/v2/contracts/sha256/{digest}",
    }
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(), request=request
            ),
            ("GET", "/meta/v2/contracts"): lambda request: httpx.Response(
                200, json=index, request=request
            ),
            ("GET", index["href"]): lambda request: httpx.Response(
                200,
                content=bundle_bytes,
                headers={"X-Contract-SHA256": digest, "ETag": f'"{digest}"'},
                request=request,
            ),
        }
    )
    client = CaptureRuntimeClient(transport=transport, allowed_contract_set_sha256=[digest])
    ready = client.handshake()
    assert isinstance(ready, RuntimeReady)
    assert client.discover().capture_document_schema_sha256 == CAPTURE_DOCUMENT_SCHEMA_SHA256


def test_contract_bundle_needs_its_job_failure_codes() -> None:
    from capture_runtime_client._discovery import validate_contract_bundle

    bundle = {
        "contractSetVersion": "2",
        "schemaDialect": "https://json-schema.org/draft/2020-12/schema",
        "surfaces": [{"id": "v2"}],
        "schemas": [],
        "operations": [],
        "problems": [],
        "invariants": [],
    }
    with pytest.raises(CaptureProtocolError, match="failureCodes"):
        validate_contract_bundle(bundle, "0" * 64)


def test_compatibility_failure_is_machine_readable() -> None:
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(apiVersion="1.0"), request=request
            )
        }
    )
    with pytest.raises(CaptureRuntimeCompatibilityError):
        CaptureRuntimeClient(transport=transport).handshake()


def _derived_runtime_version(
    *, major_delta: int = 0, minor_delta: int = 0, patch_delta: int = 0
) -> str:
    major_text, minor_text, patch_and_suffix = CAPTURE_RUNTIME_VERSION.split(".", 2)
    patch = int(patch_and_suffix.split("-", 1)[0].split("+", 1)[0])
    return f"{int(major_text) + major_delta}.{int(minor_text) + minor_delta}.{patch + patch_delta}"


@pytest.mark.parametrize(
    ("runtime_version", "accepted"),
    [
        (_derived_runtime_version(patch_delta=1), True),
        (f"{_derived_runtime_version(patch_delta=1)}-rc.1", False),
        (f"{_derived_runtime_version(patch_delta=1)}+build.2", False),
        (_derived_runtime_version(minor_delta=1), False),
        (_derived_runtime_version(major_delta=1), False),
        ("not-a-version", False),
        ("1.2", False),
    ],
)
def test_handshake_checks_runtime_major_minor(runtime_version: str, accepted: bool) -> None:
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(runtimeVersion=runtime_version), request=request
            )
        }
    )
    client = CaptureRuntimeClient(transport=transport)
    if accepted:
        assert client.handshake().runtime_version == runtime_version
    else:
        with pytest.raises(
            CaptureRuntimeCompatibilityError,
            match=(
                rf"runtime version {re.escape(runtime_version)} is incompatible with "
                rf"client runtime version {re.escape(CAPTURE_RUNTIME_VERSION)}"
            ),
        ):
            client.handshake()


@pytest.mark.parametrize(
    ("mode", "reason", "accepted"),
    [
        ("gpu", None, True),
        ("cpu-fallback", "gpu_provider_unavailable", True),
        ("gpu-dml", None, False),
        ("cpu-fallback", "dml_provider_unavailable", False),
    ],
)
def test_handshake_requires_current_ocr_compute_names(
    mode: str, reason: str | None, accepted: bool
) -> None:
    compute = {
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetSha256": CAPTURE_CONTRACT_SET_SHA256,
        "mode": mode,
        "adapterClass": "dedicated",
        "reasonCode": reason,
        "userNoticeRequired": reason is not None,
        "noticeCode": "ocr_cpu_fallback" if reason else None,
    }
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(ocrCompute=compute), request=request
            )
        }
    )
    client = CaptureRuntimeClient(transport=transport)
    if accepted:
        ocr_compute = client.handshake().ocr_compute
        assert ocr_compute is not None
        assert ocr_compute.model_dump(mode="json", by_alias=True, exclude_unset=True) == compute
    else:
        with pytest.raises(CaptureProtocolError):
            client.handshake()


def test_get_ocr_maps_completed_and_failed_page_projections() -> None:
    completed = _ocr_projection()
    failed = _ocr_projection(status="failed")
    transport = _transport(
        {
            ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                200, json=completed, request=request
            )
        }
    )
    result = CaptureRuntimeClient(transport=transport).get_ocr("cap")
    assert isinstance(result, CaptureOcrProjection)
    assert result.pages[0].provenance is not None
    assert result.pages[0].provenance.engine == "text-recognition"
    assert [(point.x, point.y) for point in result.pages[0].boxes[0].polygon] == [
        (10.5, 20.25),
        (310.75, 12.5),
        (320, 80.5),
        (5, 90),
    ]

    failed_transport = _transport(
        {
            ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                200, json=failed, request=request
            )
        }
    )
    failed_result = CaptureRuntimeClient(transport=failed_transport).get_ocr("cap")
    assert failed_result.status.value == "failed"
    assert failed_result.failure is not None
    assert failed_result.failure.code == "ocr_unavailable"


@pytest.mark.parametrize(
    ("status_code", "code", "error_type"),
    [
        (401, "unauthorized", CaptureAuthenticationError),
        (403, "origin_not_allowed", CaptureRemoteError),
        (403, "forbidden_by_proxy", CaptureRemoteError),
        # The status decides: a 403 naming `unauthorized` is still a refusal.
        (403, "unauthorized", CaptureRemoteError),
        (404, "capture_not_found", CaptureRemoteError),
        (409, "ocr_unavailable", CaptureRemoteError),
    ],
)
def test_get_ocr_maps_auth_not_found_and_pending_errors(
    status_code: int, code: str, error_type: type[CaptureRuntimeError]
) -> None:
    transport = _transport(
        {
            ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                status_code,
                json={
                    "error": {
                        "code": code,
                        "message": "OCR is pending." if status_code == 409 else "OCR failed.",
                        "details": {
                            "retryable": status_code == 409,
                            **({"category": "authentication"} if status_code == 403 else {}),
                        },
                    }
                },
                request=request,
            )
        }
    )
    with pytest.raises(error_type) as caught:
        CaptureRuntimeClient(transport=transport).get_ocr("cap")
    assert caught.value.status_code == status_code
    assert caught.value.code == code
    if status_code == 403:
        # A refused origin is an authorization error, never a bad token.
        assert not isinstance(caught.value, CaptureAuthenticationError)
        assert caught.value.category == "authorization"


def test_generated_ocr_model_rejects_invalid_box_and_projection_state() -> None:
    assert CaptureOcrProjection.model_fields["pages"].is_required()
    unavailable = {
        "status": "unavailable",
        "profileId": "ocr-pipeline-v1",
        "profileSpecSha256": "b" * 64,
        "reason": "model_unavailable",
    }
    failed_with_unavailable = _ocr_projection(status="failed")
    failed_with_unavailable["provenance"] = unavailable
    failed_result = CaptureRuntimeClient(
        transport=_transport(
            {
                ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                    200, json=failed_with_unavailable, request=request
                )
            }
        )
    ).get_ocr("cap")
    assert failed_result.provenance.status == "unavailable"

    unresolved_model_digest = _ocr_projection()
    unresolved_provenance = unresolved_model_digest["provenance"]
    unresolved_pages = unresolved_model_digest["pages"]
    assert isinstance(unresolved_provenance, dict)
    assert isinstance(unresolved_pages, list) and isinstance(unresolved_pages[0], dict)
    unresolved_provenance["modelDigest"] = "sha256:" + "0" * 64
    unresolved_page_provenance = unresolved_pages[0]["provenance"]
    assert isinstance(unresolved_page_provenance, dict)
    unresolved_page_provenance["modelDigest"] = unresolved_provenance["modelDigest"]
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=unresolved_model_digest, request=request
                    )
                }
            )
        ).get_ocr("cap")

    completed_with_unavailable = _ocr_projection()
    completed_with_unavailable["provenance"] = unavailable
    completed_page = completed_with_unavailable["pages"][0]
    assert isinstance(completed_page, dict)
    completed_page["provenance"] = unavailable
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=completed_with_unavailable, request=request
                    )
                }
            )
        ).get_ocr("cap")

    invalid_box = _ocr_projection()
    page = invalid_box["pages"][0]
    assert isinstance(page, dict)
    boxes = page["boxes"]
    assert isinstance(boxes, list)
    boxes[0]["polygon"][0]["x"] = 1201
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=invalid_box, request=request
                    )
                }
            )
        ).get_ocr("cap")

    rectangle_only = _ocr_projection()
    rectangle_page = rectangle_only["pages"][0]
    assert isinstance(rectangle_page, dict)
    rectangle_page["boxes"] = [{"x": 10, "y": 20, "width": 300, "height": 60}]
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=rectangle_only, request=request
                    )
                }
            )
        ).get_ocr("cap")

    too_few_points = _ocr_projection()
    too_few_page = too_few_points["pages"][0]
    assert isinstance(too_few_page, dict)
    too_few_boxes = too_few_page["boxes"]
    assert isinstance(too_few_boxes, list) and isinstance(too_few_boxes[0], dict)
    too_few_boxes[0]["polygon"] = too_few_boxes[0]["polygon"][:3]
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=too_few_points, request=request
                    )
                }
            )
        ).get_ocr("cap")

    # A box is a region where text was recognized, so it never has empty text.
    empty_box_text = _ocr_projection()
    empty_box_page = empty_box_text["pages"][0]
    assert isinstance(empty_box_page, dict)
    empty_box_boxes = empty_box_page["boxes"]
    assert isinstance(empty_box_boxes, list) and isinstance(empty_box_boxes[0], dict)
    empty_box_boxes[0]["text"] = " "
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=empty_box_text, request=request
                    )
                }
            )
        ).get_ocr("cap")

    non_finite_point = _ocr_projection()
    non_finite_page = non_finite_point["pages"][0]
    assert isinstance(non_finite_page, dict)
    non_finite_boxes = non_finite_page["boxes"]
    assert isinstance(non_finite_boxes, list) and isinstance(non_finite_boxes[0], dict)
    non_finite_boxes[0]["polygon"][0]["x"] = float("nan")
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200,
                        content=json.dumps(non_finite_point, allow_nan=True).encode("utf-8"),
                        request=request,
                    )
                }
            )
        ).get_ocr("cap")

    completed_without_page_provenance = _ocr_projection()
    page = completed_without_page_provenance["pages"][0]
    assert isinstance(page, dict)
    del page["provenance"]
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200,
                        json=completed_without_page_provenance,
                        request=request,
                    )
                }
            )
        ).get_ocr("cap")

    completed_without_recognized_text = _ocr_projection()
    page = completed_without_recognized_text["pages"][0]
    assert isinstance(page, dict)
    page.update(
        {
            "status": "empty",
            "text": "",
            "boxes": [],
            "confidence": None,
            "provenance": None,
        }
    )
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200,
                        json=completed_without_recognized_text,
                        request=request,
                    )
                }
            )
        ).get_ocr("cap")

    page["provenance"] = completed_without_recognized_text["provenance"]
    projection = CaptureOcrProjection.model_validate(completed_without_recognized_text)
    assert projection.status.value == "completed"
    assert projection.failure is None
    assert [item.status.value for item in projection.pages] == ["empty"]

    missing_pages = _ocr_projection()
    del missing_pages["pages"]
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=missing_pages, request=request
                    )
                }
            )
        ).get_ocr("cap")

    completed_with_failure = _ocr_projection()
    completed_with_failure["failure"] = {
        "code": "ocr_unavailable",
        "message": "OCR failed.",
    }
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(
            transport=_transport(
                {
                    ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                        200, json=completed_with_failure, request=request
                    )
                }
            )
        ).get_ocr("cap")


def test_shared_perspective_corpus_has_python_parity_with_rectangle_nan_and_bounds_rejections() -> (
    None
):
    payload = _shared_perspective_payload()
    parsed = CaptureOcrProjection.model_validate(payload)
    assert [(point.x, point.y) for point in parsed.pages[0].boxes[0].polygon] == [
        (11.25, 20.5),
        (91.75, 18.0),
        (104.0, 61.25),
        (4.5, 64.0),
    ]

    rectangle = deepcopy(payload)
    rectangle["pages"][0]["boxes"] = [{"x": 4, "y": 18, "width": 100, "height": 46}]
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(rectangle)

    non_finite = deepcopy(payload)
    non_finite["pages"][0]["boxes"][0]["polygon"][0]["x"] = float("nan")
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(non_finite)

    out_of_bounds = deepcopy(payload)
    out_of_bounds["pages"][0]["boxes"][0]["polygon"][0]["x"] = 121
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(out_of_bounds)


def _with_unwritten_lines(corpus: dict[str, Any], **page: Any) -> dict[str, Any]:
    payload: Any = _shared_perspective_payload()
    payload["pages"][0]["boxes"][0]["text"] = corpus["boxText"]
    payload["pages"][0].update(page)
    return payload


def test_shared_unwritten_lines_corpus_has_python_parity_with_typescript() -> None:
    corpus = json.loads(SHARED_UNWRITTEN_LINES_FIXTURE.read_text(encoding="utf-8"))
    lines = corpus["unwrittenLines"]
    parsed = CaptureOcrProjection.model_validate(
        _with_unwritten_lines(corpus, unwrittenLines=lines)
    )
    found = parsed.pages[0].unwritten_lines
    assert [line.model_dump(mode="json", by_alias=True) for line in found] == lines
    position = found[1].text_position
    assert position is not None
    assert (position.box_index, position.offset) == (0, len(corpus["boxText"]))
    assert found[2].text_position is None

    for invalid in corpus["invalid"]:
        payload = _with_unwritten_lines(corpus, unwrittenLines=invalid["unwrittenLines"])
        with pytest.raises(ValidationError):
            CaptureOcrProjection.model_validate(payload)
    too_many = _with_unwritten_lines(corpus, unwrittenLines=[lines[2]] * 10_001)
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(too_many)

    # As earlier runtimes wrote a page.
    parsed = CaptureOcrProjection.model_validate(_with_unwritten_lines(corpus))
    assert parsed.pages[0].unwritten_lines == []


def test_shared_referenced_invalid_corpus_has_python_parity_with_typescript() -> None:
    corpus = _shared_referenced_invalid_corpus()
    assert len(corpus) == 12
    for invalid in corpus:
        base = (
            _shared_perspective_payload()
            if invalid["base"] == "completed"
            else _ocr_projection(status="failed")
        )
        _apply_referenced_invalid_mutation(base, invalid)
        with pytest.raises(ValidationError):
            CaptureOcrProjection.model_validate(base)


def test_shared_page_selection_keeps_source_page_numbers_like_typescript() -> None:
    fixture = _shared_page_selection()
    transport = _transport(
        {
            ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                200, json=fixture["projection"], request=request
            )
        }
    )

    result = CaptureRuntimeClient(transport=transport).get_ocr("cap")
    upload = CaptureUpload(
        "selected-pages.pdf",
        b"pdf-bytes",
        "pdf",
        media_type="application/pdf",
        pdf_page_numbers=fixture["pdfPageNumbers"],  # type: ignore[arg-type]
    )

    assert result.processed_page_count == 4
    assert [page.page for page in result.pages] == [3, 7, 8, 20]
    assert upload.pdf_page_numbers == (3, 7, 8, 20)
    for pages in fixture["invalidPdfPageNumbers"]:  # type: ignore[attr-defined]
        with pytest.raises(ValueError, match="ascending order without duplicates|1 to 500"):
            CaptureUpload(
                "selected-pages.pdf",
                b"pdf-bytes",
                "pdf",
                media_type="application/pdf",
                pdf_page_numbers=pages,
            )
    for order in fixture["invalidProjectionPageOrders"]:  # type: ignore[attr-defined]
        projection = deepcopy(fixture["projection"])
        for page, number in zip(projection["pages"], order, strict=True):  # type: ignore[index]
            page["page"] = number
        with pytest.raises(ValidationError, match="ascending source page order"):
            CaptureOcrProjection.model_validate(projection)


def test_loopback_validation_rejects_remote_or_credentials() -> None:
    assert validate_loopback_base_url(43123) == "http://127.0.0.1:43123"
    with pytest.raises(CaptureRuntimeError):
        validate_loopback_base_url("https://example.test:43123")
    with pytest.raises(CaptureRuntimeError):
        validate_loopback_base_url("http://localhost:43123")


def test_discovery_rejects_unknown_contract_set_hash() -> None:
    bundle = b'{"contractSetVersion":"2","schemas":[],"operations":[]}'
    digest = hashlib.sha256(bundle).hexdigest()
    index = {
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetVersion": "2",
        "surfaces": [{"id": "v2"}],
        "sha256": digest,
        "href": f"/meta/v2/contracts/sha256/{digest}",
    }
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(), request=request
            ),
            ("GET", "/meta/v2/contracts"): lambda request: httpx.Response(
                200, json=index, request=request
            ),
            ("GET", index["href"]): lambda request: httpx.Response(
                200, content=bundle, request=request
            ),
        }
    )
    with pytest.raises(CaptureRuntimeCompatibilityError, match="allowlisted"):
        CaptureRuntimeClient(transport=transport).discover()


def test_discovery_rejects_a_contract_index_with_the_retired_catalog_version() -> None:
    digest = "a" * 64
    index = {
        "catalogVersion": "2",
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetVersion": "2",
        "surfaces": [{"id": "v2"}],
        "sha256": digest,
        "href": f"/meta/v2/contracts/sha256/{digest}",
        "mediaType": "application/json",
    }
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(), request=request
            ),
            ("GET", "/meta/v2/contracts"): lambda request: httpx.Response(
                200, json=index, request=request
            ),
        }
    )
    with pytest.raises(CaptureProtocolError, match="outside the contract index"):
        CaptureRuntimeClient(transport=transport, allowed_contract_set_sha256=[digest]).discover()


def test_discovery_rejects_wrong_content_addressed_href() -> None:
    digest = "a" * 64
    index = {
        "runtimeVersion": CAPTURE_RUNTIME_VERSION,
        "contractSetVersion": "2",
        "surfaces": [{"id": "v2"}],
        "sha256": digest,
        "href": f"/meta/v2/contracts/sha256/{'b' * 64}",
    }
    transport = InMemoryRuntimeTransport(
        {
            ("GET", "/v2/health/ready"): lambda request: httpx.Response(
                200, json=_ready(), request=request
            ),
            ("GET", "/meta/v2/contracts"): lambda request: httpx.Response(
                200, json=index, request=request
            ),
        }
    )
    with pytest.raises(CaptureRuntimeCompatibilityError, match="href digest"):
        CaptureRuntimeClient(transport=transport, allowed_contract_set_sha256=[digest]).discover()


def test_error_taxonomy_preserves_remote_diagnostics() -> None:
    response = httpx.Response(
        409,
        json={
            "error": {
                "code": "new_problem",
                "message": "conflict",
                "details": {
                    "category": "conflict",
                    "retryable": True,
                    "issues": [{"location": ["id"], "message": "duplicate"}],
                    "requestId": "body-request",
                },
            }
        },
        headers={"X-Request-ID": "header-request"},
    )
    with pytest.raises(CaptureRemoteError) as caught:
        CaptureRuntimeClient(transport=_transport({})).get_capture("x")
    assert caught.value.status_code == 404

    with pytest.raises(CaptureRemoteError) as mapped:
        from capture_runtime_client.codec import decode_json

        decode_json(response)
    assert mapped.value.code == "new_problem"
    assert mapped.value.category == "conflict"
    assert mapped.value.retryable is True
    assert mapped.value.request_id == "header-request"
    assert mapped.value.issues[0]["message"] == "duplicate"

    unauthorized = httpx.Response(
        401,
        json={"error": {"code": "unauthorized", "message": "Bearer secret"}},
    )
    with pytest.raises(CaptureAuthenticationError):
        decode_json(unauthorized)


def test_malformed_json_and_sse_resume_are_protocol_safe() -> None:
    from capture_runtime_client.codec import decode_json

    with pytest.raises(CaptureProtocolError):
        decode_json(httpx.Response(200, content=b"not-json"))
    event = {
        "protocolVersion": "2",
        "eventId": "e1",
        "sequence": 2,
        "captureId": "cap",
        "kind": "recording",
        "eventType": "completed",
        "stage": "completed",
        "createdAt": "2026-01-01T00:00:00+00:00",
    }
    stream = f"id: 2\ndata: {json.dumps(event)}\n\n".encode()
    transport = _transport(
        {
            ("GET", "/v2/captures/cap/events"): lambda request: httpx.Response(
                200,
                content=stream,
                headers={"Content-Type": "text/event-stream"},
                request=request,
            )
        }
    )
    result = list(CaptureRuntimeClient(transport=transport).capture_events("cap", last_event_id=1))
    assert result[0].sequence == 2


def test_model_installation_operations_and_failure_idempotency_header() -> None:
    captured_headers: dict[str, str] = {}
    model_installation = {
        "installationId": "model-1",
        "optionId": "option-1",
        "status": "running",
        "progress": 0.5,
        "createdAt": "2026-01-01T00:00:00+00:00",
        "updatedAt": "2026-01-01T00:00:00+00:00",
    }
    job = {
        "protocolVersion": "2",
        "captureId": "cap",
        "ingestionId": "ingestion-1",
        "kind": "recording",
        "status": "failed",
        "progress": 1,
        "partialRevision": 0,
        "lastEventSequence": 1,
        "createdAt": "2026-01-01T00:00:00+00:00",
        "updatedAt": "2026-01-01T00:00:00+00:00",
        "completedAt": "2026-01-01T00:00:00+00:00",
    }

    def report(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json=job, request=request)

    started: list[tuple[str | None, object]] = []

    def start_model(request: httpx.Request) -> httpx.Response:
        started.append((request.headers.get("x-idempotency-key"), json.loads(request.content)))
        return httpx.Response(202, json=model_installation, request=request)

    transport = _transport(
        {
            ("POST", "/v2/runtime/structuring-model-installations"): start_model,
            ("GET", "/v2/runtime/structuring-model-installations/model-1"): lambda request: (
                httpx.Response(200, json=model_installation, request=request)
            ),
            (
                "POST",
                "/v2/runtime/structuring-model-installations/model-1/cancel",
            ): lambda request: httpx.Response(
                200,
                json={**model_installation, "status": "cancelled"},
                request=request,
            ),
            ("POST", "/v2/captures/cap/structure/failure"): report,
        }
    )
    client = CaptureRuntimeClient(transport=transport)
    assert (
        client.start_model_installation("option-1", idempotency_key="install-1").installation_id
        == model_installation["installationId"]
    )
    assert started == [("install-1", {"optionId": "option-1", "consent": True})]
    assert client.get_model_installation("model-1").status.value == "running"
    assert client.cancel_model_installation("model-1").status.value == "cancelled"
    client.report_structuring_failure(
        "cap", code="invalid", message="unable to structure", idempotency_key="failure-1"
    )
    assert captured_headers["x-idempotency-key"] == "failure-1"


def test_general_installation_does_not_take_the_structuring_model() -> None:
    requested: list[str] = []

    def start(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(500, request=request)

    client = CaptureRuntimeClient(
        transport=_transport({("POST", "/v2/runtime/installations"): start})
    )
    with pytest.raises(ValueError, match="start_model_installation"):
        client.start_installation(
            "structuring-model",  # type: ignore[arg-type]
            idempotency_key="model-request",
        )
    assert requested == []


def test_uninstall_requirement_deletes_its_installation_and_checks_the_reply() -> None:
    requirement = {
        "requirementId": "speech-recognition",
        "kind": "speech-recognition",
        "displayName": "Speech recognition",
        "status": "installable",
        "requiredFor": ["recording"],
        "installStrategy": "runtime-catalog",
        "downloadBytes": 1024,
    }
    replies: list[httpx.Response] = [
        httpx.Response(200, json=requirement),
        httpx.Response(200, json={**requirement, "installedAt": "2026-01-01T00:00:00+00:00"}),
        httpx.Response(
            409,
            json={
                "error": {
                    "code": "requirement_in_use",
                    "message": "An installation or capture is active.",
                    "details": {"category": "conflict", "retryable": False},
                }
            },
        ),
    ]
    methods: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return replies.pop(0)

    transport = _transport(
        {("DELETE", "/v2/runtime/requirements/speech-recognition/installation"): reply}
    )
    client = CaptureRuntimeClient(transport=transport)

    uninstalled = client.uninstall_requirement("speech-recognition")
    assert uninstalled.requirement_id == "speech-recognition"
    assert uninstalled.status.value == "installable"
    assert methods == ["DELETE"]
    with pytest.raises(CaptureProtocolError):
        client.uninstall_requirement("speech-recognition")
    with pytest.raises(CaptureRemoteError) as in_use:
        client.uninstall_requirement("speech-recognition")
    assert in_use.value.code == "requirement_in_use"


def test_public_python_sdk_is_v2_only_and_hides_generated_wire_module() -> None:
    import capture_runtime_client as sdk
    import capture_runtime_client.contracts as contracts

    generated_suffixes = ("V" + "1", "V" + "2")
    assert not any(name.endswith(generated_suffixes) for name in sdk.__all__)
    assert "generated_models" not in sdk.__dict__
    assert all(not name.endswith(generated_suffixes) for name in contracts.__all__)

    requested_paths: list[str] = []
    inner = _transport(
        {
            ("GET", "/v2/captures/cap/ocr"): lambda request: httpx.Response(
                200, json=_shared_perspective_payload(), request=request
            ),
            ("GET", "/v2/runtime/installations"): lambda request: httpx.Response(
                200, json={"items": []}, request=request
            ),
        }
    )

    class _RecordingTransport:
        def request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
            requested_paths.append(path)
            return inner.request(method, path, **kwargs)

        def stream(self, method: str, path: str, **kwargs: object) -> object:
            requested_paths.append(path)
            return inner.stream(method, path, **kwargs)

    client = CaptureRuntimeClient(transport=_RecordingTransport())
    client.handshake()
    client.discover()
    client.get_ocr("cap")
    client.list_installations()

    assert requested_paths
    assert all(path.startswith(("/v2/", "/meta/v2/")) for path in requested_paths)
    assert not any("/v" + "1/" in path for path in requested_paths)


def test_retry_policy_retries_idempotent_requests_only() -> None:
    attempts = 0

    def ready(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                503,
                json={"error": {"code": "busy", "message": "retry"}},
                request=request,
            )
        return httpx.Response(200, json=_ready(), request=request)

    transport = InMemoryRuntimeTransport({("GET", "/v2/health/ready"): ready})
    result = CaptureRuntimeClient(transport=transport, max_retries=1).handshake()
    assert result.ready is True
    assert attempts == 2

    post_attempts = 0

    def non_idempotent(request: httpx.Request) -> httpx.Response:
        nonlocal post_attempts
        post_attempts += 1
        return httpx.Response(
            503,
            json={"error": {"code": "busy", "message": "retry"}},
            request=request,
        )

    transport = _transport({("POST", "/v2/captures/cap/cancel"): non_idempotent})
    with pytest.raises(CaptureRemoteError):
        CaptureRuntimeClient(transport=transport, max_retries=2).cancel_capture("cap")
    assert post_attempts == 1

    keyed_attempts = 0

    def keyed(request: httpx.Request) -> httpx.Response:
        nonlocal keyed_attempts
        keyed_attempts += 1
        if keyed_attempts == 1:
            return httpx.Response(
                503,
                json={"error": {"code": "busy", "message": "retry"}},
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "protocolVersion": "2",
                "captureId": "cap",
                "ingestionId": "ingestion",
                "kind": "recording",
                "status": "failed",
                "partialRevision": 0,
                "lastEventSequence": 0,
                "createdAt": "2026-01-01T00:00:00+00:00",
                "updatedAt": "2026-01-01T00:00:00+00:00",
                "completedAt": "2026-01-01T00:00:00+00:00",
            },
            request=request,
        )

    transport = _transport({("POST", "/v2/captures/cap/structure/failure"): keyed})
    CaptureRuntimeClient(transport=transport, max_retries=1).report_structuring_failure(
        "cap", code="failed", message="failed", idempotency_key="request-1"
    )
    assert keyed_attempts == 2


def test_sse_reconnects_with_last_event_id_cursor() -> None:
    calls: list[dict[str, str]] = []
    events = [
        {
            "protocolVersion": "2",
            "eventId": "e1",
            "sequence": 1,
            "captureId": "cap",
            "kind": "recording",
            "eventType": "checkpoint",
            "stage": "extracting",
            "partialRevision": 1,
            "createdAt": "2026-01-01T00:00:00+00:00",
        },
        {
            "protocolVersion": "2",
            "eventId": "e2",
            "sequence": 2,
            "captureId": "cap",
            "kind": "recording",
            "eventType": "completed",
            "stage": "completed",
            "partialRevision": 1,
            "createdAt": "2026-01-01T00:00:01+00:00",
        },
    ]

    class ResumeTransport(InMemoryRuntimeTransport):
        def __init__(self) -> None:
            super().__init__(_discovery_routes())

        def stream(self, method: str, path: str, **kwargs: object) -> object:
            headers = {
                str(key): str(value) for key, value in dict(kwargs.get("headers", {})).items()
            }
            calls.append(headers)
            index = len(calls) - 1

            @contextmanager
            def response() -> object:
                payload = events[index]
                stream = f"id: {payload['sequence']}\ndata: {json.dumps(payload)}\n\n".encode()
                yield httpx.Response(
                    200,
                    content=stream,
                    headers={"Content-Type": "text/event-stream"},
                )

            return response()

    transport = ResumeTransport()
    result = list(CaptureRuntimeClient(transport=transport).capture_events("cap"))
    assert [event.sequence for event in result] == [1, 2]
    assert calls[0].get("Last-Event-ID") is None
    assert calls[1].get("Last-Event-ID") == "1"


def test_pull_session_methods_use_routes_and_matching_idempotency() -> None:
    session = {
        "protocolVersion": "2",
        "sessionId": "session-1",
        "captureId": "cap",
        "sourceSha256": "a" * 64,
        "contractSetSha256": CAPTURE_CONTRACT_SET_SHA256,
        "providerCapability": {
            "provider": {"engine": "ollama", "model": "model-1", "digest": "sha256:" + "b" * 64},
            "schemaDialect": "https://json-schema.org/draft/2020-12/schema",
        },
        "schemaDialect": "https://json-schema.org/draft/2020-12/schema",
        "batchCount": 1,
        "nextBatchIndex": 0,
        "sessionDigest": "c" * 64,
        "status": "open",
        "createdAt": "2026-01-01T00:00:00+00:00",
        "updatedAt": "2026-01-01T00:00:00+00:00",
        "completedAt": None,
    }
    batch = {
        "protocolVersion": "2",
        "sessionId": "session-1",
        "captureId": "cap",
        "batchIndex": 0,
        "batchCount": 1,
        "sourceSegmentIds": ["segment-1"],
        "providerPrompt": {"rawSegments": []},
        "providerSchema": {"type": "object"},
        "numCtx": 8192,
        "numPredict": 256,
        "batchDigest": "d" * 64,
        "status": "ready",
    }
    seen: dict[str, object] = {}

    def open_route(request: httpx.Request) -> httpx.Response:
        seen["open-key"] = request.headers["x-idempotency-key"]
        seen["open-body"] = json.loads(request.content)
        return httpx.Response(201, json=session, request=request)

    def submit_route(request: httpx.Request) -> httpx.Response:
        seen["submit-key"] = request.headers["x-idempotency-key"]
        return httpx.Response(
            200,
            json={
                **session,
                "status": "completed",
                "nextBatchIndex": 1,
                "completedAt": "2026-01-01T00:00:01+00:00",
            },
            request=request,
        )

    transport = _transport(
        {
            ("POST", "/v2/captures/cap/structure/session"): open_route,
            ("GET", "/v2/captures/cap/structure/session"): lambda request: httpx.Response(
                200, json=session, request=request
            ),
            ("GET", "/v2/captures/cap/structure/session/batches/0"): lambda request: httpx.Response(
                200, json=batch, request=request
            ),
            ("PUT", "/v2/captures/cap/structure/session/batches/0"): submit_route,
        }
    )
    client = CaptureRuntimeClient(transport=transport)
    request = {
        "profileId": "qwen3.5-0.8b-structure-v1",
        "providerCapability": session["providerCapability"],
        "schemaDialect": session["schemaDialect"],
    }
    opened = client.open_structuring_session("cap", request, idempotency_key="session-key")
    assert opened.session_id == "session-1"
    replayed = client.open_structuring_session("cap", request, idempotency_key="session-key")
    assert replayed.session_id == "session-1"
    # The route names the capture and the header names the request.
    assert set(seen["open-body"]) == {  # type: ignore[arg-type]
        "protocolVersion",
        "targetLanguage",
        "profileId",
        "providerCapability",
        "schemaDialect",
    }
    assert client.get_structuring_session("cap").session_id == "session-1"
    assert client.get_structuring_batch("cap", 0).batch_digest == batch["batchDigest"]
    client.submit_structuring_batch(
        "cap",
        0,
        {
            "batchDigest": batch["batchDigest"],
            "blocks": [{"sourceSegmentId": "segment-1", "type": "paragraph"}],
        },
        idempotency_key="batch-key",
    )
    client.submit_structuring_batch(
        "cap",
        0,
        {
            "batchDigest": batch["batchDigest"],
            "blocks": [{"sourceSegmentId": "segment-1", "type": "paragraph"}],
        },
        idempotency_key="batch-key",
    )
    assert (seen["open-key"], seen["submit-key"]) == ("session-key", "batch-key")
    with pytest.raises(CaptureProtocolError):
        client.open_structuring_session(
            "cap", {**request, "clientRequestId": "session-key"}, idempotency_key="session-key"
        )
    with pytest.raises(CaptureProtocolError):
        client.open_structuring_session("cap", request, idempotency_key="")


def test_pull_session_rejects_extra_semantic_fields_and_maps_conflict() -> None:
    def conflict(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={"error": {"code": "idempotency_conflict", "message": "same key"}},
            request=request,
        )

    transport = _transport({("PUT", "/v2/captures/cap/structure/session/batches/0"): conflict})
    client = CaptureRuntimeClient(transport=transport)
    with pytest.raises(CaptureProtocolError):
        client.submit_structuring_batch(
            "cap",
            0,
            {
                "batchDigest": "e" * 64,
                "blocks": [
                    {
                        "sourceSegmentId": "segment-1",
                        "type": "paragraph",
                        "sourceText": "must-not-cross-the-wire",
                    }
                ],
            },
            idempotency_key="batch-key",
        )
    with pytest.raises(CaptureRemoteError, match="idempotency_conflict"):
        client.submit_structuring_batch(
            "cap",
            0,
            {
                "batchDigest": "e" * 64,
                "blocks": [{"sourceSegmentId": "segment-1", "type": "paragraph"}],
            },
            idempotency_key="batch-key",
        )


def test_pull_session_rejects_extra_response_fields() -> None:
    batch = {
        "protocolVersion": "2",
        "sessionId": "session-1",
        "captureId": "cap",
        "batchIndex": 0,
        "batchCount": 1,
        "sourceSegmentIds": ["segment-1"],
        "providerPrompt": {},
        "providerSchema": {},
        "numCtx": 1,
        "numPredict": 1,
        "batchDigest": "e" * 64,
        "status": "ready",
        "unexpected": True,
    }
    transport = _transport(
        {
            ("GET", "/v2/captures/cap/structure/session/batches/0"): lambda request: httpx.Response(
                200, json=batch, request=request
            )
        }
    )
    with pytest.raises(CaptureProtocolError):
        CaptureRuntimeClient(transport=transport).get_structuring_batch("cap", 0)


def test_decodes_what_the_runtime_sends_for_speakers() -> None:
    from capture_runtime_client import (
        CaptureDocument,
        RawCapture,
        RuntimeInstallation,
        RuntimeRequirements,
    )

    samples = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "packages/capture-runtime/tests/fixtures/speaker-wire-samples.json"
        ).read_text(encoding="utf-8")
    )

    raw = RawCapture.model_validate(samples["rawCapture"])
    assert [segment.speaker for segment in raw.segments] == ["SPEAKER_00", None]
    assert raw.segments[1].speaker_overlap is True
    assert [speaker.speaker_id for speaker in raw.speakers] == ["SPEAKER_00", "SPEAKER_01"]
    assert raw.speakers[0].sample is not None
    assert (raw.speakers[0].sample.start_ms, raw.speakers[0].sample.end_ms) == (0, 1000)
    assert raw.diarization_engine is not None
    assert raw.extraction_engine.expected_term_count == 2
    assert raw.diarization_engine.expected_term_count is None

    document = CaptureDocument.model_validate(samples["captureDocument"])
    assert document.speakers == raw.speakers
    assert document.extraction_engine.expected_term_count == 2
    assert raw.warnings == ["Speech recognition generation limit reached in 2 chunk(s)."]
    assert document.warnings == raw.warnings
    plain = RawCapture.model_validate(samples["rawCaptureWithoutSpeakers"])
    assert plain.speakers == []
    assert plain.diarization_engine is None
    assert plain.extraction_engine.expected_term_count is None
    requirements = RuntimeRequirements.model_validate(samples["runtimeRequirements"])
    assert requirements.items[0].optional is True
    assert requirements.items[1].download_bytes == 10_480_000_000
    installation = RuntimeInstallation.model_validate(samples["runtimeInstallation"])
    assert (installation.downloaded_bytes, installation.download_bytes) == (
        2_950_000_000,
        10_480_000_000,
    )


def test_decodes_page_and_media_progress_the_runtime_sends() -> None:
    from capture_runtime_client.private.generated_models import (
        CaptureEvent,
        CaptureOperation,
    )

    samples = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "packages/capture-runtime/tests/fixtures/speaker-wire-samples.json"
        ).read_text(encoding="utf-8")
    )
    document = CaptureOperation.model_validate(samples["documentCaptureOperation"])
    assert (document.pages_done, document.pages_total) == (9, 12)
    recording = CaptureOperation.model_validate(samples["recordingCaptureOperation"])
    assert (recording.covered_until_ms, recording.duration_ms) == (724_000, 2_490_000)
    event = CaptureEvent.model_validate(samples["documentCaptureEvent"])
    assert (event.pages_done, event.pages_total) == (9, 12)

    for progress in (
        {"pagesDone": 13, "pagesTotal": 12},
        {"pagesDone": 3, "pagesTotal": None},
        {"durationMs": 1_000},
    ):
        with pytest.raises(ValidationError):
            CaptureOperation.model_validate({**samples["documentCaptureOperation"], **progress})


def test_capture_upload_asks_for_speakers_only_when_told() -> None:
    assert CaptureUpload("meeting.wav", b"audio", "recording").identify_speakers is False
    assert (
        CaptureUpload(
            "meeting.wav", b"audio", "recording", identify_speakers=True
        ).identify_speakers
        is True
    )


@pytest.mark.parametrize(
    "timings",
    [
        {},
        {"elapsedMs": None, "stageMs": None},
        {"elapsedMs": 0, "stageMs": {}},
        {"elapsedMs": 1500, "stageMs": {"modelLoad": 200, "inference": 1000}},
    ],
)
def test_engine_processing_times_round_trip_through_public_client_model(timings) -> None:
    from capture_runtime_client import CaptureEngine

    payload = {
        "engine": "speaker-diarization",
        "model": "nemotron",
        "digest": "sha256:" + "a" * 64,
        "device": "cpu",
        **timings,
    }
    engine = CaptureEngine.model_validate(payload)
    assert engine.elapsed_ms == timings.get("elapsedMs")
    assert engine.stage_ms == timings.get("stageMs")
    assert CaptureEngine.model_validate_json(engine.model_dump_json(by_alias=True)) == engine


def test_delete_ingestion_deletes_the_uploaded_source() -> None:
    deleted: list[str] = []

    def delete(request: httpx.Request) -> httpx.Response:
        deleted.append(request.url.path)
        return httpx.Response(204, request=request)

    transport = _transport({("DELETE", "/v2/ingestions/ingestion-1"): delete})

    CaptureRuntimeClient(transport=transport).delete_ingestion("ingestion-1")

    assert deleted == ["/v2/ingestions/ingestion-1"]


def test_ollama_device_name_round_trips_through_public_client_model() -> None:
    from capture_runtime_client import CaptureEngine

    engine = CaptureEngine.model_validate(
        {
            "engine": "ollama",
            "model": "example",
            "digest": "sha256:" + "a" * 64,
            "device": "cuda",
            "deviceName": "GPU example",
        }
    )
    assert engine.device == "cuda"
    assert engine.device_name == "GPU example"
    assert CaptureEngine.model_validate_json(engine.model_dump_json(by_alias=True)) == engine


_RECOVERY_CONTENT = b"recorded audio"
_RECOVERY_DIGEST = hashlib.sha256(_RECOVERY_CONTENT).hexdigest()
_RECOVERY_REQUEST_ID = "recording-reference-1"
_ORIGINAL_SOURCE: dict[str, object] = {
    "sha256": _RECOVERY_DIGEST,
    "fileName": "meeting.m4a",
    "mediaType": "audio/mp4",
    "bytes": len(_RECOVERY_CONTENT),
}
_CLEANUP = "DELETE /v2/ingestions/ingestion-new"
_LOOKUP = "GET /v2/captures/by-client-request-id"

Handler = Callable[[httpx.Request], httpx.Response]


def _replacement_ingestion(
    request: httpx.Request, *, received: int, status: str, file_name: str = "meeting.m4a"
) -> httpx.Response:
    return httpx.Response(
        201 if received == 0 else 200,
        json={
            "protocolVersion": "2",
            "kind": "recording",
            "ingestionId": "ingestion-new",
            "status": status,
            "fileName": file_name,
            "mediaType": "audio/mp4",
            "totalBytes": len(_RECOVERY_CONTENT),
            "receivedBytes": received,
            "contiguousBytes": received,
            "nextChunkIndex": 1 if received else 0,
            "nextOffset": received,
            "sourceSha256": _RECOVERY_DIGEST,
            "finalizedSha256": _RECOVERY_DIGEST if status == "ready" else None,
            "expiresAt": "2026-01-01T00:00:00+00:00",
        },
        request=request,
    )


def _original_capture(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "protocolVersion": "2",
        "captureId": "capture-original",
        "ingestionId": "ingestion-original",
        "kind": "recording",
        "status": "completed",
        "partialRevision": 2,
        "lastEventSequence": 7,
        "source": _ORIGINAL_SOURCE,
        "createdAt": "2026-01-01T00:00:00+00:00",
        "updatedAt": "2026-01-01T00:01:00+00:00",
        "completedAt": "2026-01-01T00:01:00+00:00",
    }
    payload.update(overrides)
    return payload


def _problem(request: httpx.Request, status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": code}}, request=request)


def _answer(status: int, code: str) -> Handler:
    return lambda request: _problem(request, status, code)


def _operation(**overrides: object) -> Handler:
    return lambda request: httpx.Response(200, json=_original_capture(**overrides), request=request)


def _connect_error(_request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("runtime went away")


_mismatch = _answer(409, "capture_ingestion_mismatch")


class _RecoveryRuntime:
    """A scripted runtime that records each request and its idempotency key."""

    def __init__(
        self,
        *,
        start: Handler,
        lookup: Handler | None = None,
        delete: Handler | None = None,
        chunk: Handler | None = None,
        finalize: Handler | None = None,
        reused: bool = False,
        echoed_file_name: str = "meeting.m4a",
    ) -> None:
        self.log: list[str] = []
        self.keys: dict[str, str | None] = {}
        self.starts: list[dict[str, object]] = []
        size = len(_RECOVERY_CONTENT)

        def ingestion(*, received: int, status: str) -> Handler:
            return lambda request: _replacement_ingestion(
                request, received=received, status=status, file_name=echoed_file_name
            )

        def on_start(request: httpx.Request) -> httpx.Response:
            self.starts.append(json.loads(request.content))
            return start(request)

        opened = (
            ingestion(received=size, status="ready")
            if reused
            else ingestion(received=0, status="open")
        )
        record = self._record
        self.client = CaptureRuntimeClient(
            transport=_transport(
                {
                    ("POST", "/v2/ingestions"): record(opened),
                    ("PUT", "/v2/ingestions/ingestion-new/chunks/0"): record(
                        chunk or ingestion(received=size, status="open")
                    ),
                    ("POST", "/v2/ingestions/ingestion-new/finalize"): record(
                        finalize or ingestion(received=size, status="ready")
                    ),
                    ("POST", "/v2/captures"): record(on_start),
                    ("GET", "/v2/captures/by-client-request-id"): record(
                        lookup or _answer(404, "capture_not_found")
                    ),
                    ("DELETE", "/v2/captures/by-client-request-id"): record(
                        lambda request: httpx.Response(204, request=request)
                    ),
                    ("DELETE", "/v2/ingestions/ingestion-new"): record(
                        delete or (lambda request: httpx.Response(204, request=request))
                    ),
                }
            ),
            max_retries=0,
        )

    def _record(self, handler: Handler) -> Handler:
        def recorded(request: httpx.Request) -> httpx.Response:
            line = f"{request.method} {request.url.path}"
            self.log.append(line)
            self.keys[line] = request.headers.get("X-Idempotency-Key")
            return handler(request)

        return recorded

    def start(self, file_name: str = "meeting.m4a", **options: Any) -> CaptureOperation:
        return self.client.start_capture(
            CaptureUpload(file_name, _RECOVERY_CONTENT, "recording", "audio/mp4", **options),
            client_request_id=_RECOVERY_REQUEST_ID,
        )


def test_start_capture_asks_for_speech_recognition_on_the_gpu_only_when_told(
    tmp_path: Path,
) -> None:
    runtime = _RecoveryRuntime(
        start=lambda request: httpx.Response(
            202,
            json=_original_capture(
                ingestionId="ingestion-new", status="extracting", completedAt=None
            ),
            request=request,
        )
    )
    recording = tmp_path / "meeting.m4a"
    recording.write_bytes(_RECOVERY_CONTENT)

    runtime.start(require_speech_recognition_gpu=True)
    runtime.start(require_speech_recognition_gpu=False)
    runtime.start()
    runtime.client.upload_path(
        recording,
        source_kind="recording",
        client_request_id=_RECOVERY_REQUEST_ID,
        media_type="audio/mp4",
        require_speech_recognition_gpu=True,
    )

    assert runtime.starts[0]["requireSpeechRecognitionGpu"] is True
    assert "requireSpeechRecognitionGpu" not in runtime.starts[1]
    assert "requireSpeechRecognitionGpu" not in runtime.starts[2]
    assert runtime.starts[3]["requireSpeechRecognitionGpu"] is True


def test_start_capture_returns_the_earlier_capture_and_deletes_only_the_refused_ingestion() -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=_operation())

    operation = runtime.start()

    assert operation.capture_id == "capture-original"
    assert operation.status.value == "completed"
    assert runtime.log == [
        "POST /v2/ingestions",
        "PUT /v2/ingestions/ingestion-new/chunks/0",
        "POST /v2/ingestions/ingestion-new/finalize",
        "POST /v2/captures",
        _LOOKUP,
        _CLEANUP,
    ]
    assert runtime.keys["POST /v2/captures"] == _RECOVERY_REQUEST_ID
    assert runtime.keys[_LOOKUP] == _RECOVERY_REQUEST_ID


def test_recovery_accepts_the_file_name_the_runtime_stripped() -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=_operation())

    assert runtime.start(" meeting.m4a ").capture_id == "capture-original"


@pytest.mark.parametrize(
    "delete", [_answer(503, "internal_error"), _connect_error], ids=["503", "connect"]
)
def test_recovery_keeps_the_capture_when_the_cleanup_fails(delete: Handler) -> None:
    runtime = _RecoveryRuntime(
        start=_mismatch, lookup=_operation(status="extracting", completedAt=None), delete=delete
    )

    assert runtime.start().capture_id == "capture-original"
    assert runtime.log.count(_CLEANUP) == 1


@pytest.mark.parametrize(
    ("status", "code"), [(404, "ingestion_not_found"), (422, "validation_error")]
)
def test_a_refused_start_deletes_the_new_ingestion(status: int, code: str) -> None:
    runtime = _RecoveryRuntime(start=_answer(status, code))

    with pytest.raises(CaptureRemoteError) as raised:
        runtime.start()

    assert raised.value.code == code
    assert runtime.log[3:] == ["POST /v2/captures", _CLEANUP]


@pytest.mark.parametrize(
    ("start", "code"),
    [
        (_answer(409, "idempotency_conflict"), "idempotency_conflict"),
        (_answer(500, "internal_error"), "internal_error"),
        (_connect_error, "transport_error"),
    ],
    ids=["conflict", "server-failure", "lost-response"],
)
def test_an_uncertain_start_failure_keeps_the_ingestion(start: Handler, code: str) -> None:
    runtime = _RecoveryRuntime(start=start)

    with pytest.raises(CaptureRuntimeError) as raised:
        runtime.start()

    assert not isinstance(raised.value, CaptureRecoveryError)
    assert raised.value.code == code
    assert runtime.log[3:] == ["POST /v2/captures"]


@pytest.mark.parametrize(
    "script",
    [
        {"start": _answer(409, "idempotency_conflict")},
        {"start": _answer(422, "validation_error")},
        {"start": _answer(500, "internal_error"), "finalize": _answer(422, "validation_error")},
    ],
    ids=["conflict", "refused-start", "failed-finalize"],
)
def test_an_ingestion_the_open_reused_is_never_deleted(script: dict[str, Any]) -> None:
    runtime = _RecoveryRuntime(reused=True, **script)

    with pytest.raises(CaptureRemoteError):
        runtime.start()

    assert "PUT /v2/ingestions/ingestion-new/chunks/0" not in runtime.log
    assert not any(line.startswith("DELETE") for line in runtime.log)


@pytest.mark.parametrize("step", ["chunk", "finalize"])
def test_a_mismatch_from_an_upload_step_is_not_recovered(step: str) -> None:
    runtime = _RecoveryRuntime(start=_answer(500, "never sent"), **{step: _mismatch})

    with pytest.raises(CaptureRemoteError) as raised:
        runtime.start()

    assert not isinstance(raised.value, CaptureRecoveryError)
    assert raised.value.code == "capture_ingestion_mismatch"
    assert "POST /v2/captures" not in runtime.log
    assert _LOOKUP not in runtime.log
    assert runtime.log[-1] == _CLEANUP


@pytest.mark.parametrize(
    "delete", [_answer(500, "internal_error"), _connect_error], ids=["500", "connect"]
)
def test_a_failed_cleanup_never_replaces_the_start_failure(delete: Handler) -> None:
    runtime = _RecoveryRuntime(start=_answer(422, "validation_error"), delete=delete)

    with pytest.raises(CaptureRemoteError) as raised:
        runtime.start()

    assert raised.value.code == "validation_error"
    assert runtime.log[-1] == _CLEANUP


def test_an_authentication_failure_of_the_start_is_not_recovered() -> None:
    runtime = _RecoveryRuntime(start=_answer(401, "unauthorized"))

    with pytest.raises(CaptureAuthenticationError):
        runtime.start()

    assert _LOOKUP not in runtime.log


def test_an_authentication_failure_of_the_lookup_passes_through_after_the_cleanup() -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=_answer(401, "unauthorized"))

    with pytest.raises(CaptureAuthenticationError) as raised:
        runtime.start()

    assert not isinstance(raised.value, CaptureRecoveryError)
    assert runtime.log[-2:] == [_LOOKUP, _CLEANUP]


@pytest.mark.parametrize(
    ("lookup", "code", "delete"),
    [
        (_answer(404, "capture_not_found"), "capture_not_found", None),
        (_answer(503, "runtime_unavailable"), "runtime_unavailable", None),
        (_answer(404, "capture_not_found"), "capture_not_found", _connect_error),
    ],
    ids=["gone", "failed", "gone-and-cleanup-failed"],
)
def test_a_failed_lookup_is_a_recovery_failure_with_the_original_conflict(
    lookup: Handler, code: str, delete: Handler | None
) -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=lookup, delete=delete)

    with pytest.raises(CaptureRecoveryError) as raised:
        runtime.start()

    assert raised.value.code == "capture_recovery_failed"
    assert raised.value.conflict.code == "capture_ingestion_mismatch"
    assert isinstance(raised.value.__cause__, CaptureRuntimeError)
    assert raised.value.__cause__.code == code
    assert runtime.log.count("POST /v2/captures") == 1
    assert runtime.log[-1] == _CLEANUP


@pytest.mark.parametrize(
    ("overrides", "echoed_file_name", "delete"),
    [
        ({"source": {**_ORIGINAL_SOURCE, "sha256": "c" * 64}}, "meeting.m4a", None),
        (
            {"source": {**_ORIGINAL_SOURCE, "bytes": len(_RECOVERY_CONTENT) + 1}},
            "meeting.m4a",
            None,
        ),
        ({"source": {**_ORIGINAL_SOURCE, "fileName": "other.m4a"}}, "meeting.m4a", None),
        ({"source": {**_ORIGINAL_SOURCE, "mediaType": "audio/mpeg"}}, "meeting.m4a", None),
        ({"kind": "pdf"}, "meeting.m4a", None),
        ({"source": None}, "meeting.m4a", None),
        ({"source": {**_ORIGINAL_SOURCE, "fileName": "other.m4a"}}, "other.m4a", None),
        ({"source": {**_ORIGINAL_SOURCE, "bytes": 1}}, "meeting.m4a", _connect_error),
    ],
    ids=[
        "content",
        "size",
        "file-name",
        "media-type",
        "kind",
        "no-source",
        "echoed-name-not-the-upload",
        "cleanup-failed",
    ],
)
def test_a_capture_with_another_source_is_refused(
    overrides: dict[str, object], echoed_file_name: str, delete: Handler | None
) -> None:
    runtime = _RecoveryRuntime(
        start=_mismatch,
        lookup=_operation(**overrides),
        delete=delete,
        echoed_file_name=echoed_file_name,
    )

    with pytest.raises(CaptureRecoveryError) as raised:
        runtime.start()

    assert raised.value.conflict.code == "capture_ingestion_mismatch"
    assert runtime.log[4:] == [_LOOKUP, _CLEANUP]


@pytest.mark.parametrize("ingestion_id", ["ingestion-new", "INGESTION-NEW"])
def test_recovery_never_deletes_the_ingestion_named_as_the_original(ingestion_id: str) -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=_operation(ingestionId=ingestion_id))

    with pytest.raises(CaptureRecoveryError):
        runtime.start()

    assert not any(line.startswith("DELETE") for line in runtime.log)


def test_an_interrupt_during_the_lookup_propagates_without_a_network_cleanup() -> None:
    def interrupt(_request: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    runtime = _RecoveryRuntime(start=_mismatch, lookup=interrupt)

    with pytest.raises(KeyboardInterrupt):
        runtime.start()

    assert runtime.log.count("POST /v2/captures") == 1
    assert runtime.log[-1] == _LOOKUP


def test_finds_and_deletes_a_capture_by_its_client_request_id() -> None:
    runtime = _RecoveryRuntime(start=_mismatch, lookup=_operation(status="cancelled"))

    operation = runtime.client.get_capture_by_client_request_id(_RECOVERY_REQUEST_ID)
    runtime.client.delete_capture_by_client_request_id(_RECOVERY_REQUEST_ID)

    assert operation.capture_id == "capture-original"
    assert runtime.log == [_LOOKUP, "DELETE /v2/captures/by-client-request-id"]
    assert runtime.keys[_LOOKUP] == _RECOVERY_REQUEST_ID
    assert runtime.keys["DELETE /v2/captures/by-client-request-id"] == _RECOVERY_REQUEST_ID


def test_decodes_install_kind_on_requirements_and_installations() -> None:
    from pydantic import ValidationError

    from capture_runtime_client import (
        RuntimeInstallation,
        RuntimeInstallKind,
        RuntimeRequirement,
    )

    requirement = {
        "requirementId": "speech-recognition",
        "kind": "speech-recognition",
        "displayName": "Speech recognition",
        "status": "installable",
        "requiredFor": ["recording"],
        "installStrategy": "runtime-catalog",
    }
    installation = {
        "installationId": "install-1",
        "requirementId": "speech-recognition",
        "status": "running",
        "progress": 0.4,
        "createdAt": "2026-11-02T00:00:00Z",
        "updatedAt": "2026-11-02T00:00:00Z",
    }

    assert RuntimeRequirement.model_validate(requirement).install_kind is None
    assert (
        RuntimeRequirement.model_validate({**requirement, "installKind": None}).install_kind
        is None
    )
    assert RuntimeInstallation.model_validate(installation).install_kind is None
    assert (
        RuntimeInstallation.model_validate({**installation, "installKind": None}).install_kind
        is None
    )

    for expected in (
        RuntimeInstallKind.INSTALL,
        RuntimeInstallKind.UPDATE,
        RuntimeInstallKind.REUSE,
    ):
        parsed_req = RuntimeRequirement.model_validate(
            {**requirement, "installKind": expected.value}
        )
        parsed_inst = RuntimeInstallation.model_validate(
            {**installation, "installKind": expected.value}
        )
        assert parsed_req.install_kind is expected
        assert parsed_inst.install_kind is expected

    with pytest.raises(ValidationError):
        RuntimeRequirement.model_validate({**requirement, "installKind": "reinstall"})
    with pytest.raises(ValidationError):
        RuntimeInstallation.model_validate({**installation, "installKind": "reinstall"})
    with pytest.raises(ValidationError):
        RuntimeRequirement.model_validate(
            {**requirement, "status": "ready", "installKind": "reuse"}
        )
    with pytest.raises(ValidationError):
        RuntimeRequirement.model_validate(
            {**requirement, "installKind": "reuse", "downloadBytes": 1000}
        )
    with pytest.raises(ValidationError):
        RuntimeInstallation.model_validate(
            {
                **installation,
                "installKind": "reuse",
                "downloadBytes": 1000,
                "downloadedBytes": 0,
            }
        )


def test_decodes_high_accuracy_speech_requirement_and_starts_installation() -> None:
    from capture_runtime_client import (
        RuntimeInstallation,
        RuntimeInstallKind,
        RuntimeRequirement,
    )

    reuse_requirement = {
        "requirementId": "speech-recognition-high-accuracy",
        "kind": "speech-recognition-high-accuracy",
        "displayName": "High-accuracy speech recognition",
        "status": "installable",
        "optional": True,
        "requiredFor": ["recording"],
        "installStrategy": "runtime-catalog",
        "installKind": "reuse",
        "artifact": None,
        "detail": "The installed files are checked again for this release.",
    }
    unavailable_requirement = {
        "requirementId": "speech-recognition-high-accuracy",
        "kind": "speech-recognition-high-accuracy",
        "displayName": "High-accuracy speech recognition",
        "status": "unavailable",
        "optional": True,
        "requiredFor": ["recording"],
        "installStrategy": "runtime-catalog",
        "artifact": None,
        "detail": (
            "The high-accuracy speech model runs only with the cuda speech recognition "
            "content; this computer uses the cpu content."
        ),
    }
    reuse_installation = {
        "installationId": "install-ha-1",
        "requirementId": "speech-recognition-high-accuracy",
        "status": "running",
        "progress": 0.5,
        "installKind": "reuse",
        "createdAt": "2026-12-20T00:00:00Z",
        "updatedAt": "2026-12-20T00:00:00Z",
    }

    parsed_reuse = RuntimeRequirement.model_validate(reuse_requirement)
    assert parsed_reuse.requirement_id == "speech-recognition-high-accuracy"
    assert parsed_reuse.install_kind is RuntimeInstallKind.REUSE
    assert parsed_reuse.download_bytes is None

    parsed_unavailable = RuntimeRequirement.model_validate(unavailable_requirement)
    assert parsed_unavailable.status.value == "unavailable"
    assert parsed_unavailable.install_kind is None

    parsed_inst = RuntimeInstallation.model_validate(reuse_installation)
    assert parsed_inst.requirement_id == "speech-recognition-high-accuracy"
    assert parsed_inst.install_kind is RuntimeInstallKind.REUSE

    captured_body: list[object] = []

    def start(request: httpx.Request) -> httpx.Response:
        captured_body.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=reuse_installation, request=request)

    client = CaptureRuntimeClient(
        transport=_transport({("POST", "/v2/runtime/installations"): start})
    )
    started = client.start_installation(
        "speech-recognition-high-accuracy",
        idempotency_key="idempotency-ha-1",
    )
    assert started.requirement_id == "speech-recognition-high-accuracy"
    assert captured_body == [
        {"requirementId": "speech-recognition-high-accuracy", "consent": True}
    ]
