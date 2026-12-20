"""Move model files that an earlier release installed inside another unit into their own unit.

Up to 0.14, the ``cuda`` content of speech recognition carried TEA-ASR-1.1. From
0.15.0 that model is the optional unit ``speech-recognition-high-accuracy``
(issue #274). A computer that has the earlier content keeps the model without a
download: its files are linked (or copied, when the disk has room) into the new
unit, every file is hashed in full against the new unit's catalog, and one
atomic state write makes the unit installed. Only then are the files removed
from the earlier install. A file that does not match leaves everything where it
was, and a speech recognition update then keeps that earlier directory.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import stat
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

from capture_runtime.constants import (
    HIGH_ACCURACY_SPEECH_REQUIREMENT_ID,
    SPEECH_RECOGNITION_REQUIREMENT_ID,
)
from capture_runtime.file_lock import replace_with_retry
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    ActiveEngineState,
    EngineCatalogError,
    EngineModelDeliveryDescriptor,
    EngineRequirementDescriptor,
)

from ._engine_installation_activation import (
    atomic_write_json,
    verification_record,
    write_verification_record,
)
from ._engine_installation_artifacts import verify_direct_model_files
from ._engine_installation_errors import EngineInstallationError
from ._engine_installation_residue import (
    is_reparse_point,
    remove_residue_path,
    resolved_child,
)
from ._engine_model_units import (
    STATE_FILE_NAME,
    has_model_unit_record,
    model_files_snapshot,
    model_unit_record,
    model_unit_verification_record_path,
)

# A model unit, and the requirement whose earlier installs held its files.
SPLIT_MODEL_UNITS: Mapping[str, str] = {
    HIGH_ACCURACY_SPEECH_REQUIREMENT_ID: SPEECH_RECOGNITION_REQUIREMENT_ID,
}
# Room left on the disk after copying, so an adoption never fills it.
_FREE_SPACE_MARGIN_BYTES = 512 * 1024**2
_COPY_CHUNK_BYTES = 8 * 1024**2


def _source_versions(source_root: Path) -> list[Path]:
    """The source requirement's version directories, the active one first."""

    versions = source_root / "versions"
    try:
        metadata = versions.lstat()
        if is_reparse_point(versions, metadata) or not stat.S_ISDIR(metadata.st_mode):
            return []
        found = []
        for item in sorted(versions.iterdir()):
            metadata = item.lstat()
            if (
                not item.name.startswith(".")
                and not is_reparse_point(item, metadata)
                and stat.S_ISDIR(metadata.st_mode)
            ):
                found.append(item)
    except OSError:
        return []
    active = _active_directory(source_root)
    return sorted(found, key=lambda item: item.name != active)


def _active_directory(source_root: Path) -> str | None:
    try:
        state = ActiveEngineState.from_dict(
            json.loads((source_root / "active.json").read_text(encoding="utf-8"))
        )
    except (OSError, ValueError, EngineCatalogError):
        return None
    return state.directory


def _holds(model_root: Path, delivery: EngineModelDeliveryDescriptor) -> bool:
    """Whether every file of ``delivery`` is a regular file of its size under ``model_root``."""

    for item in delivery.files:
        try:
            path = resolved_child(model_root, item.path)
            metadata = path.lstat()
        except (OSError, EngineInstallationError):
            return False
        if (
            is_reparse_point(path, metadata)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size != item.bytes
        ):
            return False
    return True


def adoption_sources(source_root: Path, delivery: EngineModelDeliveryDescriptor) -> list[Path]:
    """Version directories of an earlier install that hold every file of ``delivery``.

    Sizes only: an adoption hashes every file in full before anything becomes active.
    """

    return [
        version for version in _source_versions(source_root) if _holds(version / "model", delivery)
    ]


@dataclass(frozen=True, slots=True)
class ModelUnitAdoption:
    """Files staged beside the unit's versions, verified, and the state that activates them."""

    staging: Path
    source: Path
    state: dict[str, str]
    record: dict[str, object]


def _copy(origin: Path, target: Path, stop: asyncio.Event, copied: Callable[[int], None]) -> None:
    with origin.open("rb") as reader, target.open("xb") as writer:
        while chunk := reader.read(_COPY_CHUNK_BYTES):
            if stop.is_set():
                raise asyncio.CancelledError
            writer.write(chunk)
            copied(len(chunk))


def _link_or_list(
    source_model: Path,
    model_root: Path,
    delivery: EngineModelDeliveryDescriptor,
    stop: asyncio.Event,
) -> list[tuple[Path, Path]]:
    """Hard-link each file into ``model_root``; return the ones that need a copy."""

    copies: list[tuple[Path, Path]] = []
    for item in delivery.files:
        if stop.is_set():
            raise asyncio.CancelledError
        origin = resolved_child(source_model, item.path)
        target = model_root.joinpath(*PurePosixPath(item.path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(origin, target)
        except OSError:
            # Another volume, or a file system without hard links.
            copies.append((origin, target))
    return copies


def stage_model_unit_adoption(
    root: Path,
    requirement: EngineRequirementDescriptor,
    source: Path,
    stop: asyncio.Event,
    report_progress: Callable[[float], None],
) -> ModelUnitAdoption:
    """Link or copy the files of ``source`` beside the unit's versions and hash them in full.

    Writes nothing the unit reads: ``commit_model_unit_adoption`` activates.
    Raises EngineInstallationError when a file differs or the files cannot be
    linked or copied, and OSError ENOSPC when the disk lacks room for a copy;
    the staged copy is then removed and ``source`` is untouched.
    """

    delivery = requirement.model_delivery()
    directory = delivery.artifact_version
    staging = root / "versions" / f".{directory}.{uuid4().hex}"
    model_root = staging / "model"
    try:
        model_root.mkdir(parents=True)
        copies = _link_or_list(source / "model", model_root, delivery, stop)
        copy_bytes = sum(origin.stat().st_size for origin, _target in copies)
        if copies and shutil.disk_usage(model_root).free < copy_bytes + _FREE_SPACE_MARGIN_BYTES:
            # Not a property of the files: the adoption is retried, never turned into a download.
            raise OSError(
                errno.ENOSPC, "there is not enough free disk space to copy the model files"
            )
        total = copy_bytes + delivery.extracted_bytes
        done = 0

        def advanced(size: int) -> None:
            nonlocal done
            done += size
            report_progress(0.95 * min(done / total, 1.0))

        for origin, target in copies:
            _copy(origin, target, stop, advanced)
        before = model_files_snapshot(model_root)
        verify_direct_model_files(model_root, delivery, cancel_event=stop, verified=advanced)
        if not before or model_files_snapshot(model_root) != before:
            raise EngineInstallationError("staged model files changed while they were checked")
        state = model_unit_record(requirement, install_directory=directory)
        record = verification_record({**state, "modelDelivery": delivery.to_dict()}, before)
        return ModelUnitAdoption(staging=staging, source=source, state=state, record=record)
    except BaseException as error:
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(error, OSError) and error.errno != errno.ENOSPC:
            raise EngineInstallationError(
                "installed model files could not be linked or copied into their unit"
            ) from error
        raise


def remove_unactivated_version(root: Path, requirement: EngineRequirementDescriptor) -> None:
    """Remove what an adoption interrupted before its state write left in the final place.

    Called before staging, so the disk check counts the space that directory held.
    """

    if not has_model_unit_record(root):
        remove_residue_path(root / "versions" / requirement.model_delivery().artifact_version)


def commit_model_unit_adoption(
    root: Path, adoption: ModelUnitAdoption, stop: asyncio.Event
) -> None:
    """Move the staged files into place and write the state, the only write that activates.

    An interruption before the state write leaves the unit not installed; the
    next attempt removes what was moved and starts again.
    """

    try:
        if stop.is_set():
            raise asyncio.CancelledError
        if has_model_unit_record(root):
            raise EngineInstallationError("the model unit was installed meanwhile")
        directory = adoption.state["installDirectory"]
        final = root / "versions" / directory
        # A version directory without a state is what an interrupted install left.
        remove_residue_path(final)
        replace_with_retry(adoption.staging, final)
        atomic_write_json(root / STATE_FILE_NAME, adoption.state)
    finally:
        shutil.rmtree(adoption.staging, ignore_errors=True)
    write_verification_record(model_unit_verification_record_path(root, directory), adoption.record)


def release_adopted_source(
    source: Path, delivery: EngineModelDeliveryDescriptor, kept_paths: Collection[str]
) -> None:
    """Remove from the earlier install the files that now belong to the unit only.

    ``kept_paths`` are files the source requirement still delivers itself, such
    as a licence both units cite. Best effort: a file that cannot be removed now
    goes with the earlier directory when speech recognition is updated.
    """

    model_root = source / "model"
    parents: set[Path] = set()
    for item in delivery.files:
        if item.path in kept_paths:
            continue
        path = model_root.joinpath(*PurePosixPath(item.path).parts)
        try:
            path.unlink()
        except OSError:
            continue
        parents.update(parent for parent in path.parents if model_root in parent.parents)
    for parent in sorted(parents, key=lambda item: len(item.parts), reverse=True):
        try:
            parent.rmdir()
        except OSError:
            continue


__all__ = [
    "SPLIT_MODEL_UNITS",
    "ModelUnitAdoption",
    "adoption_sources",
    "commit_model_unit_adoption",
    "release_adopted_source",
    "remove_unactivated_version",
    "stage_model_unit_adoption",
]
