"""Checksum-pinned optional engine download, extraction, and activation."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock, RLock
from uuid import uuid4

from capture_runtime._worker_payloads import WorkerProbeResult
from capture_runtime.constants.requirements import TEXT_RECOGNITION_REQUIREMENT_ID
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import OcrComputePreflight, RuntimeInstallKind
from capture_runtime.file_lock import replace_with_retry
from capture_runtime.install_progress import DownloadProgress
from capture_runtime.ocr.infrastructure.ocr_preflight import OcrComputeSelection
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    ActiveEngineState,
    EngineArtifactDescriptor,
    EngineCatalog,
    EngineCatalogError,
    EngineContentDescriptor,
    EngineModelDeliveryDescriptor,
    EngineModelFileDescriptor,
    EngineRequirementDescriptor,
)
from capture_runtime.provisioning.infrastructure.engine_content_selection import (
    content_id_for_variant,
    detect_nvidia_driver,
)
from capture_runtime.worker_client import InstalledEngine, WorkerClient
from capture_runtime.worker_process import WorkerExecutionError

from . import _engine_installation_limits as _installation_limits
from ._engine_download_cache import (
    VerifiedDownloadCache,
    default_cache_root,
    network_download,
    with_shared_cache,
)
from ._engine_installation_activation import (
    VERIFICATION_RECORD_NAME,
    discard_verification_record,
    matches_verification_record,
    verification_record,
    write_verification_record,
)
from ._engine_installation_activation import (
    InstalledFileSnapshot as _InstalledFileSnapshot,
)
from ._engine_installation_activation import (
    activate_version as _activate_version_impl,
)
from ._engine_installation_activation import (
    atomic_write_json as _atomic_write_json_impl,
)
from ._engine_installation_activation import (
    cleanup_install_attempt as _cleanup_install_attempt_impl,
)
from ._engine_installation_activation import (
    installed_engine_snapshot as _installed_engine_snapshot_impl,
)
from ._engine_installation_artifacts import (
    ArtifactValidationLimits,
)
from ._engine_installation_artifacts import (
    safe_extract_artifact as _safe_extract_artifact_impl,
)
from ._engine_installation_artifacts import (
    sha256_file as _sha256_file_impl,
)
from ._engine_installation_artifacts import (
    verify_direct_model_files as _verify_direct_model_files_impl,
)
from ._engine_installation_artifacts import (
    verify_extracted_artifact as _verify_extracted_artifact_impl,
)
from ._engine_installation_download import (
    ArtifactDownloader,
    HttpArtifactDownloader,
    HttpModelFileDownloader,
    LocalModelFileDownloader,
    ModelFileDownloader,
    NetworkOutageRetry,
    _cancellable_file_operation,
    _commit_operation,
    _file_operation,
)
from ._engine_installation_download import (
    pdf_ocr_e2e_local_model_root as _pdf_ocr_e2e_local_model_root_impl,
)
from ._engine_installation_download import (
    smoke_worker_mirror_url as _smoke_worker_mirror_url_impl,
)
from ._engine_installation_errors import (
    EngineFilesInUseError,
    EngineInstallationError,
    EngineInstallBusyError,
    EngineResolutionTimeoutError,
    ExtractionRuntimeUnavailableError,
    RequirementResolutionTimeoutError,
    SpeechModelNotInstalledError,
)
from ._engine_installation_lock import ExclusiveInstallFile
from ._engine_installation_residue import (
    remove_inactive_versions as _remove_inactive_versions_impl,
)
from ._engine_installation_residue import (
    remove_stale_install_residue as _remove_stale_install_residue_impl,
)
from ._engine_installation_residue import (
    resolved_child as _resolved_child_impl,
)
from ._engine_model_units import (
    ModelUnitSnapshot,
    active_model_unit_dir,
    commit_model_unit_reuse,
    has_model_unit_record,
    install_model_unit,
    model_unit_install_kind,
    model_unit_snapshot,
    model_unit_state,
    requirement_model_dir,
    verify_model_unit_for_reuse,
)
from ._engine_uninstall import (
    has_unit_files,
    remove_cached_downloads,
    remove_installed_markers,
    remove_unit_files,
)
from ._install_stop import InstallStop
from ._installed_engine_reuse import (
    EngineDelivery,
    content_sha256,
    engine_install_kind,
    installed_state,
    reusable_state,
    state_names_delivery,
    verify_installed_delivery,
)
from ._model_unit_adoption import (
    SPLIT_MODEL_UNITS,
    adoption_sources,
    commit_model_unit_adoption,
    release_adopted_source,
    remove_unactivated_version,
    stage_model_unit_adoption,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_ACTIVE_ENGINE_RESOLUTION_TIMEOUT_SECONDS = (
    _installation_limits.DEFAULT_ACTIVE_ENGINE_RESOLUTION_TIMEOUT_SECONDS
)
DOWNLOAD_CHUNK_BYTES = _installation_limits.DOWNLOAD_CHUNK_BYTES
FILES_MANIFEST_NAME = _installation_limits.FILES_MANIFEST_NAME
MAX_ARCHIVE_FILES = _installation_limits.MAX_ARCHIVE_FILES
MAX_COMPRESSION_RATIO = _installation_limits.MAX_COMPRESSION_RATIO
MAX_DIRECT_MODEL_REDIRECTS = _installation_limits.MAX_DIRECT_MODEL_REDIRECTS
MAX_FILES_MANIFEST_BYTES = _installation_limits.MAX_FILES_MANIFEST_BYTES
MAX_SINGLE_EXTRACTED_FILE_BYTES = _installation_limits.MAX_SINGLE_EXTRACTED_FILE_BYTES
MAX_TOTAL_EXTRACTED_BYTES = _installation_limits.MAX_TOTAL_EXTRACTED_BYTES
MAX_WORKER_FILE_PATH_CHARACTERS = _installation_limits.MAX_WORKER_FILE_PATH_CHARACTERS
WINDOWS_FORBIDDEN_PATH_CHARACTERS = _installation_limits.WINDOWS_FORBIDDEN_PATH_CHARACTERS
WINDOWS_RESERVED_DEVICE_BASENAMES = _installation_limits.WINDOWS_RESERVED_DEVICE_BASENAMES

_SMOKE_WORKER_MIRROR_OPT_IN = "CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN"
_SMOKE_WORKER_MIRROR_URL = "CAPTURE_SMOKE_WORKER_MIRROR_URL"
_ExclusiveInstallFile = ExclusiveInstallFile


@dataclass(frozen=True, slots=True)
class _VerifiedActiveEngine:
    state: ActiveEngineState
    engine: InstalledEngine
    files: _InstalledFileSnapshot


def _smoke_worker_mirror_url(environ: dict[str, str] | None = None) -> str | None:
    return _smoke_worker_mirror_url_impl(environ)


def _pdf_ocr_e2e_local_model_root(environ: dict[str, str] | None = None) -> Path | None:
    return _pdf_ocr_e2e_local_model_root_impl(environ)


def _artifact_validation_limits() -> ArtifactValidationLimits:
    return ArtifactValidationLimits(
        max_archive_files=MAX_ARCHIVE_FILES,
        max_single_extracted_file_bytes=MAX_SINGLE_EXTRACTED_FILE_BYTES,
        max_total_extracted_bytes=MAX_TOTAL_EXTRACTED_BYTES,
        max_compression_ratio=MAX_COMPRESSION_RATIO,
        files_manifest_name=FILES_MANIFEST_NAME,
        max_files_manifest_bytes=MAX_FILES_MANIFEST_BYTES,
        download_chunk_bytes=DOWNLOAD_CHUNK_BYTES,
    )


def sha256_file(path: Path) -> str:
    return _sha256_file_impl(path, chunk_bytes=DOWNLOAD_CHUNK_BYTES)


def safe_extract_artifact(
    archive: Path,
    destination: Path,
    descriptor: EngineArtifactDescriptor,
    *,
    cancel_event: asyncio.Event,
) -> None:
    _safe_extract_artifact_impl(
        archive,
        destination,
        descriptor,
        cancel_event=cancel_event,
        limits=_artifact_validation_limits(),
    )


def verify_extracted_artifact(root: Path, descriptor: EngineArtifactDescriptor) -> None:
    _verify_extracted_artifact_impl(
        root,
        descriptor,
        limits=_artifact_validation_limits(),
    )


def _check_worker_path_lengths(root: Path) -> None:
    """Reject a worker whose files would sit beyond MAX_PATH where it is installed.

    Its native libraries would not load: the model probe would fail only after
    the model files, gigabytes for speech recognition, were downloaded.
    """

    if sys.platform != "win32":
        return
    longest = max((len(str(path)) for path in root.rglob("*") if path.is_file()), default=0)
    if longest > MAX_WORKER_FILE_PATH_CHARACTERS:
        raise EngineInstallationError(
            f"engine worker file paths reach {longest} characters, beyond Windows MAX_PATH "
            f"({MAX_WORKER_FILE_PATH_CHARACTERS}); use a shorter CAPTURE_APP_DATA_DIR"
        )


def verify_direct_model_files(
    root: Path,
    descriptor: EngineModelDeliveryDescriptor,
    *,
    cancel_event: asyncio.Event | None = None,
) -> None:
    _verify_direct_model_files_impl(
        root,
        descriptor,
        limits=_artifact_validation_limits(),
        cancel_event=cancel_event,
    )


def _installed_engine_snapshot(
    worker_root: Path, model_root: Path
) -> _InstalledFileSnapshot | None:
    return _installed_engine_snapshot_impl(worker_root, model_root)


def _atomic_write_json(path: Path, payload: object) -> None:
    _atomic_write_json_impl(path, payload)


def _activate_version(
    *,
    version: Path,
    new_version: Path,
    previous_version: Path,
    active_state_path: Path,
    state: ActiveEngineState,
) -> None:
    _activate_version_impl(
        version=version,
        new_version=new_version,
        previous_version=previous_version,
        active_state_path=active_state_path,
        state=state,
        write_state=_atomic_write_json,
    )


def _cleanup_install_attempt(
    *,
    staging: Path,
    new_version: Path,
    previous_version: Path,
    version: Path,
    activated: bool,
) -> None:
    _cleanup_install_attempt_impl(
        staging=staging,
        new_version=new_version,
        previous_version=previous_version,
        version=version,
        activated=activated,
    )


def _verification_binding(
    state: ActiveEngineState,
    delivery: EngineDelivery,
    files: _InstalledFileSnapshot | None,
) -> dict[str, object]:
    """The verified-files record of ``state``: what it was verified against, and the files."""

    return verification_record(
        {
            **state.to_dict(),
            "workerDescriptor": delivery.worker_artifact().to_dict(),
            "modelDelivery": delivery.model_delivery().to_dict(),
        },
        files,
    )


def _probe_options_for_installed_content(
    engine: InstalledEngine,
    probe_options: dict[str, object] | None,
) -> dict[str, object] | None:
    """Name the recorded speech content on an asset probe.

    A legacy engine has no content id, so its probe stays exactly today's request.
    """

    content_id = engine.content_id
    if engine.requirement_id != "speech-recognition" or content_id is None:
        return probe_options
    options = dict(probe_options or {})
    options["content"] = content_id
    return options


class EngineInstallationManager:
    def __init__(
        self,
        root: Path,
        catalog: EngineCatalog,
        *,
        worker_client: WorkerClient,
        downloader: ArtifactDownloader | None = None,
        model_downloader: ModelFileDownloader | None = None,
        active_engine_resolution_timeout_seconds: float = (
            DEFAULT_ACTIVE_ENGINE_RESOLUTION_TIMEOUT_SECONDS
        ),
        download_cache: VerifiedDownloadCache | None = None,
        speech_variant: str = "auto",
        nvidia_driver_present: Callable[[], bool] | None = None,
    ) -> None:
        if not 0 < active_engine_resolution_timeout_seconds <= 300:
            raise ValueError("active engine resolution timeout must be between 0 and 300 seconds")
        if speech_variant not in {"auto", "cuda", "cpu"}:
            raise ValueError("CAPTURE_SPEECH_RECOGNITION_VARIANT must be auto, cuda or cpu")
        self.root = root
        self._speech_variant = speech_variant
        # None uses the real driver file. Tests pass a callable so a suite never
        # depends on whether this machine has nvcuda.dll.
        self._nvidia_driver_present: Callable[[], bool] = (
            (lambda: detect_nvidia_driver())
            if nvidia_driver_present is None
            else nvidia_driver_present
        )
        self.catalog = catalog
        self.worker_client = worker_client
        # Network downloads go through the machine-wide verified cache, so
        # every host and every fresh app-data directory downloads once.
        self.downloader = downloader or with_shared_cache(HttpArtifactDownloader())
        local_model_root = _pdf_ocr_e2e_local_model_root()
        self._model_downloader = (
            with_shared_cache(HttpModelFileDownloader())
            if model_downloader is None
            else model_downloader
        )
        self._local_ocr_model_downloader = (
            LocalModelFileDownloader(local_model_root)
            if model_downloader is None and local_model_root is not None
            else None
        )
        # Uninstall frees the cached downloads of the unit. Only the cache the
        # default downloaders use is touched on its own; an injected downloader
        # has its cache passed in, so a test never reaches the machine cache.
        if download_cache is None and downloader is None and model_downloader is None:
            cache_root = default_cache_root()
            download_cache = None if cache_root is None else VerifiedDownloadCache(cache_root)
        self._download_cache = download_cache
        self._smoke_worker_mirror_url = _smoke_worker_mirror_url()
        self._locks: dict[str, asyncio.Lock] = {}
        self._activation_locks: dict[str, AbstractContextManager[object]] = {}
        self._verified_active_engines: dict[str, _VerifiedActiveEngine] = {}
        self._verified_model_units: dict[str, tuple[ModelUnitSnapshot, str]] = {}
        # The content identity whose installed files failed the reuse check, per
        # requirement: it is then an update, which downloads (issue #579).
        self._reuse_rejected: dict[str, str] = {}
        self._verified_active_engines_lock = Lock()
        self._ocr_compute_preflight_cache: dict[
            tuple[InstalledEngine, str], OcrComputePreflight
        ] = {}
        self._ocr_compute_selection_cache: dict[
            tuple[InstalledEngine, str], OcrComputeSelection
        ] = {}
        self._ocr_compute_preflight_lock = asyncio.Lock()
        self._active_engine_resolution_timeout_seconds = active_engine_resolution_timeout_seconds

    def _model_downloader_for(
        self, requirement: EngineRequirementDescriptor | EngineContentDescriptor
    ) -> ModelFileDownloader:
        if (
            requirement.requirement_id == TEXT_RECOGNITION_REQUIREMENT_ID
            and self._local_ocr_model_downloader is not None
        ):
            return self._local_ocr_model_downloader
        return self._model_downloader

    def requirement(self, requirement_id: str) -> EngineRequirementDescriptor:
        return self.catalog.requirement(requirement_id)

    def choose_content(
        self, requirement: EngineRequirementDescriptor
    ) -> tuple[str, EngineContentDescriptor | None]:
        """The content a fresh listing or install uses.

        ``auto`` asks the driver and prefers that content. When ``auto`` and
        the catalog does not publish it, the only published content is used.
        ``cuda`` and ``cpu`` do not ask the driver. A missing forced content
        is ``(content_id, None)``. Launch reads the recorded content id.
        Uninstall does not: it removes the requirement tree and frees every
        content's cached downloads.
        """

        if not requirement.contents:
            raise EngineInstallationError(f"{requirement.requirement_id} has no contents")
        # A forced variant must not stat nvcuda.dll. Only auto asks the driver.
        driver_present = self._nvidia_driver_present() if self._speech_variant == "auto" else False
        content_id = content_id_for_variant(self._speech_variant, driver_present=driver_present)
        chosen = requirement.find_content(content_id)
        if chosen is None and self._speech_variant == "auto" and len(requirement.contents) == 1:
            only = requirement.contents[0]
            return only.content_id, only
        return content_id, chosen

    def installed_content(self, requirement_id: str) -> EngineContentDescriptor | None:
        """The content named in ``active.json``, or None when that file names none."""

        requirement = self.requirement(requirement_id)
        if not requirement.contents:
            return None
        state = self._read_active_state(requirement_id)
        if state is None:
            return None
        delivery = self._recorded_delivery(requirement, state)
        if isinstance(delivery, EngineContentDescriptor):
            return delivery
        return None

    def _read_active_state(self, requirement_id: str) -> ActiveEngineState | None:
        state_path = self._requirement_root(requirement_id) / "active.json"
        try:
            return ActiveEngineState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, EngineCatalogError):
            return None

    def _recorded_delivery(
        self,
        requirement: EngineRequirementDescriptor,
        state: ActiveEngineState,
    ) -> EngineRequirementDescriptor | EngineContentDescriptor | None:
        """The delivery ``active.json`` names. Never consults the driver."""

        if state.requirement_id != requirement.requirement_id:
            return None
        if requirement.contents:
            if state.content_id is None:
                return None
            content = requirement.find_content(state.content_id)
            if content is None or not content.complete:
                return None
            return content
        if state.content_id is not None:
            return None
        return requirement

    def active_model_unit(self, requirement_id: str) -> Path | None:
        """The installed directory of a models-only unit, or None when it is not installed."""

        try:
            requirement = self.requirement(requirement_id)
        except EngineCatalogError:
            return None
        if not requirement.complete or not requirement.model_only:
            return None
        root = self._requirement_root(requirement_id)
        snapshot = model_unit_snapshot(root, requirement)
        with self._verified_active_engines_lock:
            cached = self._verified_model_units.get(requirement_id)
        if cached is not None and snapshot and cached == (snapshot, model_unit_state(root)):
            return requirement_model_dir(root, requirement)
        with self._verified_active_engines_lock:
            self._verified_model_units.pop(requirement_id, None)
        directory = active_model_unit_dir(root, requirement)
        if directory is None:
            return None
        with self._verified_active_engines_lock:
            self._verified_model_units[requirement_id] = (snapshot, model_unit_state(root))
        return directory

    def _delivery_files(
        self, delivery: EngineRequirementDescriptor | EngineContentDescriptor
    ) -> Iterator[tuple[str, EngineArtifactDescriptor | EngineModelFileDescriptor, object]]:
        if not delivery.model_only:
            yield "worker", delivery.worker_artifact(), self.downloader
        downloader = self._model_downloader_for(delivery)
        for item in delivery.model_delivery().files:
            yield item.path, item, downloader

    def pending_download_bytes(
        self, delivery: EngineRequirementDescriptor | EngineContentDescriptor
    ) -> int | None:
        """Bytes still to download for a requirement that is not installed.

        None when every file is already in the shared cache, or the delivery
        is incomplete. An unreadable cache counts as empty, so the full size
        remains.
        """

        if not delivery.complete:
            return None
        return network_download(self._delivery_files(delivery), None).total

    def install_delivery(self, requirement: EngineRequirementDescriptor) -> EngineDelivery:
        """The delivery an install of ``requirement`` uses; its content is fixed from here on."""

        if not requirement.contents:
            if not requirement.complete:
                raise EngineInstallationError(
                    requirement.unavailable_reason or "engine catalog entry is incomplete"
                )
            return requirement
        content_id, chosen = self.choose_content(requirement)
        if chosen is None:
            raise EngineInstallationError(
                f"No {content_id} content is published for this runtime release."
            )
        if not chosen.complete:
            raise EngineInstallationError(
                chosen.unavailable_reason or "engine catalog entry is incomplete"
            )
        return chosen

    def install_kind_for(self, delivery: EngineDelivery) -> RuntimeInstallKind:
        """Install, update or reuse of a complete delivery; reads records, hashes nothing."""

        requirement_id = delivery.requirement_id
        rejected = self._reuse_rejected.get(requirement_id) == content_sha256(delivery)
        if delivery.model_only:
            requirement = self.requirement(requirement_id)
            kind = model_unit_install_kind(
                self._requirement_root(requirement_id), requirement, reuse_rejected=rejected
            )
            # An earlier release installed this unit's files inside another unit
            # (issue #274): they are adopted without a download. Files that failed
            # that check make it an update, which the user starts.
            if kind == RuntimeInstallKind.INSTALL and self._adoption_source(requirement):
                return RuntimeInstallKind.UPDATE if rejected else RuntimeInstallKind.REUSE
            return kind
        return engine_install_kind(
            self._read_active_state(requirement_id), delivery, reuse_rejected=rejected
        )

    def _adoption_source(self, requirement: EngineRequirementDescriptor) -> Path | None:
        """An earlier install of another unit that holds this unit's files, checked by size."""

        source_id = SPLIT_MODEL_UNITS.get(requirement.requirement_id)
        if source_id is None or not requirement.complete:
            return None
        sources = adoption_sources(self._requirement_root(source_id), requirement.model_delivery())
        return sources[0] if sources else None

    def _split_units(self, source_id: str) -> list[EngineRequirementDescriptor]:
        """The complete models-only units whose files earlier ``source_id`` installs held."""

        units = []
        for unit_id, unit_source in SPLIT_MODEL_UNITS.items():
            if unit_source != source_id:
                continue
            try:
                unit = self.requirement(unit_id)
            except EngineCatalogError:
                continue
            if unit.complete and unit.model_only:
                units.append(unit)
        return units

    def _unadopted_versions(self, source_id: str) -> frozenset[str]:
        """Version directories of ``source_id`` that hold files of a unit not yet installed.

        An update of ``source_id`` keeps them: removing them would lose a model
        that the earlier release installed and that its unit could still adopt.
        """

        root = self._requirement_root(source_id)
        return frozenset(
            version.name
            for unit in self._split_units(source_id)
            if not self.is_installed(unit.requirement_id)
            for version in adoption_sources(root, unit.model_delivery())
        )

    async def _adopt_split_units(self, source_id: str, cancel_event: asyncio.Event) -> None:
        """Before an update of ``source_id`` can remove its earlier install, adopt what it holds.

        A failed adoption is no install failure: the update then keeps the
        earlier directory (see ``_unadopted_versions``).
        """

        for unit in self._split_units(source_id):
            await self._adopt_unit(unit, cancel_event)
        await _file_operation(self._set_aside_unadopted_version, source_id)

    def _set_aside_unadopted_version(self, source_id: str) -> None:
        """Rename an earlier directory that the update would replace in place.

        An install of the same ``artifactVersion`` swaps ``versions/<version>``
        and deletes the old tree. When that tree still holds files of a unit
        that is not installed, it moves to a name of its own, which the removal
        of replaced versions then keeps like any other unadopted directory.
        """

        unadopted = self._unadopted_versions(source_id)
        if not unadopted or self.is_installed(source_id):
            return
        try:
            name = self.install_delivery(self.requirement(source_id)).artifact_version
        except (EngineCatalogError, EngineInstallationError):
            return
        if name is None or name not in unadopted:
            return
        versions = self._requirement_root(source_id) / "versions"
        replace_with_retry(versions / name, versions / f"{name}-unadopted-{uuid4().hex[:8]}")

    async def _adopt_unit(
        self, unit: EngineRequirementDescriptor, cancel_event: asyncio.Event
    ) -> None:
        """Adopt ``unit`` under its own locks unless it is installed; a failure is remembered."""

        unit_id = unit.requirement_id
        async with self._locks.setdefault(unit_id, asyncio.Lock()):
            with _ExclusiveInstallFile(self._requirement_root(unit_id) / ".install.lock"):
                if await _file_operation(self.is_installed, unit_id):
                    return
                try:
                    await self._reuse_locked(
                        unit, unit, cancel_event=cancel_event, report_progress=lambda _v: None
                    )
                except OSError:
                    # A full disk: the earlier files stay, and the update keeps them.
                    _LOGGER.warning("The %s files could not be adopted", unit_id, exc_info=True)

    async def _remove_replaced_versions(self, requirement_id: str, active_version: str) -> None:
        root = self._requirement_root(requirement_id)
        keep = await _file_operation(self._unadopted_versions, requirement_id)
        await _commit_operation(self._remove_inactive_versions, root, active_version, keep=keep)

    def has_model_unit_record(self, requirement_id: str) -> bool:
        """Whether a models-only unit has an install of any release on disk; hashes nothing."""

        return has_model_unit_record(self._requirement_root(requirement_id))

    def is_installed(self, requirement_id: str) -> bool:
        requirement = self.requirement(requirement_id)
        if requirement.model_only:
            return self.active_model_unit(requirement_id) is not None
        return self.active_engine(requirement_id) is not None

    def active_engine(self, requirement_id: str) -> InstalledEngine | None:
        requirement = self.requirement(requirement_id)
        with self._activation_lock(requirement_id):
            return self._read_verified_active_engine(requirement)

    def _activation_lock(self, requirement_id: str) -> AbstractContextManager[object]:
        with self._verified_active_engines_lock:
            return self._activation_locks.setdefault(requirement_id, RLock())

    def _read_verified_active_engine(
        self, requirement: EngineRequirementDescriptor
    ) -> InstalledEngine | None:
        requirement_id = requirement.requirement_id
        if requirement.model_only or not (requirement.complete or requirement.contents):
            return None
        state = self._read_active_state(requirement_id)
        if state is None:
            return None
        delivery = self._recorded_delivery(requirement, state)
        if (
            delivery is None
            or not delivery.complete
            or delivery.model_only
            or not state_names_delivery(state, delivery)
        ):
            return None
        worker_descriptor = delivery.worker_artifact()
        model_descriptor = delivery.model_delivery()
        version_root = self._requirement_root(requirement_id) / "versions" / state.directory
        worker_root = version_root / "worker"
        model_root = version_root / "model"
        files_before_verification = _installed_engine_snapshot(worker_root, model_root)
        with self._verified_active_engines_lock:
            cached = self._verified_active_engines.get(requirement_id)
        if (
            cached is not None
            and cached.state == state
            and cached.files == files_before_verification
            and cached.engine.executable.is_file()
            and cached.engine.model_dir.is_dir()
        ):
            return cached.engine
        record_path = version_root / VERIFICATION_RECORD_NAME
        record = _verification_binding(state, delivery, files_before_verification)
        record_matches = matches_verification_record(record_path, record)
        if not record_matches:
            discard_verification_record(record_path)
            with self._verified_active_engines_lock:
                self._verified_active_engines.pop(requirement_id, None)
            try:
                verify_extracted_artifact(worker_root, worker_descriptor)
                verify_direct_model_files(model_root, model_descriptor)
            except EngineInstallationError:
                return None
        files_after_verification = _installed_engine_snapshot(worker_root, model_root)
        if (
            files_before_verification is None
            or files_after_verification != files_before_verification
        ):
            discard_verification_record(record_path)
            return None
        executable = self._resolved_child(self._requirement_root(requirement_id), state.entry_point)
        model_dir = self._resolved_child(model_root, model_descriptor.entry_point)
        if not executable.is_file() or not model_dir.is_dir():
            return None
        engine = InstalledEngine(
            requirement_id=requirement_id,
            artifact_version=state.artifact_version,
            executable=executable,
            model_dir=model_dir,
            # The catalog digest identifies the downloaded archive.  The
            # worker-owned preflight binds to the executable that was
            # extracted and verified against that archive's inner manifest.
            worker_sha256=sha256_file(executable),
            content_id=state.content_id,
        )
        if not record_matches:
            write_verification_record(record_path, record)
        with self._verified_active_engines_lock:
            self._verified_active_engines[requirement_id] = _VerifiedActiveEngine(
                state=state,
                engine=engine,
                files=files_after_verification,
            )
        return engine

    async def resolve_active_engine(self, requirement_id: str) -> InstalledEngine | None:
        """Resolve and cold-verify an engine without blocking the runtime event loop."""

        try:
            async with asyncio.timeout(self._active_engine_resolution_timeout_seconds):
                return await asyncio.to_thread(self.active_engine, requirement_id)
        except TimeoutError as error:
            raise EngineResolutionTimeoutError(
                f"active engine resolution timed out for requirement {requirement_id}"
            ) from error

    async def probe(
        self,
        requirement_id: str,
        *,
        probe_options: dict[str, object] | None = None,
    ) -> WorkerProbeResult | None:
        try:
            engine = await self.resolve_active_engine(requirement_id)
        except EngineResolutionTimeoutError:
            return None
        if engine is None:
            return None
        try:
            return await self.worker_client.probe(
                engine,
                include_model=True,
                options=_probe_options_for_installed_content(engine, probe_options),
            )
        except Exception:
            return None

    async def ocr_compute_selection(
        self,
        *,
        contract_set_sha256: str,
    ) -> OcrComputeSelection | None:
        """Resolve and retain the worker-owned immutable OCR compute plan."""

        async with self._ocr_compute_preflight_lock:
            try:
                engine = await self.resolve_active_engine("text-recognition")
            except Exception:
                return None
            if engine is None:
                return None
            cache_key = (engine, contract_set_sha256)
            cached = self._ocr_compute_selection_cache.get(cache_key)
            if cached is not None:
                return cached
            worker_probe = getattr(self.worker_client, "ocr_compute_selection", None)
            if not callable(worker_probe):
                return None
            try:
                value = await worker_probe(
                    engine,
                    contract_set_sha256=contract_set_sha256,
                )
                selection = (
                    value
                    if isinstance(value, OcrComputeSelection)
                    else OcrComputeSelection.from_dict(value)
                )
            except Exception:
                return None
            if (
                selection.readiness.contract_set_sha256 != contract_set_sha256
                or selection.readiness.runtime_version != RUNTIME_VERSION
            ):
                return None
            if engine.worker_sha256 is not None and (
                selection.execution_plan.worker_sha256 != engine.worker_sha256
            ):
                return None
            self._ocr_compute_selection_cache[cache_key] = selection
            return selection

    async def ocr_compute_preflight(
        self,
        *,
        contract_set_sha256: str,
    ) -> OcrComputePreflight | None:
        """Probe OCR compute in the installed worker and cache valid evidence.

        The core runtime intentionally does not carry ONNX Runtime.  The
        installed OCR worker owns provider discovery and native adapter
        enumeration; an absent, failed, or malformed worker response is
        therefore unavailable rather than a CPU decision invented by core.
        """

        if callable(getattr(self.worker_client, "ocr_compute_selection", None)):
            selection = await self.ocr_compute_selection(
                contract_set_sha256=contract_set_sha256,
            )
            return None if selection is None else selection.readiness

        async with self._ocr_compute_preflight_lock:
            try:
                engine = await self.resolve_active_engine("text-recognition")
            except Exception:
                return None
            if engine is None:
                return None
            cache_key = (engine, contract_set_sha256)
            cached = self._ocr_compute_preflight_cache.get(cache_key)
            if cached is not None:
                return cached
            worker_probe = getattr(self.worker_client, "ocr_compute_preflight", None)
            if not callable(worker_probe):
                return None
            try:
                value = await worker_probe(
                    engine,
                    contract_set_sha256=contract_set_sha256,
                )
                if isinstance(value, OcrComputePreflight):
                    payload = value.model_dump(mode="json", by_alias=True)
                elif isinstance(value, dict):
                    payload = value
                else:
                    return None
                decision = OcrComputePreflight.model_validate(payload)
            except Exception:
                return None
            if (
                decision.contract_set_sha256 != contract_set_sha256
                or decision.runtime_version != RUNTIME_VERSION
            ):
                return None
            if engine.worker_sha256 is not None and decision.worker_sha256 != engine.worker_sha256:
                return None
            self._ocr_compute_preflight_cache[cache_key] = decision
            return decision

    async def install(
        self,
        requirement_id: str,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
        probe_options: dict[str, object] | None = None,
        report_download: DownloadProgress | None = None,
    ) -> None:
        requirement = self.requirement(requirement_id)
        if not requirement.contents and not requirement.complete:
            raise EngineInstallationError(
                requirement.unavailable_reason or "engine catalog entry is incomplete"
            )
        lock = self._locks.setdefault(requirement_id, asyncio.Lock())
        async with lock:
            requirement_root = self._requirement_root(requirement_id)
            with _ExclusiveInstallFile(requirement_root / ".install.lock"):
                await self._adopt_split_units(requirement_id, cancel_event)
                await self._install_locked(
                    requirement,
                    cancel_event=cancel_event,
                    report_progress=report_progress,
                    probe_options=probe_options,
                    report_download=report_download,
                )

    async def reuse(
        self,
        requirement_id: str,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
    ) -> None:
        """Make installed files of identical content active without downloading.

        The runtime starts this by itself after an application update, without
        the user's consent to a download, so it never downloads: files that do
        not match fail it, and the requirement is then an update.
        """

        requirement = self.requirement(requirement_id)
        lock = self._locks.setdefault(requirement_id, asyncio.Lock())
        async with lock:
            requirement_root = self._requirement_root(requirement_id)
            with _ExclusiveInstallFile(requirement_root / ".install.lock"):
                if await _file_operation(self.is_installed, requirement_id):
                    report_progress(1)
                    return
                delivery = self.install_delivery(requirement)
                # Decided again under the lock: an uninstall that ran while this
                # reuse waited leaves nothing to reuse, which is no failure.
                if self.install_kind_for(delivery) == RuntimeInstallKind.INSTALL:
                    report_progress(1)
                    return
                if not await self._reuse_locked(
                    requirement,
                    delivery,
                    cancel_event=cancel_event,
                    report_progress=report_progress,
                ):
                    raise EngineInstallationError(
                        "installed engine files differ from this release's catalog; "
                        "an update downloads them"
                    )
                report_progress(1)

    async def _reuse_locked(
        self,
        requirement: EngineRequirementDescriptor,
        delivery: EngineDelivery,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
    ) -> bool:
        """Reuse the installed files when only the publishing release changed.

        False when the record names other content, or when a full hash of the
        installed files finds a difference; that content is then remembered as
        an update. The only write is the final atomic record replace, so an
        interrupted reuse leaves the previous record for the next attempt.
        """

        requirement_id = requirement.requirement_id
        identity = content_sha256(delivery)
        if self.install_kind_for(delivery) != RuntimeInstallKind.REUSE:
            return False
        stop = InstallStop(cancel_event)
        root = self._requirement_root(requirement_id)
        loop = asyncio.get_running_loop()

        def progress(value: float) -> None:
            # The hashing runs in a worker thread; the job is updated on the loop.
            loop.call_soon_threadsafe(report_progress, value)

        try:
            if delivery.model_only and not has_model_unit_record(root):
                await self._adopt_model_unit(requirement, stop, progress)
            elif delivery.model_only:
                reused = await _cancellable_file_operation(
                    stop, verify_model_unit_for_reuse, root, requirement, stop, progress
                )
                await _commit_operation(commit_model_unit_reuse, root, reused, stop)
            else:
                await self._reuse_engine(delivery, stop, progress)
        except EngineInstallationError:
            self._reuse_rejected[requirement_id] = identity
            return False
        self._forget_verified(requirement_id, keep_records=True)
        self._reuse_rejected.pop(requirement_id, None)
        return True

    async def _adopt_model_unit(
        self,
        requirement: EngineRequirementDescriptor,
        stop: InstallStop,
        report_progress: Callable[[float], None],
    ) -> None:
        """Adopt the unit's files from an earlier install of another unit (issue #274)."""

        root = self._requirement_root(requirement.requirement_id)
        source = await _file_operation(self._adoption_source, requirement)
        if source is None:
            raise EngineInstallationError("no earlier install holds this unit's files")
        await _file_operation(self._remove_stale_install_residue, root)
        await _file_operation(remove_unactivated_version, root, requirement)
        adoption = await _cancellable_file_operation(
            stop, stage_model_unit_adoption, root, requirement, source, stop, report_progress
        )
        await _commit_operation(commit_model_unit_adoption, root, adoption, stop)
        # The unit is installed: the earlier copies are no longer needed. Files
        # the source still delivers itself (a shared licence) stay.
        source_requirement = self.requirement(SPLIT_MODEL_UNITS[requirement.requirement_id])
        kept = {
            item.path
            for delivery in (source_requirement.contents or (source_requirement,))
            if delivery.complete
            for item in delivery.model_delivery().files
        }
        await _file_operation(
            release_adopted_source, source, requirement.model_delivery(), frozenset(kept)
        )

    async def _reuse_engine(
        self,
        delivery: EngineDelivery,
        stop: InstallStop,
        report_progress: Callable[[float], None],
    ) -> None:
        requirement_id = delivery.requirement_id
        root = self._requirement_root(requirement_id)
        state = self._read_active_state(requirement_id)
        if state is None or not reusable_state(state, delivery):
            raise EngineInstallationError("the installed engine record changed")
        version_root = root / "versions" / state.directory
        files = await _cancellable_file_operation(
            stop,
            verify_installed_delivery,
            version_root,
            delivery,
            limits=_artifact_validation_limits(),
            cancel_event=stop,
            report_progress=lambda value: report_progress(0.95 * value),
        )
        reused = installed_state(delivery, install_directory=state.directory)

        def commit() -> None:
            with self._activation_lock(requirement_id):
                if stop.is_set():
                    raise asyncio.CancelledError
                if self._read_active_state(requirement_id) != state:
                    raise EngineInstallationError("the installed engine record changed")
                _atomic_write_json(root / "active.json", reused.to_dict())
                write_verification_record(
                    version_root / VERIFICATION_RECORD_NAME,
                    _verification_binding(reused, delivery, files),
                )

        await _commit_operation(commit)

    async def _install_locked(
        self,
        requirement: EngineRequirementDescriptor,
        *,
        cancel_event: asyncio.Event,
        report_progress: Callable[[float], None],
        probe_options: dict[str, object] | None,
        report_download: DownloadProgress | None,
    ) -> None:
        requirement_root = self._requirement_root(requirement.requirement_id)
        # Every step that walks, hashes, extracts or deletes installed files runs
        # in a worker thread: a speech worker archive is gigabytes, and on the
        # event loop it held every request, installation status included, for
        # minutes.
        await _file_operation(self._remove_stale_install_residue, requirement_root)
        if requirement.model_only:
            if await _file_operation(
                self.active_model_unit, requirement.requirement_id
            ) is None and not await self._reuse_locked(
                requirement, requirement, cancel_event=cancel_event, report_progress=report_progress
            ):
                await install_model_unit(
                    requirement_root,
                    requirement,
                    self._model_downloader_for(requirement),
                    cancel_event=cancel_event,
                    report_progress=report_progress,
                    report_download=report_download,
                )
            else:
                report_progress(1)
            return
        if await _file_operation(self.active_engine, requirement.requirement_id) is not None:
            report_progress(1)
            return
        # The content is fixed for this install. A later launch reads contentId
        # from active.json and does not detect the driver again.
        delivery = self.install_delivery(requirement)
        if await self._reuse_locked(
            requirement, delivery, cancel_event=cancel_event, report_progress=report_progress
        ):
            report_progress(1)
            return
        content_id = delivery.content_id if isinstance(delivery, EngineContentDescriptor) else None
        artifact_version = delivery.artifact_version
        if artifact_version is None:
            raise EngineInstallationError("engine catalog entry is incomplete")
        # Thread work polls this, never the job's cancel event: a shutdown must
        # stop it without recording a user cancellation.
        stop = InstallStop(cancel_event)
        staging = requirement_root / ".staging" / uuid4().hex
        version = requirement_root / "versions" / artifact_version
        active_state = self._read_active_state(requirement.requirement_id)
        version_is_referenced = (
            active_state is not None and active_state.directory == artifact_version
        )
        # On a first install there is no active version to preserve. Probe the
        # candidate at its final path and activate by writing active.json only;
        # this avoids a transient Windows directory rename denial when a native
        # worker or endpoint scanner still holds a handle in the candidate tree.
        # Stage away from an existing pointer even if its version tree is missing.
        new_version = (
            version
            if not version_is_referenced and not version.exists()
            else requirement_root / "versions" / f".{artifact_version}.{uuid4().hex}"
        )
        previous_version = requirement_root / f".previous-{uuid4().hex}"
        staging.mkdir(parents=True)
        new_version.parent.mkdir(parents=True, exist_ok=True)
        activated = False
        try:
            worker_descriptor = delivery.worker_artifact()
            model_descriptor = delivery.model_delivery()
            worker_archive = staging / worker_descriptor.file_name
            network = network_download(self._delivery_files(delivery), report_download)

            def worker_progress(copied: int) -> None:
                report_progress(0.25 * (copied / worker_descriptor.bytes))
                network.observe("worker", copied, size=worker_descriptor.bytes)

            # The smoke mirror changes only transport URLs. Integrity checks
            # still use the original catalog descriptor.
            download_descriptor = worker_descriptor
            if self._smoke_worker_mirror_url is not None:
                mirror = self._smoke_worker_mirror_url
                download_descriptor = replace(
                    worker_descriptor,
                    url=None
                    if worker_descriptor.parts
                    else f"{mirror}/{worker_descriptor.file_name}",
                    parts=tuple(
                        replace(part, url=f"{mirror}/{part.file_name}")
                        for part in worker_descriptor.parts
                    ),
                )
            await self.downloader.download(
                download_descriptor,
                worker_archive,
                cancel_event=cancel_event,
                progress=worker_progress,
            )
            await _cancellable_file_operation(
                stop,
                safe_extract_artifact,
                worker_archive,
                new_version / "worker",
                worker_descriptor,
                cancel_event=stop,
            )
            model_root = new_version / "model"
            model_root.mkdir()
            verified_worker_files = await _file_operation(
                _installed_engine_snapshot, new_version / "worker", model_root
            )
            # Fail before the model download rather than at the model probe.
            await _file_operation(_check_worker_path_lengths, new_version / "worker")
            probe_executable = self._resolved_child(
                new_version / "worker", worker_descriptor.entry_point
            )
            probe_engine = InstalledEngine(
                requirement_id=requirement.requirement_id,
                artifact_version=artifact_version,
                executable=probe_executable,
                model_dir=new_version / "model" / model_descriptor.entry_point,
                worker_sha256=await _file_operation(sha256_file, probe_executable),
                content_id=content_id,
            )
            try:
                code_probe = await self.worker_client.probe(
                    probe_engine,
                    include_model=False,
                    options=probe_options,
                )
            except asyncio.CancelledError:
                raise
            except WorkerExecutionError as error:
                raise EngineInstallationError(
                    f"engine worker code probe failed: {error}"
                ) from error
            except Exception as error:
                raise EngineInstallationError("engine worker code probe failed") from error
            if not code_probe.code_ready:
                raise EngineInstallationError(
                    f"engine worker code probe failed: {code_probe.detail}"
                )
            report_progress(0.35)

            model_downloader = self._model_downloader_for(requirement)
            completed_model_bytes = 0
            for file_descriptor in model_descriptor.files:
                if cancel_event.is_set():
                    raise asyncio.CancelledError
                destination = self._resolved_child(model_root, file_descriptor.path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists() or destination.is_symlink():
                    raise EngineInstallationError(
                        "direct model destination already exists or is unsafe"
                    )

                def model_progress(
                    copied: int,
                    *,
                    completed: int = completed_model_bytes,
                    key: str = file_descriptor.path,
                    size: int = file_descriptor.bytes,
                ) -> None:
                    report_progress(
                        0.35 + 0.5 * ((completed + copied) / model_descriptor.extracted_bytes)
                    )
                    network.observe(key, copied, size=size)

                await model_downloader.download(
                    file_descriptor,
                    destination,
                    cancel_event=cancel_event,
                    progress=model_progress,
                )
                completed_model_bytes += file_descriptor.bytes
            await _cancellable_file_operation(
                stop,
                verify_direct_model_files,
                model_root,
                model_descriptor,
                cancel_event=stop,
            )
            verified_files = await _file_operation(
                _installed_engine_snapshot, new_version / "worker", model_root
            )
            if verified_files is not None and verified_worker_files is not None:
                verified_files = tuple(
                    sorted(
                        verified_worker_files
                        + tuple(item for item in verified_files if item[0].startswith("model/"))
                    )
                )
            else:
                verified_files = None
            report_progress(0.85)
            engine_executable = self._resolved_child(
                new_version / "worker", worker_descriptor.entry_point
            )
            engine = InstalledEngine(
                requirement_id=requirement.requirement_id,
                artifact_version=artifact_version,
                executable=engine_executable,
                model_dir=self._resolved_child(model_root, model_descriptor.entry_point),
                worker_sha256=await _file_operation(sha256_file, engine_executable),
                content_id=content_id,
            )
            try:
                probe = await self.worker_client.probe(
                    engine,
                    include_model=True,
                    options=_probe_options_for_installed_content(engine, probe_options),
                )
            except WorkerExecutionError as error:
                raise EngineInstallationError(
                    f"engine post-install probe failed: {error}"
                ) from error
            if not probe.ready:
                raise EngineInstallationError(f"engine post-install probe failed: {probe.detail}")
            if cancel_event.is_set():
                raise asyncio.CancelledError
            # The post-install probe may load native OCR DLLs in a packaged
            # worker. Ensure every process handle is released before Windows
            # attempts the atomic version swap below.
            await self.worker_client.shutdown()
            state = installed_state(delivery, install_directory=artifact_version)
            if verified_files is not None:
                await _file_operation(
                    write_verification_record,
                    new_version / VERIFICATION_RECORD_NAME,
                    _verification_binding(state, delivery, verified_files),
                )
            requirement_id = requirement.requirement_id

            def activate_verified_version() -> None:
                # A same-version swap changes the tree behind the existing pointer.
                # Readers must see a consistent pointer, tree, and cache entry.
                with self._activation_lock(requirement_id):
                    if cancel_event.is_set():
                        raise asyncio.CancelledError
                    candidate_root = new_version.resolve()
                    final_root = version.parent.resolve() / version.name
                    active_engine = replace(
                        engine,
                        executable=final_root / engine.executable.relative_to(candidate_root),
                        model_dir=final_root / engine.model_dir.relative_to(candidate_root),
                    )
                    with self._verified_active_engines_lock:
                        previous_cache = self._verified_active_engines.pop(requirement_id, None)
                        if verified_files is not None:
                            self._verified_active_engines[requirement_id] = _VerifiedActiveEngine(
                                state=state,
                                engine=active_engine,
                                files=verified_files,
                            )
                    try:
                        _activate_version(
                            version=version,
                            new_version=new_version,
                            previous_version=previous_version,
                            active_state_path=requirement_root / "active.json",
                            state=state,
                        )
                    except BaseException:
                        with self._verified_active_engines_lock:
                            self._verified_active_engines.pop(requirement_id, None)
                            if previous_cache is not None:
                                self._verified_active_engines[requirement_id] = previous_cache
                        raise
                    installed_files = _installed_engine_snapshot(
                        version / "worker", version / "model"
                    )
                    if installed_files is None or installed_files != verified_files:
                        discard_verification_record(version / VERIFICATION_RECORD_NAME)
                        with self._verified_active_engines_lock:
                            self._verified_active_engines.pop(requirement_id, None)

            activation_error: OSError | None = None
            for activation_attempt in range(3):
                if cancel_event.is_set():
                    raise asyncio.CancelledError
                try:
                    await _commit_operation(activate_verified_version)
                    activation_error = None
                    break
                except OSError as error:
                    activation_error = error
                    if cancel_event.is_set():
                        raise asyncio.CancelledError from error
                    operation = getattr(error, "activation_operation", None)
                    if operation not in {"move_existing_version", "move_new_version"}:
                        raise
                    if activation_attempt == 2:
                        raise
                    await asyncio.sleep(1)
            if activation_error is not None:
                raise activation_error
            # The new version is active from here on: a cancel that arrives now
            # is too late, and reporting it would leave a cancelled job with an
            # installed engine.
            activated = True
            report_progress(1)
            await self._remove_replaced_versions(requirement.requirement_id, artifact_version)
        finally:
            cleanup_operation = _commit_operation if activated else _file_operation
            await cleanup_operation(
                _cleanup_install_attempt,
                staging=staging,
                new_version=new_version,
                previous_version=previous_version,
                version=version,
                activated=activated,
            )

    async def uninstall(self, requirement_id: str) -> None:
        """Remove the installed unit and its cached downloads; a unit not installed is a no-op.

        The caller guarantees that no capture or installation is running. The
        installed marker goes first, so a crash midway leaves the unit reported
        as not installed; uninstalling again or installing removes what is left.
        """

        lock = self._locks.setdefault(requirement_id, asyncio.Lock())
        async with lock:
            requirement_root = self._requirement_root(requirement_id)
            if requirement_root.is_dir():
                with _ExclusiveInstallFile(requirement_root / ".install.lock"):
                    await asyncio.to_thread(remove_installed_markers, requirement_root)
                    self._forget_verified(requirement_id)
                    if await asyncio.to_thread(has_unit_files, requirement_root):
                        # An idle OCR worker may still hold the files open.
                        await self.worker_client.shutdown()
                        await asyncio.to_thread(remove_unit_files, requirement_root)
            try:
                requirement = self.requirement(requirement_id)
            except EngineCatalogError:
                # A catalog without the unit lists no downloads of it to free.
                return
            await asyncio.to_thread(
                remove_cached_downloads,
                self._download_cache,
                requirement,
                self.catalog.requirements,
            )

    def _forget_verified(self, requirement_id: str, *, keep_records: bool = False) -> None:
        """Drop what this process verified; ``keep_records`` keeps the files on disk."""

        root = self._requirement_root(requirement_id)
        if not keep_records:
            self._reuse_rejected.pop(requirement_id, None)
            for record in (root / "versions").glob(f"*/{VERIFICATION_RECORD_NAME}"):
                discard_verification_record(record)
        with self._verified_active_engines_lock:
            self._verified_active_engines.pop(requirement_id, None)
            self._verified_model_units.pop(requirement_id, None)
        for cache in (self._ocr_compute_preflight_cache, self._ocr_compute_selection_cache):
            for key in [key for key in cache if key[0].requirement_id == requirement_id]:
                del cache[key]

    async def shutdown(self) -> None:
        await self.worker_client.shutdown()

    def _requirement_root(self, requirement_id: str) -> Path:
        if not requirement_id or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in requirement_id
        ):
            raise EngineInstallationError("engine requirement ID is unsafe")
        return self.root / requirement_id

    @staticmethod
    def _resolved_child(root: Path, relative: str) -> Path:
        return _resolved_child_impl(root, relative)

    @staticmethod
    def _remove_inactive_versions(
        root: Path, active_version: str, *, keep: frozenset[str] = frozenset()
    ) -> None:
        _remove_inactive_versions_impl(root, active_version, keep=keep)

    @classmethod
    def _remove_stale_install_residue(cls, root: Path) -> None:
        _remove_stale_install_residue_impl(root)


__all__ = [
    "EngineFilesInUseError",
    "EngineInstallBusyError",
    "EngineInstallationError",
    "EngineInstallationManager",
    "EngineResolutionTimeoutError",
    "ExtractionRuntimeUnavailableError",
    "RequirementResolutionTimeoutError",
    "SpeechModelNotInstalledError",
    "HttpArtifactDownloader",
    "NetworkOutageRetry",
    "LocalModelFileDownloader",
    "safe_extract_artifact",
    "sha256_file",
    "verify_extracted_artifact",
]
