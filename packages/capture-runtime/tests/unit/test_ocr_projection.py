import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

import capture_runtime.ocr.infrastructure.ocr_projection as ocr_projection_module
from capture_runtime.capture.infrastructure.capture_extraction import CaptureExtractionOutcome
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    MAX_UNWRITTEN_LINES,
    CaptureEngine,
    CaptureOcrProjection,
    CaptureSource,
    OcrBox,
    OcrPageProjection,
    OcrPageStatus,
    OcrProjectionStatus,
    OcrProvenance,
    OcrRaster,
    OperationFailure,
    PageLocator,
    RawCapture,
    RawCaptureSegment,
)
from capture_runtime.ocr.domain import PageRegion, TextPosition, UnwrittenLine
from capture_runtime.ocr.infrastructure.ocr_page_result import OcrRegion, OcrTextResult
from capture_runtime.ocr.infrastructure.ocr_projection import (
    OcrBoxInput,
    OcrEngineFailure,
    OcrEngineRequest,
    OcrEngineRun,
    OcrPageInput,
    OcrPageManifest,
    OcrPipeline,
    OcrProjectionError,
    OcrRequest,
    OcrTerminalOutcome,
)

# Shared with the TypeScript and Python clients.
UNWRITTEN_LINES_FIXTURE = Path(__file__).parents[1] / "fixtures" / "ocr-unwritten-lines.json"


def _source() -> CaptureSource:
    return CaptureSource(
        sha256="a" * 64,
        file_name="scan.pdf",
        media_type="application/pdf",
        bytes=128,
    )


def _engine() -> OcrProvenance:
    return OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="pp-ocrv6-medium",
        model_digest="sha256:" + "b" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )


def _page_manifest() -> OcrPageManifest:
    return OcrPageManifest(page=1, raster_width=120, raster_height=80, raster_scale=1)


def _other_engine() -> OcrProvenance:
    return OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="other-model",
        model_digest="sha256:" + "d" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )


def _normalized_page(
    observation: object,
    *,
    expected: OcrPageManifest | None = None,
    use_manifest_raster: bool = False,
    raster_scale_override: float | None = None,
    provenance_override: OcrProvenance | None = None,
) -> OcrPageInput:
    # None means "use the resolved engine". A test that must pass no override
    # calls OcrPipeline._normalize_observation directly.
    return OcrPipeline(runtime_version=RUNTIME_VERSION)._normalize_observation(
        _page_manifest() if expected is None else expected,
        observation,
        use_manifest_raster=use_manifest_raster,
        raster_scale_override=raster_scale_override,
        provenance_override=_engine() if provenance_override is None else provenance_override,
    )


def test_canonical_projection_requires_pages_but_allows_failed_empty_pages() -> None:
    schema = CaptureOcrProjection.model_json_schema(by_alias=True)
    assert "pages" in schema["required"]
    assert "minItems" not in schema["properties"]["pages"]

    failure = OperationFailure(
        code="ocr_worker_failed",
        message="OCR worker failed.",
        stage="ocr",
        retryable=True,
    )
    projection = CaptureOcrProjection(
        capture_id="capture-empty-failed",
        status=OcrProjectionStatus.FAILED,
        source=None,
        pages=[],
        provenance=_engine(),
        api_version="2.0",
        schema_version="3",
        processed_page_count=0,
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="d" * 64,
        failure=failure,
        created_at=datetime.now(UTC),
    )
    assert projection.pages == []

    with pytest.raises(ValidationError):
        CaptureOcrProjection(
            capture_id="capture-missing-pages",
            status=OcrProjectionStatus.FAILED,
            source=None,
            provenance=None,
            failure=failure,
            created_at=datetime.now(UTC),
        )


def test_canonical_projection_requires_wire_identity_and_processed_page_count() -> None:
    schema = CaptureOcrProjection.model_json_schema(by_alias=True)
    required = set(schema["required"])
    assert {
        "apiVersion",
        "schemaVersion",
        "processedPageCount",
        "runtimeVersion",
        "contractSetSha256",
        "provenance",
    } <= required
    assert "coordinateSystem" in OcrRaster.model_json_schema(by_alias=True)["required"]


def test_canonical_box_schema_requires_polygon_text_and_confidence_shape() -> None:
    schema = OcrBox.model_json_schema(by_alias=True)
    assert set(schema["required"]) == {"polygon", "text", "confidence"}
    assert "x" not in schema["properties"]
    assert schema["properties"]["polygon"]["minItems"] == 4
    # A box is a region where text was recognized, so its text is never empty.
    assert schema["properties"]["text"]["minLength"] == 1
    square = [{"x": 0, "y": 0}, {"x": 10, "y": 0}, {"x": 10, "y": 10}, {"x": 0, "y": 10}]
    for blank in ("", " \t"):
        with pytest.raises(ValidationError):
            OcrBox(polygon=square, text=blank, confidence=None)

    with pytest.raises(ValidationError):
        OcrBox(
            polygon=[
                {"x": 0, "y": 0},
                {"x": 10, "y": 0},
                {"x": 10, "y": 10},
            ],
            text="malformed",
        )
    with pytest.raises(ValidationError):
        OcrBox(
            polygon=[
                {"x": 0, "y": 0},
                {"x": 10, "y": 0},
                {"x": 10, "y": 10},
                {"x": float("nan"), "y": 10},
            ],
            text="nan",
        )


def test_pre_inference_provenance_is_an_explicit_unavailable_variant() -> None:
    resolved_schema = OcrProvenance.model_json_schema(by_alias=True)
    resolved_digest_schema = resolved_schema["$defs"]["OcrProvenanceResolved"]["properties"][
        "modelDigest"
    ]
    assert resolved_digest_schema["not"]["const"] == "sha256:" + "0" * 64
    unavailable = {
        "status": "unavailable",
        "profileId": "ocr-pipeline-v1",
        "profileSpecSha256": "c" * 64,
        "reason": "model_unavailable",
    }
    parsed = OcrProvenance.model_validate(unavailable)
    assert parsed.status == "unavailable"
    assert parsed.profile_id == "ocr-pipeline-v1"
    assert "modelDigest" not in parsed.model_dump(by_alias=True)
    assert "device" not in parsed.model_dump(by_alias=True)

    with pytest.raises(ValidationError):
        OcrProvenance.model_validate(
            {
                **unavailable,
                "modelDigest": "sha256:" + "0" * 64,
                "device": "directml",
            }
        )

    with pytest.raises(ValidationError, match="resolved model"):
        OcrProvenance(
            status="resolved",
            engine="text-recognition",
            model="pp-ocrv6-medium",
            model_digest="sha256:" + "0" * 64,
            device="directml",
            profile_id="ocr-pipeline-v1",
            profile_spec_sha256="c" * 64,
        )


def test_unavailable_provenance_is_only_valid_for_failed_pages_and_documents() -> None:
    unavailable = OcrProvenance(
        status="unavailable",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
        reason="model_unavailable",
    )
    raster = OcrRaster(width=100, height=80, scale=2, coordinate_system="pixel")
    failure = OperationFailure(
        code="ocr_worker_failed",
        message="OCR worker failed.",
        stage="ocr",
        retryable=True,
    )
    failed_page = OcrPageProjection(
        page=1,
        status=OcrPageStatus.FAILED,
        raster=raster,
        provenance=unavailable,
        failure=failure,
    )
    failed = CaptureOcrProjection(
        capture_id="capture-unavailable",
        status=OcrProjectionStatus.FAILED,
        source=None,
        pages=[failed_page],
        provenance=unavailable,
        api_version="2.0",
        schema_version="3",
        processed_page_count=1,
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="d" * 64,
        failure=failure,
        created_at=datetime.now(UTC),
    )
    assert failed.provenance.status == "unavailable"

    with pytest.raises(ValidationError, match="resolved provenance"):
        OcrPageProjection(
            page=1,
            status=OcrPageStatus.RECOGNIZED,
            raster=raster,
            text="recognized",
            confidence=0.9,
            provenance=unavailable,
        )
    with pytest.raises(ValidationError, match="resolved provenance"):
        CaptureOcrProjection(
            capture_id="capture-completed-unavailable",
            status=OcrProjectionStatus.COMPLETED,
            source=_source(),
            pages=[failed_page],
            provenance=unavailable,
            api_version="2.0",
            schema_version="3",
            processed_page_count=1,
            runtime_version=RUNTIME_VERSION,
            contract_set_sha256="d" * 64,
            created_at=datetime.now(UTC),
        )


def test_completed_projection_accepts_empty_pages_and_requires_matching_page_provenance() -> None:
    empty_page = OcrPageProjection(
        page=1,
        status=OcrPageStatus.EMPTY,
        raster=OcrRaster(width=100, height=80, scale=2, coordinate_system="pixel"),
        provenance=_engine(),
    )
    CaptureOcrProjection(
        capture_id="capture-no-recognized",
        status=OcrProjectionStatus.COMPLETED,
        source=_source(),
        pages=[empty_page],
        provenance=_engine(),
        api_version="2.0",
        schema_version="3",
        processed_page_count=1,
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="d" * 64,
        created_at=datetime.now(UTC),
    )

    page_with_other_provenance = OcrPageProjection(
        page=1,
        status=OcrPageStatus.RECOGNIZED,
        raster=OcrRaster(width=100, height=80, scale=2, coordinate_system="pixel"),
        text="recognized",
        confidence=0.5,
        provenance=OcrProvenance(
            status="resolved",
            engine="text-recognition",
            model="other",
            model_digest="sha256:" + "e" * 64,
            device="cpu",
            profile_id="ocr-pipeline-v1",
            profile_spec_sha256="c" * 64,
        ),
    )
    with pytest.raises(ValidationError, match="provenance"):
        CaptureOcrProjection(
            capture_id="capture-mismatched-provenance",
            status=OcrProjectionStatus.COMPLETED,
            source=_source(),
            pages=[page_with_other_provenance],
            provenance=_engine(),
            api_version="2.0",
            schema_version="3",
            processed_page_count=1,
            runtime_version=RUNTIME_VERSION,
            contract_set_sha256="d" * 64,
            created_at=datetime.now(UTC),
        )


class _InMemoryOcrEngine:
    """Test adapter for the OCR pipeline seam; no Paddle transport leaks here."""

    def __init__(self, pages: tuple[OcrPageInput, ...]) -> None:
        self.pages = pages
        self.manifest: tuple[OcrPageManifest, ...] | None = None

    def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
        self.manifest = request.manifest
        return OcrEngineRun(
            pages=self.pages,
            provenance=_engine(),
            warnings=("adapter warning",),
        )


def test_pipeline_interface_accepts_source_manifest_and_engine_port() -> None:
    engine = _InMemoryOcrEngine(
        (
            OcrPageInput(
                page=1,
                text="繁體中文 English",
                raster_width=1200,
                raster_height=800,
                raster_scale=2,
                boxes=((10, 20, 300, 40),),
                region_confidences=(0.94,),
            ),
            OcrPageInput(
                page=2,
                text="",
                raster_width=1200,
                raster_height=800,
                raster_scale=2,
            ),
        )
    )

    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-pipeline",
            source=_source(),
            page_scope=None,
            manifest=(
                OcrPageManifest(page=1, raster_width=1200, raster_height=800, raster_scale=2),
                OcrPageManifest(page=2, raster_width=1200, raster_height=800, raster_scale=2),
            ),
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        engine,
    )

    assert isinstance(projection, CaptureOcrProjection)
    assert engine.manifest is not None
    assert projection.status is OcrProjectionStatus.COMPLETED
    assert [page.page for page in projection.pages] == [1, 2]
    assert projection.pages[0].status is OcrPageStatus.RECOGNIZED
    assert projection.pages[0].boxes[0].x == 10
    assert projection.pages[0].confidence == pytest.approx(0.94)
    assert projection.pages[1].status is OcrPageStatus.EMPTY
    assert projection.pages[1].raster.coordinate_system == "pixel"
    assert projection.warnings == ["adapter warning"]


def _streaming_request(
    manifest: tuple[OcrPageManifest, ...],
    progress: list[dict[str, object]],
    is_cancelled: Callable[[], bool],
    page_scope: tuple[int, ...] | None = None,
) -> OcrRequest:
    return OcrRequest(
        capture_id="capture-streaming-seam",
        source=_source(),
        page_scope=page_scope,
        manifest=manifest,
        created_at=datetime.now(UTC),
        warnings=(),
        is_cancelled=is_cancelled,
        progress=progress.append,
    )


def test_canonical_request_accepts_explicit_manifest_scope() -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []
    seen_manifests: list[tuple[OcrPageManifest, ...]] = []

    class ScopedEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            seen_manifests.append(request.manifest)
            pages = tuple(
                request.observe(
                    expected,
                    OcrPageInput(
                        page=expected.page,
                        text="page text",
                        raster_width=expected.raster_width,
                        raster_height=expected.raster_height,
                        raster_scale=expected.raster_scale,
                        provenance=_engine(),
                    ),
                    _engine(),
                )
                for expected in request.manifest
            )
            return OcrEngineRun(pages=pages, provenance=_engine())

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False, page_scope=(1, 2)),
        ScopedEngine(),
    )

    assert isinstance(outcome, CaptureOcrProjection)
    assert seen_manifests == [manifest]
    assert [page.page for page in outcome.pages] == [1, 2]


@pytest.mark.parametrize(
    "page_scope",
    [(2, 1), (1, 1), (1,), (1, 2, 3), (True, 2)],
)
def test_canonical_request_rejects_scope_before_engine_or_progress(
    page_scope: tuple[object, ...],
) -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []
    engine_calls = 0

    class NeverEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            nonlocal engine_calls
            engine_calls += 1
            raise AssertionError("invalid page scope must stop before the engine")

    with pytest.raises(OcrProjectionError, match="page scope"):
        OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            _streaming_request(
                manifest,
                progress,
                lambda: False,
                page_scope=page_scope,  # type: ignore[arg-type]
            ),
            NeverEngine(),
        )

    assert engine_calls == 0
    assert progress == []


def test_canonical_request_cancellation_stops_before_engine_or_progress() -> None:
    manifest = (OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),)
    progress: list[dict[str, object]] = []
    engine_calls = 0

    class NeverEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            nonlocal engine_calls
            engine_calls += 1
            raise AssertionError("pre-cancelled request must stop before the engine")

    with pytest.raises(InterruptedError):
        OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            _streaming_request(manifest, progress, lambda: True),
            NeverEngine(),
        )

    assert engine_calls == 0
    assert progress == []


def _malformed_manifest_item(**changes: object) -> OcrPageManifest:
    item = object.__new__(OcrPageManifest)
    values: dict[str, object] = {
        "page": 1,
        "raster_width": 640,
        "raster_height": 480,
        "raster_scale": 1,
    }
    values.update(changes)
    for name, value in values.items():
        object.__setattr__(item, name, value)
    return item


@pytest.mark.parametrize(
    "manifest",
    [
        object(),
        (object(),),
        (_malformed_manifest_item(page=True),),
        (_malformed_manifest_item(raster_width=0),),
        (_malformed_manifest_item(raster_width=-1),),
        (_malformed_manifest_item(raster_height=float("inf")),),
        (_malformed_manifest_item(raster_scale=float("nan")),),
    ],
)
def test_public_extract_rejects_malformed_manifest_before_engine_or_progress(
    manifest: object,
) -> None:
    progress: list[dict[str, object]] = []
    engine_calls = 0

    class NeverEngine:
        def recognize(self, _request: object) -> OcrEngineRun:
            nonlocal engine_calls
            engine_calls += 1
            raise AssertionError("invalid manifest must stop before the engine")

    pipeline = OcrPipeline(runtime_version=RUNTIME_VERSION)
    request = OcrRequest(
        capture_id="capture-malformed-manifest",
        source=_source(),
        page_scope=None,
        manifest=manifest,  # type: ignore[arg-type]
        created_at=datetime.now(UTC),
        warnings=(),
        is_cancelled=lambda: False,
        progress=progress.append,
    )
    with pytest.raises(OcrProjectionError):
        pipeline.extract(request, NeverEngine())

    assert engine_calls == 0
    assert progress == []


def test_extract_requires_positional_request_and_engine() -> None:
    manifest = (OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),)
    request = _streaming_request(manifest, [], lambda: False)
    pipeline = OcrPipeline(runtime_version=RUNTIME_VERSION)

    with pytest.raises(TypeError):
        pipeline.extract(request, object(), warnings=())
    with pytest.raises(TypeError):
        pipeline.extract(request=request, engine=object())


def test_canonical_execution_stops_before_second_page_after_cancellation() -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []
    cancelled = False
    recognized_pages: list[int] = []

    class StreamingEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            nonlocal cancelled
            first = request.observe(
                manifest[0],
                OcrPageInput(
                    page=1,
                    text="first",
                    raster_width=640,
                    raster_height=480,
                    raster_scale=1,
                    provenance=_engine(),
                ),
                _engine(),
            )
            recognized_pages.append(first.page)
            cancelled = True
            if request.is_cancelled():
                raise InterruptedError
            raise AssertionError("second page recognition must not start")

    with pytest.raises(InterruptedError):
        OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            _streaming_request(manifest, progress, lambda: cancelled),
            StreamingEngine(),
        )

    assert recognized_pages == [1]
    assert [event["type"] for event in progress] == ["ocr-header", "ocr-page"]


def test_canonical_execution_emits_failed_page_and_no_success_on_provenance_change() -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []
    changed = OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="different-model",
        model_digest="sha256:" + "d" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )

    class ChangingEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            request.observe(
                manifest[0],
                OcrPageInput(
                    page=1,
                    text="first",
                    raster_width=640,
                    raster_height=480,
                    raster_scale=1,
                    provenance=_engine(),
                ),
                _engine(),
            )
            try:
                request.observe(
                    manifest[1],
                    OcrPageInput(
                        page=2,
                        text="second",
                        raster_width=640,
                        raster_height=480,
                        raster_scale=1,
                        provenance=changed,
                    ),
                    changed,
                )
            except ValueError:
                request.fail_page(manifest[1])
                raise
            raise AssertionError("provenance drift must fail")

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False),
        ChangingEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.code == "ocr_worker_protocol"
    assert outcome.projection.status is OcrProjectionStatus.FAILED
    assert [page.status for page in outcome.projection.pages] == [
        OcrPageStatus.RECOGNIZED,
        OcrPageStatus.FAILED,
    ]
    assert [event["type"] for event in progress] == [
        "ocr-header",
        "ocr-page",
        "ocr-page",
    ]
    assert progress[-1]["page"]["status"] == "failed"  # type: ignore[index]


def test_canonical_execution_keeps_empty_pages_and_returns_typed_no_text_outcome() -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []

    class EmptyEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            pages = tuple(
                request.observe(
                    expected,
                    OcrPageInput(
                        page=expected.page,
                        text="",
                        raster_width=expected.raster_width,
                        raster_height=expected.raster_height,
                        raster_scale=expected.raster_scale,
                        provenance=_engine(),
                    ),
                    _engine(),
                )
                for expected in manifest
            )
            return OcrEngineRun(pages=pages, provenance=_engine())

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False),
        EmptyEngine(),
    )

    assert not isinstance(outcome, OcrTerminalOutcome)
    assert outcome.status is OcrProjectionStatus.COMPLETED
    assert outcome.failure is None
    assert [page.status for page in outcome.pages] == [
        OcrPageStatus.EMPTY,
        OcrPageStatus.EMPTY,
    ]
    assert [event["type"] for event in progress] == [
        "ocr-header",
        "ocr-page",
        "ocr-page",
    ]


def test_canonical_execution_emits_no_progress_before_early_dml_failure() -> None:
    manifest = (OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),)
    progress: list[dict[str, object]] = []

    class UnavailableEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            raise OcrEngineFailure(kind="unavailable")

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False),
        UnavailableEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.code == "ocr_runtime_unavailable"
    assert progress == []


@pytest.mark.parametrize("page_sequence", [(2, 1), (1, 1)])
def test_private_execution_rejects_out_of_order_or_duplicate_pages(
    page_sequence: tuple[int, int],
) -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    progress: list[dict[str, object]] = []

    class InvalidOrderEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            pages = []
            for page_number in page_sequence:
                expected = manifest[page_number - 1]
                pages.append(
                    request.observe(
                        expected,
                        OcrPageInput(
                            page=page_number,
                            text=f"page {page_number}",
                            raster_width=640,
                            raster_height=480,
                            raster_scale=1,
                            provenance=_engine(),
                        ),
                        _engine(),
                    )
                )
            return OcrEngineRun(pages=tuple(pages), provenance=_engine())

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False),
        InvalidOrderEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.code == "ocr_worker_protocol"
    assert outcome.projection.status is OcrProjectionStatus.FAILED
    if page_sequence == (2, 1):
        assert progress == []
    else:
        assert [event["type"] for event in progress] == ["ocr-header", "ocr-page"]


def test_polygon_round_trip_preserves_each_predictor_point_in_wire_order() -> None:
    polygon = (
        (11.25, 20.5),
        (91.75, 18.0),
        (104.0, 61.25),
        (4.5, 64.0),
    )
    observation = OcrTextResult(
        text="perspective",
        device="cpu",
        model="pp-ocrv6-medium",
        digest="sha256:" + "b" * 64,
        regions=(OcrRegion(text="perspective", confidence=0.93, polygon=polygon),),
        raster_width=120,
        raster_height=80,
        raster_scale=1,
        provenance=_engine(),
    )
    pipeline = OcrPipeline(runtime_version=RUNTIME_VERSION)
    manifest = (OcrPageManifest(page=1, raster_width=120, raster_height=80, raster_scale=1),)
    progress: list[dict[str, object]] = []

    class PolygonEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            page = request.observe(manifest[0], observation, _engine())
            return OcrEngineRun(pages=(page,), provenance=_engine())

    projection = pipeline.extract(
        _streaming_request(manifest, progress, lambda: False),
        PolygonEngine(),
    )
    assert isinstance(projection, CaptureOcrProjection)
    wire = projection.model_dump(mode="json", by_alias=True)

    assert wire["pages"][0]["boxes"][0] == {
        "polygon": [{"x": x, "y": y} for x, y in polygon],
        "text": "perspective",
        "confidence": 0.93,
    }

    worker_wire = progress[-1]["page"]
    assert isinstance(worker_wire, dict)
    assert worker_wire["boxes"] == [
        {
            "polygon": [{"x": x, "y": y} for x, y in polygon],
            "text": "perspective",
            "confidence": 0.93,
        }
    ]


def _page_with_unwritten_lines(lines: object, **page: object) -> dict[str, Any]:
    corpus = json.loads(UNWRITTEN_LINES_FIXTURE.read_text("utf-8"))
    provenance = _engine().model_dump(mode="json", by_alias=True)
    box = {
        "polygon": [{"x": x, "y": y} for x, y in ((1, 1), (90, 1), (90, 20), (1, 20))],
        "text": corpus["boxText"],
        "confidence": 0.9,
    }
    return {
        "page": 1,
        "status": "recognized",
        "raster": {"width": 120, "height": 80, "scale": 1, "coordinateSystem": "pixel"},
        "text": corpus["boxText"],
        "boxes": [box],
        "confidence": 0.9,
        "provenance": provenance,
        "unwrittenLines": lines,
        **page,
    }


def test_unwritten_lines_stand_on_their_page_and_in_its_text() -> None:
    corpus = json.loads(UNWRITTEN_LINES_FIXTURE.read_text("utf-8"))
    lines = corpus["unwrittenLines"]
    page = OcrPageProjection.model_validate(_page_with_unwritten_lines(lines))
    assert page.model_dump(mode="json", by_alias=True)["unwrittenLines"] == lines
    for invalid in corpus["invalid"]:
        with pytest.raises(ValidationError):
            OcrPageProjection.model_validate(_page_with_unwritten_lines(invalid["unwrittenLines"]))
    too_many = [lines[2]] * (MAX_UNWRITTEN_LINES + 1)
    with pytest.raises(ValidationError):
        OcrPageProjection.model_validate(_page_with_unwritten_lines(too_many))
    empty = dict(status="empty", text="", boxes=[], confidence=None)
    assert OcrPageProjection.model_validate(_page_with_unwritten_lines([], **empty))
    with pytest.raises(ValidationError):
        OcrPageProjection.model_validate(_page_with_unwritten_lines(lines[2:], **empty))


def test_a_stored_page_without_unwritten_lines_still_reads() -> None:
    stored = _page_with_unwritten_lines([])
    del stored["unwrittenLines"]
    assert OcrPageProjection.model_validate(stored).unwritten_lines == []


def test_the_lines_of_an_engine_page_reach_the_projection_beside_unchanged_text() -> None:
    region = PageRegion("彼は", 0.9, ((1.0, 1.0), (50.0, 1.0), (50.0, 20.0), (1.0, 20.0)))
    lines = (
        UnwrittenLine((55.0, 20.5), (90.0, 20.5), TextPosition(0, 2)),
        UnwrittenLine((10.0, 60.0), (40.0, 61.0)),
    )

    def projection(unwritten_lines: tuple[UnwrittenLine, ...]) -> CaptureOcrProjection:
        class Engine:
            def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
                page = SimpleNamespace(
                    text="彼は", regions=(region,), unwritten_lines=unwritten_lines
                )
                observed = request.observe(request.manifest[0], page, _engine())
                return OcrEngineRun(pages=(observed,), provenance=_engine())

        result = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            _streaming_request((OcrPageManifest(1, 120, 80, 1.0),), [], lambda: False), Engine()
        )
        assert isinstance(result, CaptureOcrProjection)
        return result

    with_lines, without = projection(lines).pages[0], projection(()).pages[0]
    assert [line.model_dump(by_alias=True) for line in with_lines.unwritten_lines] == [
        {
            "start": {"x": 55.0, "y": 20.5},
            "end": {"x": 90.0, "y": 20.5},
            "textPosition": {"boxIndex": 0, "offset": 2},
        },
        {"start": {"x": 10.0, "y": 60.0}, "end": {"x": 40.0, "y": 61.0}, "textPosition": None},
    ]
    assert with_lines.model_copy(update={"unwritten_lines": []}) == without


def test_pipeline_rejects_polygon_outside_manifest_raster() -> None:
    polygon = ((0, 0), (10, 0), (10, 81), (0, 10))
    observation = OcrTextResult(
        text="outside",
        device="cpu",
        model="pp-ocrv6-medium",
        digest="sha256:" + "b" * 64,
        regions=(OcrRegion(text="outside", confidence=0.9, polygon=polygon),),
        raster_width=120,
        raster_height=80,
        raster_scale=1,
        provenance=_engine(),
    )
    manifest = (OcrPageManifest(page=1, raster_width=120, raster_height=80, raster_scale=1),)
    progress: list[dict[str, object]] = []

    class InvalidPolygonEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            request.observe(manifest[0], observation, _engine())
            raise AssertionError("invalid polygon must fail during observation")

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False),
        InvalidPolygonEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.code == "ocr_worker_protocol"
    assert outcome.projection.pages[0].status is OcrPageStatus.FAILED
    assert outcome.projection.pages[0].failure == outcome.failure
    assert progress == []


def test_public_pipeline_boundary_retired_helpers_are_absent() -> None:
    pipeline = OcrPipeline(runtime_version=RUNTIME_VERSION)

    for helper in ("normalize_observation", "serialize_page", "failed_page"):
        assert not hasattr(pipeline, helper)
    for private_alias in ("_OcrRequest", "_OcrEngineRequest", "_OcrEnginePort"):
        assert not hasattr(ocr_projection_module, private_alias)


def test_pipeline_failure_keeps_a_readable_typed_projection() -> None:
    class FailingEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            raise OcrEngineFailure(kind="worker")

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-failure",
            source=_source(),
            page_scope=None,
            manifest=(
                OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
            ),
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        FailingEngine(),
    )
    assert isinstance(outcome, OcrTerminalOutcome)

    projection = outcome.projection
    assert projection.status is OcrProjectionStatus.FAILED
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_failed"
    assert projection.pages[0].status is OcrPageStatus.FAILED
    assert projection.pages[0].failure == projection.failure


def test_invalid_model_digest_fails_closed_with_unavailable_provenance() -> None:
    class InvalidIdentityEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            return OcrEngineRun(
                pages=(
                    OcrPageInput(
                        page=1,
                        text="should not be trusted",
                        raster_width=640,
                        raster_height=480,
                        raster_scale=1,
                    ),
                ),
                provenance=CaptureEngine(
                    engine="text-recognition",
                    model="pp-ocrv6-medium",
                    digest="sha256:" + "0" * 64,
                    device="directml",
                ),
            )

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-invalid-model-digest",
            source=_source(),
            page_scope=None,
            manifest=(
                OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
            ),
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        InvalidIdentityEngine(),
    )
    assert isinstance(outcome, OcrTerminalOutcome)

    projection = outcome.projection
    assert projection.provenance.status == "unavailable"
    assert projection.provenance.reason == "protocol_failure"
    assert projection.pages[0].status is OcrPageStatus.FAILED
    assert projection.pages[0].provenance == projection.provenance
    assert "modelDigest" not in projection.provenance.model_dump(by_alias=True)


def test_all_empty_terminal_projection_completes() -> None:
    engine = _InMemoryOcrEngine(
        (
            OcrPageInput(page=1, text="", raster_width=640, raster_height=480, raster_scale=1),
            OcrPageInput(page=2, text="   ", raster_width=640, raster_height=480, raster_scale=1),
        )
    )

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-empty",
            source=_source(),
            page_scope=None,
            manifest=(
                OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
                OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
            ),
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        engine,
    )
    assert not isinstance(outcome, OcrTerminalOutcome)

    projection = outcome
    assert projection.status is OcrProjectionStatus.COMPLETED
    assert projection.failure is None
    assert [page.status for page in projection.pages] == [OcrPageStatus.EMPTY, OcrPageStatus.EMPTY]


def test_worker_failure_preserves_only_trusted_completed_pages() -> None:
    manifest = (
        OcrPageManifest(page=1, raster_width=640, raster_height=480, raster_scale=1),
        OcrPageManifest(page=2, raster_width=640, raster_height=480, raster_scale=1),
    )
    completed_pages = (
        OcrPageInput(
            page=1,
            text="trusted page",
            raster_width=640,
            raster_height=480,
            raster_scale=1,
            provenance=_engine(),
        ),
        OcrPageInput(
            page=2,
            text="untrusted raster",
            raster_width=641,
            raster_height=480,
            raster_scale=1,
        ),
    )

    class FailingEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            raise OcrEngineFailure(
                kind="protocol",
                completed_pages=completed_pages,
            )

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-protocol",
            source=_source(),
            page_scope=(1, 2),
            manifest=manifest,
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        FailingEngine(),
    )
    assert isinstance(outcome, OcrTerminalOutcome)

    assert outcome.failure.code == "ocr_worker_protocol"
    assert outcome.failure.message == "OCR worker returned an invalid response."
    assert [page.status for page in outcome.projection.pages] == [
        OcrPageStatus.RECOGNIZED,
        OcrPageStatus.FAILED,
    ]
    assert outcome.projection.pages[0].text == "trusted page"
    assert outcome.projection.pages[1].failure == outcome.failure


def test_pipeline_rejects_box_outside_raw_raster_as_typed_failure() -> None:
    engine = _InMemoryOcrEngine(
        (
            OcrPageInput(
                page=1,
                text="text",
                raster_width=10,
                raster_height=10,
                raster_scale=1,
                boxes=((9, 9, 2, 2),),
            ),
        )
    )

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-box",
            source=_source(),
            page_scope=None,
            manifest=(OcrPageManifest(page=1, raster_width=10, raster_height=10, raster_scale=1),),
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        engine,
    )
    assert isinstance(outcome, OcrTerminalOutcome)

    assert outcome.projection.failure is not None
    assert outcome.projection.failure.code == "ocr_worker_protocol"
    assert outcome.projection.pages[0].status is OcrPageStatus.FAILED


def test_pipeline_requires_a_nonempty_ordered_manifest() -> None:
    with pytest.raises(OcrProjectionError, match="complete and ordered"):
        OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            OcrRequest(
                capture_id="capture-no-pages",
                source=_source(),
                page_scope=None,
                manifest=(),
                created_at=datetime.now(UTC),
                warnings=(),
                is_cancelled=lambda: False,
            ),
            _InMemoryOcrEngine(()),
        )


def test_extraction_outcome_owns_projection_without_raw_capture_side_channel() -> None:
    raw = RawCapture(
        source=_source(),
        segments=[
            RawCaptureSegment(
                segment_id="page-1",
                order=0,
                locator=PageLocator(page=1),
                text="recognized",
            )
        ],
        source_text="recognized",
        extraction_engine=CaptureEngine(
            engine="text-recognition",
            model="model",
            digest="sha256:" + "d" * 64,
            device="cpu",
        ),
        created_at=datetime.now(UTC),
    )
    outcome = CaptureExtractionOutcome(raw=raw, ocr_projection=None)

    assert outcome.raw is raw
    assert outcome.ocr_projection is None
    assert not hasattr(ocr_projection_module, "OcrProjectionExtractor")
    assert not hasattr(RawCapture, "attach_ocr_projection")
    assert not hasattr(raw, "ocr_projection")


def _selection_manifest(pages: tuple[int, ...]) -> tuple[OcrPageManifest, ...]:
    return tuple(
        OcrPageManifest(page=page, raster_width=640, raster_height=480, raster_scale=1)
        for page in pages
    )


def test_canonical_request_keeps_source_page_numbers_of_a_non_contiguous_selection() -> None:
    selection = (3, 7, 8, 20)
    manifest = _selection_manifest(selection)
    progress: list[dict[str, object]] = []

    class SourcePageEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            pages = tuple(
                request.observe(
                    expected,
                    OcrPageInput(
                        page=expected.page,
                        text=f"source page {expected.page}",
                        raster_width=expected.raster_width,
                        raster_height=expected.raster_height,
                        raster_scale=expected.raster_scale,
                        provenance=_engine(),
                    ),
                    _engine(),
                )
                for expected in request.manifest
            )
            return OcrEngineRun(pages=pages, provenance=_engine())

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False, page_scope=selection),
        SourcePageEngine(),
    )

    assert isinstance(outcome, CaptureOcrProjection)
    assert outcome.processed_page_count == 4
    assert [page.page for page in outcome.pages] == list(selection)
    assert [page.text for page in outcome.pages] == [f"source page {page}" for page in selection]
    header = progress[0]
    assert header["type"] == "ocr-header"
    assert [item["page"] for item in header["pages"]] == list(selection)  # type: ignore[index]
    assert [event["page"]["page"] for event in progress[1:]] == list(selection)  # type: ignore[index]


def test_worker_failure_of_a_selection_keeps_trusted_pages_by_source_number() -> None:
    manifest = _selection_manifest((3, 7))

    class FailingEngine:
        def recognize(self, _request: OcrEngineRequest) -> OcrEngineRun:
            raise OcrEngineFailure(
                kind="protocol",
                completed_pages=(
                    OcrPageInput(
                        page=3,
                        text="trusted source page 3",
                        raster_width=640,
                        raster_height=480,
                        raster_scale=1,
                        provenance=_engine(),
                    ),
                ),
            )

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        OcrRequest(
            capture_id="capture-selection-protocol",
            source=_source(),
            page_scope=(3, 7),
            manifest=manifest,
            created_at=datetime.now(UTC),
            warnings=(),
            is_cancelled=lambda: False,
        ),
        FailingEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert [(page.page, page.status) for page in outcome.projection.pages] == [
        (3, OcrPageStatus.RECOGNIZED),
        (7, OcrPageStatus.FAILED),
    ]


@pytest.mark.parametrize("pages", [(7, 3), (3, 3)])
def test_pipeline_rejects_a_manifest_that_is_not_ascending_source_pages(
    pages: tuple[int, ...],
) -> None:
    with pytest.raises(OcrProjectionError, match="complete and ordered"):
        OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
            OcrRequest(
                capture_id="capture-unordered-selection",
                source=_source(),
                page_scope=None,
                manifest=_selection_manifest(pages),
                created_at=datetime.now(UTC),
                warnings=(),
                is_cancelled=lambda: False,
            ),
            _InMemoryOcrEngine(()),
        )


def test_engine_page_out_of_selection_order_is_a_typed_protocol_failure() -> None:
    manifest = _selection_manifest((3, 7))
    progress: list[dict[str, object]] = []

    class OutOfOrderEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            page = request.observe(
                manifest[1],
                OcrPageInput(
                    page=7,
                    text="page 7 first",
                    raster_width=640,
                    raster_height=480,
                    raster_scale=1,
                    provenance=_engine(),
                ),
                _engine(),
            )
            return OcrEngineRun(pages=(page,), provenance=_engine())

    outcome = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request(manifest, progress, lambda: False, page_scope=(3, 7)),
        OutOfOrderEngine(),
    )

    assert isinstance(outcome, OcrTerminalOutcome)
    assert outcome.failure.code == "ocr_worker_protocol"
    assert progress == []


@pytest.mark.parametrize("pages", [[7, 3], [3, 3], [0, 3]])
def test_projection_contract_requires_ascending_source_page_numbers(pages: list[int]) -> None:
    def page(number: int) -> dict[str, object]:
        return {
            "page": number,
            "status": "empty",
            "raster": {"width": 1, "height": 1, "scale": 1, "coordinateSystem": "pixel"},
            "provenance": _engine().model_dump(mode="json", by_alias=True),
        }

    payload = {
        "apiVersion": "2.0",
        "schemaVersion": "3",
        "captureId": "capture-contract",
        "status": "failed",
        "source": None,
        "pages": [page(3), page(7)],
        "processedPageCount": 2,
        "runtimeVersion": RUNTIME_VERSION,
        "contractSetSha256": "d" * 64,
        "provenance": _engine().model_dump(mode="json", by_alias=True),
        "failure": {
            "code": "ocr_worker_failed",
            "message": "No text.",
            "stage": "extraction",
            "retryable": False,
        },
        "createdAt": "2026-10-19T00:00:00+00:00",
    }
    assert [item.page for item in CaptureOcrProjection.model_validate(payload).pages] == [3, 7]

    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate({**payload, "pages": [page(n) for n in pages]})
    legacy_page_count = {**payload}
    legacy_page_count["pageCount"] = legacy_page_count.pop("processedPageCount")
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(legacy_page_count)
    legacy_contract = {**payload}
    legacy_contract["contractSha256"] = legacy_contract.pop("contractSetSha256")
    with pytest.raises(ValidationError):
        CaptureOcrProjection.model_validate(legacy_contract)


def test_region_geometry_uses_polygon_or_corner_rectangle() -> None:
    polygon = ((1.0, 2.0), (3.0, 2.0), (3.5, 4.0), (1.0, 4.0))
    page = _normalized_page(
        SimpleNamespace(
            text="  page text  ",
            confidence=0.4,
            region_confidences=(2.0,),
            boxes=((1, 1, 2, 2),),
            regions=(
                SimpleNamespace(
                    text="  poly  ", confidence=0.25, polygon=polygon, box=(9, 9, 12, 12)
                ),
                SimpleNamespace(text="rect", confidence=None, box=(10, 20, 40, 50)),
                SimpleNamespace(text="empty", confidence=0.0, polygon=(), box=(1, 1, 3, 3)),
                SimpleNamespace(text="skip", confidence=0.5),
                SimpleNamespace(polygon=((5, 5), (6, 5), (6, 6), (5, 6))),
            ),
            status="recognized",
            provenance=_engine(),
        )
    )

    assert page.text == "page text"
    assert page.confidence is None
    assert page.page == 1
    assert page.status is OcrPageStatus.RECOGNIZED
    assert page.provenance == _engine()
    assert page.region_confidences == (0.25, 0.0, 0.5)
    assert page.boxes == (
        OcrBoxInput(polygon=polygon, text="poly", confidence=0.25),
        OcrBoxInput(
            polygon=((10.0, 20.0), (40.0, 20.0), (40.0, 50.0), (10.0, 50.0)),
            text="rect",
            confidence=None,
        ),
        OcrBoxInput(
            polygon=((1.0, 1.0), (3.0, 1.0), (3.0, 3.0), (1.0, 3.0)),
            text="empty",
            confidence=0.0,
        ),
        OcrBoxInput(
            polygon=((5.0, 5.0), (6.0, 5.0), (6.0, 6.0), (5.0, 6.0)),
            text="page text",
            confidence=None,
        ),
    )


def test_region_geometry_checks_text_and_confidence_before_polygon() -> None:
    with pytest.raises(OcrProjectionError, match="OCR engine page text is invalid"):
        _normalized_page(SimpleNamespace(text=None, regions=(SimpleNamespace(text=1),)))
    with pytest.raises(OcrProjectionError, match="OCR region text is invalid"):
        _normalized_page(
            SimpleNamespace(
                text="page",
                confidence=2,
                regions=(SimpleNamespace(text=1, polygon=((1, 1), (2, 1), (2, 2), (1, 2))),),
            )
        )
    with pytest.raises(OcrProjectionError, match="OCR engine confidence is invalid"):
        _normalized_page(
            SimpleNamespace(
                text="page",
                regions=(SimpleNamespace(text="t", confidence=2, polygon=(-1, 0, 2, 2)),),
            )
        )


def test_rectangle_geometry_uses_size_or_normalized_box() -> None:
    owned = ((2.0, 3.0), (8.0, 3.0), (8.0, 9.0), (2.0, 4.0))
    page = _normalized_page(
        SimpleNamespace(
            text="  line  ",
            confidence=0.7,
            page=1,
            region_confidences=(1, None, 0.8),
            boxes=(
                (10, 20, 30, 40),
                OcrBoxInput(polygon=owned, text="  owned  ", confidence=0.2),
                (1, 1, 2, 2),
            ),
            status="recognized",
            provenance=_engine(),
        )
    )

    assert page.text == "line"
    assert page.confidence is None
    assert page.region_confidences == (1.0, 0.8)
    assert page.boxes == (
        OcrBoxInput(
            polygon=((10.0, 20.0), (40.0, 20.0), (40.0, 60.0), (10.0, 60.0)),
            text="line",
            confidence=1.0,
        ),
        OcrBoxInput(polygon=owned, text="owned", confidence=0.2),
        OcrBoxInput(
            polygon=((1.0, 1.0), (3.0, 1.0), (3.0, 3.0), (1.0, 3.0)),
            text="line",
            confidence=0.8,
        ),
    )

    stored = _normalized_page(
        SimpleNamespace(
            text="line",
            boxes=(OcrBoxInput(polygon=owned, text="owned", confidence=0.2),),
            provenance=_engine(),
        )
    )
    assert stored.region_confidences == ()
    assert stored.boxes[0].confidence == 0.2


def test_rectangle_geometry_checks_polygon_before_confidence() -> None:
    with pytest.raises(OcrProjectionError, match="OCR polygon is invalid"):
        _normalized_page(
            SimpleNamespace(text="line", boxes=((10, 20, 0, 5),), region_confidences=(2,))
        )
    with pytest.raises(OcrProjectionError, match="OCR engine confidence is invalid"):
        _normalized_page(
            SimpleNamespace(
                text="line",
                boxes=((10, 20, 30, 40),),
                region_confidences=(0.5, 2),
            )
        )
    with pytest.raises(OcrProjectionError, match="OCR box text is invalid"):
        _normalized_page(
            SimpleNamespace(
                text="line",
                boxes=(
                    OcrBoxInput(
                        polygon=((1, 1), (2, 1), (2, 2), (1, 2)), text="  ", confidence=0.2
                    ),
                ),
            )
        )


def test_empty_regions_ignore_boxes_and_read_region_confidences() -> None:
    page = _normalized_page(
        SimpleNamespace(
            text="kept",
            regions=(),
            boxes=((10, 20, 30, 40),),
            region_confidences=(0.3, None),
            provenance=_engine(),
        )
    )

    assert page.boxes == ()
    assert page.region_confidences == (0.3,)
    with pytest.raises(OcrProjectionError, match="OCR engine confidence is invalid"):
        _normalized_page(
            SimpleNamespace(
                text="kept", regions=(), region_confidences=(2.0,), provenance=_engine()
            )
        )


def test_page_input_skips_geometry_conversion_and_strips_text() -> None:
    original = OcrPageInput(
        page=1,
        text="kept",
        raster_width=120,
        raster_height=80,
        raster_scale=1,
        boxes=((10, 20, 30, 40),),
        region_confidences=(0.5,),
        provenance=_engine(),
    )
    spaced = OcrPageInput(
        page=1,
        text="  kept  ",
        raster_width=120,
        raster_height=80,
        raster_scale=1,
        boxes=((10, 20, 30, 40),),
        provenance=_engine(),
    )

    assert _normalized_page(original) is original
    stripped = _normalized_page(spaced)
    assert stripped is not spaced
    assert stripped.text == "kept"
    assert stripped.boxes == ((10, 20, 30, 40),)
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(
            OcrPageInput(
                page=1,
                text="kept",
                raster_width=10,
                raster_height=10,
                raster_scale=1,
                provenance=_engine(),
            ),
            use_manifest_raster=True,
        )


@pytest.mark.parametrize(
    "observation",
    [
        SimpleNamespace(
            text="text",
            regions=(
                SimpleNamespace(
                    text="text",
                    confidence=0.5,
                    polygon=((1, 1), (2, 1), (2, 2), (1, 2)),
                ),
            ),
            raster_width=121,
            provenance=_engine(),
        ),
        SimpleNamespace(
            text="text",
            boxes=((10, 20, 30, 40),),
            region_confidences=(0.5,),
            raster_width=121,
            provenance=_engine(),
        ),
        SimpleNamespace(
            text="text",
            boxes=((10, 20, 30, 40),),
            raster_scale=2,
            provenance=_engine(),
        ),
        OcrPageInput(
            page=2,
            text="text",
            raster_width=120,
            raster_height=80,
            raster_scale=1,
            provenance=_engine(),
        ),
    ],
)
def test_each_observation_shares_the_manifest_mismatch(observation: object) -> None:
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(observation)


def test_manifest_check_runs_after_status_and_before_raster_bounds() -> None:
    with pytest.raises(OcrProjectionError, match="OCR engine page status is invalid"):
        _normalized_page(
            SimpleNamespace(text="page", status="nope", raster_width=1, provenance=_engine())
        )
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(
            SimpleNamespace(
                text="page",
                boxes=((0, 0, 10, 90),),
                raster_width=121,
                provenance=_engine(),
            )
        )
    with pytest.raises(
        OcrProjectionError, match="OCR polygon must stay inside the raw raster bounds"
    ):
        _normalized_page(
            SimpleNamespace(text="page", boxes=((0, 0, 10, 90),), provenance=_engine())
        )
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(
            SimpleNamespace(text="page", raster_scale=1, provenance=_engine()),
            raster_scale_override=0.0,
        )


def test_manifest_raster_policy_and_scale_override() -> None:
    differing = SimpleNamespace(
        text="page",
        raster_width=10,
        raster_height=10,
        raster_scale=4,
        provenance=_engine(),
    )

    forced = _normalized_page(differing, use_manifest_raster=True, raster_scale_override=1)
    assert (forced.raster_width, forced.raster_height, forced.raster_scale) == (120, 80, 1)
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(differing, use_manifest_raster=True, raster_scale_override=2)
    with pytest.raises(OcrProjectionError, match="OCR page metadata does not match the manifest"):
        _normalized_page(differing, use_manifest_raster=False, raster_scale_override=1)

    fallback = _normalized_page(
        SimpleNamespace(text="page", raster_width=0, raster_height=None, provenance=_engine())
    )
    assert (fallback.raster_width, fallback.raster_height, fallback.raster_scale) == (120, 80, 1)

    manifest = _page_manifest()
    progress: list[dict[str, object]] = []

    class RectangleEngine:
        def recognize(self, request: OcrEngineRequest) -> OcrEngineRun:
            page = request.observe(
                manifest,
                SimpleNamespace(
                    text="line",
                    boxes=((10, 20, 30, 40),),
                    region_confidences=(0.5,),
                    raster_width=120,
                    raster_height=80,
                    raster_scale=4,
                    provenance=_engine(),
                ),
                _engine(),
            )
            return OcrEngineRun(pages=(page,), provenance=_engine())

    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).extract(
        _streaming_request((manifest,), progress, lambda: False),
        RectangleEngine(),
    )
    assert isinstance(projection, CaptureOcrProjection)
    assert projection.pages[0].raster.scale == 1
    assert projection.pages[0].confidence == pytest.approx(0.5)
    assert [(point.x, point.y) for point in projection.pages[0].boxes[0].polygon] == [
        (10, 20),
        (40, 20),
        (40, 60),
        (10, 60),
    ]


def test_observation_provenance_prefers_an_object_then_identity_then_override() -> None:
    identity = SimpleNamespace(
        text="hi",
        model="pp-ocrv6-medium",
        digest="sha256:" + "b" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )
    failure = OperationFailure(
        code="ocr_page_failed",
        message="OCR page processing failed.",
        stage="extraction",
        retryable=False,
    )

    assert _normalized_page(identity, provenance_override=_other_engine()).provenance == _engine()
    assert (
        _normalized_page(
            SimpleNamespace(text="hi", provenance=_engine(), model=""),
            provenance_override=_other_engine(),
        ).provenance
        == _engine()
    )
    assert _normalized_page(
        SimpleNamespace(text="hi"), provenance_override=_other_engine()
    ).provenance == (_other_engine())
    failed = _normalized_page(
        SimpleNamespace(
            text="", status="failed", failure=failure, page_number=9, provenance=_engine()
        )
    )
    assert failed.failure is failure
    assert failed.status is OcrPageStatus.FAILED
    assert failed.page == 1
    with pytest.raises(OcrProjectionError, match="OCR observation model identity is unavailable"):
        _normalized_page(
            SimpleNamespace(text="hi", model="", digest="sha256:" + "b" * 64, device="directml")
        )
    with pytest.raises(ValidationError, match="require resolved provenance"):
        OcrPipeline(runtime_version=RUNTIME_VERSION)._normalize_observation(
            _page_manifest(), SimpleNamespace(text="hi")
        )
    unstored = OcrPipeline(runtime_version=RUNTIME_VERSION)._normalize_observation(
        _page_manifest(),
        SimpleNamespace(text="", status="failed", failure=failure),
    )
    assert unstored.provenance is None
    assert unstored.failure is failure
