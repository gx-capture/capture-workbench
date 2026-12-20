"""Explicit runtime dependency context used by the application and routes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from capture_runtime.capture.application.streaming_capture_service import StreamingCaptureService
from capture_runtime.capture.domain.size_policy import SourceSizePolicy
from capture_runtime.capture.infrastructure.capture_extraction import (
    CaptureExtractor,
    StandaloneRuntimeCaptureExtractor,
)
from capture_runtime.capture.infrastructure.capture_worker_client import WorkerClient
from capture_runtime.capture.infrastructure.streaming_repository import StreamingRepository
from capture_runtime.clock import Clock, SystemClock
from capture_runtime.config import RuntimeSettings
from capture_runtime.constants import (
    DIARIZATION_REQUIREMENT_ID,
    HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
    SPEECH_RECOGNITION_REQUIREMENT_ID,
    STRUCTURING_MODEL_REQUIREMENT_ID,
    STRUCTURING_RUNTIME_REQUIREMENT_ID,
    TEXT_RECOGNITION_REQUIREMENT_ID,
    VERTICAL_READER_REQUIREMENT_ID,
)
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contract_set import ContractSet, load_contract_set
from capture_runtime.contracts import StructuringMode
from capture_runtime.ocr.infrastructure.ocr_preflight import OcrComputePreflight
from capture_runtime.provisioning.application.installation_service import InstallationService
from capture_runtime.provisioning.application.requirement_installer import RequirementInstaller
from capture_runtime.provisioning.infrastructure.engine_catalog import load_engine_catalog
from capture_runtime.provisioning.infrastructure.engine_installation import (
    EngineInstallationManager,
)
from capture_runtime.provisioning.infrastructure.installation_repository import (
    InstallationRepository,
)
from capture_runtime.provisioning.infrastructure.system_requirement_installer import (
    SystemRequirementInstaller,
)
from capture_runtime.speech.infrastructure.progressive_capture import ProgressiveCaptureProcessor
from capture_runtime.structuring.application.model_installation_service import (
    ModelInstallationService,
    ModelOptionInstaller,
)
from capture_runtime.structuring.application.structuring_session_service import (
    StructuringSessionService,
)
from capture_runtime.structuring.infrastructure.coordinator import StructuringCoordinator
from capture_runtime.structuring.infrastructure.model_installation_repository import (
    ModelInstallationRepository,
)
from capture_runtime.structuring.infrastructure.ollama import (
    ExternalOllamaCaptureStructuringProvider,
    IsolatedOllamaLifecycle,
    OllamaCaptureStructuringProvider,
    ProcessController,
)
from capture_runtime.structuring.infrastructure.ollama.requirement_installation import (
    OllamaRequirementInstaller,
)
from capture_runtime.structuring.infrastructure.structuring_provider import (
    CaptureStructuringProvider,
    FakeCaptureStructuringProvider,
    HostOnlyCaptureStructuringProvider,
)
from capture_runtime.structuring.infrastructure.structuring_session_repository import (
    StructuringSessionRepository,
)
from capture_runtime.testing.deterministic_extractor import DeterministicCaptureExtractor
from capture_runtime.worker_process import WorkerProcess


class RuntimeInstallationOverride(RequirementInstaller, ModelOptionInstaller, Protocol):
    """Override both installation services with the same implementation."""


@dataclass(slots=True)
class RuntimeDependencies:
    """All process-local dependencies for one runtime app instance."""

    settings: RuntimeSettings
    clock: Clock
    lifecycle: IsolatedOllamaLifecycle
    extractor: CaptureExtractor
    structurer: CaptureStructuringProvider
    installer: RequirementInstaller
    installation_repository: InstallationRepository
    streaming_repository: StreamingRepository
    streaming_capture_service: StreamingCaptureService
    structuring_session_service: StructuringSessionService
    installation_service: InstallationService
    model_installation_repository: ModelInstallationRepository
    model_installation_service: ModelInstallationService
    engine_manager: EngineInstallationManager
    staging_root: Path
    supported_structuring_modes: list[StructuringMode]
    disabled_requirement_ids: set[str]
    enabled_requirement_ids: set[str] | None
    ocr_preflight: OcrComputePreflight


def build_runtime_dependencies(
    settings: RuntimeSettings,
    *,
    clock: Clock | None = None,
    extractor: CaptureExtractor | None = None,
    structurer: CaptureStructuringProvider | None = None,
    installer: RuntimeInstallationOverride | None = None,
    process_controller: ProcessController | None = None,
    installation_repository: InstallationRepository | None = None,
    model_installation_repository: ModelInstallationRepository | None = None,
    contract_set: ContractSet | None = None,
    ocr_preflight: OcrComputePreflight | None = None,
) -> RuntimeDependencies:
    """Build one isolated dependency graph for a runtime application."""

    runtime_clock = clock or SystemClock()
    runtime_contract_set = contract_set or load_contract_set()
    # The owned structurer and model installer share this lifecycle's exclusive lease.
    lifecycle = IsolatedOllamaLifecycle(
        settings.ollama,
        process_controller=process_controller,
        clock=runtime_clock,
    )
    worker_process = WorkerProcess()
    worker_client = WorkerClient(
        worker_process,
        ocr_idle_seconds=settings.extraction.ocr_worker_idle_seconds,
    )
    engine_manager = EngineInstallationManager(
        settings.app_data_dir / "engines",
        load_engine_catalog(),
        worker_client=worker_client,
        active_engine_resolution_timeout_seconds=(
            settings.extraction.engine_resolution_timeout_seconds
        ),
        speech_variant=settings.extraction.speech_recognition_variant,
    )
    active_ocr_preflight = ocr_preflight or OcrComputePreflight(
        contract_set_sha256=runtime_contract_set.sha256,
        runtime_version=RUNTIME_VERSION,
        worker_probe=lambda: engine_manager.ocr_compute_preflight(
            contract_set_sha256=runtime_contract_set.sha256,
        ),
    )
    standalone_extractor = StandaloneRuntimeCaptureExtractor(
        runtime_clock,
        settings.extraction,
        engine_manager=engine_manager,
        contract_set_sha256=runtime_contract_set.sha256,
    )
    active_extractor = extractor
    if active_extractor is None:
        active_extractor = (
            DeterministicCaptureExtractor(runtime_clock)
            if settings.extraction_provider == "fake"
            else standalone_extractor
        )

    active_structurer = structurer
    if active_structurer is None:
        if settings.structuring_provider == "fake":
            active_structurer = FakeCaptureStructuringProvider(runtime_clock)
        elif settings.structuring_provider == "ollama":
            active_structurer = OllamaCaptureStructuringProvider(lifecycle, clock=runtime_clock)
        elif settings.structuring_provider == "external-ollama":
            if settings.external_ollama is None:
                raise ValueError("external Ollama configuration is required")
            active_structurer = ExternalOllamaCaptureStructuringProvider(
                settings.external_ollama,
                clock=runtime_clock,
            )
        else:
            active_structurer = HostOnlyCaptureStructuringProvider()

    supported_structuring_modes = (
        [StructuringMode.HOST]
        if settings.structuring_provider == "host"
        else [StructuringMode.RUNTIME, StructuringMode.HOST]
    )
    disabled_requirement_ids = (
        {STRUCTURING_RUNTIME_REQUIREMENT_ID, STRUCTURING_MODEL_REQUIREMENT_ID}
        if settings.structuring_provider in {"host", "external-ollama"}
        else set()
    )
    enabled_requirement_ids = (
        {
            TEXT_RECOGNITION_REQUIREMENT_ID,
            SPEECH_RECOGNITION_REQUIREMENT_ID,
            HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
            DIARIZATION_REQUIREMENT_ID,
            VERTICAL_READER_REQUIREMENT_ID,
        }
        if settings.structuring_provider in {"host", "external-ollama"}
        else None
    )
    active_installer: RequirementInstaller
    model_installer: ModelOptionInstaller
    if installer is None:
        ollama_installer = OllamaRequirementInstaller(lifecycle, clock=runtime_clock)
        active_installer = SystemRequirementInstaller(
            ollama_installer,
            engine_manager=engine_manager,
            enabled_requirement_ids=enabled_requirement_ids,
            extraction_config=settings.extraction,
        )
        model_installer = ollama_installer
    else:
        active_installer = installer
        model_installer = installer

    active_installation_repository = installation_repository or InstallationRepository(
        settings.app_data_dir / "jobs" / "installations",
        clock=runtime_clock,
        retention_hours=settings.retention_hours,
    )
    active_model_installation_repository = (
        model_installation_repository
        or ModelInstallationRepository(
            settings.app_data_dir / "jobs" / "model-installations",
            clock=runtime_clock,
            retention_hours=settings.retention_hours,
        )
    )
    policy = SourceSizePolicy(settings.max_upload_bytes)
    streaming_repository = StreamingRepository(
        settings.app_data_dir / "jobs" / "streaming",
        clock=runtime_clock,
        retention_hours=settings.retention_hours,
        policy=policy,
    )
    staging_root = settings.staging_root
    progressive_processor = (
        None
        if settings.extraction_provider == "fake"
        else ProgressiveCaptureProcessor(
            clock=runtime_clock,
            config=settings.extraction,
            engine_manager=engine_manager,
        )
    )
    streaming_capture_service = StreamingCaptureService(
        streaming_repository,
        clock=runtime_clock,
        processor=progressive_processor,
        extractor=active_extractor,
        structurer=active_structurer,
        policy=policy,
    )
    structuring_session_repository = StructuringSessionRepository(
        settings.app_data_dir / "jobs" / "structuring-sessions",
        clock=runtime_clock,
        retention_hours=settings.retention_hours,
    )
    structuring_session_service = StructuringSessionService(
        structuring_session_repository,
        streaming_repository,
        coordinator=StructuringCoordinator(),
        clock=runtime_clock,
        contract_set_sha256=runtime_contract_set.sha256,
        host_result_committer=streaming_capture_service.commit_host_result_use_case.execute,
    )
    installation_service = InstallationService(
        active_installation_repository,
        installer=active_installer,
        clock=runtime_clock,
    )
    model_installation_service = ModelInstallationService(
        active_model_installation_repository,
        installer=model_installer,
        clock=runtime_clock,
    )
    return RuntimeDependencies(
        settings=settings,
        clock=runtime_clock,
        lifecycle=lifecycle,
        extractor=active_extractor,
        structurer=active_structurer,
        installer=active_installer,
        installation_repository=active_installation_repository,
        streaming_repository=streaming_repository,
        streaming_capture_service=streaming_capture_service,
        structuring_session_service=structuring_session_service,
        installation_service=installation_service,
        model_installation_repository=active_model_installation_repository,
        model_installation_service=model_installation_service,
        engine_manager=engine_manager,
        staging_root=staging_root,
        supported_structuring_modes=supported_structuring_modes,
        disabled_requirement_ids=disabled_requirement_ids,
        enabled_requirement_ids=enabled_requirement_ids,
        ocr_preflight=active_ocr_preflight,
    )


__all__ = ["RuntimeDependencies", "RuntimeInstallationOverride", "build_runtime_dependencies"]
