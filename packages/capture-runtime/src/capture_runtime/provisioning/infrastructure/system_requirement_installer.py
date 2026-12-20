"""System-backed installation of engine and structuring requirements."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection

from capture_runtime.config import ExtractionRuntimeConfig
from capture_runtime.constants import (
    DIARIZATION_REQUIREMENT_ID,
    HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
    MAX_RUNTIME_ARTIFACT_BYTES,
    SPEECH_RECOGNITION_REQUIREMENT_ID,
    STRUCTURING_MODEL_REQUIREMENT_ID,
    STRUCTURING_RUNTIME_REQUIREMENT_ID,
    TEXT_RECOGNITION_REQUIREMENT_ID,
    VERTICAL_READER_REQUIREMENT_ID,
)
from capture_runtime.constants.requirements import RETIRED_STRUCTURING_REQUIREMENT_IDS
from capture_runtime.contracts import (
    RuntimeArtifactDescriptor,
    RuntimeInstallKind,
    RuntimeRequirement,
    RuntimeRequirementStatus,
)
from capture_runtime.install_progress import DownloadProgress
from capture_runtime.provisioning.application.requirement_installer import (
    StructuringRequirementInstaller,
)
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    EngineArtifactDescriptor,
    EngineCatalogError,
    EngineContentDescriptor,
    EngineRequirementDescriptor,
)
from capture_runtime.provisioning.infrastructure.engine_content_selection import (
    installed_high_accuracy_models,
    speech_model_not_installed_message,
)
from capture_runtime.provisioning.infrastructure.engine_installation import (
    EngineInstallationError,
    EngineInstallationManager,
)


def _artifact_descriptor(worker: EngineArtifactDescriptor) -> RuntimeArtifactDescriptor | None:
    """Describe a worker in the public contract, which names one download of at most 512 MiB.

    A larger worker, such as the speech recognition worker published as parts, installs the
    same way from the engine catalog; its requirement then carries no artifact, like a
    models-only unit.
    """
    if worker.url is None or worker.bytes > MAX_RUNTIME_ARTIFACT_BYTES:
        return None
    return RuntimeArtifactDescriptor(
        artifact_url=worker.url,
        artifact_file_name=worker.file_name,
        bytes=worker.bytes,
        sha256=worker.sha256,
    )


def _offer(
    install_kind: RuntimeInstallKind, download_bytes: int | None, detail: str | None
) -> tuple[RuntimeInstallKind, int | None, str | None]:
    """A reuse checks the files already on disk, so it has nothing to download."""

    if install_kind == RuntimeInstallKind.REUSE:
        return install_kind, None, "The installed files are checked again for this release."
    return install_kind, download_bytes, detail


_ENGINE_UNIT_IDS = frozenset(
    {
        TEXT_RECOGNITION_REQUIREMENT_ID,
        SPEECH_RECOGNITION_REQUIREMENT_ID,
        HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
        DIARIZATION_REQUIREMENT_ID,
        VERTICAL_READER_REQUIREMENT_ID,
    }
)


# Each runtime-catalog engine: display name, the capture kinds that need it, optional.
_ENGINE_ROWS: dict[str, tuple[str, list[str], bool]] = {
    TEXT_RECOGNITION_REQUIREMENT_ID: ("Text recognition", ["pdf", "image"], False),
    SPEECH_RECOGNITION_REQUIREMENT_ID: ("Speech recognition", ["recording"], True),
    HIGH_ACCURACY_SPEECH_REQUIREMENT_ID: (
        "High-accuracy speech recognition",
        ["recording"],
        True,
    ),
    DIARIZATION_REQUIREMENT_ID: ("Speaker identification", ["recording"], True),
    VERTICAL_READER_REQUIREMENT_ID: ("Vertical Japanese reader", ["pdf", "image"], True),
}


# The cpu content never loads TEA-ASR-1.1, so the unit is not offered there (issue #274).
HIGH_ACCURACY_CPU_DETAIL = (
    "The high-accuracy speech model runs only with the cuda speech recognition content; "
    "this computer uses the cpu content."
)
HIGH_ACCURACY_UNUSED_DETAIL = (
    "Installed but not used: the installed speech recognition content is cpu."
)


def _speech_content_id(manager: EngineInstallationManager) -> str | None:
    """The speech content installed, or the one an install would choose; None for a legacy one."""

    try:
        speech = manager.requirement(SPEECH_RECOGNITION_REQUIREMENT_ID)
    except EngineCatalogError:
        return None
    if not speech.contents:
        return None
    installed = manager.installed_content(SPEECH_RECOGNITION_REQUIREMENT_ID)
    if installed is not None:
        return installed.content_id
    return manager.choose_content(speech)[0]


def _validate_enabled_requirements(requirement_ids: Collection[str] | None) -> None:
    if requirement_ids is not None and "windowsml-ocr" in requirement_ids:
        raise ValueError("windowsml-ocr is retired; use text-recognition")
    for requirement_id in requirement_ids or ():
        replacement = RETIRED_STRUCTURING_REQUIREMENT_IDS.get(requirement_id)
        if replacement is not None:
            raise ValueError(f"{requirement_id} is retired; use {replacement}")


class SystemRequirementInstaller:
    """Probe/install product requirements without dynamic package installation."""

    def __init__(
        self,
        structuring: StructuringRequirementInstaller,
        *,
        engine_manager: EngineInstallationManager | None = None,
        enabled_requirement_ids: Collection[str] | None = None,
        extraction_config: ExtractionRuntimeConfig | None = None,
    ) -> None:
        _validate_enabled_requirements(enabled_requirement_ids)
        self._structuring = structuring
        self._engine_manager = engine_manager
        self._extraction_config = extraction_config
        self._enabled_requirement_ids = (
            None if enabled_requirement_ids is None else frozenset(enabled_requirement_ids)
        )

    def requirements(
        self,
        enabled_requirement_ids: Collection[str] | None = None,
    ) -> list[RuntimeRequirement]:
        _validate_enabled_requirements(enabled_requirement_ids)
        effective_requirement_ids = (
            self._enabled_requirement_ids
            if enabled_requirement_ids is None
            else frozenset(enabled_requirement_ids)
            if self._enabled_requirement_ids is None
            else self._enabled_requirement_ids.intersection(enabled_requirement_ids)
        )

        def is_enabled(requirement_id: str) -> bool:
            return effective_requirement_ids is None or requirement_id in effective_requirement_ids

        requirements = [
            self._engine_requirement(requirement_id)
            for requirement_id in _ENGINE_ROWS
            if is_enabled(requirement_id)
        ]
        requirements.extend(self._structuring.requirements(effective_requirement_ids))
        return requirements

    def _engine_requirement(self, requirement_id: str) -> RuntimeRequirement:
        """One engine's row. It alone decides status, size and install kind."""

        display_name, required_for, optional = _ENGINE_ROWS[requirement_id]
        install_kind: RuntimeInstallKind | None = None
        delivery: EngineRequirementDescriptor | EngineContentDescriptor | None
        try:
            if self._engine_manager is None:
                raise EngineCatalogError("engine manager is unavailable")
            descriptor = self._engine_manager.requirement(requirement_id)
            if requirement_id == HIGH_ACCURACY_SPEECH_REQUIREMENT_ID and (
                _speech_content_id(self._engine_manager) == "cpu"
            ):
                return self._high_accuracy_on_cpu(self._engine_manager, descriptor)
            if descriptor.contents:
                status, artifact, download_bytes, detail, delivery = (
                    self._listed_content_requirement(
                        self._engine_manager, requirement_id, descriptor
                    )
                )
            else:
                status, artifact, download_bytes, detail = self._listed_plain_requirement(
                    self._engine_manager, descriptor
                )
                delivery = descriptor
            if status == RuntimeRequirementStatus.READY and delivery is not None:
                detail = self._speech_model_detail(self._engine_manager, delivery) or detail
            if status == RuntimeRequirementStatus.INSTALLABLE and delivery is not None:
                install_kind, download_bytes, detail = _offer(
                    self._engine_manager.install_kind_for(delivery), download_bytes, detail
                )
        except EngineCatalogError:
            status = RuntimeRequirementStatus.UNAVAILABLE
            artifact = None
            download_bytes = None
            detail = "No downloadable model is published for this runtime release."
        return RuntimeRequirement(
            requirement_id=requirement_id,
            kind=requirement_id,
            display_name=display_name,
            status=status,
            required_for=list(required_for),
            install_strategy="runtime-catalog",
            optional=optional,
            detail=detail,
            artifact=artifact,
            download_bytes=download_bytes,
            install_kind=install_kind,
        )

    def _speech_model_detail(
        self,
        manager: EngineInstallationManager,
        delivery: EngineRequirementDescriptor | EngineContentDescriptor,
    ) -> str | None:
        """The sentence for a ready speech engine that cannot run the configured model.

        auto and mini run on every speech install, so the status stays ready;
        TEA-ASR-1.1 needs the cuda content and its optional unit.
        """

        if (
            delivery.requirement_id != SPEECH_RECOGNITION_REQUIREMENT_ID
            or self._extraction_config is None
        ):
            return None
        content_id = delivery.content_id if isinstance(delivery, EngineContentDescriptor) else None
        return speech_model_not_installed_message(
            content_id,
            self._extraction_config.speech_recognition_model,
            high_accuracy_installed=installed_high_accuracy_models(manager, content_id) is not None,
        )

    def _high_accuracy_on_cpu(
        self, manager: EngineInstallationManager, descriptor: EngineRequirementDescriptor
    ) -> RuntimeRequirement:
        """Not offered on the cpu content; an install of any release stays removable."""

        display_name, required_for, optional = _ENGINE_ROWS[HIGH_ACCURACY_SPEECH_REQUIREMENT_ID]
        installed = manager.has_model_unit_record(HIGH_ACCURACY_SPEECH_REQUIREMENT_ID)
        return RuntimeRequirement(
            requirement_id=HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
            kind=HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
            display_name=display_name,
            status=(
                RuntimeRequirementStatus.READY
                if installed
                else RuntimeRequirementStatus.UNAVAILABLE
            ),
            required_for=list(required_for),
            install_strategy="runtime-catalog",
            optional=optional,
            detail=HIGH_ACCURACY_UNUSED_DETAIL if installed else HIGH_ACCURACY_CPU_DETAIL,
            artifact=None,
            download_bytes=descriptor.download_bytes if installed else None,
            install_kind=None,
        )

    def _listed_plain_requirement(
        self,
        manager: EngineInstallationManager,
        descriptor: EngineRequirementDescriptor,
    ) -> tuple[RuntimeRequirementStatus, RuntimeArtifactDescriptor | None, int | None, str | None]:
        """Status, artifact, size and detail of a requirement without contents."""

        installed = manager.is_installed(descriptor.requirement_id)
        worker = (
            descriptor.worker_artifact()
            if descriptor.complete and not descriptor.model_only
            else None
        )
        if installed:
            status, detail = RuntimeRequirementStatus.READY, None
        elif descriptor.complete:
            status = RuntimeRequirementStatus.INSTALLABLE
            detail = "Pinned worker and direct model files are available for installation."
        else:
            status, detail = RuntimeRequirementStatus.UNAVAILABLE, descriptor.unavailable_reason
        return (
            status,
            _artifact_descriptor(worker) if worker is not None else None,
            self._listed_download_bytes(manager, descriptor, installed=installed),
            detail,
        )

    def _listed_download_bytes(
        self,
        manager: EngineInstallationManager,
        delivery: EngineRequirementDescriptor | EngineContentDescriptor,
        *,
        installed: bool,
    ) -> int | None:
        """Installed size is what a removal frees. Otherwise, bytes still to fetch."""

        if installed:
            return delivery.download_bytes
        return manager.pending_download_bytes(delivery)

    def _listed_content_requirement(
        self,
        manager: EngineInstallationManager,
        requirement_id: str,
        descriptor: EngineRequirementDescriptor,
    ) -> tuple[
        RuntimeRequirementStatus,
        RuntimeArtifactDescriptor | None,
        int | None,
        str | None,
        EngineContentDescriptor | None,
    ]:
        """Status and size for a requirement that publishes cuda and cpu contents.

        Not installed: the bytes this machine will still download. Installed: the
        content recorded at install time, so a removal dialog shows what is on
        disk. Speech stays ``artifact: null`` for every content. A single-file
        CPU archive can be under the 512 MiB public cap while the parted CUDA
        archive is not, and hosts must not start that download themselves on
        only some machines.
        """

        installed = manager.is_installed(requirement_id)
        delivery: EngineContentDescriptor | None
        if installed:
            delivery = manager.installed_content(requirement_id)
            content_id = None if delivery is None else delivery.content_id
            if delivery is None:
                installed = False
                content_id, delivery = manager.choose_content(descriptor)
        else:
            content_id, delivery = manager.choose_content(descriptor)
        if delivery is None:
            return (
                RuntimeRequirementStatus.UNAVAILABLE,
                None,
                None,
                f"No {content_id} content is published for this runtime release.",
                None,
            )
        worker = (
            delivery.worker_artifact() if delivery.complete and not delivery.model_only else None
        )
        if requirement_id == SPEECH_RECOGNITION_REQUIREMENT_ID:
            artifact = None
        else:
            artifact = _artifact_descriptor(worker) if worker is not None else None
        status = (
            RuntimeRequirementStatus.READY
            if installed
            else RuntimeRequirementStatus.INSTALLABLE
            if delivery.complete
            else RuntimeRequirementStatus.UNAVAILABLE
        )
        detail = (
            None
            if installed
            else delivery.unavailable_reason
            if not delivery.complete
            else "Pinned worker and direct model files are available for installation."
        )
        return (
            status,
            artifact,
            self._listed_download_bytes(manager, delivery, installed=installed),
            detail,
            delivery,
        )

    async def install(
        self,
        requirement_id: str,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
        report_download: DownloadProgress | None = None,
    ) -> None:
        if requirement_id in _ENGINE_UNIT_IDS:
            if self._engine_manager is None:
                raise RuntimeError("runtime-owned engine catalog is unavailable")
            if requirement_id == HIGH_ACCURACY_SPEECH_REQUIREMENT_ID and (
                await asyncio.to_thread(_speech_content_id, self._engine_manager) == "cpu"
            ):
                raise EngineInstallationError(HIGH_ACCURACY_CPU_DETAIL)
            await self._engine_manager.install(
                requirement_id,
                cancel_event=cancel_event,
                report_progress=report_progress,
                report_download=report_download,
            )
            return
        if requirement_id in {STRUCTURING_RUNTIME_REQUIREMENT_ID, STRUCTURING_MODEL_REQUIREMENT_ID}:
            await self._structuring.install(
                requirement_id,
                cancel_event=cancel_event,
                report_progress=report_progress,
            )
            return
        raise ValueError(f"unknown requirementId: {requirement_id}")

    async def reuse(
        self,
        requirement_id: str,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
    ) -> None:
        if self._engine_manager is None or requirement_id not in _ENGINE_UNIT_IDS:
            raise ValueError(f"requirement is not an engine install unit: {requirement_id}")
        await self._engine_manager.reuse(
            requirement_id, cancel_event=cancel_event, report_progress=report_progress
        )

    def install_kind(self, requirement_id: str) -> RuntimeInstallKind | None:
        """The install kind the requirement lists now; None unless it is an installable engine.

        Reads what listing reads, so it can verify an installed engine: call it
        off the event loop.
        """

        if requirement_id not in _ENGINE_ROWS:
            return None
        return self._engine_requirement(requirement_id).install_kind

    def is_uninstallable(self, requirement_id: str) -> bool:
        return self._engine_manager is not None and requirement_id in _ENGINE_UNIT_IDS

    async def uninstall(self, requirement_id: str) -> None:
        if self._engine_manager is None or requirement_id not in _ENGINE_UNIT_IDS:
            raise ValueError(f"requirement is not an engine install unit: {requirement_id}")
        await self._engine_manager.uninstall(requirement_id)
