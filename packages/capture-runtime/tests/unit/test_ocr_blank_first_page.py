"""DirectML evidence when a fresh OCR session's first pages are blank (#518).

These run the worker's real page loop and the real OCR adapter and evidence adapter
against a Paddle pipeline double. The double behaves as PaddleOCR does on a blank page:
text detection runs, the recognition model does not, so the recognition session's
profile has no node events until a page with text has been read.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from functools import partial
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

import capture_runtime.workers.ocr_main as ocr_main
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import OcrAdapterClass
from capture_runtime.ocr.infrastructure.ocr_execution_evidence import (
    PaddleOcrExecutionEvidenceAdapter,
)
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    OcrComputePlan,
    OcrExecutionPlan,
    OcrGpuAdapter,
    OcrGpuCapabilitySnapshot,
)
from capture_runtime.ocr.infrastructure.ocr_profile import (
    CANONICAL_PROFILE_PATH,
    canonical_json_bytes,
)
from capture_runtime.ocr.infrastructure.ocr_projection import OcrPipeline, OcrProjectionError
from capture_runtime.worker_contracts import WorkerRequest
from capture_runtime.worker_probe import EngineRuntimeUnavailableError

_DML = "DmlExecutionProvider"
_CPU = "CPUExecutionProvider"
_PAGE_SIZE = 4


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
        assessment="positive-usable",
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


def _write_models(root: Path) -> None:
    profile = json.loads(CANONICAL_PROFILE_PATH.read_text(encoding="utf-8"))
    for artifact in profile["artifacts"]:
        path = root / artifact["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        data = artifact["path"].encode()
        path.write_bytes(data)
        artifact["bytes"] = len(data)
        artifact["sha256"] = hashlib.sha256(data).hexdigest()
        if artifact["path"] == "rec/ppocrv6_dict.txt":
            profile["dictionary"]["sha256"] = artifact["sha256"]
    (root / "pipeline.json").write_bytes(canonical_json_bytes(profile))


class _ProfiledSession:
    """An ONNX Runtime session double whose profile lists one node per run it executed."""

    def __init__(self, path: Path, provider: str) -> None:
        self.path = path
        self.provider = provider
        self.runs = 0
        # As in ONNX Runtime, the profile file exists from the start of the session.
        self.path.touch()

    def get_providers(self) -> list[str]:
        return [_DML, _CPU]

    def disable_fallback(self) -> None:
        return None

    def get_provider_graph_assignment_info(self) -> list[object]:
        raise RuntimeError(
            "Session configuration entry "
            "'session.record_ep_graph_assignment_info' must be set to \"1\""
        )

    def end_profiling(self) -> str:
        events = [{"cat": "Node", "args": {"provider": self.provider}}] * self.runs
        self.path.write_text(json.dumps(events), encoding="utf-8")
        return str(self.path)


class _Pipeline:
    """Text detection runs on every page; recognition only on a page where text was found."""

    def __init__(
        self,
        root: Path,
        page_texts: list[list[str]],
        *,
        detection_provider: str = _DML,
        recognition_provider: str = _DML,
        fail: bool = False,
    ) -> None:
        self.detection = _ProfiledSession(root / "ocr-profile_1.json", detection_provider)
        self.recognition = _ProfiledSession(root / "ocr-profile_2.json", recognition_provider)
        self.paddlex_pipeline = SimpleNamespace(
            text_det_model=SimpleNamespace(runner=SimpleNamespace(session=self.detection)),
            text_rec_model=SimpleNamespace(runner=SimpleNamespace(session=self.recognition)),
        )
        self._page_texts = iter(page_texts)
        self._fail = fail

    def predict(self, _source: str) -> list[dict[str, object]]:
        if self._fail:
            raise RuntimeError("DML inference failed")
        texts = next(self._page_texts)
        self.detection.runs += 1
        if texts:
            self.recognition.runs += 1
        polygon = [[0, 0], [3, 0], [3, 3], [0, 3]]
        return [
            {
                "res": {
                    "rec_texts": texts,
                    "rec_scores": [0.9] * len(texts),
                    "rec_polys": [polygon] * len(texts),
                }
            }
        ]


class _Worker:
    """The OCR worker's run operation with the real adapter over one pipeline per run."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.model_path = tmp_path / "model"
        _write_models(self.model_path)
        self.source = tmp_path / "public-fixture.pdf"
        self.source.write_bytes(b"public test fixture")
        self.pipelines: list[_Pipeline] = []
        self.progress: list[dict[str, Any]] = []
        self._monkeypatch = monkeypatch
        page = BytesIO()
        Image.new("RGB", (_PAGE_SIZE, _PAGE_SIZE), "white").save(page, format="PNG")
        self.page_png = page.getvalue()
        self._runs = 0
        monkeypatch.setattr(ocr_main, "_reusable_session", None)
        monkeypatch.setattr(ocr_main, "OnnxOcrAdapter", self._adapter)

    def _adapter(self, path: Path, **kwargs: Any) -> OnnxOcrAdapter:
        plan = kwargs["execution_plan"]
        return OnnxOcrAdapter(
            path,
            pipeline_factory=lambda **_kwargs: self.pipelines[-1],
            provider_resolver=lambda: [_DML, _CPU],
            provider_evidence_adapter=PaddleOcrExecutionEvidenceAdapter(self.root / "ocr-profile"),
            adapter_map_resolver=lambda: (plan.adapter_map_sha256, plan.identity.luid, True),
            **kwargs,
        )

    def adapter(self) -> OnnxOcrAdapter:
        return self._adapter(
            self.model_path, execution_plan=OcrExecutionPlan.from_dict(_gpu_plan_dict())
        )

    def run(
        self,
        pipeline: _Pipeline,
        pages: list[int],
        *,
        after_first_page: Callable[[Event], None] = lambda _cancellation: None,
        options: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        cancellation = Event()
        self.pipelines.append(pipeline)
        self.progress.clear()
        self._runs += 1
        self._monkeypatch.setattr(
            ocr_main,
            "_pdf_page_images",
            lambda *_args, **_kwargs: self._images(pages, partial(after_first_page, cancellation)),
        )
        return ocr_main.handle(
            WorkerRequest(
                request_id=f"ocr-blank-first-page-{self._runs}",
                operation="run",
                payload={
                    "requirementId": "text-recognition",
                    "artifactVersion": RUNTIME_VERSION,
                    "modelPath": str(self.model_path),
                    "sourcePath": str(self.source),
                    "mediaType": "application/pdf",
                    "runtimeVersion": RUNTIME_VERSION,
                    "options": {
                        "computePlan": _gpu_plan_dict(),
                        "maxPages": 30,
                        "renderScale": 2,
                        "pageNumbers": pages,
                        "pageManifest": [
                            {
                                "page": number,
                                "raster": {
                                    "width": _PAGE_SIZE,
                                    "height": _PAGE_SIZE,
                                    "scale": 2,
                                    "coordinateSystem": "pixel",
                                },
                            }
                            for number in pages
                        ],
                        **(options or {}),
                    },
                },
            ),
            cancellation,
            self._record,
        )

    def _images(
        self, pages: list[int], after_first_page: Callable[[], None]
    ) -> Iterator[tuple[int, bytes]]:
        for index, number in enumerate(pages):
            if index == 1:
                after_first_page()
            yield number, self.page_png

    def _record(self, frame: dict[str, Any]) -> None:
        pipeline = self.pipelines[-1]
        self.progress.append({**frame, "_recognitionRuns": pipeline.recognition.runs})

    def page_frames(self) -> list[tuple[int, str]]:
        return [
            (frame["page"]["page"], frame["page"]["status"])
            for frame in self.progress
            if frame["type"] == "ocr-page"
        ]


def _statuses(result: dict[str, Any]) -> list[tuple[int, str]]:
    return [(page["page"], page["status"]) for page in result["pages"]]


def test_a_blank_first_page_of_a_new_session_waits_for_the_page_that_runs_recognition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    result = worker.run(_Pipeline(tmp_path, [[], ["Page fifteen"]]), [13, 15])

    assert _statuses(result) == [(13, "empty"), (15, "recognized")]
    assert result["provenance"]["device"] == "directml"
    # Nothing is emitted before the evidence is closed by the page with text, and then
    # the held page comes first.
    assert worker.progress[0]["type"] == "ocr-header"
    assert all(frame["_recognitionRuns"] == 1 for frame in worker.progress)
    assert worker.page_frames() == [(13, "empty"), (15, "recognized")]
    assert ocr_main._reusable_session is not None
    assert not list(tmp_path.glob("ocr-profile*"))


def test_a_first_page_with_text_closes_the_evidence_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    result = worker.run(_Pipeline(tmp_path, [["Page twelve"], [], ["Page fifteen"]]), [12, 13, 15])

    assert _statuses(result) == [(12, "recognized"), (13, "empty"), (15, "recognized")]
    assert worker.page_frames() == [(12, "recognized"), (13, "empty"), (15, "recognized")]
    assert worker.progress[0]["_recognitionRuns"] == 1


def test_a_run_with_only_blank_pages_ends_without_text_and_keeps_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    result = worker.run(_Pipeline(tmp_path, [[], []]), [13, 14])
    assert result["segments"] == []
    assert _statuses(result) == [(13, "empty"), (14, "empty")]

    header = worker.progress[0]
    assert header["type"] == "ocr-header"
    assert header["provenance"]["device"] == "directml"
    assert worker.page_frames() == [(13, "empty"), (14, "empty")]
    # The recognition session never ran, so it is not reused unproven.
    assert ocr_main._reusable_session is None
    assert not list(tmp_path.glob("ocr-profile*"))


@pytest.mark.parametrize(
    "page_texts",
    [[["Page fifteen"]], [[], ["Page fifteen"]]],
    ids=["text-first", "blank-then-text"],
)
def test_a_page_with_text_still_needs_dml_evidence_from_every_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page_texts: list[list[str]]
) -> None:
    worker = _Worker(tmp_path, monkeypatch)
    pages = [13, 15][-len(page_texts) :]

    with pytest.raises(Exception, match="not associated with every OCR session"):
        worker.run(_Pipeline(tmp_path, page_texts, recognition_provider=_CPU), pages)

    assert worker.progress == []
    assert ocr_main._reusable_session is None


def test_a_run_with_only_blank_pages_still_needs_dml_evidence_from_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    with pytest.raises(Exception, match="every OCR session that ran"):
        worker.run(_Pipeline(tmp_path, [[]], detection_provider=_CPU), [13])

    assert worker.progress == []


def _cancel(cancellation: Event) -> None:
    cancellation.set()


def _fail_to_render(_cancellation: Event) -> None:
    raise ValueError("could not render PDF page 15")


@pytest.mark.parametrize(
    ("after_first_page", "expected"),
    [(_cancel, InterruptedError), (_fail_to_render, ValueError)],
    ids=["cancelled", "render-failure"],
)
def test_a_run_that_ends_while_a_blank_page_waits_leaves_no_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    after_first_page: Callable[[Event], None],
    expected: type[Exception],
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    with pytest.raises(expected):
        worker.run(
            _Pipeline(tmp_path, [[], ["Page fifteen"]]),
            [13, 15],
            after_first_page=after_first_page,
        )

    assert worker.page_frames() == []
    assert ocr_main._reusable_session is None
    assert not list(tmp_path.glob("ocr-profile*"))


def test_a_run_with_an_execution_proof_and_only_blank_pages_needs_every_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)

    with pytest.raises(Exception, match="not associated with every OCR session\\."):
        worker.run(_Pipeline(tmp_path, [[]]), [13], options={"runtimeSha256": "c" * 64})

    assert worker.progress == []
    assert not list(tmp_path.glob("ocr-profile*"))


def test_a_session_ended_without_recognition_reads_no_further_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)
    page = worker.page_png
    worker.pipelines.append(_Pipeline(tmp_path, [[], ["Page fifteen"]]))
    adapter = worker.adapter()

    assert adapter.extract_png(page).execution_evidence_pending
    adapter.finish_without_recognition()

    with pytest.raises(EngineRuntimeUnavailableError, match="without running its recognition"):
        adapter.extract_png(page)


def test_a_result_without_closed_evidence_has_no_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)
    worker.pipelines.append(_Pipeline(tmp_path, [[]]))
    adapter = worker.adapter()
    pending = adapter.extract_png(worker.page_png)

    assert pending.provenance is None
    with pytest.raises(OcrProjectionError, match="evidence is still open"):
        OcrPipeline(runtime_version=RUNTIME_VERSION).observation_provenance(pending)

    adapter.discard_open_evidence()
    assert not list(tmp_path.glob("ocr-profile*"))


def test_a_worker_restarted_after_a_failed_run_reads_a_blank_first_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _Worker(tmp_path, monkeypatch)
    with pytest.raises(Exception, match="DML inference failed"):
        worker.run(_Pipeline(tmp_path, [], fail=True), [13])
    assert ocr_main._reusable_session is None

    result = worker.run(_Pipeline(tmp_path, [[], ["Page fifteen"]]), [13, 15])

    assert _statuses(result) == [(13, "empty"), (15, "recognized")]
    assert worker.page_frames() == [(13, "empty"), (15, "recognized")]
