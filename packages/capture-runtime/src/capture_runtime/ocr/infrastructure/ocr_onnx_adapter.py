"""Standalone Text recognition engine adapter.

The adapter deliberately owns its dependency and model probes. It never imports a host
application package, never downloads during extraction, and reports the exact missing runtime
asset instead of substituting deterministic content.
"""

from __future__ import annotations

import importlib.util
import tempfile
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from capture_runtime.contracts import OcrProvenance
from capture_runtime.ocr.application.use_cases import OrderPageRegions, VerifyExecutionEvidence
from capture_runtime.ocr.domain import UnwrittenLine
from capture_runtime.ocr.domain.page.reading_order import ReadingPlan
from capture_runtime.ocr.infrastructure.native_error_text import native_error_text
from capture_runtime.ocr.infrastructure.ocr_alignment import (
    AlignmentCollector,
    AlignmentContractError,
    AlignmentRecord,
)
from capture_runtime.ocr.infrastructure.ocr_composite_regions import CompositeSplit
from capture_runtime.ocr.infrastructure.ocr_execution_evidence import (
    OcrExecutionEvidence,
    OcrExecutionEvidenceAdapter,
    OcrExecutionEvidenceError,
    OcrExecutionEvidenceFailure,
    OcrInferenceCleanupError,
    PaddleOcrExecutionEvidenceAdapter,
)
from capture_runtime.ocr.infrastructure.ocr_execution_proof import (
    OcrExecutionDeviceProofV1,
    OcrExecutionProofContextV1,
    OcrPipelineConstructionProofV1,
)
from capture_runtime.ocr.infrastructure.ocr_paddle_normalization import (
    PaddleNormalizedResult,
    PaddleResultNormalizationError,
    compose_aligned_regions,
    normalize_paddle_results,
    paddle_results_found_no_text,
    paddle_results_sequence,
)
from capture_runtime.ocr.infrastructure.ocr_page_result import (
    OcrLayoutEvidence,
    OcrRegion,
    OcrTextResult,
    VerticalReader,
)
from capture_runtime.ocr.infrastructure.ocr_page_turning import result_as_given
from capture_runtime.ocr.infrastructure.ocr_pipeline_session import (
    AdapterMapSource,
    OcrPipelineSession,
    OcrPipelineSpec,
    ReusableOcrSession,
)
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    NativeOcrAdapterMapLease,
    OcrExecutionPlan,
    OcrSelectionDeviceProofV1,
)
from capture_runtime.ocr.infrastructure.ocr_profile import (
    TEXT_RECOGNITION_REQUIRED_MODEL_FILES,
    OcrProfileSpec,
    load_profile_spec,
    validate_model_artifacts,
)
from capture_runtime.ocr.infrastructure.ocr_region_lineage import (
    RegionSource,
    validate_region_sources,
)
from capture_runtime.ocr.infrastructure.ocr_upright_page import UprightPage
from capture_runtime.ocr.infrastructure.ocr_vertical_routing import (
    PageRoute,
    VerticalLayoutError,
    VerticalReaderAssetError,
    VerticalReaderDeviceError,
    characters,
    reader_result_reason,
    route_reason,
    vertical_reader_directory,
    vertical_share,
)
from capture_runtime.provisioning.infrastructure._engine_download_cache import default_cache_root
from capture_runtime.worker_probe import (
    EngineProbe,
    EngineRuntimeUnavailableError,
    directory_digest,
)
from capture_runtime.worker_stage_policy import (
    ocr_probe_providers_stage,
    ocr_probe_readiness_stage,
    ocr_provider_evidence_stage,
    ocr_stage_failure,
    sanitize_worker_stage,
)


def _load_ocr_profile(model_dir: Path) -> OcrProfileSpec:
    profile = load_profile_spec(model_dir / "pipeline.json")
    validate_model_artifacts(model_dir, profile)
    return profile


def _png_dimensions(image_png: bytes) -> tuple[int, int] | tuple[None, None]:
    try:
        from PIL import Image

        with Image.open(BytesIO(image_png)) as image:
            width, height = image.size
            if width > 0 and height > 0:
                return width, height
    except Exception:
        pass
    return None, None


class OnnxOcrAdapter:
    """PaddleOCR DML-first session with no separate CPU-only retry."""

    def __init__(
        self,
        model_dir: Path,
        *,
        execution_plan: OcrExecutionPlan | None = None,
        pipeline_factory: Callable[..., Any] | None = None,
        alignment_collector_factory: Callable[[Any], Any] | None = None,
        provider_resolver: Callable[[], list[str]] | None = None,
        provider_evidence_adapter: OcrExecutionEvidenceAdapter | None = None,
        stage_reporter: Callable[[str], None] | None = None,
        adapter_map_resolver: Callable[[], tuple[str, str] | tuple[str, str, bool]] | None = None,
        adapter_map_lease_factory: Callable[[], NativeOcrAdapterMapLease] | None = None,
        selection_proof: Any | None = None,
        execution_proof_context: OcrExecutionProofContextV1 | None = None,
        source_sha256: str | None = None,
        requested_page_scope: tuple[int, ...] | None = None,
        runtime_sha256: str | None = None,
        vertical_reader_factory: Callable[[], VerticalReader] | None = None,
        vertical_reader_dir: Path | None = None,
        reusable_session: ReusableOcrSession | None = None,
    ) -> None:
        self.model_dir = model_dir
        # Where the optional vertical reader unit is installed; without it the
        # reader is looked for inside the OCR model directory, as before it
        # became optional.
        self._order_regions = OrderPageRegions()
        self._verify_evidence = VerifyExecutionEvidence()
        self._vertical_reader_dir = vertical_reader_dir
        # A page would have gone to the vertical reader, but it is not installed.
        self.vertical_reader_wanted = False
        self._vertical_reader_factory = vertical_reader_factory
        self._vertical_reader: VerticalReader | None = None
        adapter_map = AdapterMapSource.for_plan(
            execution_plan, adapter_map_resolver, adapter_map_lease_factory
        )
        self.execution_plan = execution_plan
        self.device_id = None if execution_plan is None else execution_plan.dml_device_id
        self._pipeline_factory = pipeline_factory
        # Injected predictors may omit PaddleX internals, which the page orientation
        # needs too. Production canonical predictors must support collection; attachment
        # errors never fall back.
        self._alignment_collector_factory = alignment_collector_factory or (
            AlignmentCollector if pipeline_factory is None else None
        )
        self._provider_resolver = provider_resolver
        self._stage_reporter = stage_reporter
        self._profile_file_prefix = (
            Path(tempfile.gettempdir()) / f"capture-runtime-ocr-{uuid4().hex}"
        )
        self._provider_evidence_adapter = provider_evidence_adapter or (
            PaddleOcrExecutionEvidenceAdapter(
                self._profile_file_prefix,
                stage_reporter=stage_reporter,
            )
        )
        self._profile = _load_ocr_profile(model_dir)
        if execution_proof_context is None and runtime_sha256 is not None:
            if execution_plan is None or execution_plan.worker_sha256 is None:
                raise ValueError("OCR execution proof requires a retained worker identity")
            if source_sha256 is None:
                raise ValueError("OCR execution proof requires a source identity")
            model_digest = directory_digest(model_dir, TEXT_RECOGNITION_REQUIRED_MODEL_FILES)
            execution_proof_context = OcrExecutionProofContextV1(
                source_sha256=source_sha256,
                requested_page_scope=requested_page_scope,
                runtime_sha256=runtime_sha256,
                worker_sha256=execution_plan.worker_sha256,
                model_sha256=model_digest.removeprefix("sha256:"),
                profile_id=self._profile.profile_id,
                profile_spec_sha256=self._profile.profile_spec_sha256,
                contract_set_sha256=execution_plan.contract_set_sha256,
            )
        self._pipeline_session = OcrPipelineSession(
            OcrPipelineSpec(
                model_dir=model_dir,
                profile=self._profile,
                execution_plan=execution_plan,
                vertical_reader_dir=vertical_reader_dir,
                profile_file_prefix=self._profile_file_prefix,
            ),
            adapter_map=adapter_map,
            report_stage=self._report_stage,
        )
        self._device = "directml"
        self._warning: str | None = None
        self._model_digest: str | None = None
        self._execution_evidence: OcrExecutionEvidence | None = None
        self._execution_evidence_finalized = False
        # The evidence was closed by a run without text, so the recognition sessions
        # never ran and are unproven; such a pipeline is not reused.
        self._recognition_unproven = False
        self._execution_proof: OcrExecutionDeviceProofV1 | None = None
        self._construction_proof: OcrPipelineConstructionProofV1 | None = None
        self._selection_proof = selection_proof
        self._execution_proof_context = execution_proof_context
        self._cleanup_pending = False
        self._lock = Lock()
        if reusable_session is not None:
            self.adopt_session(reusable_session)

    @property
    def detector_input_limit(self) -> int | None:
        return self._pipeline_session.detector_input_limit

    def adopt_session(self, session: ReusableOcrSession) -> None:
        """Take ownership before extraction. A proof binds this run's own sessions.

        Whatever this adapter held before is released, so it never owns two pipelines:
        adopting releases the held pipeline first.
        """
        self._vertical_reader = None
        if self._pipeline_session.adopt(
            session, reuse_allowed=self._execution_proof_context is None
        ):
            self._model_digest = session.model_digest
            self._vertical_reader = session.vertical_reader

    def close(self) -> None:
        """Release even a retained pipeline whose adapter check never completed."""
        self._vertical_reader = None
        self._pipeline_session.release()

    def reusable_session(self) -> ReusableOcrSession | None:
        """This run's pipeline for the worker's next run, once its execution is evidenced."""

        if (
            self._cleanup_pending
            or self._execution_proof_context is not None
            or self._recognition_unproven
            or (
                self._device != "cpu"
                and (not self._execution_evidence_finalized or self._execution_evidence is None)
            )
        ):
            return None
        return self._pipeline_session.hand_off(
            device=self._device,
            warning=self._warning,
            evidence=self._execution_evidence,
            model_digest=self._model_digest,
            vertical_reader=self._vertical_reader,
        )

    def provenance(self) -> OcrProvenance:
        """Return identity only after the selected provider is evidenced.

        A DML provider list is configuration, not execution evidence.  The
        evidence adapter is finalized by :meth:`extract_png` after prediction;
        this method must not create a pipeline or imply that a prediction ran.
        """

        providers = self._providers()
        if "DmlExecutionProvider" in providers:
            if (
                not self._execution_evidence_finalized
                or self._execution_evidence is None
                or self._execution_evidence.dml_node_count < 1
            ):
                raise EngineRuntimeUnavailableError(
                    "DML provenance is available only after OCR prediction and "
                    "execution evidence finalization."
                )
            device = "directml"
        else:
            device = "cpu"
        if self._model_digest is None:
            self._model_digest = directory_digest(
                self.model_dir, TEXT_RECOGNITION_REQUIRED_MODEL_FILES
            )
        return OcrProvenance(
            status="resolved",
            engine="text-recognition",
            model=self._profile.model,
            model_digest=self._model_digest,
            device=device,
            profile_id=self._profile.profile_id,
            profile_spec_sha256=self._profile.profile_spec_sha256,
        )

    def _report_stage(self, stage: str) -> None:
        safe_stage = sanitize_worker_stage(stage)
        if safe_stage is not None and self._stage_reporter is not None:
            self._stage_reporter(safe_stage)

    def probe(self) -> EngineProbe:
        self._report_stage("ocr-probe-modules-start")
        missing_modules = [
            module
            for module in ("onnxruntime", "paddleocr")
            if importlib.util.find_spec(module) is None
            and not (self._pipeline_factory is not None and self._provider_resolver is not None)
        ]
        self._report_stage(ocr_probe_readiness_stage("modules", len(missing_modules)))
        missing_files = [
            relative
            for relative in TEXT_RECOGNITION_REQUIRED_MODEL_FILES
            if not (self.model_dir / relative).is_file()
        ]
        self._report_stage(ocr_probe_readiness_stage("assets", len(missing_files)))
        code_ready = not missing_modules
        assets_ready = not missing_files
        code_detail = (
            "Missing Text recognition dependencies: " + ", ".join(missing_modules)
            if missing_modules
            else None
        )
        assets_detail = (
            "Missing Text recognition model assets: " + ", ".join(missing_files)
            if missing_files
            else None
        )
        if missing_modules:
            detail = code_detail or "Text recognition dependencies are unavailable."
        elif missing_files:
            detail = assets_detail or "Text recognition model assets are unavailable."
        else:
            try:
                providers = self._providers()
            except Exception as error:
                self._report_stage("ocr-probe-providers-error")
                return EngineProbe(False, True, True, f"Provider probe failed: {error}")
            self._report_stage(
                ocr_probe_providers_stage(
                    len(providers),
                    cpu="CPUExecutionProvider" in providers,
                    dml="DmlExecutionProvider" in providers,
                )
            )
            if "CPUExecutionProvider" not in providers:
                return EngineProbe(
                    False,
                    True,
                    True,
                    "CPUExecutionProvider is required for deterministic fallback.",
                )
            detail = (
                "OCR DML-first session with CPU execution-provider support is ready."
                if "DmlExecutionProvider" in providers
                else "DmlExecutionProvider is unavailable; CPU OCR fallback is ready."
            )
        return EngineProbe(
            code_ready and assets_ready,
            code_ready,
            assets_ready,
            detail,
            code_detail=code_detail,
            assets_detail=assets_detail,
        )

    def extract_png(self, image_png: bytes) -> OcrTextResult:
        with self._lock:
            if self._recognition_unproven:
                raise EngineRuntimeUnavailableError(
                    "The OCR session ended without running its recognition models."
                )
            self._retry_pending_cleanup()
            return self._extract_png_locked(image_png)

    def _retry_pending_cleanup(self) -> None:
        if not self._cleanup_pending:
            return
        cleanup_error = self._abort_provider_evidence(None)
        if cleanup_error is not None:
            raise OcrInferenceCleanupError(
                primary_code="ocr_profile_cleanup_retry_failed",
                cleanup_error=cleanup_error,
            )

    def _abort_provider_evidence(self, pipeline: Any | None) -> OcrExecutionEvidenceError | None:
        abort = getattr(self._provider_evidence_adapter, "abort", None)
        if not callable(abort):
            self._cleanup_pending = False
            self._reset_after_abort()
            return None
        try:
            abort(pipeline)
        except OcrExecutionEvidenceError as error:
            self._cleanup_pending = True
            return error
        except Exception:
            self._cleanup_pending = True
            return OcrExecutionEvidenceError(
                [OcrExecutionEvidenceFailure("profile_cleanup_failed")],
                cleanup_verified=False,
            )
        self._cleanup_pending = False
        self._reset_after_abort()
        return None

    def _pipeline_with_open_profiles(self) -> Any | None:
        """The held pipeline while its sessions still write execution profiles.

        A DirectML pipeline this run constructed profiles from its construction
        until its evidence is finalized. A pipeline taken over from an earlier run
        was finalized there, and a CPU pipeline never profiles.
        """

        if self._device == "cpu" or self._execution_evidence_finalized:
            return None
        return self._pipeline_session.pipeline

    def _reset_after_abort(self) -> None:
        self.close()
        self._execution_evidence = None
        self._execution_evidence_finalized = False
        self._execution_proof = None

    def execution_proof(self) -> OcrExecutionDeviceProofV1 | None:
        """Return the validated private receipt, if this run requested one."""

        return self._execution_proof

    def _finalize_execution_proof(self) -> None:
        """Bind finalized ORT evidence to the retained plan and run identities."""

        if self._execution_proof_context is None:
            return
        plan = self.execution_plan
        evidence = self._execution_evidence
        construction = self._construction_proof
        if plan is None or evidence is None or construction is None:
            raise EngineRuntimeUnavailableError(
                "OCR execution proof is missing retained plan construction evidence."
            )
        if plan.mode.value != "gpu" or plan.identity is None:
            raise EngineRuntimeUnavailableError("OCR execution proof requires a retained GPU plan")
        selection_proof = self._selection_proof
        if selection_proof is None:
            selection_proof = OcrSelectionDeviceProofV1(
                identity=plan.identity,
                high_performance_rank=plan.high_performance_rank,
                dml_device_id=plan.dml_device_id,
                adapter_map_sha256=plan.adapter_map_sha256,
                plan_sha256=plan.plan_sha256,
            )
        if not isinstance(selection_proof, OcrSelectionDeviceProofV1):
            raise EngineRuntimeUnavailableError("OCR execution selection proof is invalid")
        context = self._execution_proof_context
        if (
            context.profile_id != self._profile.profile_id
            or context.profile_spec_sha256 != self._profile.profile_spec_sha256
            or context.model_sha256 != (self._model_digest or "").removeprefix("sha256:")
        ):
            raise EngineRuntimeUnavailableError(
                "OCR execution proof model/profile identity drifted"
            )
        try:
            proof = OcrExecutionDeviceProofV1.build(
                plan=plan,
                selection_proof=selection_proof,
                construction=construction,
                evidence=evidence,
                context=context,
            )
            proof.validate_against(plan)
            proof.validate_context(context)
        except (TypeError, ValueError) as error:
            raise EngineRuntimeUnavailableError(
                "OCR execution proof failed closed after DML evidence"
            ) from error
        self._execution_proof = proof

    def finish_without_recognition(self) -> OcrProvenance:
        """Close the evidence of a run in which no page had text, and return its provenance.

        No page ran the recognition models, so only the sessions that ran (text
        detection) can be evidenced, and each of them must show DirectML execution on
        the selected device. The pipeline is not kept for reuse: its recognition
        sessions are still unproven. A run that records an execution proof still
        requires evidence from every session.
        """

        with self._lock:
            if self._device != "cpu" and not self._execution_evidence_finalized:
                self._finish_evidence_without_recognition()
            return self.provenance()

    def discard_open_evidence(self) -> None:
        """End the profiling of a run that stopped before its evidence was closed.

        Between pages without text the evidence stays open, so a cancellation or a
        failure outside this adapter would leave its profile files behind. The run
        already ends with its own error; a failed cleanup does not replace it.
        """

        with self._lock:
            pipeline = self._pipeline_with_open_profiles()
            if pipeline is not None:
                self._abort_provider_evidence(pipeline)

    def _finish_evidence_without_recognition(self) -> None:
        pipeline = self._pipeline_session.pipeline
        ran_sessions_only = self._execution_proof_context is None
        try:
            self._finalize_provider_evidence(pipeline, ran_sessions_only=ran_sessions_only)
        except Exception as error:
            replacement = self._inference_failure(error, "provider-evidence")
            if replacement is error:
                raise
            raise replacement from error
        self._recognition_unproven = ran_sessions_only

    def _finalize_provider_evidence(
        self, pipeline: Any, *, ran_sessions_only: bool = False
    ) -> None:
        self._report_stage("ocr-provider-evidence-start")
        finalize = getattr(self._provider_evidence_adapter, "finalize", None)
        if not callable(finalize):
            raise EngineRuntimeUnavailableError(
                "DML execution evidence finalization is unavailable."
            )
        evidence = (
            finalize(pipeline, ran_sessions_only=True) if ran_sessions_only else finalize(pipeline)
        )
        if not self._verify_evidence.execute(evidence):
            raise EngineRuntimeUnavailableError(
                "DML execution evidence contained zero assigned DML nodes."
            )
        self._execution_evidence = evidence
        self._execution_evidence_finalized = True
        if self._model_digest is None:
            self._model_digest = directory_digest(
                self.model_dir, TEXT_RECOGNITION_REQUIRED_MODEL_FILES
            )
        self._finalize_execution_proof()
        self._report_stage(
            ocr_provider_evidence_stage(
                self._execution_evidence.dml_node_count,
                self._execution_evidence.cpu_node_count,
            )
        )

    def _inference_failure(self, error: Exception, failure_stage: str) -> Exception:
        """The exception to raise for a failure before the page result is built.

        Returns ``error`` itself when it is raised unchanged.
        """

        self._report_stage(ocr_stage_failure(failure_stage, error))
        if self._device == "cpu":
            return error
        cleanup_error = self._abort_provider_evidence(self._pipeline_with_open_profiles())
        primary_code = {
            "pipeline-create": "ocr_pipeline_init_failed",
            "predict": "ocr_prediction_failed",
            "provider-evidence": "ocr_execution_evidence_failed",
        }.get(failure_stage, "ocr_inference_failed")
        if cleanup_error is not None:
            return OcrInferenceCleanupError(primary_code=primary_code, cleanup_error=cleanup_error)
        if isinstance(error, OcrExecutionEvidenceError):
            return error
        return EngineRuntimeUnavailableError(
            "DirectML OCR execution failed while a GPU provider was available; "
            "a separate CPU-only pipeline retry is disabled: "
            f"{native_error_text(error)}"
        )

    def _extract_png_locked(self, image_png: bytes) -> OcrTextResult:
        self._report_stage("ocr-probe-start")
        probe = self.probe()
        if not probe.ready:
            raise EngineRuntimeUnavailableError(probe.detail)
        self._report_stage("ocr-probe-complete")
        failure_stage = "pipeline-create"
        try:
            self._report_stage("ocr-pipeline-create-start")
            pipeline = self._get_pipeline()
            self._report_stage("ocr-pipeline-create-complete")
            failure_stage = "predict"
            self._report_stage("ocr-predict-start")
            page, results, alignment_records = self._recognize(pipeline, image_png)
            self._report_stage("ocr-predict-complete")
            evidence_pending = False
            if self._device != "cpu" and not self._execution_evidence_finalized:
                if paddle_results_found_no_text(results):
                    # Nothing was detected, so the recognition models did not run and
                    # their evidence cannot be read yet; the first page that runs them
                    # closes the evidence for this page too.
                    evidence_pending = True
                else:
                    failure_stage = "provider-evidence"
                    self._finalize_provider_evidence(pipeline)
        except Exception as error:
            replacement = self._inference_failure(error, failure_stage)
            if replacement is error:
                raise
            raise replacement from error
        result_failure_code = "ocr_provenance_failed"
        try:
            model_digest = self._cached_model_digest()
            raster_width, raster_height = _png_dimensions(page.image_png)
            if alignment_records is not None:
                result_failure_code = "ocr_composite_split_failed"
                results = self._canonical_alignment_results(results, alignment_records)
            normalized = normalize_paddle_results(
                results,
                raster_width=raster_width,
                raster_height=raster_height,
            )
            result_failure_code = "ocr_composite_split_failed"
            layout_regions, sources, splits = compose_aligned_regions(
                normalized, alignment_records, raster_width, raster_height
            )
            result_failure_code = "ocr_reading_order_failed"
            regions, text, layout_evidence, reading_plan = self._ordered_layout(
                layout_regions, sources, splits, normalized
            )
            result_failure_code = "ocr_vertical_reader_failed"
            page_route, regions, text, layout_evidence = self._vertical_page(
                page.image_png,
                normalized.regions,
                reading_plan,
                (regions, text, layout_evidence),
            )
            result_failure_code = "ocr_unwritten_lines_failed"
            unwritten_lines: tuple[UnwrittenLine, ...] = ()
            read_vertically = page_route is not None and page_route.reader == "vertical"
            if regions and raster_width is not None and not read_vertically:
                unwritten_lines = _unwritten_lines(page, regions, alignment_records)
            result_failure_code = "ocr_provenance_failed"
            result = self._page_result(
                (text, regions),
                (raster_width, raster_height),
                (layout_evidence, page_route),
                evidence_pending,
                model_digest,
            )
            result = replace(result, unwritten_lines=unwritten_lines)
            return result_as_given(result, page.turn)
        except Exception as error:
            replacement = self._page_result_failure(error, result_failure_code)
            if replacement is error:
                raise
            raise replacement from error

    def _page_result_failure(self, error: Exception, failure_code: str) -> Exception:
        """The exception to raise for a failure while the page result is built.

        Returns ``error`` itself when it is raised unchanged.
        """

        if isinstance(error, VerticalReaderDeviceError):
            # The page fails as when the regular pipeline's own evidence fails.
            return self._inference_failure(
                EngineRuntimeUnavailableError(str(error)), "provider-evidence"
            )
        if isinstance(error, PaddleResultNormalizationError):
            self._report_stage(ocr_stage_failure("normalize", error))
            failure_code = error.primary_code
        cleanup_error = self._abort_provider_evidence(self._pipeline_with_open_profiles())
        if cleanup_error is not None:
            return OcrInferenceCleanupError(primary_code=failure_code, cleanup_error=cleanup_error)
        return error

    def _cached_model_digest(self) -> str:
        # An adopted session already has a digest; this page must not replace it.
        if self._model_digest is None:
            self._model_digest = directory_digest(
                self.model_dir, TEXT_RECOGNITION_REQUIRED_MODEL_FILES
            )
        return self._model_digest

    def _canonical_alignment_results(
        self, results: Any, alignment_records: tuple[AlignmentRecord, ...]
    ) -> list[Any]:
        sequenced = paddle_results_sequence(results)
        if len(sequenced) != 1 or any(record.page_index != 0 for record in alignment_records):
            raise AlignmentContractError(
                "OCR alignment requires the canonical single-PNG, single-result path."
            )
        return sequenced

    def _ordered_layout(
        self,
        layout_regions: tuple[OcrRegion, ...],
        sources: tuple[RegionSource, ...],
        splits: tuple[CompositeSplit, ...],
        normalized: PaddleNormalizedResult,
    ) -> tuple[tuple[OcrRegion, ...], str, OcrLayoutEvidence | None, ReadingPlan]:
        reading_plan = self._order_regions.execute(
            layout_regions, raw_source_slots=normalized.source_slots if not splits else None
        )
        regions = tuple(layout_regions[index] for index in reading_plan.order)
        ordered_sources = tuple(sources[index] for index in reading_plan.order)
        validate_region_sources(
            normalized.regions, normalized.source_slots, regions, ordered_sources
        )
        text = reading_plan.text if reading_plan.applied or splits else normalized.text
        return (
            regions,
            text,
            OcrLayoutEvidence(
                reading_plan,
                ordered_sources,
                splits,
                normalized.regions,
                normalized.source_slots,
            ),
            reading_plan,
        )

    def _vertical_page(
        self,
        image_png: bytes,
        first_pass: tuple[OcrRegion, ...],
        reading_plan: ReadingPlan,
        ordered: tuple[tuple[OcrRegion, ...], str, OcrLayoutEvidence | None],
    ) -> tuple[PageRoute | None, tuple[OcrRegion, ...], str, OcrLayoutEvidence | None]:
        regions, text, layout_evidence = ordered
        page_route, vertical_regions = self._read_vertical_page(image_png, first_pass, reading_plan)
        if vertical_regions is not None:
            regions = vertical_regions
            text = "\n".join(region.text for region in regions)
            layout_evidence = None
        return page_route, regions, text, layout_evidence

    def _page_result(
        self,
        page: tuple[str, tuple[OcrRegion, ...]],
        raster: tuple[int | None, int | None],
        layout: tuple[OcrLayoutEvidence | None, PageRoute | None],
        evidence_pending: bool,
        digest: str,
    ) -> OcrTextResult:
        text, regions = page
        raster_width, raster_height = raster
        layout_evidence, page_route = layout
        return OcrTextResult(
            text=text,
            device=self._device,
            model=self._profile.model,
            digest=digest,
            warning=self._warning,
            regions=regions,
            raster_width=raster_width,
            raster_height=raster_height,
            region_confidences=tuple(
                region.confidence for region in regions if region.confidence is not None
            ),
            profile_id=self._profile.profile_id,
            profile_spec_sha256=self._profile.profile_spec_sha256,
            layout_evidence=layout_evidence,
            page_route=page_route,
            provenance=None
            if evidence_pending
            else OcrProvenance(
                status="resolved",
                engine="text-recognition",
                model=self._profile.model,
                model_digest=digest,
                device=self._device,
                profile_id=self._profile.profile_id,
                profile_spec_sha256=self._profile.profile_spec_sha256,
            ),
            execution_evidence_pending=evidence_pending,
        )

    def _read_vertical_page(
        self,
        image_png: bytes,
        first_pass: tuple[OcrRegion, ...],
        reading_plan: ReadingPlan,
    ) -> tuple[PageRoute | None, tuple[OcrRegion, ...] | None]:
        """Read a vertical-dominant page with the whole-page reader, when one is installed.

        Returns the routing record and the reader's regions in its reading order,
        or no regions when the page stays with the regular pipeline. A reader that
        cannot be loaded or fails in inference fails the page; a page it cannot
        lay out, or reads far shorter than the first pass, keeps the first pass.
        """

        measure = vertical_share(first_pass)
        if self._vertical_reader_factory is None and self._reader_directory() is None:
            # Not installed: the page keeps its first pass. Remember that the
            # reader would have run, so the host can offer the optional unit.
            if route_reason(measure, treated_as_vertical=bool(reading_plan.articles)) is None:
                self.vertical_reader_wanted = True
            return None, None

        def route(reader: str, reason: str, lines: tuple[OcrRegion, ...] | None) -> PageRoute:
            return PageRoute(
                reader=reader,
                reason=reason,
                vertical_share=measure.share,
                tall_boxes=measure.tall_boxes,
                first_pass_characters=measure.characters,
                kana_share=measure.kana_share,
                reader_characters=(
                    None if lines is None else sum(characters(line.text) for line in lines)
                ),
                reader_lines=None if lines is None else len(lines),
                recognizer_device=getattr(self._vertical_reader, "recognizer_device", None),
                derived_recognizers=getattr(self._vertical_reader, "derived_recognizers", None),
            )

        reason = route_reason(measure, treated_as_vertical=bool(reading_plan.articles))
        if reason is not None:
            return route("regular", reason, None), None
        if self._vertical_reader is None:
            self._vertical_reader = self._create_vertical_reader()
        try:
            lines = self._vertical_reader.read_png(image_png)
        except VerticalLayoutError:
            return route("regular", "reader_layout_failed", None), None
        regions = tuple(
            OcrRegion(text, line.confidence, line.polygon)
            for line in lines
            if (text := line.text.strip())
        )
        reason = reader_result_reason(measure.characters, [region.text for region in regions])
        if reason is not None:
            return route("regular", reason, regions), None
        return route("vertical", "vertical_dominant", regions), regions

    def _reader_directory(self) -> Path | None:
        if self._vertical_reader_dir is not None:
            return self._vertical_reader_dir if self._vertical_reader_dir.is_dir() else None
        return vertical_reader_directory(self.model_dir)

    def _create_vertical_reader(self) -> VerticalReader:
        if self._vertical_reader_factory is not None:
            return self._vertical_reader_factory()
        directory = self._reader_directory()
        if directory is None:
            raise EngineRuntimeUnavailableError("The vertical reader is not installed.")
        try:
            return self._load_vertical_reader(directory)
        except VerticalReaderDeviceError:
            raise
        except VerticalReaderAssetError as error:
            raise EngineRuntimeUnavailableError(str(error)) from error
        except EngineRuntimeUnavailableError as error:
            # The adapter map could not be read, or the selected adapter changed.
            raise VerticalReaderDeviceError(str(error)) from error
        except Exception as error:
            raise EngineRuntimeUnavailableError(
                f"The vertical reader could not be loaded: {type(error).__name__}."
            ) from error

    def _load_vertical_reader(self, directory: Path) -> VerticalReader:
        """Create the reader on the regular pipeline's device, with no CPU retry."""

        from capture_runtime.ocr.infrastructure.ocr_vertical_reader import VerticalPageReader

        cache_root = default_cache_root()
        if self._device == "cpu":
            return VerticalPageReader(directory, dml_device_id=None, cache_root=cache_root)
        if self.device_id is None:
            raise VerticalReaderDeviceError("The OCR compute plan has no DirectML device id.")
        # The device id names the selected adapter only while the adapter map is
        # unchanged, so the map is checked around these sessions' creation too.
        pipelines = self._pipeline_session
        with pipelines.adapter_map_lease() as lease:
            before_map = pipelines.check_adapter_map(lease)
            reader = VerticalPageReader(
                directory, dml_device_id=self.device_id, cache_root=cache_root
            )
            pipelines.check_adapter_map(lease, before_map)
        return reader

    def _providers(self) -> list[str]:
        if self._provider_resolver is not None:
            return list(self._provider_resolver())
        import onnxruntime as ort

        return list(ort.get_available_providers())

    def _get_pipeline(self) -> Any:
        pipelines = self._pipeline_session
        if pipelines.pipeline is not None:
            return pipelines.pipeline
        if pipelines.adopted is not None:
            reusable = pipelines.take_over()
            self._device = reusable.device
            self._warning = reusable.warning
            self._execution_evidence = reusable.evidence
            self._execution_evidence_finalized = reusable.evidence is not None
            return reusable.pipeline
        if self.execution_plan is None:
            raise EngineRuntimeUnavailableError(
                "OCR pipeline construction requires a retained compute plan"
            )
        plan = self.execution_plan
        return self._create_pipeline(plan, self._select_execution_provider(plan))

    def _select_execution_provider(self, plan: OcrExecutionPlan) -> bool:
        """Whether the pipeline runs on DirectML; CPU only where the plan allows it."""

        providers = self._providers()
        use_dml = self._device != "cpu" and "DmlExecutionProvider" in providers
        if plan.mode.value == "gpu" and not use_dml:
            raise EngineRuntimeUnavailableError(
                "retained OCR GPU plan cannot be satisfied by the worker provider set"
            )
        if plan.mode.value == "cpu-fallback":
            use_dml = False
        if not use_dml:
            self._device = "cpu"
            if self._warning is None and "DmlExecutionProvider" not in providers:
                self._warning = "DmlExecutionProvider is unavailable; CPU OCR fallback was used."
        if use_dml and self.device_id is None:
            raise EngineRuntimeUnavailableError("OCR execution plan has no device id")
        return use_dml

    def _create_pipeline(self, plan: OcrExecutionPlan, use_dml: bool) -> Any:
        """Check the adapter map, construct, check it again, then prepare the evidence.

        The pipeline is held from construction on: when a later step fails, the run's
        failure path ends the evidence first and then releases the pipeline.
        """

        pipelines = self._pipeline_session
        with pipelines.adapter_map_lease() as lease:
            if use_dml:
                self._report_stage("ocr-native-map-before")
            before_map = pipelines.check_adapter_map(lease)
            pipeline = pipelines.create(self._pipeline_factory, use_dml=use_dml, lease=lease)
            if use_dml:
                self._report_stage("ocr-native-map-after")
            after_map = pipelines.check_adapter_map(lease, before_map)
            if (
                self._execution_proof_context is not None
                and before_map is not None
                and after_map is not None
                and before_map.factory_current
                and after_map.factory_current
            ):
                self._construction_proof = OcrPipelineConstructionProofV1(
                    pre_adapter_luid=before_map.luid,
                    post_adapter_luid=after_map.luid,
                    pre_adapter_map_sha256=before_map.adapter_map_sha256,
                    post_adapter_map_sha256=after_map.adapter_map_sha256,
                    pre_factory_current=before_map.factory_current,
                    post_factory_current=after_map.factory_current,
                )
            if use_dml:
                self._prepare_provider_evidence(pipeline, plan.dml_device_id)
            return pipeline

    def _prepare_provider_evidence(self, pipeline: Any, expected_device_id: int | None) -> None:
        # Preparation only disables ORT's implicit fallback.  It cannot
        # establish which provider actually executed a node; that proof is
        # finalized after _predict returns.
        self._report_stage("ocr-execution-evidence-prepare")
        prepare = self._provider_evidence_adapter.prepare
        try:
            prepare(pipeline, expected_device_id=expected_device_id)
        except TypeError as error:
            # A custom adapter cannot validate a retained plan, so it
            # is not accepted on the plan path.
            raise EngineRuntimeUnavailableError(
                "OCR evidence adapter cannot validate the retained device plan"
            ) from error

    def _recognize(
        self, pipeline: Any, image_png: bytes
    ) -> tuple[UprightPage, Any, tuple[AlignmentRecord, ...] | None]:
        """Run the pipeline on the page, put upright first when it lies turned."""

        if self._alignment_collector_factory is None:
            return UprightPage(image_png), self._predict(pipeline, image_png), None
        page = self._pipeline_session.page_orientation().upright(pipeline, image_png)
        with (
            page.detection_reused(pipeline),
            self._alignment_collector_factory(pipeline) as collector,
        ):
            results = self._predict(pipeline, page.image_png)
        return page, results, collector.records

    @staticmethod
    def _predict(pipeline: Any, image_png: bytes) -> Any:
        with tempfile.NamedTemporaryFile(prefix="ocr-", suffix=".png", delete=False) as temporary:
            temporary.write(image_png)
            path = Path(temporary.name)
        try:
            return pipeline.predict(str(path))
        finally:
            path.unlink(missing_ok=True)


def _unwritten_lines(
    page: UprightPage,
    regions: tuple[OcrRegion, ...],
    records: tuple[AlignmentRecord, ...] | None,
) -> tuple[UnwrittenLine, ...]:
    """The printed lines beside the page's text; the text itself is final before this step.

    An error in here is an error of the page: an empty list would hide it.
    """

    # The rule needs numpy and OpenCV, which only the OCR worker has.
    from capture_runtime.ocr.infrastructure.ocr_unwritten_lines import find_unwritten_lines

    return find_unwritten_lines(page.gray(), regions, records)


__all__ = [
    "OnnxOcrAdapter",
]
