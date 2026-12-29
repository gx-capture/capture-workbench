from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from PIL import Image

import capture_runtime.ocr.domain.page.models as page_models
import capture_runtime.ocr.infrastructure.ocr_execution_evidence as execution_evidence
import capture_runtime.ocr.infrastructure.ocr_execution_profile_files as profile_files
import capture_runtime.ocr.infrastructure.ocr_paddle_normalization as paddle_normalization
import capture_runtime.ocr.infrastructure.ocr_pipeline_session as pipeline_session
from capture_runtime._worker_payloads import WorkerRunResult, WorkerSegment
from capture_runtime.capture.infrastructure.capture_extraction import (
    CaptureExtractionOutcome,
    OcrExtractionFailure,
    OcrSourcePreflightError,
    PdfPageSelectionError,
    StandaloneRuntimeCaptureExtractor,
)
from capture_runtime.clock import SystemClock
from capture_runtime.config import ExtractionRuntimeConfig, OllamaRuntimeConfig, RuntimeSettings
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureSource,
    OcrAdapterClass,
    OcrProvenance,
    PageLocator,
    TimeLocator,
)
from capture_runtime.gpu_inventory import GpuAdapter, GpuAdapterClass
from capture_runtime.ocr.infrastructure.image_normalization import normalize_image_png
from capture_runtime.ocr.infrastructure.ocr_execution_evidence import OcrExecutionEvidence
from capture_runtime.ocr.infrastructure.ocr_offline_stubs import install_offline_huggingface_stubs
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.ocr.infrastructure.ocr_paddle_normalization import (
    PaddleResultNormalizationError,
)
from capture_runtime.ocr.infrastructure.ocr_page_result import OcrRegion, OcrTextResult
from capture_runtime.ocr.infrastructure.ocr_page_turning import turn_points
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    NativeOcrAdapterMapLease,
    OcrComputePlan,
    OcrExecutionPlan,
    OcrGpuAdapter,
    OcrGpuCapabilitySnapshot,
)
from capture_runtime.ocr.infrastructure.ocr_profile import (
    CANONICAL_PROFILE_PATH,
    TEXT_RECOGNITION_REQUIRED_MODEL_FILES,
    canonical_json_bytes,
    load_profile_spec,
)
from capture_runtime.ocr.infrastructure.ocr_projection import OcrBoxInput
from capture_runtime.ocr.infrastructure.ocr_region_lineage import validate_region_sources
from capture_runtime.ocr.infrastructure.ocr_upright_page import UprightPage
from capture_runtime.ocr.infrastructure.ocr_vertical_routing import (
    VerticalLayoutError,
    VerticalReaderDeviceError,
)
from capture_runtime.ocr.infrastructure.ocr_worker_result import (
    OcrWorkerFailure,
    OcrWorkerRunResult,
    WorkerOcrPage,
    WorkerOcrProgress,
)
from capture_runtime.processing_error import SpeechGpuUnavailable
from capture_runtime.provisioning.infrastructure.engine_installation import (
    ExtractionRuntimeUnavailableError,
)
from capture_runtime.speech.domain import SpeechTranscriptSegment
from capture_runtime.speech.domain.transcript.models import SpeechRecognitionResult
from capture_runtime.structuring.infrastructure.ollama import IsolatedOllamaLifecycle
from capture_runtime.worker_client import InstalledEngine
from capture_runtime.worker_probe import EngineProbe, EngineRuntimeUnavailableError
from tests.speech_model_fakes import FakeModels
from tests.speech_model_fakes import adapter as speech_adapter


def _write_ocr_models(root: Path) -> None:
    for relative in (
        "det/inference.onnx",
        "det/inference.yml",
        "orientation/inference.onnx",
        "orientation/inference.yml",
        "rec/inference.onnx",
        "rec/inference.yml",
        "rec/ppocrv6_dict.txt",
        "pipeline.json",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if relative != "pipeline.json":
            path.write_bytes(relative.encode())
    profile = json.loads(CANONICAL_PROFILE_PATH.read_text(encoding="utf-8"))
    for artifact in profile["artifacts"]:
        data = (root / artifact["path"]).read_bytes()
        artifact["bytes"] = len(data)
        artifact["sha256"] = hashlib.sha256(data).hexdigest()
        if artifact["path"] == "rec/ppocrv6_dict.txt":
            profile["dictionary"]["sha256"] = artifact["sha256"]
    (root / "pipeline.json").write_bytes(canonical_json_bytes(profile))


class _StaticGpuProbe:
    def __init__(self, snapshot: OcrGpuCapabilitySnapshot) -> None:
        self.snapshot = snapshot

    def probe(self) -> OcrGpuCapabilitySnapshot:
        return self.snapshot


def _cpu_plan() -> OcrExecutionPlan:
    selection = OcrComputePlan(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="a" * 64,
        worker_sha256="b" * 64,
        capability_probe=_StaticGpuProbe(OcrGpuCapabilitySnapshot()),
    ).select()
    assert selection is not None
    return selection.execution_plan


def _gpu_plan_kwargs() -> dict[str, object]:
    adapter = OcrGpuAdapter(
        index=0,
        adapter_class=OcrAdapterClass.DEDICATED,
        is_software=False,
        luid="00000000000000aa",
        high_performance_rank=0,
        vendor_id=0x10DE,
        pci_device_id=0x2204,
        subsystem_id=0x00000001,
        revision=1,
        description="test-gpu",
    )
    selection = OcrComputePlan(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="a" * 64,
        worker_sha256="b" * 64,
        capability_probe=_StaticGpuProbe(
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
    plan = selection.execution_plan
    return {
        "execution_plan": plan,
        "adapter_map_resolver": lambda: (plan.adapter_map_sha256, plan.identity.luid, True),
    }


def _worker_ocr_plan_selection() -> SimpleNamespace:
    return SimpleNamespace(
        execution_plan=SimpleNamespace(
            to_dict=lambda: _gpu_plan_kwargs()["execution_plan"].to_dict()
        )
    )


def _resolved_ocr_provenance() -> OcrProvenance:
    return OcrProvenance(
        status="resolved",
        engine="text-recognition",
        model="pp-ocrv6-medium",
        model_digest="sha256:" + "1" * 64,
        device="directml",
        profile_id="ocr-pipeline-v1",
        profile_spec_sha256="c" * 64,
    )


def test_offline_huggingface_stub_blocks_model_downloads() -> None:
    module_names = (
        "huggingface_hub",
        "huggingface_hub.logging",
        "huggingface_hub.utils",
    )
    original = {name: pipeline_session.sys.modules.get(name) for name in module_names}
    try:
        for name in module_names:
            pipeline_session.sys.modules.pop(name, None)
        install_offline_huggingface_stubs()
        package = pipeline_session.sys.modules["huggingface_hub"]
        utils = pipeline_session.sys.modules["huggingface_hub.utils"]

        package.logging.set_verbosity_error()
        with pytest.raises(
            EngineRuntimeUnavailableError,
            match="only uses checksum-verified local model assets",
        ):
            package.snapshot_download("forbidden")
        assert issubclass(utils.RepositoryNotFoundError, utils.HfHubHTTPError)
    finally:
        for name in module_names:
            pipeline_session.sys.modules.pop(name, None)
            if original[name] is not None:
                pipeline_session.sys.modules[name] = original[name]


def _config(tmp_path: Path) -> ExtractionRuntimeConfig:
    return ExtractionRuntimeConfig(
        temp_dir=tmp_path / "temp",
        max_pdf_pages=10,
        max_image_pixels=100_000,
        ocr_render_scale=2,
        max_audio_duration_ms=60_000,
        speech_prefer_gpu=True,
    )


def test_onnx_adapter_prefers_dml_with_cert_prep_adapter_zero_and_model_digest(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    configurations: list[dict[str, object]] = []
    stages: list[str] = []

    class Result:
        json = {
            "res": {
                "rec_texts": ["First", "Second"],
                "rec_scores": [0.91, 0.83],
                "rec_boxes": [[10, 20, 100, 60], [120, 80, 300, 140]],
            }
        }

    class Pipeline:
        def predict(self, source: str) -> list[Result]:
            assert Path(source).is_file()
            return [Result()]

    def factory(**kwargs: object) -> Pipeline:
        configurations.append(kwargs["engine_config"])
        return Pipeline()

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=_StaticOcrEvidenceAdapter(
            OcrExecutionEvidence(dml_node_count=2, cpu_node_count=1)
        ),
        stage_reporter=stages.append,
    )
    result = adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")
    assert result.text == "First\nSecond"
    assert result.device == "directml"
    assert result.digest.startswith("sha256:")
    expected_digest = hashlib.sha256()
    for relative in TEXT_RECOGNITION_REQUIRED_MODEL_FILES:
        expected_digest.update(relative.encode("utf-8"))
        expected_digest.update(b"\0")
        expected_digest.update((model_dir / relative).read_bytes())
    assert result.digest == f"sha256:{expected_digest.hexdigest()}"
    assert result.warning is None
    assert [region.text for region in result.regions] == ["First", "Second"]
    assert result.regions[0].confidence == pytest.approx(0.91)
    assert result.regions[0].box == (10, 20, 90, 40)
    assert configurations[0]["providers"] == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert configurations[0]["provider_options"] == [{"device_id": 0}, {}]
    assert configurations[0]["enable_mem_pattern"] is False
    assert configurations[0]["execution_mode"] == "sequential"
    session_options = configurations[0]["session_options"]
    assert session_options["enable_profiling"] is True
    assert isinstance(session_options["profile_file_prefix"], str)
    assert Path(session_options["profile_file_prefix"]).name.startswith("capture-runtime-ocr-")
    assert [
        stage
        for stage in stages
        if stage
        in {
            "ocr-native-map-before",
            "ocr-paddle-factory",
            "ocr-native-map-after",
            "ocr-execution-evidence-prepare",
        }
    ] == [
        "ocr-native-map-before",
        "ocr-paddle-factory",
        "ocr-native-map-after",
        "ocr-execution-evidence-prepare",
    ]


def test_planless_dml_pipeline_construction_fails_closed(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    adapter = OnnxOcrAdapter(
        model_dir,
        pipeline_factory=lambda **_kwargs: object(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="requires a retained compute plan"):
        adapter._get_pipeline()


def test_native_map_bracket_rejects_stale_factory_even_when_map_is_unchanged(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)

    class Lease:
        def __init__(self) -> None:
            self.current_calls = 0
            self.closed = False

        def is_current(self) -> bool:
            self.current_calls += 1
            return self.current_calls == 1

        def adapter_map(self) -> tuple[str, tuple[object, ...]]:
            return (
                plan.adapter_map_sha256 or "",
                (SimpleNamespace(index=plan.dml_device_id, luid=plan.identity.luid),),
            )

        def close(self) -> None:
            self.closed = True

    lease = Lease()
    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=plan,
        adapter_map_lease_factory=lambda: lease,  # type: ignore[arg-type]
        pipeline_factory=lambda **_kwargs: object(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=_StaticOcrEvidenceAdapter(
            OcrExecutionEvidence(dml_node_count=1, cpu_node_count=0)
        ),
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="native adapter map"):
        adapter._get_pipeline()
    assert lease.current_calls == 2
    assert lease.closed is True


def test_native_map_bracket_rejects_factory_current_query_exception(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)
    factory_calls = 0

    class Lease:
        def is_current(self) -> bool:
            raise RuntimeError("DXGI IsCurrent failed")

        def adapter_map(self) -> tuple[str, tuple[object, ...]]:
            raise AssertionError("map must not be read after IsCurrent fails")

        def close(self) -> None:
            return None

    def factory(**_kwargs: object) -> object:
        nonlocal factory_calls
        factory_calls += 1
        return object()

    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=plan,
        adapter_map_lease_factory=lambda: Lease(),  # type: ignore[arg-type]
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="native adapter map"):
        adapter._get_pipeline()
    assert factory_calls == 0


def test_onnx_adapter_uses_cpu_only_when_dml_is_unavailable(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    configurations: list[dict[str, object]] = []

    class Result:
        json = {
            "res": {
                "rec_texts": ["CPU result"],
                "rec_scores": [0.9],
                "rec_polys": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
            }
        }

    class Pipeline:
        def predict(self, source: str) -> list[Result]:
            assert Path(source).is_file()
            return [Result()]

    def factory(**kwargs: object) -> Pipeline:
        configurations.append(kwargs["engine_config"])
        return Pipeline()

    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )

    result = adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert result.text == "CPU result"
    assert result.device == "cpu"
    assert "CPU OCR fallback" in (result.warning or "")
    assert configurations == [
        {
            "providers": ["CPUExecutionProvider"],
            "provider_options": [{}],
            "enable_mem_pattern": False,
            "execution_mode": "sequential",
        }
    ]


def test_onnx_adapter_hands_paddle_only_profile_derived_kwargs(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    received: dict[str, object] = {}

    class Result:
        json = {
            "res": {
                "rec_texts": ["profile-bound"],
                "rec_scores": [0.9],
                "rec_polys": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    def factory(**kwargs: object) -> Pipeline:
        received.update(kwargs)
        return Pipeline()

    OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["CPUExecutionProvider"],
    ).extract_png(b"not-a-raster-but-sufficient-for-the-fake-pipeline")

    expected = load_profile_spec(model_dir / "pipeline.json").paddle_kwargs(
        model_dir=model_dir,
        use_dml=False,
        profile_file_prefix=None,
    )
    assert received == expected
    assert "targetLanguage" not in received
    assert "ocrLanguage" not in received


def test_onnx_adapter_applies_reading_order_to_text_regions_and_scores(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    texts = ["文章を読んでください。", "次の欄。", "最初の欄。", "さいしょ", "問1 内容はどれか。"]
    rectangles = [
        (0, 0, 300, 20),
        (190, 70, 210, 230),
        (230, 70, 250, 230),
        (247, 85, 256, 122),
        (0, 280, 300, 300),
    ]
    polygons = [[[x0, y0], [x1, y0], [x1, y1], [x0, y1]] for x0, y0, x1, y1 in rectangles]
    payload = {"rec_texts": texts, "rec_polys": polygons}
    scores = [0.91, 0.82, 0.73, 0.64, 0.95]
    payload["rec_scores"] = scores

    class Pipeline:
        def predict(self, _source: str) -> list[dict[str, object]]:
            return [{"res": payload}]

    image = BytesIO()
    Image.new("RGB", (400, 320), "white").save(image, format="PNG")
    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )
    result = adapter.extract_png(image.getvalue())

    expected_order = (0, 2, 1, 3, 4)
    assert result.text == (
        "文章を読んでください。\n最初の欄。\n次の欄。\n\nさいしょ\n\n問1 内容はどれか。"
    )
    assert tuple(region.text for region in result.regions) == tuple(
        texts[i] for i in expected_order
    )
    assert tuple(region.polygon for region in result.regions) == tuple(
        tuple(tuple(point) for point in polygons[i]) for i in expected_order
    )
    assert tuple(region.confidence for region in result.regions) == tuple(
        scores[i] for i in expected_order
    )
    assert result.region_confidences == tuple(scores[i] for i in expected_order)
    assert result.profile_id == load_profile_spec(model_dir / "pipeline.json").profile_id
    assert (
        result.profile_spec_sha256
        == load_profile_spec(model_dir / "pipeline.json").profile_spec_sha256
    )


def test_onnx_adapter_horizontal_page_preserves_normalized_identity(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    # Deliberately not geometric order: all-horizontal identity is the contract.
    payload = {
        "rec_texts": [" 下段。 ", "上段。", "右の段。"],
        "rec_scores": [0.79, 0.91, 0.87],
        "rec_boxes": [[10, 100, 170, 120], [10, 20, 170, 40], [210, 20, 390, 40]],
    }

    class Pipeline:
        def predict(self, _source: str) -> list[dict[str, object]]:
            return [{"res": payload}]

    image = BytesIO()
    Image.new("RGB", (400, 200), "white").save(image, format="PNG")
    result = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    ).extract_png(image.getvalue())
    normalized = paddle_normalization.normalize_paddle_results(
        [{"res": payload}], raster_width=400, raster_height=200
    )
    assert result.text.encode("utf-8") == normalized.text.encode("utf-8")
    assert result.regions == normalized.regions
    assert result.region_confidences == (0.79, 0.91, 0.87)


def _composite_adapter_observations():
    from capture_runtime.ocr.infrastructure.ocr_alignment import AlignmentRecord, CtcRun

    rectangles = [(100, 50, 20, 400)] + [
        (x, y, 20, 180) for y in (50, 270) for x in (140, 180, 220)
    ]
    records = []
    for index, (x, y, w, h) in enumerate(rectangles):
        text = "甲乙" if index == 0 else f"本文{index}"
        path = (
            [(0, 2, 0, ""), (2, 4, 1, "甲"), (4, 16, 0, ""), (16, 18, 2, "乙"), (18, 20, 0, "")]
            if index == 0
            else [(0, 20, 1, text)]
        )
        runs = []
        offset = 0
        for start, end, token_id, token in path:
            runs.append(
                CtcRun(start, end, token_id, token, offset, offset + len(token), 0.91, 0.91)
            )
            offset += len(token)
        records.append(
            AlignmentRecord(
                detector_slot=index,
                polygon=((x, y), (x + w, y), (x + w, y + h), (x, y + h)),
                crop_width=h,
                crop_height=w,
                pre_rotation_width=w,
                pre_rotation_height=h,
                rotated_90=True,
                source_to_rect=((1.0, 0.0, -x), (0.0, 1.0, -y), (0.0, 0.0, 1.0)),
                blank_intervals=((180, 220),) if index == 0 else (),
                resize_content_width=h * 2,
                normalized_width=h * 2,
                batch_width=h * 2,
                time_steps=20,
                text=text,
                confidence=0.91,
                runs=tuple(runs),
                record_id=index,
                raster_width=1000,
                raster_height=1000,
            )
        )
    payload = {
        "rec_texts": [r.text for r in records],
        "rec_scores": [r.confidence for r in records],
        "rec_polys": [r.polygon for r in records],
    }
    return payload, tuple(records)


@pytest.fixture(autouse=True)
def _pages_lie_as_given(monkeypatch):
    """The adapters here run without the orientation classifier's weights."""

    monkeypatch.setattr(pipeline_session, "PageOrientation", lambda _: _TurnedPages(0))


class _TurnedPages:
    def __init__(self, turn):
        self.turn = turn

    def upright(self, _pipeline, image_png):
        return UprightPage(image_png, self.turn)

    def close(self):
        pass


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_onnx_adapter_composite_uses_one_prediction_and_retains_parent_span_identity(
    tmp_path, monkeypatch, turn
):
    monkeypatch.setattr(pipeline_session, "PageOrientation", lambda _: _TurnedPages(turn))
    payload, observations = _composite_adapter_observations()
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    events = []

    class Collector:
        records = observations

        def __init__(self, pipeline):
            self.pipeline = pipeline

        def __enter__(self):
            events.append("attach")
            return self

        def __exit__(self, *args):
            events.append("restore")

    class Pipeline:
        def predict(self, _source):
            events.append("predict")
            return [{"res": payload}]

    image = BytesIO()
    Image.new("RGB", (1000, 1000), "white").save(image, format="PNG")
    result = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
        alignment_collector_factory=Collector,
    ).extract_png(image.getvalue())
    assert events == ["attach", "predict", "restore"]
    assert len(result.regions) == 8
    assert result.text.splitlines() == [r.text for r in result.regions]
    assert result.region_confidences == tuple(r.confidence for r in result.regions)
    evidence = result.layout_evidence
    assert evidence is not None
    assert len(evidence.splits) == 1
    parent_children = [
        (region, source)
        for region, source in zip(result.regions, evidence.sources, strict=True)
        if source.raw_slot == (0, 0)
    ]
    assert [(r.text, s.text_span) for r, s in parent_children] == [("甲", (0, 1)), ("乙", (1, 2))]
    for region, source in zip(result.regions, evidence.sources, strict=True):
        original = observations[source.raw_slot[1]]
        assert region.text == original.text[slice(*source.text_span)]
        assert region.confidence == original.confidence
        if source.raw_slot != (0, 0):
            assert region.polygon == turn_points(original.polygon, (1000, 1000), turn)
    # Split lines still partition their parents on the page as given.
    validate_region_sources(
        evidence.parent_regions, evidence.parent_slots, result.regions, evidence.sources
    )


@pytest.mark.parametrize("stage", ["attach", "exit", "mismatch"])
def test_onnx_adapter_does_not_turn_alignment_failure_into_unsplit_success(tmp_path, stage):
    from dataclasses import replace

    payload, observations = _composite_adapter_observations()
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    calls = []

    class Collector:
        records = (
            (replace(observations[0], text="wrong"), *observations[1:])
            if stage == "mismatch"
            else observations
        )

        def __init__(self, pipeline):
            pass

        def __enter__(self):
            if stage == "attach":
                raise RuntimeError("alignment attach failed")
            return self

        def __exit__(self, *args):
            if stage == "exit":
                raise RuntimeError("alignment exit failed")

    class Pipeline:
        def predict(self, _source):
            calls.append("predict")
            return [{"res": payload}]

    image = BytesIO()
    Image.new("RGB", (1000, 1000), "white").save(image, format="PNG")
    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
        alignment_collector_factory=Collector,
    )
    with pytest.raises((RuntimeError, ValueError), match="alignment"):
        adapter.extract_png(image.getvalue())
    assert len(calls) == (0 if stage == "attach" else 1)


def test_composite_matching_cannot_reuse_one_observation_for_duplicate_source_tuples():
    payload, observations = _composite_adapter_observations()
    for values in payload.values():
        values.append(values[0])
    normalized = paddle_normalization.normalize_paddle_results(
        [{"res": payload}], raster_width=1000, raster_height=1000
    )
    with pytest.raises(RuntimeError, match="alignment"):
        paddle_normalization.compose_aligned_regions(normalized, observations, 1000, 1000)


def test_composite_matching_ambiguous_equal_observations_preserves_whole_parents():
    from dataclasses import replace

    payload, observations = _composite_adapter_observations()
    for values in payload.values():
        values.append(values[0])
    records = (*observations, replace(observations[0], record_id=99, detector_slot=7))
    normalized = paddle_normalization.normalize_paddle_results(
        [{"res": payload}], raster_width=1000, raster_height=1000
    )
    regions, sources, splits = paddle_normalization.compose_aligned_regions(
        normalized, records, 1000, 1000
    )
    assert not splits
    assert regions == normalized.regions
    assert tuple(source.raw_slot for source in sources) == normalized.source_slots


@dataclass(frozen=True)
class _ReaderLine:
    text: str
    polygon: tuple[tuple[float, float], ...]
    confidence: float


class _Reader:
    recognizer_device = "cpu"

    def __init__(self, lines: tuple[_ReaderLine, ...] | Exception) -> None:
        self.lines = lines
        self.calls = 0

    def read_png(self, _image_png: bytes) -> tuple[_ReaderLine, ...]:
        self.calls += 1
        if isinstance(self.lines, Exception):
            raise self.lines
        return self.lines


def _rectangle(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _vertical_page_adapter(
    tmp_path: Path,
    reader: _Reader | None,
    *,
    horizontal_lines: int = 0,
    column_text: str = "縦書きの本文の第{index}行です。",
    score: float = 0.9,
    provider_evidence_adapter: object | None = None,
    events: list[str] | None = None,
    gpu: dict[str, object] | None = None,
) -> tuple[OnnxOcrAdapter, bytes, list[str], list[int]]:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    texts = [column_text.format(index=index) for index in range(5)]
    rectangles = [(360 - 40 * index, 20, 380 - 40 * index, 300) for index in range(5)]
    texts += [f"横書きの設問文の第{index}行です。" for index in range(horizontal_lines)]
    rectangles += [
        (20, 320 + 30 * index, 380, 344 + 30 * index) for index in range(horizontal_lines)
    ]
    payload = {
        "rec_texts": texts,
        "rec_polys": [[list(point) for point in _rectangle(*item)] for item in rectangles],
        "rec_scores": [score] * len(texts),
    }

    class Pipeline:
        def predict(self, _source: str) -> list[dict[str, object]]:
            return [{"res": payload}]

    created: list[int] = []

    def factory() -> _Reader:
        assert reader is not None
        created.append(1)
        return reader

    class ClosingPipeline(Pipeline):
        """Records release so a test can see that abort ran while this pipeline was open."""

        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True
            assert events is not None
            events.append("close")

    def pipeline_factory(**_kwargs: object) -> Pipeline:
        if events is None:
            return Pipeline()
        events.append("construct")
        return ClosingPipeline()

    image = BytesIO()
    Image.new("RGB", (400, 480), "white").save(image, format="PNG")
    providers = ["CPUExecutionProvider"]
    if gpu is not None:
        providers.insert(0, "DmlExecutionProvider")
    adapter = OnnxOcrAdapter(
        model_dir,
        pipeline_factory=pipeline_factory,
        provider_resolver=lambda: providers,
        provider_evidence_adapter=provider_evidence_adapter,
        vertical_reader_factory=None if reader is None else factory,
        **({"execution_plan": _cpu_plan()} if gpu is None else gpu),
    )
    return adapter, image.getvalue(), texts, created


_READER_LINES = (
    _ReaderLine("縦書きの本文の第0行です。", _rectangle(358, 18, 382, 302), 0.97),
    _ReaderLine("  ", _rectangle(340, 18, 350, 30), 0.2),
    _ReaderLine("縦書きの本文の第1行です。", _rectangle(318, 18, 342, 302), 0.96),
    _ReaderLine(
        "別の読み取り器が読んだ残りの三行をまとめた行です。", _rectangle(198, 18, 302, 302), 0.95
    ),
)


def test_vertical_dominant_page_is_read_by_the_vertical_reader(tmp_path: Path) -> None:
    reader = _Reader(_READER_LINES)
    adapter, png, _texts, created = _vertical_page_adapter(tmp_path, reader)

    result = adapter.extract_png(png)
    again = adapter.extract_png(png)

    kept = [line for line in _READER_LINES if line.text.strip()]
    assert result.text == "\n".join(line.text for line in kept)
    assert tuple(region.text for region in result.regions) == tuple(line.text for line in kept)
    assert tuple(region.polygon for region in result.regions) == tuple(
        line.polygon for line in kept
    )
    assert result.region_confidences == tuple(line.confidence for line in kept)
    assert result.layout_evidence is None
    assert result.page_route is not None
    assert (result.page_route.reader, result.page_route.reason) == ("vertical", "vertical_dominant")
    assert result.page_route.vertical_share == 1.0
    assert result.page_route.reader_lines == 3
    assert result.page_route.recognizer_device == "cpu"
    assert again.text == result.text
    assert (len(created), reader.calls) == (1, 2)


_CHINESE_COLUMN = "本件原告主張被告未依約給付工資第{index}項"


def test_vertical_page_without_kana_stays_with_the_regular_pipeline(tmp_path: Path) -> None:
    # The reader is a Japanese model; a confidently read page with no kana is not Japanese.
    reader = _Reader(_READER_LINES)
    adapter, png, texts, created = _vertical_page_adapter(
        tmp_path, reader, column_text=_CHINESE_COLUMN
    )

    result = adapter.extract_png(png)

    assert result.page_route is not None
    assert (result.page_route.reader, result.page_route.reason) == ("regular", "no_kana")
    assert result.page_route.kana_share == 0.0
    assert (created, reader.calls) == ([], 0)
    assert sorted(region.text for region in result.regions) == sorted(texts)
    assert result.layout_evidence is not None


@pytest.mark.parametrize(
    ("reader_text", "expected"),
    [
        ("漢字カタカナ交リノ手書キ講義録ノ一行デアル", ("vertical", "vertical_dominant")),
        ("本件原告主張被告未依約給付工資及加班費等語", ("regular", "reader_text_without_kana")),
    ],
)
def test_unsure_first_pass_without_kana_is_settled_by_the_reader_text(
    tmp_path: Path, reader_text: str, expected: tuple[str, str]
) -> None:
    # Handwriting the first pass could not read has no kana in its text either.
    lines = tuple(
        _ReaderLine(reader_text, _rectangle(358 - 40 * index, 18, 382 - 40 * index, 302), 0.9)
        for index in range(5)
    )
    reader = _Reader(lines)
    adapter, png, texts, _created = _vertical_page_adapter(
        tmp_path, reader, column_text=_CHINESE_COLUMN, score=0.6
    )

    result = adapter.extract_png(png)

    assert result.page_route is not None
    assert (result.page_route.reader, result.page_route.reason) == expected
    assert reader.calls == 1
    if expected[0] == "vertical":
        assert [region.text for region in result.regions] == [reader_text] * 5
    else:
        assert sorted(region.text for region in result.regions) == sorted(texts)


def test_page_without_an_installed_vertical_reader_is_unchanged(tmp_path: Path) -> None:
    adapter, png, texts, _created = _vertical_page_adapter(tmp_path, None)

    result = adapter.extract_png(png)

    assert result.page_route is None
    assert result.text == "\n".join(texts)
    assert result.layout_evidence is not None
    # The page would have gone to the reader, so the host can offer the unit.
    assert adapter.vertical_reader_wanted is True


def test_missing_vertical_reader_is_not_offered_for_a_page_it_would_not_read(
    tmp_path: Path,
) -> None:
    adapter, png, _texts, _created = _vertical_page_adapter(tmp_path, None, horizontal_lines=4)

    adapter.extract_png(png)

    assert adapter.vertical_reader_wanted is False


def test_vertical_reader_is_loaded_from_its_own_install_directory(tmp_path: Path) -> None:
    _adapter, png, texts, _created = _vertical_page_adapter(tmp_path, None)
    model_dir = tmp_path / "ocr"

    def adapter(reader_dir: Path) -> OnnxOcrAdapter:
        payload = {
            "rec_texts": texts,
            "rec_polys": [
                [list(point) for point in _rectangle(360 - 40 * index, 20, 380 - 40 * index, 300)]
                for index in range(5)
            ],
            "rec_scores": [0.9] * 5,
        }

        class Pipeline:
            def predict(self, _source: str) -> list[dict[str, object]]:
                return [{"res": payload}]

        return OnnxOcrAdapter(
            model_dir,
            execution_plan=_cpu_plan(),
            pipeline_factory=lambda **_kwargs: Pipeline(),
            provider_resolver=lambda: ["CPUExecutionProvider"],
            vertical_reader_dir=reader_dir,
        )

    absent = adapter(tmp_path / "not-installed")
    assert absent.extract_png(png).text == "\n".join(texts)
    assert absent.vertical_reader_wanted is True

    # An installed directory is used: this one holds no model files, so the
    # reader cannot load and the page fails instead of silently staying regular.
    empty = tmp_path / "reader-unit"
    empty.mkdir()
    present = adapter(empty)
    with pytest.raises(EngineRuntimeUnavailableError):
        present.extract_png(png)
    assert present.vertical_reader_wanted is False


def test_mixed_page_stays_with_the_regular_pipeline(tmp_path: Path) -> None:
    reader = _Reader(_READER_LINES)
    adapter, png, texts, created = _vertical_page_adapter(tmp_path, reader, horizontal_lines=4)
    plain, _png, _texts, _created = _vertical_page_adapter(
        tmp_path / "plain", None, horizontal_lines=4
    )

    result = adapter.extract_png(png)

    assert result.page_route is not None
    assert (result.page_route.reader, result.page_route.reason) == ("regular", "mixed_directions")
    assert 0.5 < result.page_route.vertical_share < 0.8
    assert (created, reader.calls) == ([], 0)
    expected = plain.extract_png(png)
    assert (result.text, result.regions) == (expected.text, expected.regions)
    assert sorted(region.text for region in result.regions) == sorted(texts)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (
            (_ReaderLine("短い", _rectangle(358, 18, 382, 60), 0.9),),
            "reader_returned_far_less_text",
        ),
        ((), "reader_returned_no_text"),
        (VerticalLayoutError("no order"), "reader_layout_failed"),
    ],
)
def test_first_pass_is_kept_when_the_vertical_reader_has_no_usable_result(
    tmp_path: Path, outcome: tuple[_ReaderLine, ...] | Exception, reason: str
) -> None:
    reader = _Reader(outcome)
    adapter, png, texts, _created = _vertical_page_adapter(tmp_path, reader)

    result = adapter.extract_png(png)

    assert result.page_route is not None
    assert (result.page_route.reader, result.page_route.reason) == ("regular", reason)
    assert result.text == "\n".join(texts)
    assert result.layout_evidence is not None
    assert reader.calls == 1


def test_vertical_reader_inference_failure_fails_the_page(tmp_path: Path) -> None:
    adapter, png, _texts, _created = _vertical_page_adapter(
        tmp_path, _Reader(RuntimeError("session failed"))
    )

    with pytest.raises(RuntimeError, match="session failed"):
        adapter.extract_png(png)


@pytest.mark.parametrize(
    ("device", "device_id", "expected"),
    [("cpu", None, None), ("cpu", 1, None), ("directml", 1, 1), ("directml", 0, 0)],
)
def test_vertical_reader_recognizers_follow_the_regular_pipeline_device(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    device: str,
    device_id: int | None,
    expected: int | None,
) -> None:
    reader_module = pytest.importorskip(
        "capture_runtime.ocr.infrastructure.ocr_vertical_reader",
        reason="The vertical reader requires the OCR extras.",
    )
    adapter, _png, _texts, _created = _vertical_page_adapter(tmp_path, None)
    (tmp_path / "ocr" / "vertical").mkdir()
    seen: list[tuple[Path, int | None, Path | None]] = []

    class Loaded:
        def __init__(
            self,
            directory: Path,
            *,
            dml_device_id: int | None = None,
            cache_root: Path | None = None,
        ) -> None:
            seen.append((directory, dml_device_id, cache_root))

    monkeypatch.setattr(reader_module, "VerticalPageReader", Loaded)
    monkeypatch.setenv("CAPTURE_ENGINE_CACHE_DIR", str(tmp_path / "cache"))
    adapter._device = device
    adapter.device_id = device_id

    assert isinstance(adapter._create_vertical_reader(), Loaded)
    assert seen == [(tmp_path / "ocr" / "vertical", expected, tmp_path / "cache")]


def _directml_reader_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    load_reader: Callable[[], object],
    *,
    cleanup_fails: bool = False,
) -> tuple[OnnxOcrAdapter, bytes, SimpleNamespace]:
    """A vertical page on DirectML whose installed reader is what ``load_reader`` returns."""

    reader_module = pytest.importorskip(
        "capture_runtime.ocr.infrastructure.ocr_vertical_reader",
        reason="The vertical reader requires the OCR extras.",
    )
    seen = SimpleNamespace(stages=[], events=[], device_ids=[], adapter_map=None, map_checks=0)
    options = _gpu_plan_kwargs()
    resolve_map = options["adapter_map_resolver"]
    assert callable(resolve_map)

    def adapter_map() -> object:
        seen.map_checks += 1
        return seen.adapter_map or resolve_map()

    class Evidence(_StaticOcrEvidenceAdapter):
        def abort(self, _pipeline: object = None) -> None:
            seen.events.append("abort")
            if cleanup_fails:
                raise execution_evidence.OcrExecutionEvidenceError(
                    [execution_evidence.OcrExecutionEvidenceFailure("profile_cleanup_failed")],
                    cleanup_verified=False,
                )

    def reader(_directory: Path, *, dml_device_id: int | None, cache_root: Path | None) -> object:
        del cache_root
        seen.device_ids.append(dml_device_id)
        return load_reader()

    adapter, png, _texts, _created = _vertical_page_adapter(
        tmp_path,
        None,
        provider_evidence_adapter=Evidence(OcrExecutionEvidence(dml_node_count=2)),
        events=seen.events,
        gpu={
            **options,
            "adapter_map_resolver": adapter_map,
            "stage_reporter": seen.stages.append,
        },
    )
    (tmp_path / "ocr" / "vertical").mkdir()
    monkeypatch.setattr(reader_module, "VerticalPageReader", reader)
    return adapter, png, seen


def test_vertical_reader_on_directml_is_created_between_two_adapter_map_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks_at_load: list[int] = []

    def load() -> object:
        checks_at_load.append(seen.map_checks)
        return _Reader(_READER_LINES)

    adapter, png, seen = _directml_reader_page(tmp_path, monkeypatch, load)

    result = adapter.extract_png(png)
    assert adapter.extract_png(png).text == result.text

    assert result.page_route is not None
    assert result.page_route.reader == "vertical"
    assert result.provenance is not None
    assert result.provenance.device == "directml"
    assert seen.device_ids == [0]
    # Two checks around the regular pipeline, then one on each side of the reader.
    assert checks_at_load == [3]
    assert seen.map_checks == 4


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_vertical_reader_without_directml_evidence_fails_the_page_as_execution_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_fails: bool
) -> None:
    def load() -> object:
        raise VerticalReaderDeviceError("zero assigned DML nodes")

    adapter, png, seen = _directml_reader_page(
        tmp_path, monkeypatch, load, cleanup_fails=cleanup_fails
    )

    with pytest.raises(EngineRuntimeUnavailableError) as raised:
        adapter.extract_png(png)

    if cleanup_fails:
        assert isinstance(raised.value, execution_evidence.OcrInferenceCleanupError)
        assert raised.value.primary_code == "ocr_execution_evidence_failed"
        assert seen.events == ["construct", "abort"]
    else:
        assert "a separate CPU-only pipeline retry is disabled" in str(raised.value)
        assert "zero assigned DML nodes" in str(raised.value)
        assert seen.events == ["construct", "abort", "close"]
    assert seen.stages[-1] == "ocr-provider-evidence-failed-engineruntimeunavailableerror"
    # The reader was not tried again on the CPU, and the pipeline is not kept.
    assert seen.device_ids == [0]
    assert adapter.reusable_session() is None


def test_vertical_reader_created_while_the_adapter_map_changes_fails_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def load() -> object:
        seen.adapter_map = ("f" * 64, "00000000000000bb", True)
        return _Reader(_READER_LINES)

    adapter, png, seen = _directml_reader_page(tmp_path, monkeypatch, load)

    with pytest.raises(EngineRuntimeUnavailableError, match="adapter identity drifted"):
        adapter.extract_png(png)

    assert seen.stages[-1] == "ocr-provider-evidence-failed-engineruntimeunavailableerror"


def test_vertical_reader_whose_adapter_map_lease_fails_fails_the_page_as_execution_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, png, seen = _directml_reader_page(
        tmp_path, monkeypatch, lambda: _Reader(_READER_LINES)
    )
    pipelines = adapter._pipeline_session

    def no_lease() -> object:
        raise OSError("DXGI factory unavailable")

    create_pipeline = pipelines.create

    def create(*args: object, **kwargs: object) -> object:
        # The regular pipeline is constructed; from here on no lease can be made.
        pipelines._adapter_map = pipeline_session.AdapterMapSource(lease_factory=no_lease)
        return create_pipeline(*args, **kwargs)

    monkeypatch.setattr(pipelines, "create", create)
    monkeypatch.setattr(pipelines, "check_adapter_map", lambda _lease, previous=None: previous)

    with pytest.raises(EngineRuntimeUnavailableError, match="native adapter map lease"):
        adapter.extract_png(png)

    assert seen.stages[-1] == "ocr-provider-evidence-failed-engineruntimeunavailableerror"
    assert seen.device_ids == []


def test_vertical_reader_on_directml_without_a_device_id_is_not_loaded_on_the_cpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, _png, seen = _directml_reader_page(
        tmp_path, monkeypatch, lambda: _Reader(_READER_LINES)
    )
    adapter.device_id = None

    with pytest.raises(VerticalReaderDeviceError, match="no DirectML device id"):
        adapter._create_vertical_reader()

    assert seen.device_ids == []


def test_vertical_reader_that_cannot_be_loaded_fails_the_page_with_a_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader_module = pytest.importorskip(
        "capture_runtime.ocr.infrastructure.ocr_vertical_reader",
        reason="The vertical reader requires the OCR extras.",
    )
    adapter, png, _texts, _created = _vertical_page_adapter(tmp_path, None)
    (tmp_path / "ocr" / "vertical").mkdir()

    def broken(_directory: Path, **_kwargs: object) -> object:
        raise KeyError("names")

    monkeypatch.setattr(reader_module, "VerticalPageReader", broken)

    with pytest.raises(EngineRuntimeUnavailableError, match="could not be loaded: KeyError"):
        adapter.extract_png(png)


def test_altered_vertical_reader_files_fail_the_page(tmp_path: Path) -> None:
    # Loading the reader needs the whole OCR extra (onnxruntime, PyYAML),
    # which the ordinary test environment does not install: see issue #383.
    pytest.importorskip("onnxruntime", reason="The vertical reader requires the OCR extra.")
    pytest.importorskip("yaml", reason="The vertical reader requires the OCR extra.")
    adapter, png, _texts, _created = _vertical_page_adapter(tmp_path, None)
    (tmp_path / "ocr" / "vertical").mkdir()

    with pytest.raises(
        EngineRuntimeUnavailableError, match="Vertical reader file is missing or altered"
    ):
        adapter.extract_png(png)


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_onnx_adapter_reading_order_failure_does_not_return_original_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_fails: bool
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Pipeline:
        def predict(self, _source: str) -> list[dict[str, object]]:
            return [
                {
                    "res": {
                        "rec_texts": ["valid"],
                        "rec_scores": [0.9],
                        "rec_boxes": [[0, 0, 80, 20]],
                    }
                }
            ]

    def broken_policy(_regions: object, **_kwargs: object) -> object:
        raise RuntimeError("reading-order invariant failed")

    monkeypatch.setattr(page_models, "plan_reading_order", broken_policy)
    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )
    if cleanup_fails:
        cleanup_error = execution_evidence.OcrExecutionEvidenceError([], cleanup_verified=False)
        monkeypatch.setattr(adapter, "_abort_provider_evidence", lambda _pipeline: cleanup_error)
        with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
            adapter.extract_png(b"fake-image-for-pipeline")
        assert raised.value.primary_code == "ocr_reading_order_failed"
        assert isinstance(raised.value.__cause__, RuntimeError)
        assert str(raised.value.__cause__) == "reading-order invariant failed"
        assert not raised.value.cleanup_verified
    else:
        with pytest.raises(RuntimeError, match="reading-order invariant failed"):
            adapter.extract_png(b"fake-image-for-pipeline")


def _evidence_abort_while_pipeline_is_open(
    events: list[str], closed_at_abort: list[bool], *, cleanup_fails: bool = True
) -> object:
    """Abort records whether the pipeline is still open, then fails the cleanup if asked."""

    class Evidence:
        def abort(self, _pipeline: object) -> None:
            closed_at_abort.append("close" in events)
            events.append("abort")
            if cleanup_fails:
                raise execution_evidence.OcrExecutionEvidenceError(
                    [execution_evidence.OcrExecutionEvidenceFailure("profile_cleanup_failed")],
                    cleanup_verified=False,
                )

    return Evidence()


def _horizontal_page_with_evidence_abort(
    tmp_path: Path,
    *,
    cleanup_fails: bool = True,
    alignment_records: tuple[object, ...] | None = None,
) -> tuple[OnnxOcrAdapter, list[str], list[bool], list[object]]:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    events: list[str] = []
    closed_at_abort: list[bool] = []
    held: list[object] = []

    class Pipeline:
        def __init__(self) -> None:
            self.closed = False

        def predict(self, _source: str) -> list[dict[str, object]]:
            return [
                {
                    "res": {
                        "rec_texts": ["valid"],
                        "rec_scores": [0.9],
                        "rec_boxes": [[0, 0, 80, 20]],
                    }
                }
            ]

        def close(self) -> None:
            self.closed = True
            events.append("close")

    def factory(**_kwargs: object) -> Pipeline:
        events.append("construct")
        pipeline = Pipeline()
        held.append(pipeline)
        return pipeline

    class Collector:
        records = alignment_records

        def __init__(self, _pipeline: object) -> None:
            pass

        def __enter__(self) -> Collector:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["CPUExecutionProvider"],
        provider_evidence_adapter=_evidence_abort_while_pipeline_is_open(
            events, closed_at_abort, cleanup_fails=cleanup_fails
        ),
        alignment_collector_factory=None if alignment_records is None else Collector,
    )
    return adapter, events, closed_at_abort, held


def _assert_phase_aborts_before_release(
    raised: pytest.ExceptionInfo[execution_evidence.OcrInferenceCleanupError],
    *,
    code: str,
    cause_message: str,
    events: list[str],
    closed_at_abort: list[bool],
    held: list[object],
) -> None:
    assert raised.value.primary_code == code
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert str(raised.value.__cause__) == cause_message
    # Cleanup failed, so the pipeline stays open: abort has run and release has not.
    assert closed_at_abort == [False]
    assert events == ["construct", "abort"]
    assert getattr(held[0], "closed", True) is False


@pytest.mark.parametrize("target", ["directory_digest", "_png_dimensions"])
def test_page_raster_failure_aborts_evidence_before_release_as_ocr_provenance_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(tmp_path)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("page raster failed")

    monkeypatch.setattr(f"capture_runtime.ocr.infrastructure.ocr_onnx_adapter.{target}", refuse)
    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"fake-image-for-pipeline")
    _assert_phase_aborts_before_release(
        raised,
        code="ocr_provenance_failed",
        cause_message="page raster failed",
        events=events,
        closed_at_abort=closed_at_abort,
        held=held,
    )


def test_non_canonical_alignment_aborts_evidence_before_release_as_ocr_composite_split_failed(
    tmp_path: Path,
) -> None:
    _payload, observations = _composite_adapter_observations()
    # A record from a second page leaves the canonical single-PNG alignment path.
    records = (replace(observations[0], page_index=1), *observations[1:])
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(
        tmp_path, alignment_records=records
    )

    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"fake-image-for-pipeline")
    _assert_phase_aborts_before_release(
        raised,
        code="ocr_composite_split_failed",
        cause_message="OCR alignment requires the canonical single-PNG, single-result path.",
        events=events,
        closed_at_abort=closed_at_abort,
        held=held,
    )


def test_composite_split_failure_aborts_evidence_before_release_as_ocr_composite_split_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(tmp_path)

    def refuse_composite(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("composite split failed")

    monkeypatch.setattr(
        "capture_runtime.ocr.infrastructure.ocr_onnx_adapter.compose_aligned_regions",
        refuse_composite,
    )
    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"fake-image-for-pipeline")
    _assert_phase_aborts_before_release(
        raised,
        code="ocr_composite_split_failed",
        cause_message="composite split failed",
        events=events,
        closed_at_abort=closed_at_abort,
        held=held,
    )


def test_reading_order_failure_aborts_evidence_before_release_as_ocr_reading_order_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(tmp_path)

    def refuse_reading_order(_regions: object, **_kwargs: object) -> object:
        raise RuntimeError("reading-order invariant failed")

    monkeypatch.setattr(page_models, "plan_reading_order", refuse_reading_order)
    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"fake-image-for-pipeline")
    _assert_phase_aborts_before_release(
        raised,
        code="ocr_reading_order_failed",
        cause_message="reading-order invariant failed",
        events=events,
        closed_at_abort=closed_at_abort,
        held=held,
    )


def test_vertical_reader_failure_aborts_evidence_before_release_as_ocr_vertical_reader_failed(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    closed_at_abort: list[bool] = []
    reader = _Reader(RuntimeError("session failed"))
    adapter, png, _texts, _created = _vertical_page_adapter(
        tmp_path,
        reader,
        provider_evidence_adapter=_evidence_abort_while_pipeline_is_open(events, closed_at_abort),
        events=events,
    )

    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(png)

    assert raised.value.primary_code == "ocr_vertical_reader_failed"
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert str(raised.value.__cause__) == "session failed"
    assert closed_at_abort == [False]
    assert events == ["construct", "abort"]


def test_provenance_failure_aborts_evidence_before_release_as_ocr_provenance_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(tmp_path)

    def refuse_provenance(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("provenance failed")

    monkeypatch.setattr(
        "capture_runtime.ocr.infrastructure.ocr_onnx_adapter.OcrProvenance",
        refuse_provenance,
    )
    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"fake-image-for-pipeline")
    _assert_phase_aborts_before_release(
        raised,
        code="ocr_provenance_failed",
        cause_message="provenance failed",
        events=events,
        closed_at_abort=closed_at_abort,
        held=held,
    )


@pytest.mark.parametrize(
    "target",
    [
        "capture_runtime.ocr.infrastructure.ocr_onnx_adapter.compose_aligned_regions",
        "capture_runtime.ocr.domain.page.models.plan_reading_order",
        "capture_runtime.ocr.infrastructure.ocr_onnx_adapter.OcrProvenance",
    ],
)
def test_a_page_assembly_failure_ends_its_evidence_before_it_closes_the_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    adapter, events, closed_at_abort, held = _horizontal_page_with_evidence_abort(
        tmp_path, cleanup_fails=False
    )

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("page assembly failed")

    monkeypatch.setattr(target, refuse)
    # A successful cleanup leaves the page's own failure as the error.
    with pytest.raises(RuntimeError, match="page assembly failed"):
        adapter.extract_png(b"fake-image-for-pipeline")

    # Profile cleanup reads the sessions, so it runs while the pipeline is still open.
    assert closed_at_abort == [False]
    assert events == ["construct", "abort", "close"]
    assert getattr(held[0], "closed", False) is True


def test_paddle_adapter_preserves_predictor_polygon_order_and_coordinates(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    polygon = [[11.25, 20.5], [91.75, 18.0], [104.0, 61.25], [4.5, 64.0]]

    class Result:
        json = {
            "res": {
                "rec_texts": ["perspective"],
                "rec_scores": [0.93],
                "rec_polys": [polygon],
                "rec_boxes": [[4, 18, 104, 64]],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    image = BytesIO()
    Image.new("RGB", (120, 80), "white").save(image, format="PNG")

    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )

    result = adapter.extract_png(image.getvalue())

    assert result.regions[0].polygon == tuple(tuple(point) for point in polygon)


def test_paddle_adapter_uses_detection_polygon_when_recognition_polygon_is_empty(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Result:
        json = {
            "res": {
                "rec_texts": ["detected"],
                "rec_scores": [0.8],
                "rec_polys": [],
                "dt_polys": [[[10, 20], [50, 20], [48, 70], [8, 68]]],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    image = BytesIO()
    Image.new("RGB", (120, 80), "white").save(image, format="PNG")

    result = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    ).extract_png(image.getvalue())

    assert result.regions[0].polygon == (
        (10.0, 20.0),
        (50.0, 20.0),
        (48.0, 70.0),
        (8.0, 68.0),
    )


@pytest.mark.parametrize(
    "polygon",
    [
        [[0, 0], [10, 0], [10, 10]],
        [[0, 0], [10, 0], [10, 10], [0, 10], [float("nan"), 0]],
        [[0, 0], [10, 0], [10, 10], [-1, 10]],
        [[0, 0], [10, 0], [101, 10], [0, 10]],
    ],
)
def test_paddle_adapter_rejects_malformed_or_out_of_raster_polygon(
    tmp_path: Path,
    polygon: list[list[float]],
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Result:
        json = {
            "res": {
                "rec_texts": ["invalid"],
                "rec_scores": [0.8],
                "rec_polys": [polygon],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    image = BytesIO()
    Image.new("RGB", (100, 80), "white").save(image, format="PNG")

    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="polygon"):
        adapter.extract_png(image.getvalue())


def test_onnx_adapter_dml_failure_does_not_create_cpu_only_retry(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    configurations: list[dict[str, object]] = []

    class Pipeline:
        def predict(self, _source: str) -> list[object]:
            raise RuntimeError("DML operator failed")

    def factory(**kwargs: object) -> Pipeline:
        configurations.append(kwargs["engine_config"])
        return Pipeline()

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=_StaticOcrEvidenceAdapter(
            OcrExecutionEvidence(dml_node_count=1, cpu_node_count=1)
        ),
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert len(configurations) == 1
    assert configurations[0]["providers"] == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]


def test_onnx_adapter_dml_initialization_failure_fails_closed_without_cpu_retry(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    configurations: list[dict[str, object]] = []

    def factory(**kwargs: object) -> object:
        configurations.append(kwargs["engine_config"])
        raise RuntimeError("DML session initialization failed")

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert len(configurations) == 1
    assert configurations[0]["providers"] == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]


def test_default_paddle_factory_does_not_patch_onnxruntime_globals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[tuple[object, object, dict[str, object]]] = []

    class InferenceSession:
        pass

    class SessionOptions:
        pass

    ort_module = ModuleType("onnxruntime")
    ort_module.InferenceSession = InferenceSession  # type: ignore[attr-defined]
    ort_module.SessionOptions = SessionOptions  # type: ignore[attr-defined]

    class FakePaddleOCR:
        def __init__(self, **kwargs: object) -> None:
            observed.append(
                (
                    ort_module.InferenceSession,
                    ort_module.SessionOptions,
                    kwargs,
                )
            )

    paddleocr_module = ModuleType("paddleocr")
    paddleocr_module.PaddleOCR = FakePaddleOCR  # type: ignore[attr-defined]
    monkeypatch.setitem(pipeline_session.sys.modules, "onnxruntime", ort_module)
    monkeypatch.setitem(pipeline_session.sys.modules, "paddleocr", paddleocr_module)

    result = pipeline_session._default_paddle_pipeline(engine="onnxruntime")

    assert isinstance(result, FakePaddleOCR)
    assert observed == [(InferenceSession, SessionOptions, {"engine": "onnxruntime"})]


def _profiling_engine_config(prefix: str) -> dict[str, object]:
    return {
        "providers": ["DmlExecutionProvider", "CPUExecutionProvider"],
        "session_options": {"enable_profiling": True, "profile_file_prefix": prefix},
    }


def test_each_ocr_model_session_gets_its_own_profile_prefix() -> None:
    pipeline_config = {
        "pipeline_name": "OCR",
        "SubModules": {
            "TextDetection": {"model_name": "det", "engine_config": {"intra_op_num_threads": 2}},
            "TextRecognition": {"model_name": "rec"},
        },
    }

    config = pipeline_session._per_session_profile_config(
        {"engine_config": _profiling_engine_config("C:/work/ocr-profile")},
        load_config=lambda name: pipeline_config,
    )

    assert config is not None
    assert config["pipeline_name"] == "OCR"
    assert config["SubModules"]["TextDetection"]["engine_config"] == {
        "intra_op_num_threads": 2,
        "session_options": {
            "enable_profiling": True,
            "profile_file_prefix": "C:/work/ocr-profile_det",
        },
    }
    assert config["SubModules"]["TextRecognition"]["engine_config"] == {
        "session_options": {
            "enable_profiling": True,
            "profile_file_prefix": "C:/work/ocr-profile_rec",
        },
    }
    # A model that is not part of the pipeline is not added to it.
    assert "TextLineOrientation" not in config["SubModules"]
    # The loaded PaddleX config is not changed in place.
    assert "engine_config" not in pipeline_config["SubModules"]["TextRecognition"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"engine_config": {"providers": ["CPUExecutionProvider"]}},
        {"engine_config": {"session_options": {"enable_profiling": False}}},
        {"engine_config": {"session_options": {"enable_profiling": True}}},
    ],
    ids=["no-engine-config", "no-session-options", "profiling-off", "no-prefix"],
)
def test_ocr_models_share_the_pipeline_config_without_profiling(
    kwargs: dict[str, object],
) -> None:
    def load_config(name: str) -> dict[str, object]:
        raise AssertionError("the PaddleX config is only needed when profiling")

    assert pipeline_session._per_session_profile_config(kwargs, load_config=load_config) is None


def test_default_paddle_factory_passes_per_model_profile_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[dict[str, object]] = []

    class FakePaddleOCR:
        def __init__(self, **kwargs: object) -> None:
            observed.append(kwargs)

    paddleocr_module = ModuleType("paddleocr")
    paddleocr_module.PaddleOCR = FakePaddleOCR  # type: ignore[attr-defined]
    paddlex_inference = ModuleType("paddlex.inference")
    paddlex_inference.load_pipeline_config = lambda name: {  # type: ignore[attr-defined]
        "SubModules": {"TextDetection": {}, "TextRecognition": {}}
    }
    monkeypatch.setitem(pipeline_session.sys.modules, "paddleocr", paddleocr_module)
    monkeypatch.setitem(pipeline_session.sys.modules, "paddlex.inference", paddlex_inference)
    engine_config = _profiling_engine_config("C:/work/ocr-profile")

    pipeline_session._default_paddle_pipeline(engine="onnxruntime", engine_config=engine_config)

    assert len(observed) == 1
    assert observed[0]["engine_config"] == engine_config
    sub_modules = observed[0]["paddlex_config"]["SubModules"]  # type: ignore[index]
    assert [
        sub_modules[name]["engine_config"]["session_options"]["profile_file_prefix"]
        for name in ("TextDetection", "TextRecognition")
    ] == ["C:/work/ocr-profile_det", "C:/work/ocr-profile_rec"]


@pytest.mark.parametrize(
    "providers",
    [
        ["CPUExecutionProvider"],
        ["CPUExecutionProvider", "DmlExecutionProvider"],
        ["DmlExecutionProvider"],
    ],
    ids=["constructor-cpu-retry", "provider-reordered", "cpu-dropped"],
)
def test_ort_session_identity_rejects_non_dml_first_session_before_inference(
    tmp_path: Path,
    providers: list[str],
) -> None:
    class Session:
        def __init__(self) -> None:
            self.disabled = False

        def get_providers(self) -> list[str]:
            return providers

        def disable_fallback(self) -> None:
            self.disabled = True

    session = Session()
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=session)),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="provider identity"):
        evidence_adapter.prepare(pipeline)

    assert session.disabled is False


def test_constructor_cpu_retry_identity_fails_before_predict(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    predict_calls: list[str] = []
    profile_prefixes: list[str] = []

    class Session:
        def get_providers(self) -> list[str]:
            return ["CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            raise AssertionError("run-time fallback must not be disabled on a rejected session")

        def end_profiling(self) -> str:
            profile = Path(f"{profile_prefixes[-1]}_1.json")
            profile.write_text("[]", encoding="utf-8")
            return str(profile)

    class Pipeline:
        paddlex_pipeline = SimpleNamespace(
            text_det_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session()),
            )
        )

        def predict(self, _source: str) -> list[object]:
            predict_calls.append(_source)
            return []

    def factory(**kwargs: object) -> Pipeline:
        engine_config = kwargs["engine_config"]
        assert isinstance(engine_config, dict)
        profile_prefixes.append(engine_config["session_options"]["profile_file_prefix"])
        return Pipeline()

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert predict_calls == []
    prefix = Path(profile_prefixes[0])
    assert not list(prefix.parent.glob(f"{prefix.name}*"))


def test_onnx_adapter_rejects_registered_dml_with_zero_assigned_nodes(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Result:
        json = {"res": {"rec_texts": ["must not be trusted"]}}

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=_StaticOcrEvidenceAdapter(
            OcrExecutionEvidence(dml_node_count=0, cpu_node_count=6)
        ),
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="DML execution evidence"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")


def test_onnx_adapter_fails_closed_without_dml_execution_evidence(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Result:
        json = {"res": {"rec_texts": ["must not be trusted"]}}

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="DML execution evidence"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")


def test_ocr_dml_provenance_is_finalized_after_prediction(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    events: list[str] = []

    class Result:
        json = {
            "res": {
                "rec_texts": ["evidenced result"],
                "rec_scores": [0.9],
                "rec_polys": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            events.append("predict")
            return [Result()]

    class EvidenceAdapter:
        def prepare(self, _pipeline: object, expected_device_id: int | None = None) -> None:
            del expected_device_id
            events.append("prepare")
            return None

        def finalize(self, _pipeline: object) -> OcrExecutionEvidence:
            assert events[-1] == "predict"
            events.append("finalize")
            return OcrExecutionEvidence(dml_node_count=1, cpu_node_count=2)

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=EvidenceAdapter(),
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="after OCR prediction"):
        adapter.provenance()
    result = adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert events == ["prepare", "predict", "finalize"]
    assert result.provenance is not None and result.provenance.is_resolved
    assert result.device == "directml"


def test_onnx_adapter_preserves_typed_profile_cleanup_failure(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)

    class Result:
        json = {
            "res": {
                "rec_texts": ["must not become resolved"],
                "rec_scores": [0.9],
                "rec_polys": [[[0, 0], [1, 0], [1, 1], [0, 1]]],
            }
        }

    class Pipeline:
        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    class EvidenceAdapter:
        def prepare(self, _pipeline: object, expected_device_id: int | None = None) -> None:
            del expected_device_id
            return None

        def finalize(self, _pipeline: object) -> OcrExecutionEvidence:
            raise execution_evidence.OcrExecutionEvidenceError(
                [execution_evidence.OcrExecutionEvidenceFailure("profile_residue")],
                cleanup_verified=False,
            )

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=EvidenceAdapter(),
    )

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert raised.value.profile_paths_absent is False


def test_ocr_prediction_failure_aborts_all_ort_profiles(
    tmp_path: Path,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    end_calls: list[int] = []

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def get_provider_options(self) -> dict[str, dict[str, int]]:
            return {"DmlExecutionProvider": {"device_id": 0}}

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            end_calls.append(self.index)
            path = adapter._profile_file_prefix.parent / (
                f"{adapter._profile_file_prefix.name}_{self.index + 1}.json"
            )
            path.write_text("[]", encoding="utf-8")
            return str(path)

    sessions = tuple(Session(index) for index in range(3))

    class Pipeline:
        paddlex_pipeline = SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[0])),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[1])),
            textline_orientation_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[2])),
        )

        def predict(self, _source: str) -> list[object]:
            raise RuntimeError("predict failed at a private source path")

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="DirectML OCR execution failed"):
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert end_calls == [0, 1, 2]
    assert not tuple(
        adapter._profile_file_prefix.parent.glob(adapter._profile_file_prefix.name + "_*.json")
    )
    with pytest.raises(EngineRuntimeUnavailableError, match="after OCR prediction"):
        adapter.provenance()


def test_ocr_prediction_failure_preserves_primary_kind_when_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    profile_paths: list[Path] = []

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def get_provider_options(self) -> dict[str, dict[str, int]]:
            return {"DmlExecutionProvider": {"device_id": 0}}

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            path = adapter._profile_file_prefix.parent / (
                f"{adapter._profile_file_prefix.name}_{self.index + 1}.json"
            )
            path.write_text("[]", encoding="utf-8")
            profile_paths.append(path)
            return str(path)

    sessions = tuple(Session(index) for index in range(3))

    class Pipeline:
        paddlex_pipeline = SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[0])),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[1])),
            textline_orientation_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[2])),
        )

        def predict(self, _source: str) -> list[object]:
            raise RuntimeError("prediction failed")

    adapter = OnnxOcrAdapter(
        model_dir,
        **_gpu_plan_kwargs(),
        pipeline_factory=lambda **_kwargs: Pipeline(),
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )
    original_unlink = Path.unlink
    failed_path: Path | None = None

    def unlink(path: Path, *args: object, **kwargs: object) -> None:
        nonlocal failed_path
        if len(profile_paths) >= 2 and path == profile_paths[1] and failed_path is None:
            failed_path = path
            raise OSError("delete failed")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(execution_evidence.OcrInferenceCleanupError) as raised:
        adapter.extract_png(b"valid-png-bytes-for-fake-pipeline")

    assert raised.value.primary_code == "ocr_prediction_failed"
    assert any(failure.code == "profile_delete_failed" for failure in raised.value.cleanup_failures)
    assert raised.value.cleanup_verified is False
    assert failed_path is not None and failed_path.exists()
    assert str(tmp_path) not in str(raised.value)


def test_ort_profile_abort_retries_cleanup_after_transient_delete_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_prefix = tmp_path / "ocr-profile"
    profile_path = tmp_path / "ocr-profile_1.json"

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            profile_path.write_text("[]", encoding="utf-8")
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    original_unlink = Path.unlink
    failed_once = False

    def unlink(path: Path, *args: object, **kwargs: object) -> None:
        nonlocal failed_once
        if path == profile_path and not failed_once:
            failed_once = True
            raise OSError("transient delete failure")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(profile_prefix)
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.abort(pipeline)
    assert raised.value.cleanup_verified is False
    assert profile_path.exists()

    evidence_adapter.abort(pipeline)
    assert not profile_path.exists()


def test_ort_profile_abort_fails_closed_when_absence_probe_is_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_prefix = tmp_path / "ocr-profile"
    profile_path = tmp_path / "ocr-profile_1.json"

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            profile_path.write_text("[]", encoding="utf-8")
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    original_iterdir = Path.iterdir

    def iterdir(path: Path):
        if path == profile_prefix.parent:
            raise PermissionError("profile directory unavailable")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(profile_prefix)
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.abort(pipeline)

    assert raised.value.cleanup_verified is False
    assert any(
        failure.code in {"profile_discovery_failed", "profile_presence_unknown"}
        for failure in raised.value.cleanup_failures
    )
    assert str(tmp_path) not in str(raised.value)


def test_ort_profile_evidence_counts_actual_assigned_nodes_and_disables_fallback(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}},'
        '{"cat":"Node","args":{"provider":"CPUExecutionProvider"}},'
        '{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def __init__(self) -> None:
            self.disabled = False

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            self.disabled = True

        def end_profiling(self) -> str:
            return str(profile_path)

    session = Session()
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=session)),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=session)),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    evidence = evidence_adapter.finalize(pipeline)

    assert session.disabled is True
    assert evidence == OcrExecutionEvidence(dml_node_count=2, cpu_node_count=1)
    assert profile_path.exists() is False


def test_ort_profile_evidence_does_not_delete_a_foreign_profile_path(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "foreign-profile.json"
    profile_path.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(EngineRuntimeUnavailableError, match="does not belong"):
        evidence_adapter.finalize(pipeline)

    assert profile_path.exists() is True


@pytest.mark.parametrize("profile_payload", [None, "not-json", "[null]", "[]"])
def test_ort_profile_finalize_is_not_trusted_when_missing_unreadable_or_zero(
    tmp_path: Path,
    profile_payload: str | None,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    if profile_payload is not None:
        profile_path.write_text(profile_payload, encoding="utf-8")

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    if profile_payload == "[]":
        assert evidence_adapter.finalize(pipeline) == OcrExecutionEvidence(
            dml_node_count=0,
            cpu_node_count=0,
        )
    else:
        with pytest.raises(EngineRuntimeUnavailableError, match="DML execution evidence"):
            evidence_adapter.finalize(pipeline)
    assert not profile_path.exists()


def test_ort_profile_finalize_attempts_every_session_after_an_earlier_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_prefix = tmp_path / "ocr-profile"
    malformed_profile = tmp_path / "ocr-profile_2.json"
    delete_failure_profile = tmp_path / "ocr-profile_3.json"
    malformed_profile.write_text("not-json", encoding="utf-8")
    delete_failure_profile.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )
    end_calls: list[str] = []

    class Session:
        def __init__(self, name: str, profile: Path | None = None) -> None:
            self.name = name
            self.profile = profile

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            end_calls.append(self.name)
            if self.name == "session-1":
                raise RuntimeError("end failed")
            assert self.profile is not None
            return str(self.profile)

    session_1 = Session("session-1")
    session_2 = Session("session-2", malformed_profile)
    session_3 = Session("session-3", delete_failure_profile)
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=session_1)),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=session_2)),
            textline_orientation_model=SimpleNamespace(runner=SimpleNamespace(session=session_3)),
        )
    )

    original_unlink = Path.unlink

    def unlink(path: Path, *args: object, **kwargs: object) -> None:
        if path == delete_failure_profile:
            raise OSError("delete failed")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(profile_prefix)
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert end_calls == ["session-1", "session-2", "session-3"]
    assert malformed_profile.exists() is False
    assert delete_failure_profile.exists() is True
    assert {failure.code for failure in raised.value.failures} >= {
        "profile_end_failed",
        "profile_invalid",
        "profile_delete_failed",
    }
    assert raised.value.profile_paths_absent is False
    assert str(tmp_path) not in str(raised.value)


def test_ort_profile_finalize_aggregates_all_session_node_counts(
    tmp_path: Path,
) -> None:
    profile_paths = [
        tmp_path / "ocr-profile_1.json",
        tmp_path / "ocr-profile_2.json",
        tmp_path / "ocr-profile_3.json",
    ]
    profile_paths[0].write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}},'
        '{"cat":"Node","args":{"provider":"CPUExecutionProvider"}}]',
        encoding="utf-8",
    )
    profile_paths[1].write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}},'
        '{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )
    profile_paths[2].write_text(
        '[{"cat":"Node","args":{"provider":"CPUExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def __init__(self, profile_path: Path) -> None:
            self.profile_path = profile_path

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(self.profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(profile_paths[0]))
            ),
            text_rec_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(profile_paths[1]))
            ),
            textline_orientation_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(profile_paths[2]))
            ),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(dml_node_count=3, cpu_node_count=2)
    assert all(not path.exists() for path in profile_paths)


def test_ort_profile_finalize_rejects_duplicate_profile_paths_but_cleans_once(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_duplicate.json"
    profile_path.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert any(failure.code == "profile_path_duplicate" for failure in raised.value.failures)
    assert raised.value.cleanup_verified is True
    assert profile_path.exists() is False
    assert str(tmp_path) not in str(raised.value)


def test_ort_profile_finalize_disambiguates_same_second_timestamp_profiles(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_2026-08-26_10-32-51.json"
    profile_payload = '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]'

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            # Sessions that share one prefix can return the same
            # second-resolution path.  Here each call writes a whole file.
            profile_path.write_text(profile_payload, encoding="utf-8")
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(dml_node_count=2, cpu_node_count=0)
    assert profile_path.exists() is False
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


def test_ort_profile_finalize_rejects_timestamp_duplicate_without_new_profile(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_2026-08-26_10-32-51.json"
    profile_path.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert any(failure.code == "profile_path_duplicate" for failure in raised.value.failures)
    assert raised.value.cleanup_verified is True
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


def test_ort_profile_finalize_copies_locked_timestamp_profiles_and_cleans_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_path = tmp_path / "ocr-profile_2026-08-26_10-32-51.json"
    payloads = (
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        '[{"cat":"Node","args":{"provider":"CPUExecutionProvider"}}]',
    )

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            profile_path.write_text(payloads[self.index], encoding="utf-8")
            return str(profile_path)

    def rename(_source: Path, _destination: Path) -> None:
        raise OSError("profile handle is still open")

    monkeypatch.setattr(Path, "rename", rename)
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session(0))),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=Session(1))),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(dml_node_count=1, cpu_node_count=1)
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


def test_ort_profile_finalize_missing_profile_is_failure_but_enoent_cleanup_is_proven(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_missing.json"

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert any(failure.code == "profile_missing" for failure in raised.value.failures)
    assert raised.value.cleanup_verified is True
    assert profile_path.exists() is False


def test_ort_profile_finalize_delete_failure_can_retry_idempotently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_path = tmp_path / "ocr-profile_retry.json"
    end_calls = 0

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            nonlocal end_calls
            end_calls += 1
            profile_path.write_text(
                '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
                encoding="utf-8",
            )
            return str(profile_path)

    original_unlink = Path.unlink
    unlink_calls = 0

    def unlink(path: Path, *args: object, **kwargs: object) -> None:
        nonlocal unlink_calls
        if path == profile_path and unlink_calls == 0:
            unlink_calls += 1
            raise OSError("transient delete failure")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as first:
        evidence_adapter.finalize(pipeline)
    assert any(failure.code == "profile_delete_failed" for failure in first.value.failures)
    assert first.value.cleanup_verified is False
    assert profile_path.exists() is True

    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(dml_node_count=1, cpu_node_count=0)
    assert end_calls == 2
    assert profile_path.exists() is False


def test_ort_graph_assignment_evidence_counts_assigned_provider_nodes(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text("[]", encoding="utf-8")

    class Assignment:
        def __init__(self, provider: str, node_count: int) -> None:
            self.ep_name = provider
            self._node_count = node_count

        def get_nodes(self) -> list[object]:
            return [object() for _ in range(self._node_count)]

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def get_provider_graph_assignment_info(self) -> list[Assignment]:
            return [
                Assignment("DmlExecutionProvider", 2),
                Assignment("CPUExecutionProvider", 5),
            ]

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(
        dml_node_count=2,
        cpu_node_count=5,
        source="ort-graph-assignment",
    )
    assert profile_path.exists() is False


def test_ort_graph_assignment_empty_fails_for_retained_gpu_plan(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text("[]", encoding="utf-8")
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[object]:
            return []

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline, expected_device_id=plan.dml_device_id)

    with pytest.raises(EngineRuntimeUnavailableError, match="zero assigned DML nodes"):
        evidence_adapter.finalize(pipeline)


def test_ort_graph_assignment_cpu_only_fails_for_retained_gpu_plan(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text("[]", encoding="utf-8")
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)

    class Assignment:
        ep_name = "CPUExecutionProvider"

        def get_nodes(self) -> list[object]:
            return [object(), object()]

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[Assignment]:
            return [Assignment()]

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline, expected_device_id=plan.dml_device_id)

    with pytest.raises(EngineRuntimeUnavailableError, match="zero assigned DML nodes"):
        evidence_adapter.finalize(pipeline)


def test_ort_graph_assignment_requires_dml_nodes_in_every_retained_gpu_session(
    tmp_path: Path,
) -> None:
    profile_paths = [tmp_path / "ocr-profile_1.json", tmp_path / "ocr-profile_2.json"]
    for profile_path in profile_paths:
        profile_path.write_text("[]", encoding="utf-8")
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)

    class Assignment:
        def __init__(self, provider: str) -> None:
            self.ep_name = provider

        def get_nodes(self) -> list[object]:
            return [object()]

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[Assignment]:
            return [] if self.index == 1 else [Assignment("DmlExecutionProvider")]

        def end_profiling(self) -> str:
            return str(profile_paths[self.index])

    sessions = (Session(0), Session(1))
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[0])),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=sessions[1])),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline, expected_device_id=plan.dml_device_id)

    with pytest.raises(EngineRuntimeUnavailableError, match="zero assigned DML nodes"):
        evidence_adapter.finalize(pipeline)


@pytest.mark.parametrize(
    "profile_payloads, message",
    [
        ((None,), "profile_missing"),
        (
            (
                '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
                "[]",
            ),
            "not associated",
        ),
    ],
    ids=["missing-session-profile", "zero-dml-session-profile"],
)
def test_ort_profile_fallback_requires_dml_in_every_retained_gpu_session(
    tmp_path: Path,
    profile_payloads: tuple[str | None, ...],
    message: str,
) -> None:
    profile_paths = [
        tmp_path / f"ocr-profile_{index + 1}.json" for index in range(len(profile_payloads))
    ]
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[object]:
            raise RuntimeError(
                "Session configuration entry "
                "'session.record_ep_graph_assignment_info' must be set to \"1\""
            )

        def end_profiling(self) -> str:
            payload = profile_payloads[self.index]
            if payload is not None:
                profile_paths[self.index].write_text(payload, encoding="utf-8")
            return str(profile_paths[self.index])

    sessions = tuple(Session(index) for index in range(len(profile_paths)))
    models = {
        "text_det_model": SimpleNamespace(runner=SimpleNamespace(session=sessions[0])),
    }
    if len(sessions) == 2:
        models["text_rec_model"] = SimpleNamespace(runner=SimpleNamespace(session=sessions[1]))
    pipeline = SimpleNamespace(paddlex_pipeline=SimpleNamespace(**models))
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline, expected_device_id=plan.dml_device_id)

    with pytest.raises(EngineRuntimeUnavailableError, match=message):
        evidence_adapter.finalize(pipeline)

    assert all(not path.exists() for path in profile_paths)


@pytest.mark.parametrize(
    "unknown_provider",
    [
        "CUDAExecutionProvider",
        "DmlExecutionProvider:spoof",
        "cpuexecutionprovider",
        "",
        None,
    ],
)
def test_ort_graph_assignment_rejects_unknown_provider_and_cleans_profiles(
    tmp_path: Path,
    unknown_provider: object,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text("[]", encoding="utf-8")

    class Assignment:
        def __init__(self, provider: object) -> None:
            self.ep_name = provider

        def get_nodes(self) -> list[object]:
            return [object()]

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[Assignment]:
            return [Assignment("DmlExecutionProvider"), Assignment(unknown_provider)]

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert any(failure.code == "graph_unknown_provider" for failure in raised.value.failures)
    assert raised.value.cleanup_verified is True
    assert profile_path.exists() is False


@pytest.mark.parametrize(
    "unknown_provider",
    [
        "CUDAExecutionProvider",
        "DmlExecutionProvider:spoof",
        "cpuexecutionprovider",
        "",
        None,
    ],
)
def test_ort_profile_rejects_same_unknown_provider_policy(
    tmp_path: Path,
    unknown_provider: object,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text(
        json.dumps([{"cat": "Node", "args": {"provider": unknown_provider}}]),
        encoding="utf-8",
    )

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    with pytest.raises(EngineRuntimeUnavailableError, match="unknown_provider"):
        evidence_adapter.finalize(pipeline)

    assert profile_path.exists() is False


def test_ort_graph_api_without_recording_config_uses_profile_evidence(
    tmp_path: Path,
) -> None:
    profile_path = tmp_path / "ocr-profile_1.json"
    profile_path.write_text(
        '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}}]',
        encoding="utf-8",
    )

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            pass

        def get_provider_graph_assignment_info(self) -> list[object]:
            raise RuntimeError(
                "Session configuration entry "
                "'session.record_ep_graph_assignment_info' must be set to \"1\""
            )

        def end_profiling(self) -> str:
            return str(profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )

    evidence_adapter.prepare(pipeline)
    evidence = evidence_adapter.finalize(pipeline)

    assert evidence == OcrExecutionEvidence(dml_node_count=1, cpu_node_count=0)
    assert evidence.source == "ort-profile"
    assert profile_path.exists() is False


def test_ort_profile_copy_fallback_reads_the_copy_and_deletes_the_open_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Windows can keep ORT's handle on the profile after end_profiling returns,
    # so the rename fails; the copy carries the evidence and the source is deleted.
    profile_path = tmp_path / "ocr-profile_2026-08-26_10-32-51.json"
    copied_path = tmp_path / "ocr-profile_session-1.json"
    rename_sources: list[Path] = []
    copies: list[tuple[Path, Path]] = []
    original_copyfile = shutil.copyfile

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def get_provider_options(self) -> dict[str, dict[str, int]]:
            return {"DmlExecutionProvider": {"device_id": 1}}

        def disable_fallback(self) -> None:
            pass

        def end_profiling(self) -> str:
            profile_path.write_text(
                '[{"cat":"Node","args":{"provider":"DmlExecutionProvider"}},'
                '{"cat":"Node","args":{"provider":"CPUExecutionProvider"}}]',
                encoding="utf-8",
            )
            return str(profile_path)

    def rename(source: Path, _destination: Path) -> None:
        rename_sources.append(source)
        raise OSError("profile handle is still open")

    def copyfile(source: object, destination: object, *args: object, **kwargs: object) -> object:
        copies.append((Path(str(source)), Path(str(destination))))
        return original_copyfile(source, destination, *args, **kwargs)

    ticks = iter(range(0, 1000, 2))
    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(shutil, "copyfile", copyfile)
    # Each clock reading is two seconds later, so the rename deadline passes at once.
    monkeypatch.setattr(
        profile_files,
        "time",
        SimpleNamespace(monotonic=lambda: float(next(ticks)), sleep=lambda _seconds: None),
    )
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline, expected_device_id=1)

    evidence = evidence_adapter.finalize(pipeline)

    assert rename_sources
    assert set(rename_sources) == {profile_path}
    assert copies == [(profile_path, copied_path)]
    assert (evidence.dml_node_count, evidence.cpu_node_count) == (1, 1)
    assert [
        (
            proof.session_index,
            proof.dml_device_id,
            proof.dml_node_count,
            proof.cpu_node_count,
            proof.evidence_source,
        )
        for proof in evidence.session_device_proofs
    ] == [(0, 1, 1, 1, "ort-profile")]
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


def test_ort_profile_abort_deletes_owned_profiles_without_reading_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Inference did not complete, so abort accepts no evidence: it must not read
    # a profile at all. Both files hold text that would fail any parse.
    ended_path = tmp_path / "ocr-profile_1.json"
    stale_path = tmp_path / "ocr-profile_stale.json"
    stale_path.write_text("{not a profile", encoding="utf-8")
    read_paths: list[Path] = []
    original_read_text = Path.read_text

    class Session:
        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def end_profiling(self) -> str:
            ended_path.write_text("{not a profile", encoding="utf-8")
            return str(ended_path)

    def read_text(path: Path, *args: object, **kwargs: object) -> str:
        if path.parent == tmp_path:
            read_paths.append(path)
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session())),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    evidence_adapter.abort(pipeline)

    assert read_paths == []
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


def test_ort_graph_unknown_provider_lists_cleanup_failures_after_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_path = tmp_path / "ocr-profile_1.json"
    undeletable_path = tmp_path / "ocr-profile_2.json"
    undeletable_path.write_text("[]", encoding="utf-8")
    original_unlink = Path.unlink

    class Assignment:
        ep_name = "CUDAExecutionProvider"

        def get_nodes(self) -> list[object]:
            return [object()]

    class Session:
        def __init__(self, profile_path: Path) -> None:
            self.profile_path = profile_path

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> list[Assignment]:
            return [Assignment()]

        def end_profiling(self) -> str:
            return str(self.profile_path)

    def unlink(path: Path, *args: object, **kwargs: object) -> None:
        if path == undeletable_path:
            raise OSError("profile is locked")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=Session(missing_path))),
            text_rec_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(undeletable_path))
            ),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert [(failure.code, failure.session_index) for failure in raised.value.failures] == [
        ("graph_unknown_provider", None),
        ("profile_missing", 0),
        ("profile_delete_failed", None),
        ("profile_residue", None),
    ]
    assert raised.value.cleanup_verified is False
    assert isinstance(raised.value.__cause__, EngineRuntimeUnavailableError)


def test_ort_graph_unknown_provider_before_a_later_session_failure_still_leads(
    tmp_path: Path,
) -> None:
    # Session 1 fails after session 0 showed an unknown provider; the cleanup
    # failure is still reported after graph_unknown_provider.
    missing_path = tmp_path / "ocr-profile_1.json"
    valid_path = tmp_path / "ocr-profile_2.json"
    valid_path.write_text("[]", encoding="utf-8")

    class Assignment:
        ep_name = "CUDAExecutionProvider"

        def get_nodes(self) -> list[object]:
            return [object()]

    class Session:
        def __init__(self, profile_path: Path, assignments: object) -> None:
            self.profile_path = profile_path
            self.assignments = assignments

        def get_providers(self) -> list[str]:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def disable_fallback(self) -> None:
            return None

        def get_provider_graph_assignment_info(self) -> object:
            return self.assignments

        def end_profiling(self) -> str:
            return str(self.profile_path)

    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(
            text_det_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(missing_path, [Assignment()]))
            ),
            text_rec_model=SimpleNamespace(
                runner=SimpleNamespace(session=Session(valid_path, "not a list"))
            ),
        )
    )
    evidence_adapter = execution_evidence.PaddleOcrExecutionEvidenceAdapter(
        tmp_path / "ocr-profile"
    )
    evidence_adapter.prepare(pipeline)

    with pytest.raises(execution_evidence.OcrExecutionEvidenceError) as raised:
        evidence_adapter.finalize(pipeline)

    assert [(failure.code, failure.session_index) for failure in raised.value.failures] == [
        ("graph_unknown_provider", None),
        ("profile_missing", 0),
    ]
    assert raised.value.cleanup_verified is True
    assert "unknown provider" in str(raised.value.__cause__)
    assert not tuple(tmp_path.glob("ocr-profile_*.json"))


class _StaticOcrEvidenceAdapter:
    def __init__(self, evidence: OcrExecutionEvidence) -> None:
        self.evidence = evidence
        self.prepare_calls = 0
        self.inspect_calls = 0
        self.finalize_calls = 0

    def prepare(self, _pipeline: object, expected_device_id: int | None = None) -> None:
        del expected_device_id
        self.prepare_calls += 1
        return None

    def inspect(self, _pipeline: object) -> OcrExecutionEvidence:
        self.inspect_calls += 1
        return self.evidence

    def finalize(self, _pipeline: object) -> OcrExecutionEvidence:
        self.finalize_calls += 1
        return self.evidence


def _warm_ocr_adapters(tmp_path: Path, events=None):
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)
    built: list[object] = []
    adapter_map = [(plan.adapter_map_sha256, plan.identity.luid, True)]
    map_checks: list[object] = []

    class Result:
        json = {"res": {"rec_texts": ["Warm"], "rec_scores": [0.9], "rec_boxes": [[0, 0, 9, 9]]}}

    class Pipeline:
        def close(self) -> None:
            if events is not None:
                events.append("close")

        def predict(self, _source: str) -> list[Result]:
            return [Result()]

    def factory(**_kwargs: object) -> Pipeline:
        if events is not None:
            events.append("construct")
        built.append(Pipeline())
        return built[-1]

    def resolver() -> tuple[str, str, bool]:
        map_checks.append(adapter_map[0])
        return adapter_map[0]  # type: ignore[return-value]

    def make(reusable=None, evidence=None, **options):  # type: ignore[no-untyped-def]
        return OnnxOcrAdapter(
            model_dir,
            execution_plan=plan,
            adapter_map_resolver=resolver,
            pipeline_factory=factory,
            provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
            provider_evidence_adapter=evidence
            or _StaticOcrEvidenceAdapter(OcrExecutionEvidence(dml_node_count=2, cpu_node_count=1)),
            reusable_session=reusable,
            **options,
        )

    return make, built, adapter_map, map_checks


def test_a_warm_ocr_worker_reuses_the_evidenced_pipeline_and_still_checks_the_adapter(
    tmp_path: Path,
) -> None:
    make, built, adapter_map, map_checks = _warm_ocr_adapters(tmp_path)
    first = make()
    assert first.extract_png(b"page").text == "Warm"
    reusable = first.reusable_session()
    assert reusable is not None and reusable.evidence is not None

    evidence = _StaticOcrEvidenceAdapter(OcrExecutionEvidence(dml_node_count=2, cpu_node_count=1))
    checks = len(map_checks)
    second = make(reusable, evidence)
    result = second.extract_png(b"page")

    assert (result.text, result.device) == ("Warm", "directml")
    assert len(built) == 1
    assert (evidence.prepare_calls, evidence.finalize_calls) == (0, 0)
    assert len(map_checks) == checks + 1
    assert second.provenance().device == "directml"
    assert first.detector_input_limit == second.detector_input_limit == 2048

    adapter_map[0] = ("0" * 64, adapter_map[0][1], True)
    with pytest.raises(EngineRuntimeUnavailableError, match="identity drifted"):
        make(second.reusable_session()).extract_png(b"page")
    assert len(built) == 1


@pytest.mark.parametrize("failure", [None, "factory", "prepare"])
def test_worker_releases_incompatible_pipeline_before_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    from threading import Event
    from weakref import ref

    from capture_runtime.worker_contracts import WorkerRequest
    from capture_runtime.workers import ocr_main

    events: list[str] = []
    make, built, _, _ = _warm_ocr_adapters(tmp_path, events)
    source = tmp_path / "source.png"
    Image.new("RGB", (10, 10), "white").save(source)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)
    payload = {
        "requirementId": "text-recognition",
        "artifactVersion": "test",
        "modelPath": str(tmp_path / "ocr"),
        "sourcePath": str(source),
        "mediaType": "image/png",
        "runtimeVersion": RUNTIME_VERSION,
        "options": {
            "computePlan": plan.to_dict(),
            "maxImagePixels": 100,
            "pageManifest": [
                {
                    "page": 1,
                    "raster": {"width": 10, "height": 10, "scale": 1, "coordinateSystem": "pixel"},
                }
            ],
        },
    }

    def adapter(_model, **kwargs):
        instance = make(vertical_reader_dir=kwargs["vertical_reader_dir"])
        if kwargs["vertical_reader_dir"] is not None:
            factory = instance._pipeline_factory

            def replacement(**options):
                assert previous() is None
                if failure == "factory":
                    events.append("failed")
                    raise RuntimeError("construction failed")
                return factory(**options)

            instance._pipeline_factory = replacement
            if failure == "prepare":
                instance._provider_evidence_adapter.prepare = fail_prepare
                instance._provider_evidence_adapter.abort = abort
        return instance

    def fail_prepare(*_args, **_kwargs):
        raise RuntimeError("preparation failed")

    def abort(_pipeline=None):
        # Profile cleanup runs while the rejected pipeline is still open.
        events.append("abort")

    monkeypatch.setattr(ocr_main, "_reusable_session", None)
    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", adapter)

    def run():
        return ocr_main.handle(
            WorkerRequest(request_id="warm", operation="run", payload=payload), Event()
        )

    assert run() == run()
    assert events == ["construct"]
    previous = ref(built.pop())
    payload["verticalReaderPath"] = str(tmp_path)
    if failure is None:
        run()
        assert events == ["construct", "close", "construct"]
        assert ocr_main._reusable_session is not None
    else:
        with pytest.raises(EngineRuntimeUnavailableError, match="failed"):
            run()
        assert ocr_main._reusable_session is None
        expected = ["failed"] if failure == "factory" else ["construct", "abort", "close"]
        assert events == ["construct", "close", *expected]


def test_adopting_a_session_releases_what_the_adapter_held(tmp_path: Path) -> None:
    events: list[str] = []
    make, _built, _, _ = _warm_ocr_adapters(tmp_path, events)
    first = make()
    first.extract_png(b"page")
    session = first.reusable_session()
    assert session is not None
    second = make()
    second.extract_png(b"page")

    second.adopt_session(session)

    assert events == ["construct", "construct", "close"]
    proof_run = make(runtime_sha256="c" * 64, source_sha256="d" * 64)
    # A rejected session whose pipeline offers no close() is dropped without error.
    proof_run.adopt_session(replace(session, pipeline=object()))
    assert proof_run.reusable_session() is None


def test_worker_closes_a_pipeline_it_does_not_retain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    from capture_runtime.worker_contracts import WorkerRequest
    from capture_runtime.workers import ocr_main

    events: list[str] = []
    make, _built, _, _ = _warm_ocr_adapters(tmp_path, events)
    source = tmp_path / "source.png"
    Image.new("RGB", (10, 10), "white").save(source)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)
    payload = {
        "requirementId": "text-recognition",
        "artifactVersion": "test",
        "modelPath": str(tmp_path / "ocr"),
        "sourcePath": str(source),
        "mediaType": "image/png",
        "runtimeVersion": RUNTIME_VERSION,
        "options": {
            "computePlan": plan.to_dict(),
            "maxImagePixels": 100,
            "pageManifest": [
                {
                    "page": 1,
                    "raster": {"width": 10, "height": 10, "scale": 1, "coordinateSystem": "pixel"},
                }
            ],
        },
    }

    def adapter(_model, **kwargs):
        instance = make(vertical_reader_dir=kwargs["vertical_reader_dir"])
        # Like a proof run or a run whose evidence stays pending: nothing to hand on.
        instance.reusable_session = lambda: None
        return instance

    monkeypatch.setattr(ocr_main, "_reusable_session", None)
    monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", adapter)

    for _ in range(2):
        ocr_main.handle(WorkerRequest(request_id="once", operation="run", payload=payload), Event())

    assert events == ["construct", "close", "construct", "close"]
    assert ocr_main._reusable_session is None


def test_an_ocr_run_with_an_execution_proof_never_reuses_a_pipeline(tmp_path: Path) -> None:
    events: list[str] = []
    make, built, _adapter_map, _map_checks = _warm_ocr_adapters(tmp_path, events)
    first = make()
    first.extract_png(b"page")
    proof_run = make(first.reusable_session(), runtime_sha256="c" * 64, source_sha256="d" * 64)

    assert events == ["construct", "close"]
    assert proof_run._pipeline_session.adopted is None
    assert proof_run.reusable_session() is None
    assert len(built) == 1


class _OrderedOcrEvidenceAdapter(_StaticOcrEvidenceAdapter):
    """Evidence that logs its cleanup beside the pipeline's construction and close."""

    def __init__(
        self,
        events: list[str],
        *,
        failing_prepares: int = 0,
        failing_finalizes: int = 0,
        failing_aborts: int = 0,
    ) -> None:
        super().__init__(OcrExecutionEvidence(dml_node_count=2, cpu_node_count=1))
        self.events = events
        self.failing_prepares = failing_prepares
        self.failing_finalizes = failing_finalizes
        self.failing_aborts = failing_aborts

    def prepare(self, pipeline: object, expected_device_id: int | None = None) -> None:
        super().prepare(pipeline, expected_device_id)
        if self.failing_prepares:
            self.failing_prepares -= 1
            raise RuntimeError("preparation failed")

    def finalize(self, pipeline: object) -> OcrExecutionEvidence:
        if self.failing_finalizes:
            self.failing_finalizes -= 1
            raise RuntimeError("evidence failed")
        return super().finalize(pipeline)

    def abort(self, _pipeline: object | None = None) -> None:
        if self.failing_aborts:
            self.failing_aborts -= 1
            self.events.append("abort-failed")
            raise RuntimeError("profile cleanup failed")
        self.events.append("abort")


@pytest.mark.parametrize("failure", ["prepare", "finalize"])
def test_a_failed_dml_run_ends_its_evidence_before_it_closes_the_pipeline(
    tmp_path: Path, failure: str
) -> None:
    events: list[str] = []
    make, _built, _, _ = _warm_ocr_adapters(tmp_path, events)
    evidence = _OrderedOcrEvidenceAdapter(
        events,
        failing_prepares=int(failure == "prepare"),
        failing_finalizes=int(failure == "finalize"),
    )
    adapter = make(evidence=evidence)

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        adapter.extract_png(b"page")

    # Profile cleanup reads the sessions, so it runs while the pipeline is still open.
    assert events == ["construct", "abort", "close"]
    assert adapter.reusable_session() is None


def test_a_failed_evidence_cleanup_keeps_the_pipeline_until_the_cleanup_succeeds(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    make, built, _, _ = _warm_ocr_adapters(tmp_path, events)
    evidence = _OrderedOcrEvidenceAdapter(events, failing_finalizes=1, failing_aborts=1)
    adapter = make(evidence=evidence)

    with pytest.raises(execution_evidence.OcrInferenceCleanupError):
        adapter.extract_png(b"page")

    assert events == ["construct", "abort-failed"]
    assert adapter.reusable_session() is None
    # The next page retries the cleanup first; only then is the pipeline released and rebuilt.
    assert adapter.extract_png(b"page").text == "Warm"
    assert events == ["construct", "abort-failed", "abort", "close", "construct"]
    assert len(built) == 2


def test_a_map_check_after_construction_that_fails_still_releases_the_new_pipeline(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    make, built, adapter_map, _ = _warm_ocr_adapters(tmp_path, events)

    def drift_after_construction(stage: str) -> None:
        if stage == "ocr-native-map-after":
            adapter_map[0] = ("0" * 64, adapter_map[0][1], True)

    adapter = make(
        evidence=_OrderedOcrEvidenceAdapter(events), stage_reporter=drift_after_construction
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        adapter.extract_png(b"page")

    assert events == ["construct", "abort", "close"]
    assert len(built) == 1
    assert adapter.reusable_session() is None


@pytest.mark.parametrize("check", ["not started", "failed"])
def test_closing_releases_an_adopted_pipeline_whose_map_check_never_finished(
    tmp_path: Path, check: str
) -> None:
    events: list[str] = []
    make, built, adapter_map, _ = _warm_ocr_adapters(tmp_path, events)
    first = make()
    first.extract_png(b"page")
    session = first.reusable_session()
    assert session is not None
    # A failed cleanup keeps the run's own failure path from releasing the pipeline.
    second = make(session, _OrderedOcrEvidenceAdapter(events, failing_aborts=1))
    if check == "failed":
        adapter_map[0] = ("0" * 64, adapter_map[0][1], True)
        with pytest.raises(execution_evidence.OcrInferenceCleanupError):
            second.extract_png(b"page")
    assert events == ["construct"] + (["abort-failed"] if check == "failed" else [])

    second.close()
    second.close()

    assert events[-1] == "close" and events.count("close") == 1
    assert second.reusable_session() is None
    assert len(built) == 1


def test_a_drifted_adopted_pipeline_is_released_once_its_evidence_ends(tmp_path: Path) -> None:
    events: list[str] = []
    make, built, adapter_map, _ = _warm_ocr_adapters(tmp_path, events)
    first = make()
    first.extract_png(b"page")
    second = make(first.reusable_session(), _OrderedOcrEvidenceAdapter(events))
    adapter_map[0] = ("0" * 64, adapter_map[0][1], True)

    with pytest.raises(EngineRuntimeUnavailableError, match="CPU-only pipeline retry is disabled"):
        second.extract_png(b"page")

    assert events == ["construct", "abort", "close"]
    second.close()
    assert events.count("close") == 1
    assert second.reusable_session() is None
    assert len(built) == 1


class _ProfiledOrtSession:
    """As ONNX Runtime: profiling ends once, and ending it again returns no file name."""

    def __init__(self, prefix: str | None, model: str, provider: str) -> None:
        self._profile = None if prefix is None else Path(f"{prefix}_{model}_1.json")
        self._provider = provider
        self.node_provider = "DmlExecutionProvider"
        self.ended = 0
        if self._profile is not None:
            self._profile.touch()

    def get_providers(self) -> list[str]:
        return [self._provider, "CPUExecutionProvider"]

    def disable_fallback(self) -> None:
        return None

    def end_profiling(self) -> str:
        self.ended += 1
        if self._profile is None or self.ended > 1:
            return ""
        self._profile.write_text(
            json.dumps([{"cat": "Node", "args": {"provider": self.node_provider}}]),
            encoding="utf-8",
        )
        return str(self._profile)


class _ProfiledPipeline:
    """Returns one page of horizontal or vertical lines, or raises, per entry of ``pages``."""

    def __init__(
        self,
        prefix: str | None,
        pages: list[str | Exception],
        recognition_provider: str = "DmlExecutionProvider",
    ) -> None:
        self.prefix = prefix
        self.sessions = (
            _ProfiledOrtSession(prefix, "det", "DmlExecutionProvider"),
            _ProfiledOrtSession(prefix, "rec", recognition_provider),
        )
        detection, recognition = self.sessions
        self.paddlex_pipeline = SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=detection)),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=recognition)),
        )
        self.pages = pages
        self.closed = 0

    def predict(self, _source: str) -> list[dict[str, object]]:
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        rectangles = [
            (360 - 40 * index, 20, 380 - 40 * index, 300)
            if page == "vertical"
            else (20, 20 + 40 * index, 380, 44 + 40 * index)
            for index in range(5)
        ]
        return [
            {
                "res": {
                    "rec_texts": [f"本文の第{index}行です。" for index in range(5)],
                    "rec_polys": [[list(point) for point in _rectangle(*r)] for r in rectangles],
                    "rec_scores": [0.9] * 5,
                }
            }
        ]

    def close(self) -> None:
        self.closed += 1

    def profiles_ended(self) -> list[int]:
        return [session.ended for session in self.sessions]

    def profile_files(self) -> list[Path]:
        assert self.prefix is not None
        prefix = Path(self.prefix)
        return list(prefix.parent.glob(f"{prefix.name}*"))


def _real_evidence_adapters(
    tmp_path: Path,
    pages: list[str | Exception],
    *,
    gpu: bool,
    load_reader: Callable[[], object],
    after_construction: Callable[[_ProfiledPipeline], None] = lambda _pipeline: None,
    recognition_provider: str = "DmlExecutionProvider",
    **options: object,
) -> tuple[Callable[..., OnnxOcrAdapter], list[_ProfiledPipeline], list[str], bytes]:
    """OCR adapters that use the real evidence adapter over a profiling pipeline double."""

    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    built: list[_ProfiledPipeline] = []
    stages: list[str] = []

    def factory(**kwargs: object) -> _ProfiledPipeline:
        engine_config = kwargs["engine_config"]
        assert isinstance(engine_config, dict)
        prefix = engine_config.get("session_options", {}).get("profile_file_prefix")
        built.append(_ProfiledPipeline(prefix, pages, recognition_provider))
        after_construction(built[-1])
        return built[-1]

    providers = (
        ["DmlExecutionProvider", "CPUExecutionProvider"] if gpu else ["CPUExecutionProvider"]
    )
    execution = _gpu_plan_kwargs() if gpu else {"execution_plan": _cpu_plan()}

    def make(reusable: object = None) -> OnnxOcrAdapter:
        return OnnxOcrAdapter(
            model_dir,
            pipeline_factory=factory,
            provider_resolver=lambda: providers,
            vertical_reader_factory=load_reader,
            stage_reporter=stages.append,
            reusable_session=reusable,
            **{**execution, **options},
        )

    image = BytesIO()
    Image.new("RGB", (400, 480), "white").save(image, format="PNG")
    return make, built, stages, image.getvalue()


def _refused_reader() -> object:
    raise VerticalReaderDeviceError("zero assigned DML nodes")


def _failing_reader() -> object:
    return _Reader(RuntimeError("session failed"))


@pytest.mark.parametrize(
    ("page", "load_reader", "message", "stage"),
    [
        (
            "vertical",
            _refused_reader,
            "CPU-only pipeline retry is disabled.*zero assigned DML nodes",
            "ocr-provider-evidence-failed-engineruntimeunavailableerror",
        ),
        ("vertical", _failing_reader, "^session failed$", None),
        (
            RuntimeError("device removed"),
            _refused_reader,
            "CPU-only pipeline retry is disabled.*device removed",
            "ocr-predict-failed-runtimeerror",
        ),
    ],
    ids=["reader-without-evidence", "reader-inference", "regular-prediction"],
)
def test_a_failure_on_an_adopted_pipeline_is_reported_and_does_not_end_its_profiles_again(
    tmp_path: Path,
    page: str | Exception,
    load_reader: Callable[[], object],
    message: str,
    stage: str | None,
) -> None:
    make, built, stages, png = _real_evidence_adapters(
        tmp_path, ["horizontal", page], gpu=True, load_reader=load_reader
    )
    first = make()
    first.extract_png(png)
    reusable = first.reusable_session()
    assert reusable is not None and reusable.vertical_reader is None

    second = make(reusable)
    with pytest.raises(RuntimeError, match=message) as raised:
        second.extract_png(png)

    assert not isinstance(raised.value, execution_evidence.OcrInferenceCleanupError)
    (pipeline,) = built
    assert pipeline.profiles_ended() == [1, 1]
    assert pipeline.profile_files() == []
    assert pipeline.closed == 1
    assert second.reusable_session() is None
    if stage is not None:
        assert stages[-1] == stage


def test_a_reader_failure_on_the_cpu_is_reported_without_ending_any_profile(
    tmp_path: Path,
) -> None:
    # A CPU pipeline does not profile, so there is no evidence to end.
    make, built, _stages, png = _real_evidence_adapters(
        tmp_path, ["vertical"], gpu=False, load_reader=_failing_reader
    )

    with pytest.raises(RuntimeError, match="^session failed$"):
        make().extract_png(png)

    assert built[0].profiles_ended() == [0, 0]
    assert built[0].closed == 1


def test_rejected_evidence_is_reported_and_does_not_end_the_profiles_again(
    tmp_path: Path,
) -> None:
    def runs_on_the_cpu(pipeline: _ProfiledPipeline) -> None:
        pipeline.sessions[1].node_provider = "CPUExecutionProvider"

    make, built, stages, png = _real_evidence_adapters(
        tmp_path,
        ["horizontal"],
        gpu=True,
        load_reader=_refused_reader,
        after_construction=runs_on_the_cpu,
    )

    with pytest.raises(EngineRuntimeUnavailableError, match="every OCR session") as raised:
        make().extract_png(png)

    assert not isinstance(raised.value, execution_evidence.OcrInferenceCleanupError)
    assert built[0].profiles_ended() == [1, 1]
    assert built[0].profile_files() == []
    assert built[0].closed == 1
    assert stages[-1] == "ocr-provider-evidence-failed-engineruntimeunavailableerror"


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("adapter-map", "adapter identity drifted"),
        ("detector-limit", "detector input limit mismatch"),
        ("second-session", "provider identity mismatch"),
    ],
)
def test_a_failure_after_construction_ends_every_profile_and_is_reported(
    tmp_path: Path, failure: str, message: str
) -> None:
    # The sessions profile from their construction, before the evidence is prepared.
    options = _gpu_plan_kwargs()
    plan = options["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan) and plan.identity is not None
    adapter_map = [(plan.adapter_map_sha256, plan.identity.luid, True)]

    def after_construction(pipeline: _ProfiledPipeline) -> None:
        if failure == "adapter-map":
            adapter_map[0] = ("0" * 64, plan.identity.luid, True)
        elif failure == "detector-limit":
            pipeline.paddlex_pipeline.text_det_max_side_limit = 1

    make, built, stages, png = _real_evidence_adapters(
        tmp_path,
        [],
        gpu=True,
        load_reader=_refused_reader,
        after_construction=after_construction,
        recognition_provider=(
            "CUDAExecutionProvider" if failure == "second-session" else "DmlExecutionProvider"
        ),
        adapter_map_resolver=lambda: adapter_map[0],
    )
    adapter = make()

    with pytest.raises(EngineRuntimeUnavailableError, match=message) as raised:
        adapter.extract_png(png)

    assert not isinstance(raised.value, execution_evidence.OcrInferenceCleanupError)
    (pipeline,) = built
    assert pipeline.profiles_ended() == [1, 1]
    assert pipeline.profile_files() == []
    assert pipeline.closed == 1
    assert adapter.reusable_session() is None
    assert stages[-1] == "ocr-pipeline-create-failed-engineruntimeunavailableerror"


def test_the_pipeline_session_holds_at_most_one_pipeline(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan)
    events: list[str] = []

    class Pipeline:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self) -> None:
            events.append(f"close {self.name}")

    def session() -> pipeline_session.OcrPipelineSession:
        return pipeline_session.OcrPipelineSession(
            pipeline_session.OcrPipelineSpec(
                model_dir=model_dir,
                profile=load_profile_spec(model_dir / "pipeline.json"),
                execution_plan=plan,
                vertical_reader_dir=None,
                profile_file_prefix=tmp_path / "profile",
            ),
            adapter_map=pipeline_session.AdapterMapSource(
                resolver=lambda: (plan.adapter_map_sha256, plan.identity.luid, True)
            ),
            report_stage=lambda _stage: None,
        )

    def create(held: pipeline_session.OcrPipelineSession, name: str) -> object:
        return held.create(lambda **_kwargs: Pipeline(name), use_dml=True, lease=None)

    created = session()
    first = create(created, "first")
    # A second construction must not replace, and so leak, the held pipeline.
    with pytest.raises(EngineRuntimeUnavailableError, match="already held"):
        create(created, "second")
    assert created.pipeline is first and events == []
    handed_on = created.hand_off(
        device="directml", warning=None, evidence=None, model_digest=None, vertical_reader=None
    )
    assert handed_on is not None

    adopting = session()
    assert adopting.adopt(handed_on, reuse_allowed=True)
    with pytest.raises(EngineRuntimeUnavailableError, match="already held"):
        create(adopting, "third")
    # Taking over moves the pipeline from the adopted slot into use; it is never in both.
    assert adopting.take_over() is handed_on
    assert (adopting.pipeline, adopting.adopted) == (first, None)
    adopting.release()
    adopting.release()
    assert events == ["close first"]
    assert adopting.pipeline is None and adopting.detector_input_limit is None


def test_an_adapter_map_has_one_source() -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        pipeline_session.AdapterMapSource(
            resolver=lambda: ("a" * 64, "00000000000000aa"),
            lease_factory=NativeOcrAdapterMapLease,
        )


def test_onnx_adapter_is_unavailable_without_dml_or_cpu(tmp_path: Path) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    stages: list[str] = []
    adapter = OnnxOcrAdapter(
        model_dir,
        pipeline_factory=lambda **_kwargs: object(),
        provider_resolver=lambda: [],
        stage_reporter=stages.append,
    )

    probe = adapter.probe()

    assert probe.ready is False
    assert "CPUExecutionProvider is required" in probe.detail
    assert stages == [
        "ocr-probe-modules-start",
        "ocr-probe-modules-ready",
        "ocr-probe-assets-ready",
        "ocr-probe-providers-0-cpu-no-dml-no",
    ]


def test_runtime_settings_defaults_to_nvidia_speech_gpu_preference() -> None:
    settings = RuntimeSettings.from_env({"CAPTURE_API_TOKEN": "a" * 32})

    assert settings.extraction.speech_prefer_gpu is True
    assert settings.extraction.speech_recognition_allow_cpu_fallback is True
    assert settings.extraction.speech_recognition_model == "auto"


@pytest.mark.parametrize("model", ["auto", "tea-asr-1.1", "tea-asr-1.1-mini"])
def test_runtime_settings_choose_a_speech_recognition_model(model: str) -> None:
    settings = RuntimeSettings.from_env(
        {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_SPEECH_RECOGNITION_MODEL": model}
    )

    assert settings.extraction.speech_recognition_model == model


@pytest.mark.parametrize("model", ["", "mini", "TEA-ASR-1.1-MINI", "primary"])
def test_runtime_settings_reject_an_unknown_speech_recognition_model(model: str) -> None:
    with pytest.raises(ValueError, match="CAPTURE_SPEECH_RECOGNITION_MODEL must be"):
        RuntimeSettings.from_env(
            {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_SPEECH_RECOGNITION_MODEL": model}
        )


def test_runtime_settings_defaults_the_speech_variant_to_auto() -> None:
    settings = RuntimeSettings.from_env({"CAPTURE_API_TOKEN": "a" * 32})

    assert settings.extraction.speech_recognition_variant == "auto"


@pytest.mark.parametrize("variant", ["auto", "cuda", "cpu"])
def test_runtime_settings_choose_a_speech_recognition_variant(variant: str) -> None:
    settings = RuntimeSettings.from_env(
        {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_SPEECH_RECOGNITION_VARIANT": variant}
    )

    assert settings.extraction.speech_recognition_variant == variant


@pytest.mark.parametrize("variant", ["", "CUDA", "gpu", "tea-asr-1.1", "auto "])
def test_runtime_settings_reject_an_unknown_speech_recognition_variant(variant: str) -> None:
    with pytest.raises(ValueError, match="CAPTURE_SPEECH_RECOGNITION_VARIANT must be"):
        RuntimeSettings.from_env(
            {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_SPEECH_RECOGNITION_VARIANT": variant}
        )


def test_runtime_settings_rejects_removed_ocr_model_directory() -> None:
    with pytest.raises(ValueError, match="CAPTURE_WINDOWSML_MODEL_DIR is no longer supported"):
        RuntimeSettings.from_env({"CAPTURE_WINDOWSML_MODEL_DIR": ""})


def test_runtime_settings_rejects_removed_ollama_profile_id() -> None:
    with pytest.raises(ValueError, match="CAPTURE_OLLAMA_PROFILE_ID is no longer supported"):
        RuntimeSettings.from_env(
            {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_OLLAMA_PROFILE_ID": "qwen3.5-4b-structure-v1"}
        )


def test_runtime_settings_rejects_retired_ocr_device_override() -> None:
    with pytest.raises(ValueError, match="CAPTURE_WINDOWSML_DEVICE_ID is retired"):
        RuntimeSettings.from_env(
            {"CAPTURE_API_TOKEN": "a" * 32, "CAPTURE_WINDOWSML_DEVICE_ID": "0"}
        )


@pytest.mark.parametrize(
    ("old_name", "new_name"),
    [
        ("CAPTURE_WHISPER_PREFER_GPU", "CAPTURE_SPEECH_PREFER_GPU"),
        ("CAPTURE_WHISPER_ALLOW_CPU_FALLBACK", "CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK"),
    ],
)
def test_runtime_settings_reject_retired_speech_variables(old_name: str, new_name: str) -> None:
    with pytest.raises(ValueError, match=f"{old_name} is retired; use {new_name}"):
        RuntimeSettings.from_env(
            {"CAPTURE_API_TOKEN": "a" * 32, old_name: "false", new_name: "true"}
        )


def test_runtime_settings_allows_explicit_speech_gpu_opt_in() -> None:
    settings = RuntimeSettings.from_env(
        {
            "CAPTURE_API_TOKEN": "a" * 32,
            "CAPTURE_SPEECH_PREFER_GPU": "true",
        }
    )

    assert settings.extraction.speech_prefer_gpu is True


def test_runtime_settings_can_disable_speech_cpu_fallback() -> None:
    settings = RuntimeSettings.from_env(
        {
            "CAPTURE_API_TOKEN": "a" * 32,
            "CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK": "false",
        }
    )

    assert settings.extraction.speech_recognition_allow_cpu_fallback is False


class FakeOcrAdapter:
    def __init__(self, text: str = "OCR text") -> None:
        self.text = text
        self.images: list[bytes] = []

    def probe(self) -> EngineProbe:
        return EngineProbe(True, True, True, "ready")

    def extract_png(self, image_png: bytes) -> OcrTextResult:
        self.images.append(image_png)
        return OcrTextResult(
            text=self.text,
            device="directml",
            model="pp-ocrv6-medium",
            digest=f"sha256:{'1' * 64}",
            raster_width=1,
            raster_height=1,
        )


class FakeSpeechRecognitionAdapter:
    def __init__(self) -> None:
        self.paths: list[Path] = []

    def probe(self) -> EngineProbe:
        return EngineProbe(True, True, True, "ready")

    def transcribe(self, source_path: Path, *, should_cancel, language=None, expected_terms=None):
        assert not should_cancel()
        assert source_path.is_file()
        self.paths.append(source_path)
        return SpeechRecognitionResult(
            segments=(SpeechTranscriptSegment(0, 900, "Audio words"),),
            duration_ms=900,
            device="cpu",
            model="tea-asr-1.1-mini",
            digest=f"sha256:{'2' * 64}",
        )


def _source(content: bytes, name: str, media_type: str) -> CaptureSource:
    return CaptureSource(
        sha256=hashlib.sha256(content).hexdigest(),
        file_name=name,
        media_type=media_type,
        bytes=len(content),
    )


@pytest.fixture(autouse=True)
def _isolate_system_temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adapters place ORT profiles in the system temp dir; tests that make
    profile deletion fail must not leave them there."""

    system_temp = tmp_path / "system-temp"
    system_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(system_temp))


@pytest.fixture(autouse=True)
def _stub_legacy_pdf_manifest_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep existing marker-only PDF adapter tests focused on their seam."""

    original = getattr(StandaloneRuntimeCaptureExtractor, "_pdf_page_raster_dimensions", None)

    def dimensions(
        extractor: StandaloneRuntimeCaptureExtractor,
        content: bytes,
        cancel_event: asyncio.Event,
        page_numbers: tuple[int, ...],
    ) -> tuple[tuple[int, int], ...]:
        if content.startswith(b"%PDF-1.7") and b"1 0 obj" not in content:
            extractor._checkpoint(cancel_event)
            return tuple((60, 40) for _ in page_numbers)
        if original is None:
            raise AssertionError("PDF metadata dimension seam is not implemented")
        return original(extractor, content, cancel_event, page_numbers)

    monkeypatch.setattr(
        StandaloneRuntimeCaptureExtractor,
        "_pdf_page_raster_dimensions",
        dimensions,
        raising=False,
    )


def _geometry_pdf(*, rotation: int, crop: tuple[float, float, float, float]) -> bytes:
    width, height = 123.4, 56.7
    left, bottom, right, top = crop
    cropbox = (left, bottom, width - right, height - top)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/CropBox [{cropbox[0]} {cropbox[1]} {cropbox[2]} {cropbox[3]}] "
            f"/Rotate {rotation} /Resources << >> /Contents 4 0 R >>"
        ).encode(),
        b"<< /Length 0 >>\nstream\nendstream",
    ]
    content = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, value in enumerate(objects, 1):
        offsets.append(len(content))
        content.extend(f"{index} 0 obj\n".encode())
        content.extend(value)
        content.extend(b"\nendobj\n")
    xref_offset = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    return bytes(content)


def _sized_pages_pdf(widths: list[int]) -> bytes:
    """A real PDF whose page k is ``widths[k - 1]`` points wide, to tell pages apart."""

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    try:
        for width in widths:
            document.new_page(width, 50).close()
        output = BytesIO()
        document.save(output)
        return output.getvalue()
    finally:
        document.close()


class _RasterWidthOcrAdapter(FakeOcrAdapter):
    """Reads back the width of the page it was given, so the test sees which page it was."""

    def extract_png(self, image_png: bytes) -> OcrTextResult:
        self.images.append(image_png)
        with Image.open(BytesIO(image_png)) as image:
            width = image.width
        return OcrTextResult(
            text=f"raster {width}",
            device="directml",
            model="pp-ocrv6-medium",
            digest=f"sha256:{'1' * 64}",
            raster_width=1,
            raster_height=1,
        )


def test_pdf_ocr_renders_only_selected_source_pages_and_keeps_their_numbers(
    tmp_path: Path,
) -> None:
    # Seven pages, page k is 100 + 10k points wide; the limit of 3 bounds the
    # selected pages, not the source.
    content = _sized_pages_pdf([100 + 10 * page for page in range(1, 8)])
    adapter = _RasterWidthOcrAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), max_pdf_pages=3, ocr_render_scale=1),
        ocr_adapter=adapter,
    )

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "source.pdf", "application/pdf"),
            asyncio.Event(),
            pdf_page_numbers=(2, 5, 7),
        )
    )

    projection = extraction.ocr_projection
    assert projection is not None
    assert [page.page for page in projection.pages] == [2, 5, 7]
    assert [page.text for page in projection.pages] == ["raster 120", "raster 150", "raster 170"]
    assert [page.raster.width for page in projection.pages] == [120, 150, 170]
    assert [segment.locator.page for segment in extraction.raw.segments] == [2, 5, 7]
    assert extraction.raw.ocr_page_scope is not None
    assert extraction.raw.ocr_page_scope.model_dump(by_alias=True) == {
        "sourcePageCount": 7,
        "requestedPageNumbers": [2, 5, 7],
        "processedPageNumbers": [2, 5, 7],
    }
    assert len(adapter.images) == 3


@pytest.mark.parametrize(
    ("page_numbers", "message"),
    [
        ((2, 8), "includes page 8, but the PDF has 7 pages"),
        ((1, 2, 3, 4), "has 4 pages; limit is 3"),
        ((5, 2), "ascending order without duplicates"),
    ],
)
def test_pdf_ocr_rejects_a_selection_the_source_cannot_satisfy_before_rendering(
    tmp_path: Path, page_numbers: tuple[int, ...], message: str
) -> None:
    content = _sized_pages_pdf([100 + 10 * page for page in range(1, 8)])
    adapter = _RasterWidthOcrAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), max_pdf_pages=3, ocr_render_scale=1),
        ocr_adapter=adapter,
    )

    with pytest.raises(PdfPageSelectionError, match=message):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "source.pdf", "application/pdf"),
                asyncio.Event(),
                pdf_page_numbers=page_numbers,
            )
        )

    assert adapter.images == []


def test_pdf_ocr_without_a_selection_still_limits_the_source_pages(tmp_path: Path) -> None:
    content = _sized_pages_pdf([100 + 10 * page for page in range(1, 8)])
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), max_pdf_pages=3, ocr_render_scale=1),
        ocr_adapter=_RasterWidthOcrAdapter(),
    )

    with pytest.raises(OcrSourcePreflightError):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "source.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )


def test_pdf_preflight_uses_metadata_without_png_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), ocr_render_scale=1.25),
        ocr_adapter=FakeOcrAdapter(),
    )
    content = _geometry_pdf(rotation=0, crop=(0, 0, 0, 0))

    def render_should_not_run(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("PDF preflight must not render PNG bytes")

    monkeypatch.setattr(extractor, "_render_pdf_page", render_should_not_run)
    manifest = extractor._ocr_pdf_page_manifest(content, asyncio.Event())

    assert len(manifest) == 1
    assert (manifest[0].raster_width, manifest[0].raster_height) == (155, 71)


@pytest.mark.parametrize(
    ("rotation", "crop"),
    [
        (0, (10, 5, 20, 7)),
        (90, (10, 5, 20, 7)),
        (180, (0, 0, 0, 0)),
        (270, (10, 5, 20, 7)),
    ],
)
def test_pdf_manifest_geometry_matches_pdfium_render(
    tmp_path: Path,
    rotation: int,
    crop: tuple[float, float, float, float],
) -> None:
    import pypdfium2 as pdfium

    scale = 1.25
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), ocr_render_scale=scale),
        ocr_adapter=FakeOcrAdapter(),
    )
    content = _geometry_pdf(rotation=rotation, crop=crop)
    manifest = extractor._ocr_pdf_page_manifest(content, asyncio.Event())

    document = pdfium.PdfDocument(content)
    try:
        page = document[0]
        try:
            width, height = page.get_size()
            assert (width, height) == (page.get_width(), page.get_height())
            bitmap = page.render(scale=scale)
            try:
                rendered_dimensions = (bitmap.width, bitmap.height)
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()

    assert (manifest[0].raster_width, manifest[0].raster_height) == rendered_dimensions


@pytest.mark.parametrize("outcome", ["success", "page-failure", "cancel"])
def test_pdf_metadata_closes_page_and_document_on_all_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    import pypdfium2 as pdfium

    events: list[str] = []
    cancel_event = asyncio.Event()

    class Page:
        def get_size(self) -> tuple[float, float]:
            events.append("page-size")
            if outcome == "page-failure":
                raise ValueError("page metadata failed")
            if outcome == "cancel":
                cancel_event.set()
            return (10.5, 20.5)

        def close(self) -> None:
            events.append("page-close")

    class Document:
        def __init__(self, _source: object) -> None:
            events.append("document-open")

        def __getitem__(self, _index: int) -> Page:
            return Page()

        def close(self) -> None:
            events.append("document-close")

    monkeypatch.setattr(pdfium, "PdfDocument", Document)
    extractor = StandaloneRuntimeCaptureExtractor(SystemClock(), _config(tmp_path))

    if outcome == "success":
        assert extractor._pdf_page_raster_dimensions(b"source", cancel_event, (1,)) == (
            (10.5, 20.5),
        )
    elif outcome == "page-failure":
        with pytest.raises(ValueError, match="page metadata failed"):
            extractor._pdf_page_raster_dimensions(b"source", cancel_event, (1,))
    else:
        with pytest.raises(InterruptedError):
            extractor._pdf_page_raster_dimensions(b"source", cancel_event, (1,))

    assert events == ["document-open", "page-size", "page-close", "document-close"]


def test_pdf_render_failure_closes_native_handles_and_releases_bitmap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pypdfium2 as pdfium

    events: list[str] = []

    class Bitmap:
        live = 0

        def __init__(self) -> None:
            self.closed = False
            type(self).live += 1

        def to_pil(self) -> None:
            raise ValueError("pixel conversion failed")

        def close(self) -> None:
            if not self.closed:
                self.closed = True
                type(self).live -= 1
                events.append("bitmap-close")

        def __del__(self) -> None:
            if not self.closed:
                type(self).live -= 1

    class Page:
        def render(self, **_kwargs: object) -> Bitmap:
            return Bitmap()

    class Document:
        def __init__(self, _source: object) -> None:
            events.append("document-open")

        def __getitem__(self, _index: int) -> Page:
            return Page()

        def close(self) -> None:
            events.append("document-close")

    monkeypatch.setattr(pdfium, "PdfDocument", Document)
    extractor = StandaloneRuntimeCaptureExtractor(SystemClock(), _config(tmp_path))

    with pytest.raises(ValueError, match="Could not render PDF page 1") as raised:
        extractor._render_pdf_page(b"source", 0)

    assert events == ["document-open", "bitmap-close", "document-close"]
    assert Bitmap.live == 0
    del raised
    gc.collect()
    assert Bitmap.live == 0


@pytest.mark.parametrize("dimensions", [(0, 100), (float("nan"), 100), (100, float("inf"))])
def test_pdf_preflight_rejects_invalid_metadata_before_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dimensions: tuple[float, float],
) -> None:
    adapter = FakeOcrAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=adapter
    )
    content = b"%PDF-1.7 invalid metadata"
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 1)
    monkeypatch.setattr(
        extractor,
        "_pdf_page_raster_dimensions",
        lambda _content, _cancel_event, _page_numbers: (dimensions,),
    )

    with pytest.raises(OcrSourcePreflightError):
        asyncio.run(
            extractor.extract(
                content, _source(content, "invalid.pdf", "application/pdf"), asyncio.Event()
            )
        )
    assert adapter.images == []


class _TrackedRaster(bytes):
    live = 0
    peak = 0

    def __new__(cls, value: bytes) -> _TrackedRaster:
        raster = super().__new__(cls, value)
        cls.live += 1
        cls.peak = max(cls.peak, cls.live)
        return raster

    def __del__(self) -> None:
        type(self).live -= 1


def _reset_tracked_raster() -> None:
    gc.collect()
    assert _TrackedRaster.live == 0
    _TrackedRaster.peak = 0


def _stub_pdf_source(
    extractor: StandaloneRuntimeCaptureExtractor,
    monkeypatch: pytest.MonkeyPatch,
    page_count: int,
) -> None:
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: page_count)
    monkeypatch.setattr(
        extractor,
        "_pdf_page_raster_dimensions",
        lambda _content, _cancel_event, page_numbers: tuple((60, 40) for _ in page_numbers),
    )


def _tracked_result(text: str) -> OcrTextResult:
    return OcrTextResult(
        text=text,
        device="directml",
        model="pp-ocrv6-medium",
        digest=f"sha256:{'1' * 64}",
        raster_width=1,
        raster_height=1,
    )


def test_pdf_sync_raster_lifetime_is_bounded_across_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_tracked_raster()
    calls: list[int] = []

    class RecordingAdapter:
        def extract_png(self, image_png: bytes) -> OcrTextResult:
            assert isinstance(image_png, _TrackedRaster)
            calls.append(len(calls) + 1)
            return _tracked_result(f"page {calls[-1]}")

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=RecordingAdapter(),  # type: ignore[arg-type]
    )
    _stub_pdf_source(extractor, monkeypatch, page_count=3)

    rendered: list[int] = []

    def render(_content: bytes, page: int) -> bytes:
        rendered.append(page)
        return _TrackedRaster(f"raster-{page}".encode())

    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        render,
    )
    content = b"%PDF-1.7 bounded raster success"

    extraction = asyncio.run(
        extractor.extract(
            content, _source(content, "bounded.pdf", "application/pdf"), asyncio.Event()
        )
    )
    del extraction
    gc.collect()

    assert calls == [1, 2, 3]
    assert rendered == [0, 1, 2]
    assert _TrackedRaster.peak == 1
    assert _TrackedRaster.live == 0


def test_pdf_sync_raster_lifetime_is_bounded_after_render_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_tracked_raster()

    class RecordingAdapter:
        def extract_png(self, image_png: bytes) -> OcrTextResult:
            assert isinstance(image_png, _TrackedRaster)
            return _tracked_result("trusted page")

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=RecordingAdapter(),  # type: ignore[arg-type]
    )
    _stub_pdf_source(extractor, monkeypatch, page_count=2)

    def render(_content: bytes, page: int) -> bytes:
        if page == 1:
            raise ValueError("render conversion failed")
        return _TrackedRaster(b"raster")

    monkeypatch.setattr(extractor, "_render_pdf_page", render)
    content = b"%PDF-1.7 bounded raster render failure"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content, _source(content, "render-failure.pdf", "application/pdf"), asyncio.Event()
            )
        )

    projection = raised.value.projection
    assert [page.status.value for page in projection.pages] == ["recognized", "failed"]
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert _TrackedRaster.live == 0
    del raised
    gc.collect()
    assert _TrackedRaster.peak == 1
    assert _TrackedRaster.live == 0


def test_pdf_sync_raster_lifetime_is_bounded_after_inference_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_tracked_raster()

    class FailingAdapter:
        calls = 0

        def extract_png(self, image_png: bytes) -> OcrTextResult:
            assert isinstance(image_png, _TrackedRaster)
            self.calls += 1
            if self.calls == 2:
                raise PaddleResultNormalizationError("inference failed")
            return _tracked_result("trusted page")

    adapter = FailingAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=adapter,  # type: ignore[arg-type]
    )
    _stub_pdf_source(extractor, monkeypatch, page_count=2)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _page: _TrackedRaster(b"raster"),
    )
    content = b"%PDF-1.7 bounded raster inference failure"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "inference-failure.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert [page.status.value for page in projection.pages] == ["recognized", "failed"]
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert adapter.calls == 2
    assert _TrackedRaster.live == 0
    del raised
    gc.collect()
    assert _TrackedRaster.peak == 1
    assert _TrackedRaster.live == 0


def test_pdf_sync_raster_lifetime_is_bounded_after_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_tracked_raster()
    cancel_event = asyncio.Event()

    class CancellingAdapter:
        calls = 0

        def extract_png(self, image_png: bytes) -> OcrTextResult:
            assert isinstance(image_png, _TrackedRaster)
            self.calls += 1
            cancel_event.set()
            return _tracked_result("cancelled page")

    adapter = CancellingAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=adapter,  # type: ignore[arg-type]
    )
    _stub_pdf_source(extractor, monkeypatch, page_count=2)
    rendered: list[int] = []

    def render(_content: bytes, page: int) -> bytes:
        rendered.append(page)
        return _TrackedRaster(b"raster")

    monkeypatch.setattr(extractor, "_render_pdf_page", render)
    content = b"%PDF-1.7 bounded raster cancellation"

    with pytest.raises(asyncio.CancelledError) as raised:
        asyncio.run(
            extractor.extract(
                content, _source(content, "cancelled.pdf", "application/pdf"), cancel_event
            )
        )

    assert adapter.calls == 1
    assert rendered == [0]
    assert _TrackedRaster.live == 0
    del raised
    gc.collect()
    assert _TrackedRaster.peak == 1
    assert _TrackedRaster.live == 0


def test_standalone_image_normalization_and_audio_provenance(tmp_path: Path) -> None:
    ocr = FakeOcrAdapter()
    speech = FakeSpeechRecognitionAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=ocr,
        speech_recognition_adapter=speech,
    )
    image_buffer = BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 0)).save(image_buffer, format="WEBP")
    image_content = image_buffer.getvalue()
    image_raw = asyncio.run(
        extractor.extract(
            image_content,
            _source(image_content, "source.webp", "image/webp"),
            asyncio.Event(),
        )
    ).raw
    assert image_raw.segments[0].locator.page == 1
    assert image_raw.extraction_engine.engine == "text-recognition"
    with Image.open(BytesIO(ocr.images[0])) as normalized:
        assert normalized.format == "PNG"
        assert normalized.mode == "RGB"
        assert normalized.getpixel((0, 0)) == (255, 255, 255)

    audio_content = b"RIFF\x00\x00\x00\x00WAVEpayload"
    audio_raw = asyncio.run(
        extractor.extract(
            audio_content,
            _source(audio_content, "source.wav", "audio/wav"),
            asyncio.Event(),
        )
    ).raw
    assert audio_raw.segments[0].locator.start_ms == 0
    assert audio_raw.segments[0].locator.end_ms == 900
    assert audio_raw.extraction_engine.engine == "speech-recognition"
    assert speech.paths and not speech.paths[0].exists()


def _in_process_recording(tmp_path: Path, speech: object, **speech_options: bool) -> CaptureEngine:
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=FakeOcrAdapter(),
        speech_recognition_adapter=speech,  # type: ignore[arg-type]
    )
    content = b"RIFF\x00\x00\x00\x00WAVEpayload"
    try:
        return asyncio.run(
            extractor.extract(
                content,
                _source(content, "source.wav", "audio/wav"),
                asyncio.Event(),
                **speech_options,  # type: ignore[arg-type]
            )
        ).raw.extraction_engine
    finally:
        assert not any((tmp_path / "temp").glob("*"))


def test_in_process_recognition_overrides_the_cpu_preference_for_a_required_gpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeModels(monkeypatch)
    recognizer = speech_adapter(tmp_path / "models", fake, content="cuda", prefer_gpu=False)

    required = _in_process_recording(tmp_path, recognizer, require_speech_recognition_gpu=True)
    permissive = _in_process_recording(tmp_path, recognizer)

    assert (required.device, permissive.device) == ("cuda", "cpu")
    assert recognizer.prefer_gpu is False and recognizer.allow_cpu_fallback is True


@pytest.mark.parametrize("unavailable", ["hidden-gpu", "cpu-content"])
def test_in_process_recognition_never_runs_on_the_cpu_for_a_required_gpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unavailable: str
) -> None:
    fake = FakeModels(monkeypatch, cuda=unavailable != "hidden-gpu")
    content = "cpu" if unavailable == "cpu-content" else "cuda"
    model = "tea-asr-1.1-mini" if content == "cpu" else None
    recognizer = speech_adapter(tmp_path / "models", fake, content=content, model=model)

    with pytest.raises(SpeechGpuUnavailable):
        _in_process_recording(tmp_path, recognizer, require_speech_recognition_gpu=True)

    assert fake.loads("asr") == []


class _CpuOnlySpeechRecognitionAdapter(FakeSpeechRecognitionAdapter):
    def requiring_gpu(self) -> _CpuOnlySpeechRecognitionAdapter:
        return self


@pytest.mark.parametrize("speech", [FakeSpeechRecognitionAdapter, _CpuOnlySpeechRecognitionAdapter])
def test_in_process_recognition_refuses_an_adapter_that_cannot_prove_a_gpu(
    tmp_path: Path, speech: type[FakeSpeechRecognitionAdapter]
) -> None:
    # One adapter cannot be told to require a GPU; the other reports a CPU run.
    recognizer = speech()

    with pytest.raises(SpeechGpuUnavailable):
        _in_process_recording(tmp_path, recognizer, require_speech_recognition_gpu=True)

    assert len(recognizer.paths) == (1 if speech is _CpuOnlySpeechRecognitionAdapter else 0)


def test_sync_ocr_all_empty_completes_with_empty_pages(
    tmp_path: Path,
) -> None:
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=FakeOcrAdapter("   "),
        speech_recognition_adapter=FakeSpeechRecognitionAdapter(),
    )
    image_buffer = BytesIO()
    Image.new("RGB", (2, 2), "white").save(image_buffer, format="PNG")
    image_content = image_buffer.getvalue()

    extraction = asyncio.run(
        extractor.extract(
            image_content,
            _source(image_content, "empty.png", "image/png"),
            asyncio.Event(),
        )
    )

    projection = extraction.ocr_projection
    assert extraction.raw.segments == []
    assert extraction.raw.source_text == ""
    assert projection is not None
    assert projection.status.value == "completed"
    assert projection.failure is None
    assert [page.status.value for page in projection.pages] == ["empty"]
    assert projection.pages[0].text == ""


def test_standalone_image_scale_adapts_to_the_pixel_limit() -> None:
    image = Image.new("RGB", (5_000, 3_000), "white")

    normalized_png = normalize_image_png(
        image,
        scale=2,
        max_pixels=50_000_000,
    )

    with Image.open(BytesIO(normalized_png)) as normalized:
        width, height = normalized.size
        assert width * height <= 50_000_000
        assert width > 5_000
        assert height > 3_000


def test_worker_backed_audio_forwards_strict_cuda_fallback_policy(tmp_path: Path) -> None:
    class RecordingWorkerClient:
        def __init__(self) -> None:
            self.options: dict[str, object] | None = None

        async def run(self, _engine: InstalledEngine, **kwargs: object) -> WorkerRunResult:
            self.options = kwargs["options"]  # type: ignore[assignment]
            return WorkerRunResult(
                segments=(WorkerSegment(0, "Audio words", start_ms=0, end_ms=900),),
                engine="speech-recognition",
                model="tea-asr-1.1",
                digest=f"sha256:{'2' * 64}",
                device="cuda",
                warnings=(),
            )

    worker_client = RecordingWorkerClient()

    class EngineManager:
        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="speech-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "speech.exe",
                model_dir=tmp_path / "models",
            )

    manager = EngineManager()
    manager.worker_client = worker_client  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), speech_recognition_allow_cpu_fallback=False),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    audio_content = b"RIFF\x00\x00\x00\x00WAVEpayload"

    raw = asyncio.run(
        extractor.extract(
            audio_content,
            _source(audio_content, "source.wav", "audio/wav"),
            asyncio.Event(),
        )
    ).raw

    assert raw.extraction_engine.device == "cuda"
    assert worker_client.options == {
        "maxDurationMs": 60_000,
        "preferGpu": True,
        "allowCpuFallback": False,
    }


def test_worker_backed_audio_engine_resolution_timeout_is_bounded(tmp_path: Path) -> None:
    class NeverResolvingEngineManager:
        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    manager = NeverResolvingEngineManager()
    manager.worker_client = object()  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), engine_resolution_timeout_seconds=0.01),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    audio_content = b"RIFF\x00\x00\x00\x00WAVEpayload"

    with pytest.raises(
        ExtractionRuntimeUnavailableError,
        match="could not be resolved within the bounded timeout",
    ):
        asyncio.run(
            extractor.extract(
                audio_content,
                _source(audio_content, "source.wav", "audio/wav"),
                asyncio.Event(),
            )
        )

    assert not extractor.config.temp_dir.exists()


def test_worker_runtime_unavailable_preserves_complete_pdf_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MissingRuntimeManager:
        worker_client = object()

        async def resolve_active_engine(self, _requirement_id: str) -> None:
            return None

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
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
    content = b"%PDF-1.7 runtime unavailable after manifest"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "unavailable.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.processed_page_count == 3
    assert [page.page for page in projection.pages] == [1, 2, 3]
    assert [page.status.value for page in projection.pages] == ["failed"] * 3
    assert all(page.text == "" and page.boxes == [] for page in projection.pages)
    assert all(page.confidence is None for page in projection.pages)
    assert all(
        (page.raster.width, page.raster.height, page.raster.scale) == (120, 80, 2)
        for page in projection.pages
    )
    assert projection.failure is not None
    assert projection.failure.code == "ocr_runtime_unavailable"
    assert projection.provenance.status == "unavailable"
    assert projection.provenance.reason.value == "model_unavailable"


def test_worker_runtime_unavailable_preserves_image_manifest(
    tmp_path: Path,
) -> None:
    class MissingRuntimeManager:
        worker_client = object()

        async def resolve_active_engine(self, _requirement_id: str) -> None:
            return None

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=MissingRuntimeManager(),  # type: ignore[arg-type]
    )
    image = BytesIO()
    Image.new("RGB", (12, 8), "white").save(image, format="PNG")
    content = image.getvalue()

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "unavailable.png", "image/png"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.processed_page_count == 1
    assert projection.pages[0].status.value == "failed"
    assert projection.pages[0].raster.width == 24
    assert projection.pages[0].raster.height == 16
    assert projection.pages[0].confidence is None
    assert projection.pages[0].boxes == []
    assert projection.failure is not None
    assert projection.failure.code == "ocr_runtime_unavailable"
    assert projection.provenance.status == "unavailable"
    assert projection.provenance.reason.value == "model_unavailable"


def test_sync_runtime_unavailable_preserves_pdf_manifest_without_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=None
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 3)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 sync runtime unavailable after manifest"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "sync-unavailable.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.processed_page_count == 3
    assert [page.status.value for page in projection.pages] == ["failed"] * 3
    assert projection.failure is not None
    assert projection.failure.code == "ocr_runtime_unavailable"
    assert projection.provenance.status == "unavailable"


def test_sync_ocr_runtime_initialization_failure_preserves_page_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingOcrAdapter(FakeOcrAdapter):
        def extract_png(self, _image_png: bytes) -> OcrTextResult:
            raise EngineRuntimeUnavailableError("DML initialization failed")

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=FailingOcrAdapter()
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 2)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 sync OCR initialization failure"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "sync-init-failure.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.processed_page_count == 2
    assert [page.status.value for page in projection.pages] == ["failed"] * 2
    assert projection.failure is not None
    assert projection.failure.code == "ocr_runtime_unavailable"
    assert projection.provenance.status == "unavailable"


@pytest.mark.parametrize("cleanup_fails", [False, True], ids=["cleanup-success", "cleanup-failure"])
def test_sync_malformed_paddle_result_preserves_diagnostics_and_public_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_fails: bool
) -> None:
    model_dir = tmp_path / "ocr"
    _write_ocr_models(model_dir)
    adapter = OnnxOcrAdapter(
        model_dir,
        execution_plan=_cpu_plan(),
        pipeline_factory=lambda **_kwargs: object(),
        provider_resolver=lambda: ["CPUExecutionProvider"],
    )
    monkeypatch.setattr(adapter, "_predict", lambda _pipeline, _image: None)
    cleanup_failure = execution_evidence.OcrExecutionEvidenceFailure(code="profile_delete_failed")
    cleanup_error = execution_evidence.OcrExecutionEvidenceError(
        [cleanup_failure], cleanup_verified=False
    )
    monkeypatch.setattr(
        adapter,
        "_abort_provider_evidence",
        lambda _pipeline: cleanup_error if cleanup_fails else None,
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    error_type = (
        execution_evidence.OcrInferenceCleanupError
        if cleanup_fails
        else PaddleResultNormalizationError
    )
    with pytest.raises(error_type) as error:
        adapter.extract_png(page_png.getvalue())
    assert error.value.primary_code == "ocr_normalization_failed"
    if isinstance(error.value, execution_evidence.OcrInferenceCleanupError):
        assert isinstance(error.value.__cause__, PaddleResultNormalizationError)
        assert error.value.__cause__.primary_code == error.value.primary_code
        assert error.value.cleanup_failures == (cleanup_failure,)
        assert error.value.cleanup_verified is False

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=adapter
    )
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 1)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 malformed Paddle output"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "malformed-paddle.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.failure is not None
    if cleanup_fails:
        assert projection.failure.code == "ocr_runtime_unavailable"
        assert (
            projection.failure.message == "OCR runtime was unavailable before completing all pages."
        )
    else:
        assert projection.failure.code == "ocr_worker_protocol"
        assert projection.failure.message == "OCR worker returned an invalid response."
        assert projection.provenance.reason.value == "protocol_failure"
    # Neither failure says that trying again can succeed.
    assert projection.failure.retryable is False
    assert projection.failure.stage == "extraction"


def test_sync_provenance_mismatch_is_sanitized_by_public_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MismatchedProvenanceAdapter(FakeOcrAdapter):
        def __init__(self) -> None:
            super().__init__("first page")
            self.calls = 0

        def extract_png(self, image_png: bytes) -> OcrTextResult:
            self.calls += 1
            result = super().extract_png(image_png)
            if self.calls == 2:
                return replace(result, digest=f"sha256:{'2' * 64}")
            return result

    adapter = MismatchedProvenanceAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=adapter
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 2)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 sync provenance mismatch"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "sync-provenance-mismatch.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert adapter.calls == 2
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert [page.status.value for page in projection.pages] == ["recognized", "failed"]
    assert projection.pages[0].text == "first page"
    assert projection.pages[1].failure == projection.failure


def test_manifest_build_failure_is_typed_before_page_count_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(), _config(tmp_path), ocr_adapter=FakeOcrAdapter()
    )
    monkeypatch.setattr(
        extractor,
        "_ocr_pdf_page_manifest",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("bad PDF")),
    )
    content = b"%PDF-1.7 manifest failure"

    with pytest.raises(OcrSourcePreflightError, match="OCR source preflight failed"):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "manifest-failure.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )


def test_ocr_enlarges_only_an_image_whose_enlarged_long_side_fits_the_cap() -> None:
    from capture_runtime.ocr.infrastructure.image_normalization import (
        OCR_MAX_ENLARGED_LONG_SIDE,
        ocr_image_scale,
    )

    assert ocr_image_scale(800, 600, 2) == 2
    assert ocr_image_scale(OCR_MAX_ENLARGED_LONG_SIDE // 2, 10, 2) == 2
    assert ocr_image_scale(10, OCR_MAX_ENLARGED_LONG_SIDE // 2 + 1, 2) == 1
    assert ocr_image_scale(1654, 2339, 2) == 1
    assert ocr_image_scale(800, 600, 1) == 1


@pytest.mark.parametrize(
    ("size", "render_scale", "raster"),
    [((100, 50), 2.0, (200, 100)), ((2500, 30), 1.0, (2500, 30))],
)
def test_worker_backed_image_is_enlarged_as_its_manifest_says(
    tmp_path: Path,
    size: tuple[int, int],
    render_scale: float,
    raster: tuple[int, int],
) -> None:
    class Recorded(Exception):
        pass

    class RecordingWorkerClient:
        def __init__(self) -> None:
            self.options: dict[str, object] | None = None

        async def run_ocr(self, _engine: InstalledEngine, **kwargs: object) -> OcrWorkerRunResult:
            self.options = kwargs["options"]  # type: ignore[assignment]
            raise Recorded

    worker_client = RecordingWorkerClient()

    class EngineManager:
        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    manager = EngineManager()
    manager.worker_client = worker_client  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    image = BytesIO()
    Image.new("RGB", size, "white").save(image, format="PNG")
    content = image.getvalue()

    with pytest.raises(Recorded):
        asyncio.run(
            extractor.extract(content, _source(content, "page.png", "image/png"), asyncio.Event())
        )

    assert worker_client.options is not None
    assert worker_client.options["renderScale"] == render_scale
    manifest = worker_client.options["pageManifest"]
    assert [(page["raster"]["width"], page["raster"]["height"]) for page in manifest] == [raster]


def test_worker_backed_pdf_dispatches_every_page_to_ocr(tmp_path: Path) -> None:
    class RecordingWorkerClient:
        def __init__(self) -> None:
            self.options: dict[str, object] | None = None

        async def run_ocr(self, _engine: InstalledEngine, **kwargs: object) -> OcrWorkerRunResult:
            self.options = kwargs["options"]  # type: ignore[assignment]
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Rendered page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.97,
                        region_confidences=(0.83,),
                        raster_width=120,
                        raster_height=80,
                        raster_scale=1,
                    ),
                    WorkerOcrPage(
                        page=2,
                        status="empty",
                        text="",
                        boxes=(),
                        confidence=None,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=1,
                    ),
                ),
            )

    worker_client = RecordingWorkerClient()

    class EngineManager:
        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    manager = EngineManager()
    manager.worker_client = worker_client  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 2  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 embedded text must not be inspected"

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "source.pdf", "application/pdf"),
            asyncio.Event(),
        )
    )
    raw = extraction.raw

    assert worker_client.options is not None
    assert worker_client.options["computePlan"] == _gpu_plan_kwargs()["execution_plan"].to_dict()
    assert {key: value for key, value in worker_client.options.items() if key != "computePlan"} == {
        "maxPages": 10,
        "renderScale": 2,
        "pageManifest": [
            {
                "page": 1,
                "raster": {
                    "width": 120,
                    "height": 80,
                    "scale": 2,
                    "coordinateSystem": "pixel",
                },
            },
            {
                "page": 2,
                "raster": {
                    "width": 120,
                    "height": 80,
                    "scale": 2,
                    "coordinateSystem": "pixel",
                },
            },
        ],
    }
    assert [segment.text for segment in raw.segments] == ["Rendered page one"]
    assert raw.source_text == extraction.ocr_projection.pages[0].text
    assert raw.extraction_engine.engine == "text-recognition"
    assert extraction.ocr_projection is not None
    assert [page.status.value for page in extraction.ocr_projection.pages] == [
        "recognized",
        "empty",
    ]
    assert extraction.ocr_projection.pages[0].confidence == pytest.approx(0.83)
    assert extraction.ocr_projection.pages[0].raster.scale == 2
    assert extraction.ocr_projection.pages[0].boxes[0].width == 40


def _pdf_extractor_with_worker_pages(
    tmp_path: Path,
    pages_and_statuses: tuple[tuple[int, str], ...],
    source_page_count: int,
) -> StandaloneRuntimeCaptureExtractor:
    """A PDF extractor whose OCR worker reports these source pages with these statuses."""

    pages = tuple(
        WorkerOcrPage(
            page=number,
            status=status,
            text=f"Rendered page {number}" if status == "recognized" else "",
            boxes=((2, 3, 40, 20),) if status == "recognized" else (),
            confidence=0.97 if status == "recognized" else None,
            region_confidences=(0.83,) if status == "recognized" else (),
            raster_width=120,
            raster_height=80,
            raster_scale=1,
        )
        for number, status in pages_and_statuses
    )

    class WorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=tuple(
                    WorkerSegment(order, page.text, page=page.page)
                    for order, page in enumerate(p for p in pages if p.status == "recognized")
                ),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=pages,
            )

    class EngineManager:
        worker_client = WorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: source_page_count  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    return extractor


@pytest.mark.parametrize(
    ("statuses", "selection"),
    [
        (("empty", "recognized"), None),
        (("recognized", "empty", "recognized"), None),
        (("recognized", "empty", "empty", "recognized"), None),
        (("recognized", "empty"), None),
        (("empty", "recognized", "empty", "recognized"), None),
        # The reported shape: a page selection of a longer PDF with a blank middle page.
        (("recognized", "empty", "recognized"), (12, 13, 14)),
    ],
    ids=[
        "empty-first",
        "empty-middle",
        "two-empty-in-a-row",
        "empty-last",
        "alternating",
        "selected-pages-with-a-blank-middle-page",
    ],
)
def test_worker_backed_pdf_with_empty_pages_keeps_the_recognized_pages_in_order(
    tmp_path: Path, statuses: tuple[str, ...], selection: tuple[int, ...] | None
) -> None:
    # An empty page has no raw segment, so the segments that follow it must still be
    # numbered 0, 1, 2, ... in list order, as RawCapture requires (#518).
    numbers = selection or tuple(range(1, len(statuses) + 1))
    extractor = _pdf_extractor_with_worker_pages(
        tmp_path, tuple(zip(numbers, statuses, strict=True)), 30 if selection else len(statuses)
    )
    content = b"%PDF-1.7 embedded text must not be inspected"

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "source.pdf", "application/pdf"),
            asyncio.Event(),
            pdf_page_numbers=selection,
        )
    )

    recognized = [
        number for number, status in zip(numbers, statuses, strict=True) if status == "recognized"
    ]
    assert [segment.order for segment in extraction.raw.segments] == list(range(len(recognized)))
    assert [segment.segment_id for segment in extraction.raw.segments] == [
        f"page-{number}" for number in recognized
    ]
    assert [segment.locator for segment in extraction.raw.segments] == [
        PageLocator(page=number) for number in recognized
    ]
    assert [segment.text for segment in extraction.raw.segments] == [
        f"Rendered page {number}" for number in recognized
    ]
    assert extraction.ocr_projection is not None
    assert [page.page for page in extraction.ocr_projection.pages] == list(numbers)
    assert [page.status.value for page in extraction.ocr_projection.pages] == list(statuses)


def test_worker_backed_pdf_with_only_empty_pages_ends_without_text(tmp_path: Path) -> None:
    extractor = _pdf_extractor_with_worker_pages(tmp_path, ((1, "empty"), (2, "empty")), 2)
    content = b"%PDF-1.7 embedded text must not be inspected"

    extraction = asyncio.run(
        extractor.extract(
            content, _source(content, "source.pdf", "application/pdf"), asyncio.Event()
        )
    )

    assert extraction.raw.segments == []
    assert extraction.raw.source_text == ""
    assert extraction.ocr_projection is not None
    assert extraction.ocr_projection.status.value == "completed"
    assert [page.status.value for page in extraction.ocr_projection.pages] == ["empty", "empty"]


def test_recording_segments_without_times_leave_no_gap_in_the_order() -> None:
    result = WorkerRunResult(
        segments=(
            WorkerSegment(0, "located by page", page=1),
            WorkerSegment(3, " \t\n", start_ms=0, end_ms=100),
            WorkerSegment(1, "first timed", start_ms=0, end_ms=900),
            WorkerSegment(2, "second timed", start_ms=900, end_ms=1800),
        ),
        engine="speech-recognition",
        model="test-model",
        digest=f"sha256:{'1' * 64}",
        device="cpu",
        warnings=(),
    )

    segments = StandaloneRuntimeCaptureExtractor._time_segments(result)

    assert [(segment.segment_id, segment.order) for segment in segments] == [
        ("segment-1", 0),
        ("segment-2", 1),
    ]
    assert [segment.locator for segment in segments] == [
        TimeLocator(start_ms=0, end_ms=900),
        TimeLocator(start_ms=900, end_ms=1800),
    ]
    assert [segment.text for segment in segments] == ["first timed", "second timed"]


def test_worker_backed_pdf_page_scope_dispatches_only_page_one_and_records_scope(
    tmp_path: Path,
) -> None:
    class RecordingWorkerClient:
        def __init__(self) -> None:
            self.options: dict[str, object] | None = None

        async def run_ocr(self, _engine: InstalledEngine, **kwargs: object) -> OcrWorkerRunResult:
            self.options = kwargs["options"]  # type: ignore[assignment]
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Rendered page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.97,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                ),
            )

    worker_client = RecordingWorkerClient()

    class EngineManager:
        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    manager = EngineManager()
    manager.worker_client = worker_client  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        replace(_config(tmp_path), max_pdf_pages=46),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    rendered: list[int] = []
    extractor._pdf_page_count = lambda _content: 46  # type: ignore[method-assign]
    extractor._render_pdf_page = (  # type: ignore[method-assign]
        lambda _content, index: rendered.append(index) or page_png.getvalue()
    )
    content = b"%PDF-1.7 page-one scope"

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "source.pdf", "application/pdf"),
            asyncio.Event(),
            pdf_page_numbers=(1,),
        )
    )

    assert rendered == []
    assert worker_client.options is not None
    assert worker_client.options["pageNumbers"] == [1]
    assert len(worker_client.options["pageManifest"]) == 1  # type: ignore[arg-type]
    assert extraction.raw.ocr_page_scope is not None
    assert extraction.raw.ocr_page_scope.model_dump(by_alias=True) == {
        "sourcePageCount": 46,
        "requestedPageNumbers": [1],
        "processedPageNumbers": [1],
    }


@pytest.mark.parametrize(
    ("segments", "canonical_second_page_text"),
    [
        (
            (
                WorkerSegment(0, "Worker B", page=1),
                WorkerSegment(1, "", page=2),
            ),
            "",
        ),
        (
            (
                WorkerSegment(0, "Rendered page one", page=1),
                WorkerSegment(1, "SECRET-EMPTY", page=2),
            ),
            "",
        ),
        ((WorkerSegment(0, "Rendered page one", page=1),), "Rendered page two"),
        (
            (
                WorkerSegment(0, "Rendered page one", page=1),
                WorkerSegment(1, "", page=2),
                WorkerSegment(2, "SECRET-EXTRA", page=3),
            ),
            "",
        ),
    ],
)
def test_worker_ocr_segments_must_match_canonical_projection(
    tmp_path: Path,
    segments: tuple[WorkerSegment, ...],
    canonical_second_page_text: str,
) -> None:
    class DivergingWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=segments,
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.97,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                    WorkerOcrPage(
                        page=2,
                        status="recognized" if canonical_second_page_text else "empty",
                        text=canonical_second_page_text,
                        boxes=(),
                        confidence=0.91 if canonical_second_page_text else None,
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                ),
            )

    class EngineManager:
        worker_client = DivergingWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 2  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 canonical projection segment divergence fixture"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "segment-divergence.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert "Worker B" not in projection.model_dump_json()
    assert "SECRET" not in projection.model_dump_json()


def test_worker_ocr_projection_drives_raw_segments_for_perspective_boxes(
    tmp_path: Path,
) -> None:
    perspective_box = OcrBoxInput(
        polygon=((5.0, 4.0), (45.0, 2.0), (42.0, 22.0), (3.0, 24.0)),
        text="Perspective page one",
        confidence=0.94,
    )

    class PerspectiveWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Perspective page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Perspective page one",
                        boxes=(perspective_box,),
                        confidence=0.94,
                        region_confidences=(0.94,),
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                ),
            )

    class EngineManager:
        worker_client = PerspectiveWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 perspective canonical projection fixture"

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "perspective.pdf", "application/pdf"),
            asyncio.Event(),
        )
    )

    assert extraction.ocr_projection is not None
    assert [segment.text for segment in extraction.raw.segments] == ["Perspective page one"]
    assert extraction.raw.source_text == extraction.ocr_projection.pages[0].text
    assert [
        (point.x, point.y) for point in extraction.ocr_projection.pages[0].boxes[0].polygon
    ] == list(perspective_box.polygon)


@pytest.mark.parametrize(
    "terminal_shape",
    (
        "extra_page",
        "extra_segment_without_page",
        "page_n_plus_one_segment",
        "duplicate_segment_page",
        "out_of_order_segment_page",
        "duplicate_terminal_page",
        "out_of_order_terminal_pages",
        "missing_terminal_page",
    ),
)
def test_worker_terminal_cardinality_is_rejected_before_raw_segments(
    tmp_path: Path,
    terminal_shape: str,
) -> None:
    def page(number: int) -> WorkerOcrPage:
        return WorkerOcrPage(
            page=number,
            status="recognized",
            text="SECRET-PREFIX" if number == 1 else f"Page {number}",
            boxes=(),
            confidence=0.5,
            raster_width=120,
            raster_height=80,
            raster_scale=2,
        )

    pages = (page(1), page(2))
    if terminal_shape == "extra_page":
        terminal_pages = (*pages, page(3))
        segments = tuple(
            WorkerSegment(
                number - 1,
                "SECRET-EXTRA" if number == 3 else f"Page {number}",
                page=number,
            )
            for number in (1, 2, 3)
        )
    elif terminal_shape == "extra_segment_without_page":
        terminal_pages = pages
        segments = (WorkerSegment(0, "SECRET-UNKNOWN", page=None),)
    elif terminal_shape == "page_n_plus_one_segment":
        terminal_pages = pages
        segments = (
            WorkerSegment(0, "Page 1", page=1),
            WorkerSegment(1, "SECRET-EXTRA", page=3),
        )
    elif terminal_shape == "duplicate_segment_page":
        terminal_pages = pages
        segments = (
            WorkerSegment(0, "Page 1", page=1),
            WorkerSegment(1, "SECRET-DUPLICATE", page=1),
        )
    elif terminal_shape == "out_of_order_segment_page":
        terminal_pages = pages
        segments = (
            WorkerSegment(0, "Page 2", page=2),
            WorkerSegment(1, "SECRET-OUT-OF-ORDER", page=1),
        )
    elif terminal_shape == "duplicate_terminal_page":
        terminal_pages = (pages[0], pages[0])
        segments = (WorkerSegment(0, "Page 1", page=1),)
    elif terminal_shape == "out_of_order_terminal_pages":
        terminal_pages = (pages[1], pages[0])
        segments = (
            WorkerSegment(0, "Page 1", page=1),
            WorkerSegment(1, "Page 2", page=2),
        )
    else:
        terminal_pages = (pages[0],)
        segments = (WorkerSegment(0, "Page 1", page=1),)

    class MalformedWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=segments,
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=terminal_pages,
            )

    class EngineManager:
        worker_client = MalformedWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 2  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 terminal cardinality fixture"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "terminal-cardinality.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert [item.page for item in projection.pages] == [1, 2]
    assert [item.status.value for item in projection.pages] == ["failed", "failed"]
    assert all(item.text == "" for item in projection.pages)
    assert "SECRET" not in projection.model_dump_json()


@pytest.mark.parametrize(
    "cancel_check",
    (3, 4, 6),
    ids=("before-validation", "after-validation", "after-observation"),
)
def test_worker_projection_cancellation_does_not_become_success_or_protocol(
    tmp_path: Path,
    cancel_check: int,
) -> None:
    class ScriptedCancellation:
        def __init__(self) -> None:
            self.checks = 0

        def is_set(self) -> bool:
            self.checks += 1
            return self.checks >= cancel_check

    class ValidWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Rendered page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.83,
                        region_confidences=(0.83,),
                        raster_width=120,
                        raster_height=80,
                        raster_scale=2,
                    ),
                ),
            )

    class EngineManager:
        worker_client = ValidWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 worker projection cancellation fixture"
    cancellation = ScriptedCancellation()

    with pytest.raises(InterruptedError):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "cancelled.pdf", "application/pdf"),
                cancellation,  # type: ignore[arg-type]
            )
        )

    assert cancellation.checks == cancel_check


def test_worker_all_empty_terminal_completes_with_empty_pages(
    tmp_path: Path,
) -> None:
    class EmptyWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=(),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="empty",
                        text="",
                        boxes=(),
                        confidence=None,
                        raster_width=240,
                        raster_height=160,
                        raster_scale=2,
                    ),
                ),
            )

    class EngineManager:
        worker_client = EmptyWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    image = BytesIO()
    Image.new("RGB", (120, 80), "white").save(image, format="PNG")

    extraction = asyncio.run(
        extractor.extract(
            image.getvalue(),
            _source(image.getvalue(), "empty.png", "image/png"),
            asyncio.Event(),
        )
    )

    projection = extraction.ocr_projection
    assert extraction.raw.segments == []
    assert extraction.raw.source_text == ""
    assert projection is not None
    assert projection.failure is None
    assert [page.status.value for page in projection.pages] == ["empty"]


def test_worker_provenance_mismatch_discards_untrusted_progress_prefix(
    tmp_path: Path,
) -> None:
    manifest = tuple(
        WorkerOcrPage(
            page=page,
            status="empty",
            text="",
            boxes=(),
            confidence=None,
            raster_width=120,
            raster_height=80,
            raster_scale=2,
        )
        for page in (1, 2)
    )
    completed = WorkerOcrPage(
        page=1,
        status="recognized",
        text="valid prefix",
        boxes=(),
        confidence=0.8,
        raster_width=120,
        raster_height=80,
        raster_scale=2,
    )

    class MismatchedWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "valid prefix", page=1),),
                engine="wrong-ocr-engine",
                model="wrong-model",
                digest=f"sha256:{'2' * 64}",
                device="cpu",
                warnings=(),
                pages=(completed,),
                ocr_progress=WorkerOcrProgress(
                    page_count=2,
                    page_manifest=manifest,
                    pages=(completed,),
                ),
            )

    class EngineManager:
        worker_client = MismatchedWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 2  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 provenance mismatch fixture"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "mismatch.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert [page.status.value for page in projection.pages] == ["failed", "failed"]
    assert projection.pages[0].text == ""


def _worker_page_raster(source_kind: str) -> tuple[int, int]:
    # PDF metadata is stubbed to 60 by 40 points and scaled by 2. A 120 by 80
    # image is enlarged by that same scale, so the worker must report the raster
    # the manifest already fixed.
    if source_kind == "pdf":
        return 120, 80
    return 240, 160


def _worker_ocr_page(source_kind: str, text: str) -> WorkerOcrPage:
    width, height = _worker_page_raster(source_kind)
    return WorkerOcrPage(
        page=1,
        status="recognized",
        text=text,
        boxes=((2, 3, 40, 20),),
        confidence=0.97,
        region_confidences=(0.83,),
        raster_width=width,
        raster_height=height,
        raster_scale=2,
    )


def _extractor_for_ocr_worker_result(
    tmp_path: Path,
    result: OcrWorkerRunResult,
) -> tuple[StandaloneRuntimeCaptureExtractor, list[str]]:
    seen_media_types: list[str] = []

    class WorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **kwargs: object) -> OcrWorkerRunResult:
            media_type = kwargs["media_type"]
            assert isinstance(media_type, str)
            seen_media_types.append(media_type)
            return result

    class EngineManager:
        worker_client = WorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    return extractor, seen_media_types


def _extract_ocr_source(
    extractor: StandaloneRuntimeCaptureExtractor, source_kind: str
) -> CaptureExtractionOutcome:
    if source_kind == "pdf":
        page_png = BytesIO()
        Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
        extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
        extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
        content = b"%PDF-1.7 worker result interpretation"
        source = _source(content, "source.pdf", "application/pdf")
    else:
        image = BytesIO()
        Image.new("RGB", (120, 80), "white").save(image, format="PNG")
        content = image.getvalue()
        source = _source(content, "source.png", "image/png")
    return asyncio.run(extractor.extract(content, source, asyncio.Event()))


@pytest.mark.parametrize("source_kind", ["pdf", "image"])
def test_pdf_and_image_worker_results_keep_execution_proof_and_engine_provenance(
    tmp_path: Path, source_kind: str
) -> None:
    digest = f"sha256:{'1' * 64}"
    proof = object()
    result = OcrWorkerRunResult(
        segments=(WorkerSegment(0, "Rendered page", page=1),),
        engine="text-recognition",
        model="pp-ocrv6-medium",
        digest=digest,
        device="directml",
        warnings=("skewed page",),
        pages=(_worker_ocr_page(source_kind, "Rendered page"),),
        execution_proof=proof,
        suggested_requirement_ids=("vertical-japanese-reader",),
        elapsed_ms=17,
        stage_ms={"recognize": 17},
    )
    extractor, media_types = _extractor_for_ocr_worker_result(tmp_path, result)

    extraction = _extract_ocr_source(extractor, source_kind)

    assert media_types == ["application/pdf" if source_kind == "pdf" else "image/png"]
    raw = extraction.raw
    assert extraction._execution_proof is proof
    assert raw.extraction_engine.engine == "text-recognition"
    assert raw.extraction_engine.model == "pp-ocrv6-medium"
    assert raw.extraction_engine.digest == digest
    assert raw.extraction_engine.device == "directml"
    # Text recognition keeps the engine identity and drops speech timings.
    assert raw.extraction_engine.elapsed_ms is None
    assert raw.extraction_engine.stage_ms is None
    assert raw.warnings == ["skewed page"]
    assert raw.suggested_requirement_ids == ["vertical-japanese-reader"]
    assert [(segment.segment_id, segment.text) for segment in raw.segments] == [
        ("page-1", "Rendered page")
    ]
    assert raw.source_text == "Rendered page"
    projection = extraction.ocr_projection
    assert projection is not None
    assert projection.pages[0].text == "Rendered page"
    assert projection.provenance.engine == "text-recognition"
    assert projection.provenance.model == "pp-ocrv6-medium"
    assert projection.provenance.model_digest == digest
    assert projection.provenance.device == "directml"
    if source_kind == "pdf":
        assert raw.ocr_page_scope is not None
        assert raw.ocr_page_scope.model_dump(by_alias=True) == {
            "sourcePageCount": 1,
            "requestedPageNumbers": [1],
            "processedPageNumbers": [1],
        }
    else:
        assert raw.ocr_page_scope is None


@pytest.mark.parametrize("source_kind", ["pdf", "image"])
@pytest.mark.parametrize(
    ("engine", "device", "profile_device", "message"),
    [
        (
            "not-text-recognition",
            "directml",
            None,
            "worker returned incompatible engine provenance",
        ),
        (
            "text-recognition",
            "cuda",
            None,
            "OCR worker returned incompatible device provenance",
        ),
        (
            "text-recognition",
            "directml",
            "cpu",
            "worker OCR profile provenance device does not match result",
        ),
    ],
)
def test_pdf_and_image_reject_incompatible_ocr_worker_provenance(
    tmp_path: Path,
    source_kind: str,
    engine: str,
    device: str,
    profile_device: str | None,
    message: str,
) -> None:
    digest = f"sha256:{'1' * 64}"
    page = _worker_ocr_page(source_kind, "SECRET-PREFIX")
    progress = WorkerOcrProgress(page_count=1, page_manifest=(page,), pages=(page,))
    provenance = None
    if profile_device is not None:
        provenance = OcrProvenance(
            status="resolved",
            engine="text-recognition",
            model="pp-ocrv6-medium",
            model_digest=digest,
            device=profile_device,
            profile_id="ocr-pipeline-v1",
            profile_spec_sha256="c" * 64,
        )
    result = OcrWorkerRunResult(
        segments=(WorkerSegment(0, "SECRET-PREFIX", page=1),),
        engine=engine,
        model="pp-ocrv6-medium",
        digest=digest,
        device=device,
        warnings=(),
        pages=(page,),
        ocr_provenance=provenance,
        ocr_progress=progress,
    )
    extractor, _seen = _extractor_for_ocr_worker_result(tmp_path, result)

    with pytest.raises(OcrExtractionFailure) as raised:
        _extract_ocr_source(extractor, source_kind)

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    cause = raised.value.__cause__
    assert isinstance(cause, OcrWorkerFailure)
    assert cause.kind == "protocol"
    assert cause.progress is progress
    assert isinstance(cause.__cause__, ValueError)
    assert str(cause.__cause__) == message


@pytest.mark.parametrize("source_kind", ["pdf", "image"])
def test_pdf_and_image_worker_segments_must_match_the_projection(
    tmp_path: Path, source_kind: str
) -> None:
    page = _worker_ocr_page(source_kind, "Rendered page")
    result = OcrWorkerRunResult(
        segments=(WorkerSegment(0, "SECRET-SEGMENT", page=1),),
        engine="text-recognition",
        model="pp-ocrv6-medium",
        digest=f"sha256:{'1' * 64}",
        device="directml",
        warnings=(),
        pages=(page,),
    )
    extractor, _seen = _extractor_for_ocr_worker_result(tmp_path, result)

    with pytest.raises(OcrExtractionFailure) as raised:
        _extract_ocr_source(extractor, source_kind)

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert "SECRET-SEGMENT" not in projection.model_dump_json()
    cause = raised.value.__cause__
    assert isinstance(cause, OcrWorkerFailure)
    assert cause.kind == "protocol"
    assert cause.progress is None
    assert cause.__cause__ is None


@pytest.mark.parametrize(
    ("kind", "with_progress", "empty_progress", "expected_code", "expected_statuses"),
    [
        ("timeout", True, False, "ocr_worker_timeout", ("recognized", "failed")),
        ("protocol", False, False, "ocr_worker_protocol", ("failed", "failed")),
        ("worker", True, False, "ocr_worker_failed", ("recognized", "failed")),
        ("unavailable", True, False, "ocr_runtime_unavailable", ("failed", "failed")),
        ("worker", True, True, "ocr_worker_failed", ("empty", "empty")),
    ],
)
def test_worker_failure_projection_is_page_complete_and_sanitized(
    tmp_path: Path,
    kind: str,
    with_progress: bool,
    empty_progress: bool,
    expected_code: str,
    expected_statuses: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    content = b"%PDF-1.7 page-count is read before worker launch"

    def page_manifest(*, empty: bool) -> WorkerOcrProgress:
        manifest = tuple(
            WorkerOcrPage(
                page=page,
                status="empty",
                text="",
                boxes=(),
                confidence=None,
                raster_width=120,
                raster_height=80,
                raster_scale=2,
            )
            for page in (1, 2)
        )
        completed = (
            manifest
            if empty
            else (
                manifest[0].__class__(
                    page=1,
                    status="recognized",
                    text="completed page",
                    boxes=((2, 3, 40, 20),),
                    confidence=0.97,
                    raster_width=120,
                    raster_height=80,
                    raster_scale=2,
                ),
            )
        )
        return WorkerOcrProgress(
            page_count=2,
            page_manifest=manifest,
            provenance=_resolved_ocr_provenance(),
            pages=completed,
        )

    class FailingWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            raise OcrWorkerFailure(
                kind=kind,  # type: ignore[arg-type]
                progress=page_manifest(empty=empty_progress) if with_progress else None,
            )

    class EngineManager:
        worker_client = FailingWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    extractor._pdf_page_count = lambda _content: 2  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    canonical_calls = 0
    original_extract = extractor.ocr_pipeline.extract

    def spy_extract(*args: object, **kwargs: object) -> object:
        nonlocal canonical_calls
        canonical_calls += 1
        return original_extract(*args, **kwargs)

    monkeypatch.setattr(extractor.ocr_pipeline, "extract", spy_extract)

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content, _source(content, "source.pdf", "application/pdf"), asyncio.Event()
            )
        )

    projection = raised.value.projection
    assert projection.status.value == "failed"
    assert [page.page for page in projection.pages] == [1, 2]
    assert [page.status.value for page in projection.pages] == list(expected_statuses)
    assert projection.failure is not None
    assert projection.failure.code == expected_code
    assert "private" not in projection.failure.message.lower()
    assert "worker detail" not in projection.failure.message.lower()
    assert canonical_calls == 1


def test_worker_failure_preserves_cancellation_priority(tmp_path: Path) -> None:
    cancellation = asyncio.Event()

    class FailingWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            cancellation.set()
            raise OcrWorkerFailure(kind="worker", progress=None)

    class EngineManager:
        worker_client = FailingWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 cancellation wins over worker failure"

    with pytest.raises(InterruptedError):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "cancelled-worker.pdf", "application/pdf"),
                cancellation,
            )
        )


def test_sync_ocr_manifest_raster_authority_ignores_adapter_dimensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MismatchedRasterAdapter(FakeOcrAdapter):
        def extract_png(self, _image_png: bytes) -> OcrTextResult:
            return OcrTextResult(
                text="Manifest raster wins",
                device="directml",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                regions=(
                    OcrRegion(
                        text="Manifest raster wins",
                        confidence=0.87,
                        polygon=((5, 5), (45, 5), (45, 25), (5, 25)),
                    ),
                ),
                raster_width=1,
                raster_height=1,
                raster_scale=1,
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=MismatchedRasterAdapter(),
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 1)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 sync manifest raster authority"

    extraction = asyncio.run(
        extractor.extract(
            content,
            _source(content, "manifest-raster.pdf", "application/pdf"),
            asyncio.Event(),
        )
    )

    assert extraction.ocr_projection is not None
    page = extraction.ocr_projection.pages[0]
    assert (page.raster.width, page.raster.height, page.raster.scale) == (120, 80, 2)
    assert page.confidence == pytest.approx(0.87)
    assert [segment.text for segment in extraction.raw.segments] == ["Manifest raster wins"]


def test_sync_ocr_cancellation_after_inference_stops_before_next_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cancel_event = asyncio.Event()

    class CancellingOcrAdapter(FakeOcrAdapter):
        calls = 0

        def extract_png(self, _image_png: bytes) -> OcrTextResult:
            self.calls += 1
            cancel_event.set()
            return OcrTextResult(
                text="Cancelled after inference",
                device="directml",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                raster_width=120,
                raster_height=80,
            )

    adapter = CancellingOcrAdapter()
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=adapter,
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 2)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 sync cancellation after inference"

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            extractor.extract(
                content,
                _source(content, "sync-cancelled.pdf", "application/pdf"),
                cancel_event,
            )
        )

    assert adapter.calls == 1


@pytest.mark.parametrize("dimension", ("width", "height"))
def test_worker_ocr_manifest_dimensions_remain_strict(
    tmp_path: Path,
    dimension: str,
) -> None:
    dimensions = {"width": 121, "height": 81}

    class MismatchedWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **_kwargs: object) -> OcrWorkerRunResult:
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Rendered page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.83,
                        region_confidences=(0.83,),
                        raster_width=dimensions["width"] if dimension == "width" else 120,
                        raster_height=dimensions["height"] if dimension == "height" else 80,
                        raster_scale=1,
                    ),
                ),
            )

    class EngineManager:
        worker_client = MismatchedWorkerClient()

        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=EngineManager(),  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 worker raster dimensions"

    with pytest.raises(OcrExtractionFailure) as raised:
        asyncio.run(
            extractor.extract(
                content,
                _source(content, f"worker-{dimension}.pdf", "application/pdf"),
                asyncio.Event(),
            )
        )

    projection = raised.value.projection
    assert projection.failure is not None
    assert projection.failure.code == "ocr_worker_protocol"
    assert [page.status.value for page in projection.pages] == ["failed"]


def test_pdf_pages_always_use_ocr_and_preserve_page_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ocr = FakeOcrAdapter("Rendered OCR")
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        ocr_adapter=ocr,
        speech_recognition_adapter=FakeSpeechRecognitionAdapter(),
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    monkeypatch.setattr(extractor, "_pdf_page_count", lambda _content: 2)
    monkeypatch.setattr(
        extractor,
        "_render_pdf_page",
        lambda _content, _index: page_png.getvalue(),
    )
    content = b"%PDF-1.7 embedded text is deliberately ignored"
    raw = asyncio.run(
        extractor.extract(
            content,
            _source(content, "source.pdf", "application/pdf"),
            asyncio.Event(),
        )
    ).raw

    assert ocr.images == [page_png.getvalue(), page_png.getvalue()]
    assert [segment.text for segment in raw.segments] == ["Rendered OCR", "Rendered OCR"]
    assert [segment.locator.page for segment in raw.segments] == [1, 2]
    assert raw.extraction_engine.engine == "text-recognition"
    assert raw.source_text == "Rendered OCR\nRendered OCR"


def _lifecycle(tmp_path: Path) -> IsolatedOllamaLifecycle:
    root = tmp_path / "ollama"
    return IsolatedOllamaLifecycle(
        OllamaRuntimeConfig(
            app_data_dir=root,
            pid_file=root / "ollama.pid.json",
            models_dir=root / "models",
        ),
        executable_resolver=lambda: None,
        clock=SystemClock(),
    )


@pytest.mark.parametrize("installed", [True, False])
def test_worker_backed_ocr_uses_the_reader_unit_and_reports_when_it_is_missed(
    tmp_path: Path, installed: bool
) -> None:
    received: list[object] = []
    unit_dir = tmp_path / "reader-unit" / "model"
    (unit_dir / "vertical").mkdir(parents=True)

    class RecordingWorkerClient:
        async def run_ocr(self, _engine: InstalledEngine, **kwargs: object) -> OcrWorkerRunResult:
            received.append(kwargs.get("vertical_reader_dir"))
            return OcrWorkerRunResult(
                segments=(WorkerSegment(0, "Rendered page one", page=1),),
                engine="text-recognition",
                model="pp-ocrv6-medium",
                digest=f"sha256:{'1' * 64}",
                device="directml",
                warnings=(),
                pages=(
                    WorkerOcrPage(
                        page=1,
                        status="recognized",
                        text="Rendered page one",
                        boxes=((2, 3, 40, 20),),
                        confidence=0.97,
                        region_confidences=(0.83,),
                        raster_width=120,
                        raster_height=80,
                        raster_scale=1,
                    ),
                ),
                suggested_requirement_ids=() if installed else ("vertical-japanese-reader",),
            )

    class EngineManager:
        async def ocr_compute_selection(self, *, contract_set_sha256: str) -> object:
            del contract_set_sha256
            return _worker_ocr_plan_selection()

        async def resolve_active_engine(self, _requirement_id: str) -> InstalledEngine:
            return InstalledEngine(
                requirement_id="text-recognition",
                artifact_version=RUNTIME_VERSION,
                executable=tmp_path / "ocr.exe",
                model_dir=tmp_path / "models",
            )

        def active_model_unit(self, requirement_id: str) -> Path | None:
            assert requirement_id == "vertical-japanese-reader"
            return unit_dir if installed else None

    manager = EngineManager()
    manager.worker_client = RecordingWorkerClient()  # type: ignore[attr-defined]
    extractor = StandaloneRuntimeCaptureExtractor(
        SystemClock(),
        _config(tmp_path),
        engine_manager=manager,  # type: ignore[arg-type]
    )
    page_png = BytesIO()
    Image.new("RGB", (120, 80), "white").save(page_png, format="PNG")
    extractor._pdf_page_count = lambda _content: 1  # type: ignore[method-assign]
    extractor._render_pdf_page = lambda _content, _index: page_png.getvalue()  # type: ignore[method-assign]
    content = b"%PDF-1.7 one scanned page"

    raw = asyncio.run(
        extractor.extract(
            content, _source(content, "source.pdf", "application/pdf"), asyncio.Event()
        )
    ).raw

    assert received == [unit_dir / "vertical" if installed else None]
    assert raw.suggested_requirement_ids == ([] if installed else ["vertical-japanese-reader"])


@pytest.mark.parametrize(("matching", "expected"), [(True, 2560), (False, 2048)])
def test_detector_limit_uses_selected_luid_from_native_map(
    tmp_path: Path, matching: bool, expected: int
) -> None:
    _write_ocr_models(tmp_path)
    plan = _gpu_plan_kwargs()["execution_plan"]
    assert isinstance(plan, OcrExecutionPlan) and plan.identity is not None
    selected = plan.identity.luid
    calls = []
    received = {}

    class Lease(NativeOcrAdapterMapLease):
        def __init__(self) -> None:
            pass

        def is_current(self) -> bool:
            return True

        def enumerate_adapters(self, *, high_performance: bool = False) -> tuple[GpuAdapter, ...]:
            calls.append(high_performance)
            return (
                GpuAdapter("other", 1, 2, "00000000000000bb", GpuAdapterClass.DEDICATED, 1, 1, 1),
                GpuAdapter(
                    "large",
                    1,
                    2,
                    selected if matching else "00000000000000cc",
                    GpuAdapterClass.DEDICATED,
                    1,
                    1,
                    8 * 1024**3,
                ),
            )

        def adapter_map(self):
            self.enumerate_tables()
            return plan.adapter_map_sha256, (
                SimpleNamespace(index=plan.dml_device_id, luid=selected),
            )

        def close(self) -> None:
            pass

    def factory(**kwargs):
        received.update(kwargs)
        return SimpleNamespace(paddlex_pipeline=SimpleNamespace(text_det_max_side_limit=expected))

    adapter = OnnxOcrAdapter(
        tmp_path,
        execution_plan=plan,
        adapter_map_lease_factory=Lease,
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        provider_evidence_adapter=_StaticOcrEvidenceAdapter(
            OcrExecutionEvidence(dml_node_count=1, cpu_node_count=0)
        ),
    )
    adapter._get_pipeline()
    assert calls == [False, True, False, True]
    assert adapter.detector_input_limit == expected
    assert received["paddlex_config"]["SubModules"]["TextDetection"] == {"max_side_limit": expected}


@pytest.mark.parametrize("effective", [2560, 4000, None])
def test_cpu_fallback_detector_limit_readback(tmp_path: Path, effective: int | None) -> None:
    _write_ocr_models(tmp_path)
    received = {}
    stages = []
    closed = []
    inner = SimpleNamespace()
    if effective is not None:
        inner.text_det_max_side_limit = effective
    pipeline = SimpleNamespace(
        paddlex_pipeline=SimpleNamespace(_pipeline=inner), close=lambda: closed.append(True)
    )

    def factory(**kwargs):
        received.update(kwargs)
        return pipeline

    adapter = OnnxOcrAdapter(
        tmp_path,
        execution_plan=_cpu_plan(),
        pipeline_factory=factory,
        provider_resolver=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
        stage_reporter=stages.append,
    )
    if effective == 4000:
        with pytest.raises(EngineRuntimeUnavailableError, match="detector input limit mismatch"):
            adapter.extract_png(b"page")
        assert any(stage.startswith("ocr-pipeline-create-failed-") for stage in stages)
        assert closed == [True]
        assert adapter.reusable_session() is None
    else:
        assert adapter._get_pipeline() is pipeline
        assert adapter.detector_input_limit == 2560
    assert received["paddlex_config"]["SubModules"]["TextDetection"] == {"max_side_limit": 2560}
    assert received["engine_config"]["providers"] == ["CPUExecutionProvider"]


@pytest.mark.parametrize("use_dml", [False, True])
def test_detector_limit_preserves_paddlex_config(
    monkeypatch: pytest.MonkeyPatch, use_dml: bool
) -> None:
    base = {
        "text_type": "general",
        "SubModules": {
            "TextDetection": {"limit_type": "min"},
            "TextRecognition": {"batch_size": 6},
        },
    }
    monkeypatch.setitem(pipeline_session.sys.modules, "paddleocr", SimpleNamespace(PaddleOCR=dict))
    monkeypatch.setitem(
        pipeline_session.sys.modules,
        "paddlex.inference",
        SimpleNamespace(load_pipeline_config=lambda name: base),
    )
    kwargs = load_profile_spec(CANONICAL_PROFILE_PATH).paddle_kwargs(
        use_dml=use_dml, device_id=0, profile_file_prefix="test", detector_limit=2560
    )
    result = pipeline_session._default_paddle_pipeline(**kwargs)
    config = result["paddlex_config"]
    assert config["text_type"] == "general"
    detection = config["SubModules"]["TextDetection"]
    assert detection["limit_type"] == "min"
    assert detection["max_side_limit"] == 2560
    assert config["SubModules"]["TextRecognition"]["batch_size"] == 6
    assert result["engine_config"] == kwargs["engine_config"]
    assert "max_side_limit" not in base["SubModules"]["TextDetection"]
    if use_dml:
        assert detection["engine_config"]["session_options"]["profile_file_prefix"] == "test_det"
