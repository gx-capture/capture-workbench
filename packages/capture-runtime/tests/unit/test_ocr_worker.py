from __future__ import annotations

import hashlib
import json
import runpy
import sys
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from PIL import Image

import capture_runtime.workers.ocr_main as ocr_main
from capture_runtime._worker_payloads import WorkerResultError
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    OcrAdapterClass,
    OcrComputeMode,
    OcrComputePreflight,
    OcrProvenance,
)
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.ocr.infrastructure.ocr_page_result import OcrRegion, OcrTextResult
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    OcrComputePlan,
    OcrGpuAdapter,
    OcrGpuCapabilitySnapshot,
)
from capture_runtime.ocr.infrastructure.ocr_profile import (
    CANONICAL_PROFILE_PATH,
    canonical_json_bytes,
)
from capture_runtime.ocr.infrastructure.ocr_projection import (
    OcrEngineRequest,
    OcrPageInput,
    OcrPageManifest,
)
from capture_runtime.ocr.infrastructure.ocr_reading_order import plan_reading_order
from capture_runtime.ocr.infrastructure.ocr_worker_result import (
    _assert_ocr_progress_matches_final,
    parse_ocr_progress,
)
from capture_runtime.ocr.infrastructure.ocr_worker_run import (
    parse_ocr_compute_preflight,
    parse_run_result,
)
from capture_runtime.worker_contracts import WorkerRequest


def _request(operation: str) -> WorkerRequest:
    return WorkerRequest(
        request_id="ocr-prepare-test",
        operation=operation,  # type: ignore[arg-type]
        payload={},
    )


class _StaticProbe:
    def __init__(self, snapshot: OcrGpuCapabilitySnapshot) -> None:
        self.snapshot = snapshot

    def probe(self) -> OcrGpuCapabilitySnapshot:
        return self.snapshot


def _gpu_plan_dict() -> dict[str, object]:
    adapter = OcrGpuAdapter(
        index=0,
        adapter_class=OcrAdapterClass.DEDICATED,
        is_software=False,
        luid="00000000000000aa",
        high_performance_rank=0,
        vendor_id=0x10DE,
        pci_device_id=0x2204,
        subsystem_id=1,
        revision=1,
        description="test-gpu",
    )
    selection = OcrComputePlan(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="a" * 64,
        worker_sha256="b" * 64,
        capability_probe=_StaticProbe(
            OcrGpuCapabilitySnapshot(
                adapters=(adapter,),
                high_performance_adapters=(adapter,),
                ordinary_adapters=(adapter,),
                dml_provider_available=True,
                ort_version="1.24.4",
            )
        ),
    ).select()
    assert selection is not None
    return selection.execution_plan.to_dict()


def _resolved_test_provenance() -> OcrProvenance:
    return OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="test-model",
        model_digest="sha256:" + "1" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )


def _worker_page_result(
    page: dict[str, object], *, include_segment: bool = True
) -> dict[str, object]:
    return {
        "segments": [
            {
                "order": 0,
                "text": page["text"],
                "page": page["page"],
                "startMs": None,
                "endMs": None,
            }
        ]
        if include_segment
        else [],
        "provenance": _resolved_test_provenance().model_dump(mode="json", by_alias=True),
        "warnings": [],
        "pages": [page],
    }


def _worker_box(index: int, confidence: object = 0.93) -> dict[str, object]:
    left = 1 + index * 4
    return {
        "polygon": [
            {"x": left, "y": 2},
            {"x": left + 20, "y": 2},
            {"x": left + 20, "y": 20},
            {"x": left, "y": 20},
        ],
        "text": f"region-{index}",
        "confidence": confidence,
    }


def _recognized_worker_page(
    *,
    boxes: list[object],
    region_confidences: list[object],
    confidence: object = None,
) -> dict[str, object]:
    return {
        "page": 1,
        "status": "recognized",
        "text": "recognized page",
        "boxes": boxes,
        "regionConfidences": region_confidences,
        "unwrittenLines": [],
        "confidence": confidence,
        "raster": {
            "width": 120,
            "height": 80,
            "scale": 1,
            "coordinateSystem": "pixel",
        },
        "failure": None,
    }


@pytest.mark.parametrize(
    ("boxes", "region_confidences", "message"),
    [
        ([_worker_box(0), _worker_box(1)], [0.93], "cardinality"),
        ([_worker_box(0)], [0.93, 0.92], "cardinality"),
        ([_worker_box(0, None)], [0.93], "does not match"),
        ([_worker_box(0, 0.92)], [0.93], "does not match"),
        ([_worker_box(0, 0.93)], [], "requires a matching"),
    ],
)
def test_worker_page_parser_enforces_box_score_index_mapping(
    boxes: list[object],
    region_confidences: list[object],
    message: str,
) -> None:
    page = _recognized_worker_page(
        boxes=boxes,
        region_confidences=region_confidences,
    )

    with pytest.raises(WorkerResultError, match=message):
        parse_run_result(_worker_page_result(page))


@pytest.mark.parametrize(
    "bad_score",
    [None, True, float("nan"), float("inf"), 10**1000, -0.1, 1.1, "0.93"],
)
def test_worker_page_parser_rejects_invalid_region_score(bad_score: object) -> None:
    page = _recognized_worker_page(
        boxes=[_worker_box(0, bad_score)],
        region_confidences=[bad_score],
    )

    with pytest.raises(WorkerResultError, match="confidence"):
        parse_run_result(_worker_page_result(page))


@pytest.mark.parametrize("page_confidence", [None, 0.0])
def test_worker_page_parser_accepts_explicit_no_score_page(page_confidence: float | None) -> None:
    page = _recognized_worker_page(
        boxes=[_worker_box(0, None)],
        region_confidences=[],
        confidence=page_confidence,
    )

    result = parse_run_result(_worker_page_result(page))

    assert result.pages[0].status == "recognized"
    assert result.pages[0].confidence == page_confidence
    assert result.pages[0].region_confidences == ()
    assert result.pages[0].boxes[0].confidence is None


def test_worker_page_parser_rejects_empty_page_with_recognized_payload() -> None:
    page = _recognized_worker_page(
        boxes=[_worker_box(0, 0.93)],
        region_confidences=[0.93],
    )
    page.update({"status": "empty", "text": "", "confidence": None})

    with pytest.raises(WorkerResultError, match="empty worker OCR pages"):
        parse_run_result(_worker_page_result(page, include_segment=False))


def test_worker_page_parser_rejects_failed_page_with_recognized_scores() -> None:
    page = _recognized_worker_page(
        boxes=[_worker_box(0, 0.93)],
        region_confidences=[0.93],
    )
    page.update(
        {
            "status": "failed",
            "text": "",
            "confidence": None,
            "failure": {
                "code": "ocr_page_failed",
                "message": "OCR page processing failed.",
                "stage": "extraction",
                "retryable": True,
            },
        }
    )

    with pytest.raises(WorkerResultError, match="failed worker OCR pages"):
        parse_run_result(_worker_page_result(page, include_segment=False))


def test_ocr_progress_rejects_unavailable_header_before_recognized_page() -> None:
    header = {
        "type": "ocr-header",
        "pageCount": 1,
        "provenance": {
            "status": "unavailable",
            "profileId": "ocr-pipeline-v1",
            "profileSpecSha256": "c" * 64,
            "reason": "protocol_failure",
        },
        "pages": [
            {
                "page": 1,
                "raster": {
                    "width": 120,
                    "height": 80,
                    "scale": 1,
                    "coordinateSystem": "pixel",
                },
            }
        ],
    }
    page = {
        "type": "ocr-page",
        "page": _recognized_worker_page(boxes=[], region_confidences=[]),
    }

    with pytest.raises(WorkerResultError, match="resolved provenance"):
        parse_ocr_progress([header, page])


@pytest.mark.parametrize("missing_field", ["modelDigest", "device", "profileSpecSha256"])
def test_ocr_progress_rejects_resolved_header_missing_identity(missing_field: str) -> None:
    provenance = _resolved_test_provenance().model_dump(mode="json", by_alias=True)
    del provenance[missing_field]
    header = {
        "type": "ocr-header",
        "pageCount": 1,
        "provenance": provenance,
        "pages": [
            {
                "page": 1,
                "raster": {
                    "width": 120,
                    "height": 80,
                    "scale": 1,
                    "coordinateSystem": "pixel",
                },
            }
        ],
    }

    with pytest.raises(WorkerResultError, match="unexpected fields"):
        parse_ocr_progress([header])


def test_ocr_progress_keeps_typed_failed_page_after_resolved_header() -> None:
    header = {
        "type": "ocr-header",
        "pageCount": 1,
        "provenance": _resolved_test_provenance().model_dump(mode="json", by_alias=True),
        "pages": [
            {
                "page": 1,
                "raster": {
                    "width": 120,
                    "height": 80,
                    "scale": 1,
                    "coordinateSystem": "pixel",
                },
            }
        ],
    }
    failed_page = _recognized_worker_page(boxes=[], region_confidences=[])
    failed_page.update(
        {
            "status": "failed",
            "text": "",
            "failure": {
                "code": "ocr_page_failed",
                "message": "OCR page processing failed.",
                "stage": "extraction",
                "retryable": True,
            },
        }
    )

    progress = parse_ocr_progress([header, {"type": "ocr-page", "page": failed_page}])

    assert progress is not None
    assert progress.provenance is not None and progress.provenance.is_resolved
    assert progress.pages[0].status == "failed"
    assert progress.pages[0].failure is not None
    assert progress.pages[0].failure.code == "ocr_page_failed"


def _source_page(page: int) -> dict[str, object]:
    return {
        **_recognized_worker_page(boxes=[], region_confidences=[]),
        "page": page,
        "text": f"source page {page}",
    }


def _source_page_header(pages: list[int]) -> dict[str, object]:
    return {
        "type": "ocr-header",
        "pageCount": len(pages),
        "provenance": _resolved_test_provenance().model_dump(mode="json", by_alias=True),
        "pages": [
            {
                "page": page,
                "raster": {"width": 120, "height": 80, "scale": 1, "coordinateSystem": "pixel"},
            }
            for page in pages
        ],
    }


def test_worker_result_and_progress_parsers_keep_source_page_numbers() -> None:
    selection = [3, 7, 8, 20]
    result = parse_run_result(
        {
            **_worker_page_result(_source_page(3)),
            "segments": [
                {
                    "order": index,
                    "text": f"source page {page}",
                    "page": page,
                    "startMs": None,
                    "endMs": None,
                }
                for index, page in enumerate(selection)
            ],
            "pages": [_source_page(page) for page in selection],
        }
    )
    progress = parse_ocr_progress(
        [
            _source_page_header(selection),
            *({"type": "ocr-page", "page": _source_page(page)} for page in selection[:2]),
        ]
    )

    assert [page.page for page in result.pages] == selection
    assert [segment.page for segment in result.segments] == selection
    assert progress is not None
    assert progress.page_count == 4
    assert [page.page for page in progress.page_manifest] == selection
    assert [page.page for page in progress.pages] == [3, 7]


@pytest.mark.parametrize("pages", [[7, 3], [3, 3], [0, 3]])
def test_worker_result_parser_rejects_pages_that_do_not_ascend(pages: list[int]) -> None:
    with pytest.raises(WorkerResultError, match="page order must be ascending"):
        parse_run_result(
            {
                **_worker_page_result(_source_page(3), include_segment=False),
                "pages": [_source_page(page) for page in pages],
            }
        )


def test_ocr_progress_rejects_a_page_outside_the_selection() -> None:
    with pytest.raises(WorkerResultError, match="progress page number is invalid"):
        parse_ocr_progress(
            [_source_page_header([3, 7]), {"type": "ocr-page", "page": _source_page(2)}]
        )


def test_worker_result_parser_preserves_canonical_polygon_wire_shape() -> None:
    polygon = [
        {"x": 11.25, "y": 20.5},
        {"x": 91.75, "y": 18.0},
        {"x": 104.0, "y": 61.25},
        {"x": 4.5, "y": 64.0},
    ]
    result = parse_run_result(
        {
            "segments": [
                {"order": 0, "text": "perspective", "page": 1, "startMs": None, "endMs": None}
            ],
            "provenance": _resolved_test_provenance().model_dump(mode="json", by_alias=True),
            "warnings": [],
            "pages": [
                {
                    "page": 1,
                    "status": "recognized",
                    "text": "perspective",
                    "boxes": [{"polygon": polygon, "text": "perspective", "confidence": 0.93}],
                    "regionConfidences": [0.93],
                    "unwrittenLines": [],
                    "confidence": 0.93,
                    "raster": {
                        "width": 120,
                        "height": 80,
                        "scale": 1,
                        "coordinateSystem": "pixel",
                    },
                    "failure": None,
                }
            ],
        }
    )

    assert result.pages[0].boxes[0].polygon == tuple((point["x"], point["y"]) for point in polygon)


def test_ocr_run_prepares_native_runtime_before_cancellation_listener(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ocr_main, "_import_ocr_runtime", lambda: calls.append("prepared"))

    ocr_main.prepare(_request("run"))
    ocr_main.prepare(_request("probe"))

    assert calls == ["prepared"]


def test_ocr_compute_preflight_uses_worker_capability_probe_without_model_initialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StaticProbe:
        def probe(self) -> OcrGpuCapabilitySnapshot:
            return OcrGpuCapabilitySnapshot(
                adapters=(OcrGpuAdapter(0, OcrAdapterClass.DEDICATED),),
                dml_provider_available=True,
            )

    monkeypatch.setattr(ocr_main, "NativeOcrGpuCapabilityProbe", StaticProbe)

    class FailingAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("compute preflight must not initialize the OCR adapter")

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", FailingAdapter)
    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-compute-preflight-test",
            operation="preflight",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": None,
                "contractSetSha256": "a" * 64,
                "runtimeVersion": RUNTIME_VERSION,
                "options": {},
            },
        ),
        Event(),
    )

    expected_worker_sha256 = hashlib.sha256(Path(ocr_main.__file__).read_bytes()).hexdigest()
    expected_readiness = OcrComputePreflight(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="a" * 64,
        worker_sha256=expected_worker_sha256,
        mode=OcrComputeMode.GPU,
        adapter_class=OcrAdapterClass.DEDICATED,
        user_notice_required=False,
    ).model_dump(mode="json", by_alias=True)
    assert result["readiness"] == expected_readiness
    assert result["executionPlan"]["mode"] == "gpu"
    assert result["selectionProof"]["dmlDeviceId"] == 0
    assert (
        parse_ocr_compute_preflight(result).model_dump(mode="json", by_alias=True)
        == expected_readiness
    )


def test_ocr_compute_preflight_reports_the_runtime_version_the_runtime_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StaticProbe:
        def probe(self) -> OcrGpuCapabilitySnapshot:
            return OcrGpuCapabilitySnapshot()

    monkeypatch.setattr(ocr_main, "NativeOcrGpuCapabilityProbe", StaticProbe)

    def preflight(runtime_version: object) -> dict[str, object]:
        return ocr_main.handle(
            WorkerRequest(
                request_id="ocr-runtime-version-test",
                operation="preflight",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": "fixture",
                    "modelPath": None,
                    "contractSetSha256": "a" * 64,
                    "runtimeVersion": runtime_version,
                    "options": {},
                },
            ),
            Event(),
        )

    readiness = preflight("9.9.9")["readiness"]
    assert isinstance(readiness, dict)
    assert readiness["runtimeVersion"] == "9.9.9"
    for invalid in ("", "9.9", "9.9.9-beta", 990, None):
        with pytest.raises(ValueError, match="runtimeVersion is invalid"):
            preflight(invalid)


@pytest.mark.parametrize(
    ("snapshot", "reason_code", "adapter_class"),
    [
        (
            OcrGpuCapabilitySnapshot(),
            "no_compatible_gpu",
            OcrAdapterClass.UNKNOWN,
        ),
        (
            OcrGpuCapabilitySnapshot(
                adapters=(OcrGpuAdapter(0, OcrAdapterClass.INTEGRATED),),
                dml_provider_available=False,
            ),
            "gpu_provider_unavailable",
            OcrAdapterClass.INTEGRATED,
        ),
    ],
)
def test_ocr_compute_preflight_worker_reports_typed_cpu_reason(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: OcrGpuCapabilitySnapshot,
    reason_code: str,
    adapter_class: OcrAdapterClass,
) -> None:
    class StaticProbe:
        def probe(self) -> OcrGpuCapabilitySnapshot:
            return snapshot

    monkeypatch.setattr(ocr_main, "NativeOcrGpuCapabilityProbe", StaticProbe)
    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-compute-cpu-test",
            operation="preflight",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": None,
                "contractSetSha256": "a" * 64,
                "runtimeVersion": RUNTIME_VERSION,
                "options": {},
            },
        ),
        Event(),
    )

    assert result["readiness"]["mode"] == "cpu-fallback"
    assert result["readiness"]["reasonCode"] == reason_code
    assert result["readiness"]["adapterClass"] == adapter_class
    assert result["readiness"]["userNoticeRequired"] is True


def test_ocr_compute_preflight_parser_rejects_malformed_worker_result() -> None:
    with pytest.raises(WorkerResultError, match="OCR compute preflight"):
        parse_ocr_compute_preflight(
            {
                "contractSetSha256": "a" * 64,
                "mode": "cpu-fallback",
                "adapterClass": "unknown",
                "userNoticeRequired": False,
            }
        )


def test_ocr_compute_preflight_rejects_a_catalog_worker_digest_mismatch() -> None:
    with pytest.raises(ValueError, match="worker executable identity mismatch"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-compute-worker-identity-test",
                operation="preflight",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": None,
                    "contractSetSha256": "a" * 64,
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {},
                    "expectedWorkerSha256": "0" * 64,
                },
            ),
            Event(),
        )


def test_ocr_compute_preflight_rejects_retired_device_id_only_request() -> None:
    with pytest.raises(ValueError, match="options are invalid"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-retired-device-id-test",
                operation="preflight",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": None,
                    "contractSetSha256": "a" * 64,
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {"deviceId": 0},
                },
            ),
            Event(),
        )


def test_ocr_worker_does_not_emit_header_or_pages_before_dml_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    progress: list[dict[str, object]] = []
    constructions = 0
    inference_calls = 0

    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter([(1, b"page")]),
    )

    class FailingAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            nonlocal constructions
            constructions += 1

        def extract_png(self, _image: bytes) -> OcrTextResult:
            nonlocal inference_calls
            inference_calls += 1
            raise RuntimeError("DML inference failed")

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", FailingAdapter)

    with pytest.raises(RuntimeError, match="DML inference failed"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-evidence-order-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 1,
                        "renderScale": 2,
                        "pageManifest": [
                            {
                                "page": 1,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 2,
                                    "coordinateSystem": "pixel",
                                },
                            }
                        ],
                    },
                },
            ),
            Event(),
            progress.append,
        )

    assert progress == []
    assert constructions == 1
    assert inference_calls == 1


def test_ocr_worker_rejects_unproven_dml_result_before_emitting_header(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.png"
    Image.new("RGB", (1, 1), "white").save(source, format="PNG")
    progress: list[dict[str, object]] = []

    class UnprovenAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="must not be projected",
                model="test-model",
                digest="sha256:" + "1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", UnprovenAdapter)

    with pytest.raises(ValueError, match="missing resolved provenance"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-unproven-result-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "image/png",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxImagePixels": 1,
                        "renderScale": 1,
                        "pageManifest": [
                            {
                                "page": 1,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            }
                        ],
                    },
                },
            ),
            Event(),
            progress.append,
        )

    assert progress == []


def test_ocr_worker_cancellation_after_page_one_prevents_second_recognition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    cancellation = Event()
    progress: list[dict[str, object]] = []
    calls: list[bytes] = []

    def emit_progress(frame: dict[str, object]) -> None:
        progress.append(frame)
        if frame["type"] == "ocr-page" and frame["page"]["page"] == 1:  # type: ignore[index]
            cancellation.set()

    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter([(1, b"page-one"), (2, b"page-two")]),
    )

    class CancellingAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, image: bytes) -> OcrTextResult:
            calls.append(image)
            return OcrTextResult(
                text="first page",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", CancellingAdapter)

    with pytest.raises(InterruptedError):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-cancel-after-page-one-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 2,
                        "renderScale": 1,
                        "pageManifest": [
                            {
                                "page": page,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            }
                            for page in (1, 2)
                        ],
                    },
                },
            ),
            cancellation,
            emit_progress,
        )

    assert calls == [b"page-one"]
    assert [event["type"] for event in progress] == ["ocr-header", "ocr-page"]


def _engine_request_for_worker_adapter(
    manifest: tuple[OcrPageManifest, ...],
    cancellation: Event,
    observe: Callable[[OcrPageManifest, object, OcrProvenance], OcrPageInput],
) -> OcrEngineRequest:
    return OcrEngineRequest(
        manifest=manifest,
        is_cancelled=cancellation.is_set,
        observe=observe,
        fail_page=lambda _expected: None,
    )


def test_worker_engine_checks_cancellation_before_advancing_the_image_iterator() -> None:
    cancellation = Event()
    manifest = (
        OcrPageManifest(1, 1, 1, 1),
        OcrPageManifest(2, 1, 1, 1),
    )
    provenance = _resolved_test_provenance()
    observed: list[int] = []

    class CountingIterator:
        def __init__(self) -> None:
            self.next_calls = 0
            self.page = 0

        def __iter__(self) -> CountingIterator:
            return self

        def __next__(self) -> tuple[int, bytes]:
            self.next_calls += 1
            if self.page == 0:
                self.page += 1
                return 1, b"page-one"
            raise AssertionError("page two iterator work must be suppressed")

    images = CountingIterator()

    class Adapter:
        def __init__(self) -> None:
            self.calls: list[bytes] = []

        def extract_png(self, image: bytes) -> OcrTextResult:
            self.calls.append(image)
            return OcrTextResult(
                text="first",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=provenance,
            )

    adapter = Adapter()

    def observe(
        expected: OcrPageManifest,
        _result: object,
        page_provenance: OcrProvenance,
    ) -> OcrPageInput:
        observed.append(expected.page)
        cancellation.set()
        return OcrPageInput(
            page=expected.page,
            text="first",
            raster_width=1,
            raster_height=1,
            raster_scale=1,
            provenance=page_provenance,
        )

    with pytest.raises(InterruptedError):
        ocr_main._PaddlePageOcrEngine(adapter, images).recognize(
            _engine_request_for_worker_adapter(manifest, cancellation, observe)
        )

    assert images.next_calls == 1
    assert adapter.calls == [b"page-one"]
    assert observed == [1]


def test_worker_engine_rejects_cancellation_after_iterator_exhaustion_before_terminal_success() -> (
    None
):
    cancellation = Event()
    manifest = (OcrPageManifest(1, 1, 1, 1),)
    provenance = _resolved_test_provenance()

    class FinalPageIterator:
        def __init__(self) -> None:
            self.next_calls = 0

        def __iter__(self) -> FinalPageIterator:
            return self

        def __next__(self) -> tuple[int, bytes]:
            self.next_calls += 1
            if self.next_calls == 1:
                return 1, b"page-one"
            cancellation.set()
            raise StopIteration

    class Adapter:
        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="final page",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=provenance,
            )

    def observe(
        expected: OcrPageManifest,
        _result: object,
        page_provenance: OcrProvenance,
    ) -> OcrPageInput:
        return OcrPageInput(
            page=expected.page,
            text="final page",
            raster_width=1,
            raster_height=1,
            raster_scale=1,
            provenance=page_provenance,
        )

    with pytest.raises(InterruptedError):
        ocr_main._PaddlePageOcrEngine(Adapter(), FinalPageIterator()).recognize(
            _engine_request_for_worker_adapter(manifest, cancellation, observe)
        )


def test_worker_engine_rejects_cancellation_after_inference_before_observation() -> None:
    cancellation = Event()
    manifest = (OcrPageManifest(1, 1, 1, 1),)
    provenance = _resolved_test_provenance()
    inference_calls = 0
    observed: list[int] = []

    class Adapter:
        def extract_png(self, _image: bytes) -> OcrTextResult:
            nonlocal inference_calls
            inference_calls += 1
            cancellation.set()
            return OcrTextResult(
                text="final page",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=provenance,
            )

    def observe(
        expected: OcrPageManifest,
        _result: object,
        page_provenance: OcrProvenance,
    ) -> OcrPageInput:
        observed.append(expected.page)
        return OcrPageInput(
            page=expected.page,
            text="final page",
            raster_width=1,
            raster_height=1,
            raster_scale=1,
            provenance=page_provenance,
        )

    with pytest.raises(InterruptedError):
        ocr_main._PaddlePageOcrEngine(Adapter(), iter([(1, b"page-one")])).recognize(
            _engine_request_for_worker_adapter(manifest, cancellation, observe)
        )

    assert inference_calls == 1
    assert observed == []


def test_ocr_pdf_page_stream_checks_cancellation_before_next_pdfium_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancellation = Event()
    accessed_pages: list[int] = []

    class TestImage:
        def convert(self, _mode: str) -> TestImage:
            return self

        def save(self, output: BytesIO, format: str) -> None:
            assert format == "PNG"
            output.write(b"page-png")
            cancellation.set()

    class TestBitmap:
        def to_pil(self) -> TestImage:
            return TestImage()

        def close(self) -> None:
            pass

    class TestPage:
        def render(self, *, scale: float) -> TestBitmap:
            assert scale == 1
            return TestBitmap()

    class TestDocument:
        def __len__(self) -> int:
            return 2

        def __getitem__(self, index: int) -> TestPage:
            accessed_pages.append(index)
            return TestPage()

        def close(self) -> None:
            pass

    monkeypatch.setattr(ocr_main.pdfium, "PdfDocument", lambda _source: TestDocument())
    stream = ocr_main._pdf_page_images(tmp_path / "source.pdf", 2, 1, cancellation)

    assert next(stream)[0] == 1
    with pytest.raises(InterruptedError):
        next(stream)
    assert accessed_pages == [0]


def test_ocr_worker_provenance_change_emits_failed_page_without_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    progress: list[dict[str, object]] = []
    changed = OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="different-model",
        model_digest="sha256:" + "2" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )

    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter([(1, b"page-one"), (2, b"page-two")]),
    )

    class ChangingAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.calls = 0

        def extract_png(self, _image: bytes) -> OcrTextResult:
            self.calls += 1
            return OcrTextResult(
                text=f"page {self.calls}",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance() if self.calls == 1 else changed,
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", ChangingAdapter)

    with pytest.raises(ValueError, match="changing provenance"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-changing-provenance-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 2,
                        "renderScale": 1,
                        "pageManifest": [
                            {
                                "page": page,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            }
                            for page in (1, 2)
                        ],
                    },
                },
            ),
            Event(),
            progress.append,
        )

    assert [event["type"] for event in progress] == [
        "ocr-header",
        "ocr-page",
        "ocr-page",
    ]
    assert progress[-1]["page"]["status"] == "failed"  # type: ignore[index]


@pytest.mark.parametrize(
    "scored", [True, False], ids=["actual-adapter-scored", "planned-no-scores"]
)
def test_ocr_worker_round_trips_reading_plan_without_changing_region_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scored: bool,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    monkeypatch.setattr(ocr_main, "_reusable_session", None)
    source = tmp_path / "reading-order.png"
    Image.new("RGB", (320, 320), "white").save(source)
    regions = tuple(
        OcrRegion(
            text=text,
            confidence=score if scored else None,
            polygon=((x, y), (x + width, y), (x + width, y + height), (x, y + height)),
        )
        for text, score, x, y, width, height in (
            ("見出し", 0.91, 0, 0, 300, 20),
            # Equal text still denotes distinct regions and must keep its
            # polygon and confidence paired with the same source index.
            ("本文", 0.72, 190, 70, 20, 160),
            ("本文", 0.83, 230, 70, 20, 160),
            ("ふりがな", 0.64, 247, 85, 9, 37),
            ("問１", 0.95, 0, 280, 300, 20),
        )
    )
    plan = plan_reading_order(regions)
    expected_text = "見出し\n本文\n本文\n\nふりがな\n\n問１"
    assert plan.applied
    assert plan.order == (0, 2, 1, 3, 4)
    assert plan.ruby == frozenset({3})
    assert plan.text == expected_text
    ordered_regions = tuple(regions[index] for index in plan.order)
    expected_scores = (0.91, 0.83, 0.72, 0.64, 0.95) if scored else ()
    progress: list[dict[str, object]] = []
    calls: list[bytes] = []

    class PlannedAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, image: bytes) -> OcrTextResult:
            calls.append(image)
            return OcrTextResult(
                text=plan.text,
                model="test-model",
                digest="1" * 64,
                device="directml",
                regions=ordered_regions,
                region_confidences=expected_scores,
                raster_width=320,
                raster_height=320,
                provenance=_resolved_test_provenance(),
            )

    compute_plan = _gpu_plan_dict()
    if scored:
        profile = json.loads(CANONICAL_PROFILE_PATH.read_text(encoding="utf-8"))
        for artifact in profile["artifacts"]:
            path = model_path / artifact["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            data = artifact["path"].encode()
            path.write_bytes(data)
            artifact["bytes"] = len(data)
            artifact["sha256"] = hashlib.sha256(data).hexdigest()
            if artifact["path"] == "rec/ppocrv6_dict.txt":
                profile["dictionary"]["sha256"] = artifact["sha256"]
        (model_path / "pipeline.json").write_bytes(canonical_json_bytes(profile))
        selection = OcrComputePlan(
            runtime_version=RUNTIME_VERSION,
            contract_set_sha256="a" * 64,
            worker_sha256="b" * 64,
            capability_probe=_StaticProbe(OcrGpuCapabilitySnapshot()),
        ).select()
        assert selection is not None
        compute_plan = selection.execution_plan.to_dict()

        class Pipeline:
            def predict(self, source_path: str) -> list[dict[str, object]]:
                calls.append(Path(source_path).read_bytes())
                return [
                    {
                        "res": {
                            "rec_texts": [region.text for region in regions],
                            "rec_polys": [region.polygon for region in regions],
                            "rec_scores": [region.confidence for region in regions],
                        }
                    }
                ]

        def create_adapter(path: Path, **kwargs: Any) -> OnnxOcrAdapter:
            return OnnxOcrAdapter(
                path,
                pipeline_factory=lambda **_kwargs: Pipeline(),
                provider_resolver=lambda: ["CPUExecutionProvider"],
                **kwargs,
            )

        monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", create_adapter)
    else:
        # No-score pages are legal on the worker wire, while Paddle results
        # require scores; cover this mode at the observation boundary.
        monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", PlannedAdapter)
    # The scored case executes the real adapter, normalizer and planner with
    # synthetic predictor output, followed by the real worker serialization.
    emitted = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-reading-plan-wire-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": "image/png",
                "runtimeVersion": RUNTIME_VERSION,
                "options": {
                    "computePlan": compute_plan,
                    "maxImagePixels": 320 * 320,
                    "renderScale": 1,
                    "pageManifest": [
                        {
                            "page": 1,
                            "raster": {
                                "width": 320,
                                "height": 320,
                                "scale": 1,
                                "coordinateSystem": "pixel",
                            },
                        }
                    ],
                },
            },
        ),
        Event(),
        progress.append,
    )
    wire_result = json.loads(json.dumps(emitted, ensure_ascii=False))
    wire_page = wire_result["pages"][0]
    assert set(wire_page) == {
        "page",
        "status",
        "text",
        "boxes",
        "regionConfidences",
        "unwrittenLines",
        "confidence",
        "raster",
        "failure",
    }
    assert wire_page["text"] == expected_text
    assert wire_page["regionConfidences"] == list(expected_scores)
    assert wire_page["boxes"] == [
        {
            "polygon": [{"x": x, "y": y} for x, y in region.polygon],
            "text": region.text,
            "confidence": region.confidence,
        }
        for region in ordered_regions
    ]
    parsed = parse_run_result(wire_result)
    parsed_progress = parse_ocr_progress(json.loads(json.dumps(progress, ensure_ascii=False)))
    assert parsed_progress is not None
    _assert_ocr_progress_matches_final(parsed_progress, parsed)
    assert len(calls) == 1
    with Image.open(BytesIO(calls[0])) as image:
        assert image.size == (320, 320)
    assert len(parsed.pages) == len(parsed.segments) == 1
    assert parsed.pages[0].text == parsed.segments[0].text == expected_text
    assert parsed.pages[0].region_confidences == expected_scores
    assert len(parsed.pages[0].boxes) == len(regions)
    for box, region in zip(parsed.pages[0].boxes, ordered_regions, strict=True):
        assert (box.text, box.polygon, box.confidence) == (
            region.text,
            region.polygon,
            region.confidence,
        )


def test_ocr_worker_handle_output_round_trips_mixed_pages_and_progress_consistency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    progress: list[dict[str, object]] = []

    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter([(1, b"page-one"), (2, b"page-two"), (3, b"page-three")]),
    )

    class MixedAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.calls = 0

        def extract_png(self, _image: bytes) -> OcrTextResult:
            self.calls += 1
            if self.calls == 2:
                return OcrTextResult(
                    text="   ",
                    model="test-model",
                    digest="1" * 64,
                    device="directml",
                    raster_width=1,
                    raster_height=1,
                    provenance=_resolved_test_provenance(),
                )
            text = "one" if self.calls == 1 else "three"
            confidence = 0.91 if self.calls == 1 else 0.77
            return OcrTextResult(
                text=text,
                model="test-model",
                digest="1" * 64,
                device="directml",
                regions=(
                    OcrRegion(
                        text=text,
                        confidence=confidence,
                        polygon=((0, 0), (1, 0), (1, 1), (0, 1)),
                    ),
                ),
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", MixedAdapter)
    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-mixed-page-wire-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": "application/pdf",
                "runtimeVersion": RUNTIME_VERSION,
                "options": {
                    "computePlan": _gpu_plan_dict(),
                    "maxPages": 3,
                    "renderScale": 1,
                    "pageManifest": [
                        {
                            "page": page,
                            "raster": {
                                "width": 1,
                                "height": 1,
                                "scale": 1,
                                "coordinateSystem": "pixel",
                            },
                        }
                        for page in (1, 2, 3)
                    ],
                },
            },
        ),
        Event(),
        progress.append,
    )

    parsed = parse_run_result(result)
    parsed_progress = parse_ocr_progress(progress)
    assert parsed_progress is not None
    _assert_ocr_progress_matches_final(parsed_progress, parsed)
    assert [page.status for page in parsed.pages] == ["recognized", "empty", "recognized"]
    assert [segment.page for segment in parsed.segments] == [1, 3]
    assert parsed.pages[0].region_confidences == (0.91,)
    assert parsed.pages[2].region_confidences == (0.77,)
    assert len(progress) == 4


@pytest.mark.parametrize("page_sequence", [(2, 1), (1, 1)])
def test_ocr_worker_rejects_out_of_order_or_duplicate_page_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_sequence: tuple[int, int],
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter((page, b"page") for page in page_sequence),
    )

    class StaticAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="page",
                model="test-model",
                digest="1" * 64,
                device="directml",
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", StaticAdapter)
    with pytest.raises(ValueError):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-invalid-page-stream-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 2,
                        "renderScale": 1,
                        "pageManifest": [
                            {
                                "page": page,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            }
                            for page in (1, 2)
                        ],
                    },
                },
            ),
            Event(),
        )


@dataclass(frozen=True, slots=True)
class _RecordedPyInstallerSpec:
    hook_calls: tuple[tuple[str, str], ...]
    analysis_kwargs: dict[str, Any]


def _run_pyinstaller_spec(
    spec_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _RecordedPyInstallerSpec:
    hook_calls: list[tuple[str, str]] = []
    analysis_calls: list[dict[str, Any]] = []

    def _record_hook(helper_name: str) -> Callable[..., list[Any]]:
        def _hook(target: str, *_args: object, **_kwargs: object) -> list[Any]:
            hook_calls.append((helper_name, target))
            return []

        return _hook

    pyinstaller_mod = types.ModuleType("PyInstaller")
    utils_mod = types.ModuleType("PyInstaller.utils")
    hooks_mod = types.ModuleType("PyInstaller.utils.hooks")
    for helper_name in (
        "collect_data_files",
        "collect_dynamic_libs",
        "collect_submodules",
        "copy_metadata",
    ):
        setattr(hooks_mod, helper_name, _record_hook(helper_name))
    utils_mod.hooks = hooks_mod
    pyinstaller_mod.utils = utils_mod
    monkeypatch.setitem(sys.modules, "PyInstaller", pyinstaller_mod)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", utils_mod)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks_mod)

    def _analysis(*_args: object, **kwargs: object) -> types.SimpleNamespace:
        analysis_calls.append(dict(kwargs))
        return types.SimpleNamespace(
            pure=[],
            scripts=[],
            binaries=kwargs.get("binaries", []),
            datas=kwargs.get("datas", []),
        )

    spec_globals: dict[str, Any] = {
        "SPEC": str(spec_path),
        "Analysis": _analysis,
        "PYZ": lambda *_args, **_kwargs: types.SimpleNamespace(),
        "EXE": lambda *_args, **_kwargs: types.SimpleNamespace(),
        "COLLECT": lambda *_args, **_kwargs: types.SimpleNamespace(),
    }
    runpy.run_path(str(spec_path), init_globals=spec_globals)
    assert len(analysis_calls) == 1
    return _RecordedPyInstallerSpec(
        hook_calls=tuple(hook_calls),
        analysis_kwargs=analysis_calls[0],
    )


def test_model_worker_pyinstaller_specs_do_not_collect_public_contract_package_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pyinstaller_root = Path(__file__).resolve().parents[2] / "pyinstaller"
    retired_package = "capture_" + "contracts"

    for name in (
        "capture-engine-ocr.spec",
        "capture-engine-speech-recognition.spec",
        "capture-engine-speech-recognition-cpu.spec",
    ):
        recorded = _run_pyinstaller_spec(pyinstaller_root / name, monkeypatch)
        for helper_name, target in recorded.hook_calls:
            assert retired_package not in target, f"{name} called {helper_name}({target!r})"
        for entry in recorded.analysis_kwargs.get("hiddenimports", []):
            assert retired_package not in str(entry), f"{name} included {entry!r} in hiddenimports"
        for entry in recorded.analysis_kwargs.get("datas", []):
            assert retired_package not in str(entry), f"{name} included {entry!r} in datas"


def test_ocr_worker_pyinstaller_spec_packages_canonical_profile_asset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pyinstaller_root = Path(__file__).resolve().parents[2] / "pyinstaller"
    recorded = _run_pyinstaller_spec(
        pyinstaller_root / "capture-engine-ocr.spec",
        monkeypatch,
    )

    matching_sources = [
        Path(src)
        for src, dest in recorded.analysis_kwargs.get("datas", [])
        if Path(src).name == "ocr-profile.json"
        and Path(dest).as_posix() == "capture_runtime/assets"
    ]
    assert len(matching_sources) == 1
    assert matching_sources[0].is_file()


def test_ocr_pdf_renders_one_page_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")
    resident_pages = 0
    peak_resident_pages = 0

    def page_images(
        _source: Path, max_pages: int, scale: float, _cancellation: Event
    ) -> Iterator[tuple[int, bytes]]:
        assert max_pages == 3
        assert scale == 2
        nonlocal resident_pages, peak_resident_pages
        for page_number in range(1, 4):
            resident_pages += 1
            peak_resident_pages = max(peak_resident_pages, resident_pages)
            yield page_number, f"page-{page_number}".encode()

    class TestAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, _image: bytes) -> OcrTextResult:
            nonlocal resident_pages
            resident_pages -= 1
            return OcrTextResult(
                text="public fixture text",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "_pdf_page_images", page_images)
    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", TestAdapter)

    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-streaming-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": "application/pdf",
                "runtimeVersion": RUNTIME_VERSION,
                "options": {
                    "computePlan": _gpu_plan_dict(),
                    "maxPages": 3,
                    "renderScale": 2,
                    "pageManifest": [
                        {
                            "page": page,
                            "raster": {
                                "width": 1,
                                "height": 1,
                                "scale": 2,
                                "coordinateSystem": "pixel",
                            },
                        }
                        for page in (1, 2, 3)
                    ],
                },
            },
        ),
        Event(),
    )

    assert peak_resident_pages == 1
    assert resident_pages == 0
    assert [segment["page"] for segment in result["segments"]] == [1, 2, 3]


def test_ocr_pdf_page_stream_enforces_configured_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = False

    class TestDocument:
        def __len__(self) -> int:
            return 4

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(ocr_main.pdfium, "PdfDocument", lambda _source: TestDocument())

    with pytest.raises(ValueError, match="PDF has 4 pages; limit is 3"):
        list(ocr_main._pdf_page_images(tmp_path / "source.pdf", 3, 2, Event()))

    assert closed


def test_ocr_pdf_page_stream_rasterizes_only_requested_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accessed_pages: list[int] = []

    class TestImage:
        def convert(self, _mode: str) -> TestImage:
            return self

        def save(self, output: BytesIO, format: str) -> None:
            assert format == "PNG"
            output.write(b"page-one-png")

    class TestBitmap:
        def to_pil(self) -> TestImage:
            return TestImage()

        def close(self) -> None:
            pass

    class TestPage:
        def render(self, *, scale: float) -> TestBitmap:
            assert scale == 2
            return TestBitmap()

    class TestDocument:
        def __len__(self) -> int:
            return 46

        def __getitem__(self, index: int) -> TestPage:
            accessed_pages.append(index)
            return TestPage()

        def close(self) -> None:
            pass

    monkeypatch.setattr(ocr_main.pdfium, "PdfDocument", lambda _source: TestDocument())

    images = list(
        ocr_main._pdf_page_images(
            tmp_path / "source.pdf",
            46,
            2,
            Event(),
            page_numbers=(1,),
        )
    )

    assert accessed_pages == [0]
    assert images == [(1, b"page-one-png")]


def _counting_pdf_document(page_count: int, accessed_pages: list[int]) -> object:
    class TestImage:
        def convert(self, _mode: str) -> TestImage:
            return self

        def save(self, output: BytesIO, format: str) -> None:
            assert format == "PNG"
            output.write(f"page-{accessed_pages[-1] + 1}-png".encode())

    class TestBitmap:
        def to_pil(self) -> TestImage:
            return TestImage()

        def close(self) -> None:
            pass

    class TestPage:
        def render(self, *, scale: float) -> TestBitmap:
            return TestBitmap()

    class TestDocument:
        def __len__(self) -> int:
            return page_count

        def __getitem__(self, index: int) -> TestPage:
            accessed_pages.append(index)
            return TestPage()

        def close(self) -> None:
            pass

    return TestDocument()


def test_ocr_pdf_page_stream_rasterizes_a_selection_from_a_source_past_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accessed_pages: list[int] = []
    monkeypatch.setattr(
        ocr_main.pdfium,
        "PdfDocument",
        lambda _source: _counting_pdf_document(46, accessed_pages),
    )

    images = list(
        ocr_main._pdf_page_images(
            tmp_path / "source.pdf",
            4,
            2,
            Event(),
            page_numbers=(3, 7, 8, 20),
        )
    )

    assert accessed_pages == [2, 6, 7, 19]
    assert images == [(page, f"page-{page}-png".encode()) for page in (3, 7, 8, 20)]


@pytest.mark.parametrize(
    "page_numbers",
    [
        (3, 47),  # past the end of the source
        (1, 2, 3, 4, 5),  # more pages than the limit of 4
        (7, 3),  # not ascending
    ],
)
def test_ocr_pdf_page_stream_rejects_a_selection_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page_numbers: tuple[int, ...]
) -> None:
    accessed_pages: list[int] = []
    monkeypatch.setattr(
        ocr_main.pdfium,
        "PdfDocument",
        lambda _source: _counting_pdf_document(46, accessed_pages),
    )

    with pytest.raises(ValueError, match="OCR PDF page selection must name ascending pages"):
        list(
            ocr_main._pdf_page_images(
                tmp_path / "source.pdf",
                4,
                2,
                Event(),
                page_numbers=page_numbers,
            )
        )

    assert accessed_pages == []


def test_ocr_pdf_page_stream_without_selection_rasterizes_every_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accessed_pages: list[int] = []

    class TestImage:
        def convert(self, _mode: str) -> TestImage:
            return self

        def save(self, output: BytesIO, format: str) -> None:
            assert format == "PNG"
            output.write(f"page-{len(accessed_pages)}-png".encode())

    class TestBitmap:
        def to_pil(self) -> TestImage:
            return TestImage()

        def close(self) -> None:
            pass

    class TestPage:
        def render(self, *, scale: float) -> TestBitmap:
            assert scale == 2
            return TestBitmap()

    class TestDocument:
        def __len__(self) -> int:
            return 3

        def __getitem__(self, index: int) -> TestPage:
            accessed_pages.append(index)
            return TestPage()

        def close(self) -> None:
            pass

    monkeypatch.setattr(ocr_main.pdfium, "PdfDocument", lambda _source: TestDocument())

    images = list(ocr_main._pdf_page_images(tmp_path / "source.pdf", 3, 2, Event()))

    assert accessed_pages == [0, 1, 2]
    assert [page for page, _image in images] == [1, 2, 3]


@pytest.mark.parametrize(
    ("media_type", "page_numbers", "page_count", "expected_scope"),
    [
        ("image/png", None, 1, None),
        ("application/pdf", None, 2, None),
        ("application/pdf", [1], 2, (1,)),
        ("application/pdf", [1, 2], 2, (1, 2)),
        ("application/pdf", [2, 4], 5, (2, 4)),
    ],
)
def test_ocr_worker_passes_requested_page_scope_from_explicit_worker_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    media_type: str,
    page_numbers: list[int] | None,
    page_count: int,
    expected_scope: tuple[int, ...] | None,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / ("source.pdf" if media_type == "application/pdf" else "source.png")
    if media_type == "application/pdf":
        source.write_bytes(b"public test fixture")

        def page_images(
            _source: Path,
            _max_pages: int,
            _scale: float,
            _cancellation: Event,
            *,
            page_numbers: tuple[int, ...] | None = None,
        ) -> Iterator[tuple[int, bytes]]:
            selected = tuple(range(1, page_count + 1)) if page_numbers is None else page_numbers
            return iter((page, b"page") for page in selected)

        monkeypatch.setattr(ocr_main, "_pdf_page_images", page_images)
    else:
        Image.new("RGB", (1, 1), "white").save(source, format="PNG")

    manifest_pages = page_numbers if page_numbers is not None else range(1, page_count + 1)
    manifest = [
        {
            "page": page,
            "raster": {
                "width": 1,
                "height": 1,
                "scale": 1,
                "coordinateSystem": "pixel",
            },
        }
        for page in manifest_pages
    ]
    options: dict[str, object] = {
        "computePlan": _gpu_plan_dict(),
        "pageManifest": manifest,
    }
    if media_type == "application/pdf":
        options.update({"maxPages": page_count, "renderScale": 1})
        if page_numbers is not None:
            options["pageNumbers"] = page_numbers
    else:
        options.update({"maxImagePixels": 1, "renderScale": 1})

    captured_scopes: list[tuple[int, ...] | None] = []

    class RecordingAdapter:
        def __init__(
            self,
            *_args: object,
            requested_page_scope: tuple[int, ...] | None = None,
            **_kwargs: object,
        ) -> None:
            captured_scopes.append(requested_page_scope)

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="public fixture text",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", RecordingAdapter)

    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-page-scope-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": media_type,
                "runtimeVersion": RUNTIME_VERSION,
                "options": options,
            },
        ),
        Event(),
    )

    assert [page["page"] for page in result["pages"]] == list(manifest_pages)
    assert captured_scopes == [expected_scope]


def test_ocr_worker_keeps_source_page_numbers_of_a_non_contiguous_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pages 3, 7, 8 and 20 of a 46-page source come back as pages 3, 7, 8 and 20."""

    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.pdf"
    source.write_bytes(b"public test fixture")
    selection = [3, 7, 8, 20]
    rendered: list[tuple[int, ...] | None] = []

    def page_images(
        _source: Path,
        max_pages: int,
        _scale: float,
        _cancellation: Event,
        *,
        page_numbers: tuple[int, ...] | None = None,
    ) -> Iterator[tuple[int, bytes]]:
        # The limit bounds the selected pages, not the 46 pages of the source.
        assert max_pages == 4
        rendered.append(page_numbers)
        return iter((page, f"page-{page}".encode()) for page in page_numbers or ())

    monkeypatch.setattr(ocr_main, "_pdf_page_images", page_images)

    class PageTextAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text=f"text of {image.decode()}",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", PageTextAdapter)

    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-non-contiguous-selection-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": "application/pdf",
                "runtimeVersion": RUNTIME_VERSION,
                "options": {
                    "computePlan": _gpu_plan_dict(),
                    "maxPages": 4,
                    "renderScale": 1,
                    "pageNumbers": selection,
                    "pageManifest": [
                        {
                            "page": page,
                            "raster": {
                                "width": 1,
                                "height": 1,
                                "scale": 1,
                                "coordinateSystem": "pixel",
                            },
                        }
                        for page in selection
                    ],
                },
            },
        ),
        Event(),
    )

    assert rendered == [tuple(selection)]
    assert [page["page"] for page in result["pages"]] == selection
    assert [(segment["page"], segment["text"]) for segment in result["segments"]] == [
        (page, f"text of page-{page}") for page in selection
    ]


def test_ocr_worker_rejects_a_manifest_that_is_not_ascending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.pdf"
    source.write_bytes(b"public test fixture")
    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", None)
    raster = {"width": 1, "height": 1, "scale": 1, "coordinateSystem": "pixel"}

    with pytest.raises(ValueError, match="OCR page manifest is not ordered"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-unordered-manifest-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 4,
                        "renderScale": 1,
                        "pageNumbers": [3, 7],
                        "pageManifest": [
                            {"page": 7, "raster": raster},
                            {"page": 3, "raster": raster},
                        ],
                    },
                },
            ),
            Event(),
        )


def test_ocr_worker_records_requested_scope_before_selection_manifest_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.pdf"
    source.write_bytes(b"public test fixture")
    captured_scopes: list[tuple[int, ...] | None] = []

    def page_images(
        _source: Path,
        _max_pages: int,
        _scale: float,
        _cancellation: Event,
        *,
        page_numbers: tuple[int, ...] | None = None,
    ) -> Iterator[tuple[int, bytes]]:
        assert page_numbers == (1,)
        return iter([(1, b"page")])

    monkeypatch.setattr(ocr_main, "_pdf_page_images", page_images)

    class RecordingAdapter:
        def __init__(
            self,
            *_args: object,
            requested_page_scope: tuple[int, ...] | None = None,
            **_kwargs: object,
        ) -> None:
            captured_scopes.append(requested_page_scope)

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="public fixture text",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", RecordingAdapter)

    with pytest.raises(ValueError, match="OCR request page scope must exactly match"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-selection-manifest-mismatch-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 2,
                        "renderScale": 1,
                        "pageNumbers": [1],
                        "pageManifest": [
                            {
                                "page": 1,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            },
                            {
                                "page": 2,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            },
                        ],
                    },
                },
            ),
            Event(),
        )

    assert captured_scopes == [(1,)]


@pytest.mark.parametrize("page_numbers", [[], [0], [1, 1], [3, 1], [True], "1"])
def test_ocr_worker_rejects_invalid_page_numbers_before_adapter_construction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_numbers: list[int],
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.pdf"
    source.write_bytes(b"public test fixture")
    constructed = False

    class UnexpectedAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            nonlocal constructed
            constructed = True

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", UnexpectedAdapter)

    with pytest.raises(ValueError, match="OCR PDF page selection is invalid"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-invalid-page-scope-test",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 3,
                        "renderScale": 1,
                        "pageNumbers": page_numbers,
                        "pageManifest": [
                            {
                                "page": 1,
                                "raster": {
                                    "width": 1,
                                    "height": 1,
                                    "scale": 1,
                                    "coordinateSystem": "pixel",
                                },
                            }
                        ],
                    },
                },
            ),
            Event(),
        )

    assert constructed is False


def test_ocr_run_without_recognized_text_returns_no_segments_and_empty_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "public-fixture.pdf"
    source.write_bytes(b"public test fixture")

    monkeypatch.setattr(
        ocr_main,
        "_pdf_page_images",
        lambda *_args: iter([(1, b"page")]),
    )

    class EmptyAdapter:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="   ",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", EmptyAdapter)

    result = ocr_main.handle(
        WorkerRequest(
            request_id="ocr-empty-output-test",
            operation="run",
            payload={
                "requirementId": "text-recognition",
                "artifactVersion": RUNTIME_VERSION,
                "modelPath": str(model_path),
                "sourcePath": str(source),
                "mediaType": "application/pdf",
                "runtimeVersion": RUNTIME_VERSION,
                "options": {
                    "computePlan": _gpu_plan_dict(),
                    "maxPages": 1,
                    "renderScale": 2,
                    "pageManifest": [
                        {
                            "page": 1,
                            "raster": {
                                "width": 1,
                                "height": 1,
                                "scale": 2,
                                "coordinateSystem": "pixel",
                            },
                        }
                    ],
                },
            },
        ),
        Event(),
    )

    assert result["segments"] == []
    assert [page["status"] for page in result["pages"]] == ["empty"]


def test_ocr_image_scale_adapts_to_the_pixel_limit(
    tmp_path: Path,
) -> None:
    source = tmp_path / "large-image.jpg"
    Image.new("RGB", (5_000, 3_000), "white").save(source, format="JPEG")

    normalized = ocr_main._normalized_png(source, 50_000_000, scale=2)

    with Image.open(BytesIO(normalized)) as image:
        width, height = image.size
        assert width * height <= 50_000_000
        assert width > 5_000
        assert height > 3_000


@pytest.mark.parametrize(("wanted", "installed"), [(True, False), (False, True), (False, False)])
def test_ocr_worker_passes_the_reader_unit_on_and_reports_when_it_is_missed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wanted: bool, installed: bool
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    reader_path = tmp_path / "reader"
    reader_path.mkdir()
    source = tmp_path / "source.png"
    Image.new("RGB", (1, 1), "white").save(source, format="PNG")
    received: list[Path | None] = []

    class Adapter:
        def __init__(self, *_args: object, **kwargs: object) -> None:
            received.append(kwargs.get("vertical_reader_dir"))  # type: ignore[arg-type]
            self.vertical_reader_wanted = wanted

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="public fixture text",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", Adapter)
    payload: dict[str, object] = {
        "requirementId": "text-recognition",
        "artifactVersion": RUNTIME_VERSION,
        "modelPath": str(model_path),
        "sourcePath": str(source),
        "mediaType": "image/png",
        "runtimeVersion": RUNTIME_VERSION,
        "options": {
            "computePlan": _gpu_plan_dict(),
            "pageManifest": [
                {
                    "page": 1,
                    "raster": {"width": 1, "height": 1, "scale": 1, "coordinateSystem": "pixel"},
                }
            ],
            "maxImagePixels": 1,
            "renderScale": 1,
        },
    }
    if installed:
        payload["verticalReaderPath"] = str(reader_path)

    result = ocr_main.handle(
        WorkerRequest(request_id="ocr-reader-unit-test", operation="run", payload=payload),
        Event(),
    )

    assert received == [reader_path if installed else None]
    expected = ["vertical-japanese-reader"] if wanted else None
    assert result.get("suggestedRequirementIds") == expected


def test_a_warm_ocr_worker_hands_each_runs_session_to_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.png"
    Image.new("RGB", (1, 1), "white").save(source, format="PNG")
    received: list[object] = []
    sessions: list[object] = []

    class Adapter:
        def __init__(self, *_args: object, **kwargs: object) -> None:
            received.append(None)

        def adopt_session(self, session: object) -> None:
            received[-1] = session

        def extract_png(self, _image: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="public fixture text",
                model="test-model",
                digest="1" * 64,
                device="directml",
                warning=None,
                raster_width=1,
                raster_height=1,
                provenance=_resolved_test_provenance(),
            )

        def reusable_session(self) -> object:
            sessions.append(object())
            return sessions[-1]

    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", Adapter)
    monkeypatch.setattr(ocr_main, "_reusable_session", None)
    payload: dict[str, object] = {
        "requirementId": "text-recognition",
        "artifactVersion": RUNTIME_VERSION,
        "modelPath": str(model_path),
        "sourcePath": str(source),
        "mediaType": "image/png",
        "runtimeVersion": RUNTIME_VERSION,
        "options": {
            "computePlan": _gpu_plan_dict(),
            "pageManifest": [
                {
                    "page": 1,
                    "raster": {"width": 1, "height": 1, "scale": 1, "coordinateSystem": "pixel"},
                }
            ],
            "maxImagePixels": 1,
            "renderScale": 1,
        },
    }
    for index in range(3):
        ocr_main.handle(
            WorkerRequest(request_id=f"ocr-warm-{index}", operation="run", payload=payload),
            Event(),
        )

    assert received == [None, sessions[0], sessions[1]]


@pytest.mark.parametrize("value", [None, 7, "relative/reader", "C:/does/not/exist/reader"])
def test_ocr_worker_rejects_an_invalid_reader_unit_path(tmp_path: Path, value: object) -> None:
    model_path = tmp_path / "model"
    model_path.mkdir()
    source = tmp_path / "source.png"
    Image.new("RGB", (1, 1), "white").save(source, format="PNG")

    with pytest.raises(ValueError, match="OCR"):
        ocr_main.handle(
            WorkerRequest(
                request_id="ocr-reader-unit-invalid",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(model_path),
                    "sourcePath": str(source),
                    "mediaType": "image/png",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {},
                    "verticalReaderPath": value,
                },
            ),
            Event(),
        )
