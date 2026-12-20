"""Install units that are models only and run inside another unit's worker.

A model unit has no worker to download, probe or start, so it does not go
through the engine activation path: its files are downloaded beside the final
location, verified against the catalog, and moved into place in one rename.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from capture_runtime.contracts import RuntimeInstallKind
from capture_runtime.file_lock import replace_with_retry
from capture_runtime.install_progress import DownloadProgress
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    EngineCatalogError,
    EngineModelDeliveryDescriptor,
    EngineRequirementDescriptor,
)

from ._engine_download_cache import network_download
from ._engine_installation_activation import (
    VERIFICATION_RECORD_NAME,
    atomic_write_json,
    discard_verification_record,
    matches_verification_record,
    verification_record,
    write_verification_record,
)
from ._engine_installation_artifacts import verify_direct_model_files
from ._engine_installation_download import (
    ModelFileDownloader,
    _cancellable_file_operation,
    _commit_operation,
    _file_operation,
)
from ._engine_installation_errors import EngineInstallationError
from ._engine_installation_residue import is_reparse_point, remove_inactive_versions
from ._install_stop import InstallStop
from ._installed_engine_reuse import content_sha256

STATE_FILE_NAME = "active-model.json"
STATE_VERSION = "1"
# Version 2 adds the content identity and the directory under ``versions``,
# which a reuse keeps while ``artifactVersion`` moves on (issue #579).
IDENTITY_STATE_VERSION = "2"
_STATE_KEYS = frozenset({"stateVersion", "requirementId", "artifactVersion", "manifestSha256"})
_IDENTITY_KEYS = _STATE_KEYS | {"contentSha256", "installDirectory"}

ModelUnitSnapshot = tuple[tuple[str, int, int, int], ...]


def remove_inactive_model_unit_versions(app_data: Path) -> None:
    """Prune installed model units before serving, with the app-data lock held."""
    engines = app_data / "engines"
    try:
        for parent in (app_data, engines):
            metadata = parent.lstat()
            if is_reparse_point(parent, metadata) or not stat.S_ISDIR(metadata.st_mode):
                return
        for root in engines.iterdir():
            try:
                metadata = root.lstat()
                if is_reparse_point(root, metadata) or not stat.S_ISDIR(metadata.st_mode):
                    continue
                state_path = root / STATE_FILE_NAME
                metadata = state_path.lstat()
                if is_reparse_point(state_path, metadata) or not stat.S_ISREG(metadata.st_mode):
                    continue
                state = _parsed_state(json.loads(state_path.read_text(encoding="utf-8")))
                if state is None or state["requirementId"] != root.name:
                    continue
                remove_inactive_versions(root, _directory(state))
            except (OSError, ValueError):
                continue
    except OSError:
        return


def _is_version_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value[0].isascii()
        and value[0].isalnum()
        and all(c.isascii() and (c.isalnum() or c in ".-_+") for c in value)
    )


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def _parsed_state(state: object) -> dict[str, str] | None:
    """A version 1 or 2 state, or None for anything else (a newer runtime's state included)."""

    if not isinstance(state, dict):
        return None
    keys = set(state)
    version = state.get("stateVersion")
    if not (
        (version == STATE_VERSION and keys == _STATE_KEYS)
        or (
            version == IDENTITY_STATE_VERSION
            and keys == _IDENTITY_KEYS
            and _is_sha256(state["contentSha256"])
            and _is_version_name(state["installDirectory"])
        )
    ):
        return None
    if (
        not isinstance(state["requirementId"], str)
        or not _is_version_name(state["artifactVersion"])
        or not _is_sha256(state["manifestSha256"])
    ):
        return None
    return state


def _read_state(root: Path) -> dict[str, str] | None:
    try:
        return _parsed_state(json.loads((root / STATE_FILE_NAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def has_model_unit_record(root: Path) -> bool:
    """Whether the unit has a state this runtime reads, whatever release wrote it."""

    return _read_state(root) is not None


def _directory(state: dict[str, str]) -> str:
    """The directory under ``versions``; version 1 named it after the artifact version."""

    return state.get("installDirectory") or state["artifactVersion"]


def _delivery(requirement: EngineRequirementDescriptor) -> EngineModelDeliveryDescriptor:
    if not requirement.model_only:
        raise EngineCatalogError(f"{requirement.requirement_id} is not a model unit")
    return requirement.model_delivery()


def _installed_directory(root: Path, delivery: EngineModelDeliveryDescriptor) -> str:
    state = _read_state(root)
    return delivery.artifact_version if state is None else _directory(state)


def _model_root(root: Path, directory: str) -> Path:
    return root / "versions" / directory / "model"


def model_unit_verification_record_path(root: Path, directory: str) -> Path:
    # Beside the version's model directory, outside the files it describes, and
    # removed with the version, so a verification that finishes after an
    # uninstall cannot write it back.
    return root / "versions" / directory / VERIFICATION_RECORD_NAME


def model_unit_record(
    requirement: EngineRequirementDescriptor, *, install_directory: str
) -> dict[str, str]:
    delivery = _delivery(requirement)
    return {
        "stateVersion": IDENTITY_STATE_VERSION,
        "requirementId": requirement.requirement_id,
        "artifactVersion": delivery.artifact_version,
        "manifestSha256": delivery.manifest_sha256,
        "contentSha256": content_sha256(requirement),
        "installDirectory": install_directory,
    }


def _names_delivery(state: dict[str, str], requirement: EngineRequirementDescriptor) -> bool:
    delivery = _delivery(requirement)
    return (
        state["requirementId"] == requirement.requirement_id
        and state["artifactVersion"] == delivery.artifact_version
        and state["manifestSha256"] == delivery.manifest_sha256
        and state.get("contentSha256", content_sha256(requirement)) == content_sha256(requirement)
    )


def _reusable(state: dict[str, str] | None, requirement: EngineRequirementDescriptor) -> bool:
    """The state names this content as another release published it; reads no file.

    A version 1 state names no content identity: the full check of the files decides.
    """

    return (
        state is not None
        and state["requirementId"] == requirement.requirement_id
        and state["artifactVersion"] != _delivery(requirement).artifact_version
        and state.get("contentSha256", content_sha256(requirement)) == content_sha256(requirement)
    )


def model_unit_install_kind(
    root: Path, requirement: EngineRequirementDescriptor, *, reuse_rejected: bool
) -> RuntimeInstallKind:
    state = _read_state(root)
    if state is None:
        return RuntimeInstallKind.INSTALL
    if not reuse_rejected and _reusable(state, requirement):
        return RuntimeInstallKind.REUSE
    return RuntimeInstallKind.UPDATE


def model_unit_snapshot(root: Path, requirement: EngineRequirementDescriptor) -> ModelUnitSnapshot:
    """Paths, sizes, modification times and Windows creation times; cheap to compare."""

    return model_files_snapshot(
        _model_root(root, _installed_directory(root, _delivery(requirement)))
    )


def model_files_snapshot(model_root: Path) -> ModelUnitSnapshot:
    files: list[tuple[str, int, int, int]] = []
    try:
        if not model_root.is_dir() or model_root.is_symlink():
            return ()
        for path in model_root.rglob("*"):
            if path.is_symlink():
                return ()
            if path.is_file():
                stat = path.stat()
                files.append(
                    (
                        path.relative_to(model_root).as_posix(),
                        stat.st_size,
                        stat.st_mtime_ns,
                        stat.st_ctime_ns,
                    )
                )
        return tuple(sorted(files))
    except (OSError, RuntimeError):
        return ()


def model_unit_state(root: Path) -> str:
    """The raw state file, to notice a reinstall between two cheap checks."""

    try:
        return (root / STATE_FILE_NAME).read_text(encoding="utf-8")
    except OSError:
        return ""


def requirement_model_dir(root: Path, requirement: EngineRequirementDescriptor) -> Path:
    delivery = _delivery(requirement)
    return _model_root(root, _installed_directory(root, delivery)) / delivery.entry_point


def active_model_unit_dir(root: Path, requirement: EngineRequirementDescriptor) -> Path | None:
    """The unit's model directory when the catalog's exact files are installed."""

    delivery = _delivery(requirement)
    state = _read_state(root)
    if state is None or not _names_delivery(state, requirement):
        return None
    model_root = _model_root(root, _directory(state))
    record_path = model_unit_verification_record_path(root, _directory(state))
    files = model_unit_snapshot(root, requirement)
    record = verification_record({**state, "modelDelivery": delivery.to_dict()}, files or None)
    record_matches = matches_verification_record(record_path, record)
    if not record_matches:
        discard_verification_record(record_path)
        try:
            verify_direct_model_files(model_root, delivery)
        except EngineInstallationError:
            return None
    if not files or model_unit_snapshot(root, requirement) != files:
        discard_verification_record(record_path)
        return None
    model_dir = model_root / delivery.entry_point
    if not model_dir.is_dir():
        return None
    if not record_matches:
        write_verification_record(record_path, record)
    return model_dir


async def install_model_unit(
    root: Path,
    requirement: EngineRequirementDescriptor,
    downloader: ModelFileDownloader,
    *,
    cancel_event: asyncio.Event,
    report_progress: Callable[[float], None],
    report_download: DownloadProgress | None = None,
) -> None:
    delivery = _delivery(requirement)
    final = root / "versions" / delivery.artifact_version
    staging = root / "versions" / f".{delivery.artifact_version}.{uuid4().hex}"
    model_root = staging / "model"
    model_root.mkdir(parents=True)
    try:
        network = network_download(
            ((item.path, item, downloader) for item in delivery.files), report_download
        )
        completed = 0
        for descriptor in delivery.files:
            if cancel_event.is_set():
                raise asyncio.CancelledError
            destination = (model_root / descriptor.path).resolve()
            if not destination.is_relative_to(model_root.resolve()):
                raise EngineInstallationError("direct model destination is unsafe")
            destination.parent.mkdir(parents=True, exist_ok=True)

            def progress(
                copied: int,
                *,
                done: int = completed,
                key: str = descriptor.path,
                size: int = descriptor.bytes,
            ) -> None:
                report_progress(0.95 * (done + copied) / delivery.extracted_bytes)
                network.observe(key, copied, size=size)

            await downloader.download(
                descriptor, destination, cancel_event=cancel_event, progress=progress
            )
            completed += descriptor.bytes
        # Hashing and deleting gigabytes run in a worker thread so that the
        # event loop keeps answering requests, installation status included.
        stop = InstallStop(cancel_event)
        await _cancellable_file_operation(
            stop, verify_direct_model_files, model_root, delivery, cancel_event=stop
        )
        verified_files = await _file_operation(model_files_snapshot, model_root)
        state = model_unit_record(requirement, install_directory=delivery.artifact_version)
        if cancel_event.is_set():
            raise asyncio.CancelledError
        state_path = root / STATE_FILE_NAME
        # Without its state file the previous copy is no longer active, so it can
        # be replaced; the new copy becomes active only once its state is written.
        for record_path in (root / "versions").glob(f"*/{VERIFICATION_RECORD_NAME}"):
            discard_verification_record(record_path)
        state_path.unlink(missing_ok=True)
        if final.exists():
            await _file_operation(shutil.rmtree, final)
        await _file_operation(replace_with_retry, staging, final)
        if cancel_event.is_set():
            raise asyncio.CancelledError
        pending = state_path.with_suffix(f".{uuid4().hex}.tmp")
        pending.write_text(
            json.dumps(
                state,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        try:
            await _commit_operation(replace_with_retry, pending, state_path)
        finally:
            pending.unlink(missing_ok=True)
        files = model_unit_snapshot(root, requirement)
        if files and files == verified_files:
            await _commit_operation(
                write_verification_record,
                model_unit_verification_record_path(root, delivery.artifact_version),
                verification_record(
                    {**state, "modelDelivery": delivery.to_dict()},
                    files,
                ),
            )
        # The state file makes the unit active; a cancel after it is too late.
        report_progress(1)
    finally:
        # Left behind only by a cancel or a failure: the files it holds can be
        # gigabytes. The drain finishes the removal before a cancel propagates.
        if staging.exists():
            await _file_operation(shutil.rmtree, staging, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class ModelUnitReuse:
    """What a reuse commits once every model file matched: the old and the new state."""

    previous: dict[str, str]
    state: dict[str, str]
    record: dict[str, object]


def verify_model_unit_for_reuse(
    root: Path,
    requirement: EngineRequirementDescriptor,
    cancel_event: asyncio.Event,
    report_progress: Callable[[float], None],
) -> ModelUnitReuse:
    """Hash the installed model files in full against this release's catalog.

    Raises EngineInstallationError when the state names other content or a file
    differs. Writes nothing: ``commit_model_unit_reuse`` activates.
    """

    delivery = _delivery(requirement)
    state = _read_state(root)
    if state is None or not _reusable(state, requirement):
        raise EngineInstallationError("the installed model unit record changed")
    directory = _directory(state)
    model_root = _model_root(root, directory)
    before = model_files_snapshot(model_root)
    done = 0

    def verified(size: int) -> None:
        nonlocal done
        done += size
        report_progress(0.95 * min(done / delivery.extracted_bytes, 1.0))

    verify_direct_model_files(model_root, delivery, cancel_event=cancel_event, verified=verified)
    if not before or model_files_snapshot(model_root) != before:
        raise EngineInstallationError("installed model files changed while they were checked")
    reused = model_unit_record(requirement, install_directory=directory)
    return ModelUnitReuse(
        previous=state,
        state=reused,
        record=verification_record({**reused, "modelDelivery": delivery.to_dict()}, before),
    )


def commit_model_unit_reuse(root: Path, reuse: ModelUnitReuse, stop: asyncio.Event) -> None:
    """Replace the state file, the only write that activates, unless stopped or changed."""

    if stop.is_set():
        raise asyncio.CancelledError
    if _read_state(root) != reuse.previous:
        raise EngineInstallationError("the installed model unit record changed")
    atomic_write_json(root / STATE_FILE_NAME, reuse.state)
    write_verification_record(
        model_unit_verification_record_path(root, reuse.state["installDirectory"]), reuse.record
    )


__all__ = [
    "STATE_FILE_NAME",
    "ModelUnitSnapshot",
    "has_model_unit_record",
    "model_files_snapshot",
    "model_unit_record",
    "model_unit_verification_record_path",
    "active_model_unit_dir",
    "install_model_unit",
    "model_unit_snapshot",
    "ModelUnitReuse",
    "commit_model_unit_reuse",
    "model_unit_install_kind",
    "model_unit_state",
    "requirement_model_dir",
    "remove_inactive_model_unit_versions",
    "verify_model_unit_for_reuse",
]
