"""The lifecycle of the one PaddleOCR pipeline an OCR adapter holds: create, take over, release.

This component never touches execution evidence. The adapter prepares, finalizes and aborts
the evidence, and releases the pipeline here only after the evidence cleanup has returned:
the cleanup reads the pipeline's sessions, so it must run while the pipeline is still open.
"""

from __future__ import annotations

import copy
import gc
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from capture_runtime.ocr.infrastructure.ocr_detector_input_limit import detector_input_limit
from capture_runtime.ocr.infrastructure.ocr_execution_evidence import OcrExecutionEvidence
from capture_runtime.ocr.infrastructure.ocr_offline_stubs import (
    install_offline_aistudio_stubs,
    install_offline_huggingface_stubs,
)
from capture_runtime.ocr.infrastructure.ocr_page_result import VerticalReader
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    NativeOcrAdapterMapLease,
    OcrExecutionPlan,
)
from capture_runtime.ocr.infrastructure.ocr_profile import OcrProfileSpec, PaddlePipelineOptions
from capture_runtime.ocr.infrastructure.ocr_upright_page import PageOrientation
from capture_runtime.worker_probe import EngineRuntimeUnavailableError


def _default_paddle_pipeline(**kwargs: Any) -> Any:
    """Create PaddleOCR without mutating ONNX Runtime's process-global module.

    PaddleX constructs ``InferenceSession`` internally and does not expose
    ORT's constructor fallback kwarg through ``engine_config``.  The factory
    therefore leaves the vendor modules untouched; the evidence adapter
    validates every returned session's provider identity before inference and
    fails closed if ORT returned a CPU-only retry session.
    """

    install_offline_aistudio_stubs()
    install_offline_huggingface_stubs()
    from paddleocr import PaddleOCR

    paddlex_config = _per_session_profile_config(kwargs)
    # PaddleOCR replaces its entire base config when given a dictionary.
    if "paddlex_config" in kwargs:
        if paddlex_config is None:
            from paddlex.inference import load_pipeline_config

            paddlex_config = copy.deepcopy(dict(load_pipeline_config("OCR")))
        detection = kwargs["paddlex_config"]["SubModules"]["TextDetection"]
        paddlex_config["SubModules"]["TextDetection"].update(detection)
    if paddlex_config is not None:
        kwargs = {**kwargs, "paddlex_config": paddlex_config}
    return PaddleOCR(**kwargs)


# Each OCR model's ONNX Runtime session profiles under its own prefix.
_SESSION_PROFILE_SUFFIXES = {
    "TextDetection": "det",
    "TextRecognition": "rec",
    "TextLineOrientation": "textline",
}


def _per_session_profile_config(
    kwargs: Mapping[str, Any],
    load_config: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Give every OCR model session its own ORT profile prefix.

    ORT opens a session's profile file when the session is created, naming it
    ``<prefix>_<timestamp to the second>.json``. PaddleX passes one prefix to
    every model, so two sessions created within the same second open the same
    file, and the shorter profile written at the end leaves the tail of the
    longer one behind it: invalid JSON, and a failed OCR run. A per-model
    ``engine_config`` replaces the pipeline's ``session_options``, so each
    model gets ``<prefix>_<model>``; ownership by ``<prefix>_`` is unchanged.
    Returns None when the kwargs do not enable profiling.
    """

    engine_config = kwargs.get("engine_config")
    if not isinstance(engine_config, Mapping):
        return None
    session_options = engine_config.get("session_options")
    if not isinstance(session_options, Mapping) or not session_options.get("enable_profiling"):
        return None
    prefix = session_options.get("profile_file_prefix")
    if not isinstance(prefix, str) or not prefix:
        return None
    if load_config is None:
        from paddlex.inference import load_pipeline_config

        load_config = load_pipeline_config
    config = copy.deepcopy(dict(load_config("OCR")))
    sub_modules = config.get("SubModules")
    if not isinstance(sub_modules, dict):
        raise EngineRuntimeUnavailableError("PaddleX OCR pipeline config has no SubModules.")
    for name, suffix in _SESSION_PROFILE_SUFFIXES.items():
        sub_module = sub_modules.get(name)
        if sub_module is None:
            continue
        if not isinstance(sub_module, dict):
            raise EngineRuntimeUnavailableError("PaddleX OCR pipeline config is invalid.")
        model_engine_config = sub_module.get("engine_config") or {}
        if not isinstance(model_engine_config, dict):
            raise EngineRuntimeUnavailableError("PaddleX OCR pipeline config is invalid.")
        sub_module["engine_config"] = {
            **model_engine_config,
            "session_options": {**session_options, "profile_file_prefix": f"{prefix}_{suffix}"},
        }
    return config


def _native_selected_adapter_map(
    plan: OcrExecutionPlan,
    lease: NativeOcrAdapterMapLease,
) -> tuple[str, str]:
    """Resolve the retained plan against the map owned by one DXGI lease."""

    if plan.mode.value != "gpu" or plan.dml_device_id is None:
        raise EngineRuntimeUnavailableError("retained OCR plan is not a GPU plan")
    map_digest, joined = lease.adapter_map()
    selected = next((item for item in joined if item.index == plan.dml_device_id), None)
    if selected is None or selected.luid is None:
        raise EngineRuntimeUnavailableError("retained OCR adapter ordinal is unavailable")
    return map_digest, selected.luid


@dataclass(frozen=True, slots=True)
class ReusableOcrSession:
    """A pipeline whose execution was evidenced on its first run, for the worker's next run.

    Its ONNX Runtime sessions keep fallback disabled, and profiling ended when
    their DML evidence was read; a later run reuses that evidence with the same
    sessions. The plan's adapter map is still checked before each run.
    """

    model_dir: Path
    execution_plan: OcrExecutionPlan | None
    vertical_reader_dir: Path | None
    pipeline: Any
    device: str
    warning: str | None
    evidence: OcrExecutionEvidence | None
    model_digest: str | None
    vertical_reader: VerticalReader | None
    detector_input_limit: int | None
    page_orientation: PageOrientation | None = None


@dataclass(frozen=True, slots=True)
class AdapterMapSource:
    """Where the checks read the current adapter map: an injected resolver, or native leases."""

    resolver: Callable[[], tuple[str, str] | tuple[str, str, bool]] | None = None
    lease_factory: Callable[[], NativeOcrAdapterMapLease] | None = None

    def __post_init__(self) -> None:
        if self.resolver is not None and self.lease_factory is not None:
            raise ValueError("OCR adapter map resolver and lease factory are mutually exclusive")

    @classmethod
    def for_plan(
        cls,
        plan: OcrExecutionPlan | None,
        resolver: Callable[[], tuple[str, str] | tuple[str, str, bool]] | None,
        lease_factory: Callable[[], NativeOcrAdapterMapLease] | None,
    ) -> AdapterMapSource:
        """Without an injected source, a GPU plan on Windows reads DXGI through native leases."""
        return cls(
            resolver,
            lease_factory
            or (
                (lambda: NativeOcrAdapterMapLease())
                if plan is not None
                and plan.mode.value == "gpu"
                and sys.platform == "win32"
                and resolver is None
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class AdapterMapCheck:
    """The retained plan's adapter as one check found it in the current adapter map."""

    adapter_map_sha256: str
    luid: str
    # The DXGI factory that produced the map was still current.
    factory_current: bool


def _has_detector_limit(pipeline: Any, limit: int | None) -> bool:
    wrapper = getattr(pipeline, "paddlex_pipeline", None)
    inner = getattr(wrapper, "_pipeline", wrapper)
    return bool(getattr(inner, "text_det_max_side_limit", limit) == limit)


def _close_models(pipeline: Any | None, page_orientation: PageOrientation | None) -> None:
    close = getattr(pipeline, "close", None)
    try:
        if callable(close):
            close()
    finally:
        if page_orientation is not None:
            page_orientation.close()


@dataclass(frozen=True, slots=True)
class OcrPipelineSpec:
    """The pipeline one run builds; a handed-on pipeline must match its model, plan and reader."""

    model_dir: Path
    profile: OcrProfileSpec
    execution_plan: OcrExecutionPlan | None
    vertical_reader_dir: Path | None
    # ONNX Runtime profiles of a DirectML pipeline are written under this prefix.
    profile_file_prefix: Path


class OcrPipelineSession:
    """Creates, takes over and releases the one pipeline an OCR adapter holds.

    It holds at most one pipeline: the one in use (created here or taken over), or a
    handed-on one from a previous run of the warm worker that is not taken over yet.
    A handed-on pipeline is taken over only after the plan's adapter is found
    unchanged in the current adapter map; until then, releasing still closes it.
    Creating while a pipeline is held fails rather than replacing it: the adapter
    decides when to release, because the execution evidence must end first. Only
    adopting, which happens before a run starts, releases what was held.
    """

    def __init__(
        self,
        spec: OcrPipelineSpec,
        *,
        adapter_map: AdapterMapSource,
        report_stage: Callable[[str], None],
    ) -> None:
        self._spec = spec
        self._adapter_map = adapter_map
        self._report_stage = report_stage
        self._pipeline: Any | None = None
        self._adopted: ReusableOcrSession | None = None
        self._detector_input_limit: int | None = None
        self._page_orientation: PageOrientation | None = None

    @property
    def pipeline(self) -> Any | None:
        """The pipeline in use: created by this run, or taken over from the previous one."""
        return self._pipeline

    @property
    def adopted(self) -> ReusableOcrSession | None:
        """The handed-on session this run holds and has not taken over yet."""
        return self._adopted

    @property
    def detector_input_limit(self) -> int | None:
        return self._detector_input_limit

    def page_orientation(self) -> PageOrientation:
        """The orientation classifier: loaded for the first page, kept with the pipeline."""
        if self._page_orientation is None:
            self._page_orientation = PageOrientation(self._spec.model_dir)
        return self._page_orientation

    def adopt(self, session: ReusableOcrSession, *, reuse_allowed: bool) -> bool:
        """Hold a handed-on session, or close its pipeline when this run cannot use it.

        Whatever was held before is released first, so at most one pipeline is held.
        """
        self.release()
        if (
            not reuse_allowed
            or session.model_dir != self._spec.model_dir
            or session.execution_plan != self._spec.execution_plan
            or session.vertical_reader_dir != self._spec.vertical_reader_dir
        ):
            _close_models(session.pipeline, session.page_orientation)
            return False
        self._adopted = session
        self._detector_input_limit = session.detector_input_limit
        return True

    def take_over(self) -> ReusableOcrSession:
        """Use the adopted pipeline after checking the plan's adapter is still current."""

        adopted = self._adopted
        if adopted is None:
            raise EngineRuntimeUnavailableError("no handed-on OCR pipeline to take over")
        if adopted.device != "cpu":
            with self.adapter_map_lease() as lease:
                self._report_stage("ocr-native-map-before")
                self.check_adapter_map(lease)
        self._pipeline = adopted.pipeline
        self._page_orientation = adopted.page_orientation
        self._adopted = None
        return adopted

    def hand_off(
        self,
        *,
        device: str,
        warning: str | None,
        evidence: OcrExecutionEvidence | None,
        model_digest: str | None,
        vertical_reader: VerticalReader | None,
    ) -> ReusableOcrSession | None:
        """The pipeline in use, for the worker's next run; None when there is none."""

        if self._pipeline is None:
            return None
        return ReusableOcrSession(
            model_dir=self._spec.model_dir,
            execution_plan=self._spec.execution_plan,
            vertical_reader_dir=self._spec.vertical_reader_dir,
            pipeline=self._pipeline,
            detector_input_limit=self._detector_input_limit,
            device=device,
            warning=warning,
            evidence=evidence,
            model_digest=model_digest,
            vertical_reader=vertical_reader,
            page_orientation=self._page_orientation,
        )

    def release(self) -> None:
        """Close the held pipeline, even an adopted one whose adapter check never completed."""
        pipeline, page_orientation = self._pipeline, self._page_orientation
        if self._adopted is not None:
            pipeline, page_orientation = self._adopted.pipeline, self._adopted.page_orientation
        self._pipeline = None
        self._page_orientation = None
        self._detector_input_limit = None
        self._adopted = None
        _close_models(pipeline, page_orientation)

    @contextmanager
    def adapter_map_lease(self) -> Iterator[NativeOcrAdapterMapLease | None]:
        """One native adapter map lease for the checks around a construction or takeover."""

        lease = None
        if self._adapter_map.lease_factory is not None:
            try:
                lease = self._adapter_map.lease_factory()
            except Exception as error:
                raise EngineRuntimeUnavailableError(
                    "retained OCR GPU plan could not create a native adapter map lease"
                ) from error
        try:
            yield lease
        finally:
            if lease is not None:
                lease.close()

    def check_adapter_map(
        self,
        lease: NativeOcrAdapterMapLease | None,
        previous: AdapterMapCheck | None = None,
    ) -> AdapterMapCheck | None:
        """Check the retained plan's adapter, and that it did not change since ``previous``."""

        if lease is not None:
            return self._check_native_map(lease, previous)
        return self._check_resolved_map(previous)

    def _check_resolved_map(self, previous: AdapterMapCheck | None) -> AdapterMapCheck | None:
        """Validate the retained ordinary ordinal/LUID map around construction."""

        plan = self._spec.execution_plan
        resolver = self._adapter_map.resolver
        if plan is None or plan.mode.value != "gpu" or resolver is None:
            return previous
        try:
            value = resolver()
            if not isinstance(value, tuple) or len(value) not in (2, 3):
                raise ValueError("adapter map resolver returned an invalid value")
            digest, luid = value[:2]
            current = len(value) == 3 and value[2] is True
            if len(value) == 3 and value[2] is not True:
                raise ValueError("DXGI adapter factory is not current")
            if not isinstance(digest, str) or not isinstance(luid, str):
                raise ValueError("adapter map resolver returned an invalid value")
        except Exception as error:
            raise EngineRuntimeUnavailableError(
                "retained OCR GPU plan could not validate the adapter map"
            ) from error
        return self._compare(plan, AdapterMapCheck(digest, luid, current), previous)

    def _check_native_map(
        self,
        lease: NativeOcrAdapterMapLease,
        previous: AdapterMapCheck | None,
    ) -> AdapterMapCheck:
        """Validate map identity and factory freshness on one native lease."""

        plan = self._spec.execution_plan
        if plan is None or plan.mode.value != "gpu":
            return previous or AdapterMapCheck("", "", factory_current=False)
        try:
            if not lease.is_current():
                raise RuntimeError("DXGI adapter factory is not current")
            digest, luid = _native_selected_adapter_map(plan, lease)
        except Exception as error:
            raise EngineRuntimeUnavailableError(
                "retained OCR GPU plan could not validate the native adapter map"
            ) from error
        return self._compare(plan, AdapterMapCheck(digest, luid, True), previous)

    @staticmethod
    def _compare(
        plan: OcrExecutionPlan, check: AdapterMapCheck, previous: AdapterMapCheck | None
    ) -> AdapterMapCheck:
        expected_luid = plan.identity.luid if plan.identity is not None else None
        if check.adapter_map_sha256 != plan.adapter_map_sha256 or check.luid != expected_luid:
            raise EngineRuntimeUnavailableError("retained OCR GPU adapter identity drifted")
        if previous is not None and (previous.adapter_map_sha256, previous.luid) != (
            check.adapter_map_sha256,
            check.luid,
        ):
            raise EngineRuntimeUnavailableError(
                "retained OCR GPU adapter map changed during construction"
            )
        return check

    def create(
        self,
        factory: Callable[..., Any] | None,
        *,
        use_dml: bool,
        lease: NativeOcrAdapterMapLease | None,
    ) -> Any:
        """Construct the pipeline for the retained plan and hold it.

        The pipeline is held before any later check, so a failure after construction
        still releases it. Creating while a pipeline is held fails instead of leaking it.
        """

        if self._pipeline is not None or self._adopted is not None:
            raise EngineRuntimeUnavailableError("an OCR pipeline is already held")
        plan = self._spec.execution_plan
        if plan is None:
            raise EngineRuntimeUnavailableError(
                "OCR pipeline construction requires a retained compute plan"
            )
        kwargs = self._pipeline_kwargs(plan, use_dml, lease)
        if use_dml:
            self._report_stage("ocr-paddle-factory")
        # Paddle predictors can retain native sessions in reference cycles.
        gc.collect()
        pipeline = (factory or _default_paddle_pipeline)(**kwargs)
        self._pipeline = pipeline
        if not _has_detector_limit(pipeline, self._detector_input_limit):
            if not use_dml:
                # A DirectML pipeline already profiles, so its caller ends that first.
                self.release()
            raise EngineRuntimeUnavailableError("PaddleX OCR detector input limit mismatch.")
        return pipeline

    def _pipeline_kwargs(
        self, plan: OcrExecutionPlan, use_dml: bool, lease: NativeOcrAdapterMapLease | None
    ) -> dict[str, Any]:
        luid = plan.identity.luid if plan.identity else None
        records = getattr(lease, "ordinary_adapters", ())
        memory = next((item.dedicated_memory_bytes for item in records if item.luid == luid), None)
        limit, _ = detector_input_limit(use_dml, plan.adapter_class, memory)
        self._detector_input_limit = limit
        options = PaddlePipelineOptions(
            model_dir=self._spec.model_dir,
            device_id=plan.dml_device_id,
            use_dml=use_dml,
            detector_limit=limit,
            profile_file_prefix=str(self._spec.profile_file_prefix) if use_dml else None,
        )
        kwargs = self._spec.profile.paddle_kwargs(**options)
        self._spec.profile.verify_paddle_kwargs(kwargs, **options)
        return kwargs


__all__ = [
    "AdapterMapCheck",
    "AdapterMapSource",
    "OcrPipelineSession",
    "OcrPipelineSpec",
    "ReusableOcrSession",
]
