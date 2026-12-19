"""Content identity of an engine delivery, and reuse of installed files (issue #579).

Whether an engine is installed depends on what runs, not on which release
published it. A release that delivers the same files again reuses the installed
copy: every installed file is hashed again in full against the new catalog,
and only the active record changes. Nothing is downloaded, extracted or moved.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from pathlib import Path

from capture_runtime.contracts import RuntimeInstallKind
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    ENGINE_IDENTITY_STATE_VERSION,
    ActivatedArtifact,
    ActiveEngineState,
    EngineContentDescriptor,
    EngineRequirementDescriptor,
    canonical_json_bytes,
)

from ._engine_installation_activation import InstalledFileSnapshot, installed_engine_snapshot
from ._engine_installation_artifacts import (
    ArtifactValidationLimits,
    verify_direct_model_files,
    verify_extracted_artifact,
)
from ._engine_installation_errors import EngineInstallationError

type EngineDelivery = EngineRequirementDescriptor | EngineContentDescriptor


def delivery_content_id(delivery: EngineDelivery) -> str | None:
    return delivery.content_id if isinstance(delivery, EngineContentDescriptor) else None


def content_sha256(delivery: EngineDelivery) -> str:
    """SHA-256 of what runs: worker archive and model files, without URLs or the release.

    A models-only unit has no worker part. ``artifactVersion``, URLs, revisions
    and licence metadata do not change what runs, so they are left out.
    """

    model = delivery.model_delivery()
    payload: dict[str, object] = {
        "requirementId": delivery.requirement_id,
        "contentId": delivery_content_id(delivery),
        "model": {
            "entryPoint": model.entry_point,
            "files": [
                {"path": item.path, "bytes": item.bytes, "sha256": item.sha256}
                for item in sorted(model.files, key=lambda item: item.path)
            ],
        },
    }
    if not delivery.model_only:
        worker = delivery.worker_artifact()
        payload["worker"] = {
            "sha256": worker.sha256,
            "bytes": worker.bytes,
            "entryPoint": worker.entry_point,
        }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _activated(state: ActiveEngineState) -> dict[str, str]:
    return {item.role: item.sha256 for item in state.activated_artifacts}


def state_names_delivery(state: ActiveEngineState, delivery: EngineDelivery) -> bool:
    """Whether the record is the one installing this delivery writes. Reads no file."""

    if (
        delivery.artifact_version is None
        or state.artifact_version != delivery.artifact_version
        or _activated(state)
        != {
            "worker": delivery.worker_artifact().sha256,
            "model": delivery.model_delivery().manifest_sha256,
        }
    ):
        return False
    return state.content_sha256 is None or state.content_sha256 == content_sha256(delivery)


def reusable_state(state: ActiveEngineState, delivery: EngineDelivery) -> bool:
    """Whether the record names this delivery's content as another release published it.

    Reads no file. A version 3 record compares the content identity. A version 1
    or 2 record names only the worker archive; the full check of the files then
    decides about the model files. The same release that is not ready has files
    that changed on disk, so it is an update.
    """

    if (
        state.requirement_id != delivery.requirement_id
        or state.content_id != delivery_content_id(delivery)
        or state.artifact_version == delivery.artifact_version
    ):
        return False
    if state.content_sha256 is not None:
        return state.content_sha256 == content_sha256(delivery)
    return _activated(state).get("worker") == delivery.worker_artifact().sha256


def engine_install_kind(
    state: ActiveEngineState | None, delivery: EngineDelivery, *, reuse_rejected: bool
) -> RuntimeInstallKind:
    if state is None:
        return RuntimeInstallKind.INSTALL
    if not reuse_rejected and reusable_state(state, delivery):
        return RuntimeInstallKind.REUSE
    return RuntimeInstallKind.UPDATE


def installed_state(delivery: EngineDelivery, *, install_directory: str) -> ActiveEngineState:
    """The version 3 record of ``delivery`` installed in ``versions/<install_directory>``."""

    worker = delivery.worker_artifact()
    model = delivery.model_delivery()
    artifact_version = delivery.artifact_version
    if artifact_version is None:
        raise EngineInstallationError("engine catalog entry is incomplete")
    return ActiveEngineState(
        requirement_id=delivery.requirement_id,
        artifact_version=artifact_version,
        worker_protocol_version=worker.worker_protocol_version,
        entry_point=(
            Path("versions") / install_directory / "worker" / worker.entry_point
        ).as_posix(),
        activated_artifacts=(
            ActivatedArtifact("worker", worker.sha256),
            ActivatedArtifact("model", model.manifest_sha256),
        ),
        state_version=ENGINE_IDENTITY_STATE_VERSION,
        content_id=delivery_content_id(delivery),
        content_sha256=content_sha256(delivery),
        install_directory=install_directory,
    )


def verify_installed_delivery(
    version_root: Path,
    delivery: EngineDelivery,
    *,
    limits: ArtifactValidationLimits,
    cancel_event: asyncio.Event,
    report_progress: Callable[[float], None],
) -> InstalledFileSnapshot:
    """Hash every installed worker and model file in full against ``delivery``.

    Sizes and times are not trusted (issue #579): a file changed in place with
    the same size and times fails here. Raises EngineInstallationError on any
    difference, including a file that changes while it is hashed.
    """

    worker = delivery.worker_artifact()
    model = delivery.model_delivery()
    worker_root = version_root / "worker"
    model_root = version_root / "model"
    before = installed_engine_snapshot(worker_root, model_root)
    if before is None:
        raise EngineInstallationError("installed engine files are missing or unsafe")
    total = worker.extracted_bytes + model.extracted_bytes
    done = 0

    def verified(size: int) -> None:
        nonlocal done
        done += size
        report_progress(min(done / total, 1.0))

    verify_extracted_artifact(
        worker_root, worker, limits=limits, cancel_event=cancel_event, verified=verified
    )
    verify_direct_model_files(
        model_root, model, limits=limits, cancel_event=cancel_event, verified=verified
    )
    if installed_engine_snapshot(worker_root, model_root) != before:
        raise EngineInstallationError("installed engine files changed while they were checked")
    return before


__all__ = [
    "EngineDelivery",
    "content_sha256",
    "delivery_content_id",
    "engine_install_kind",
    "installed_state",
    "reusable_state",
    "state_names_delivery",
    "verify_installed_delivery",
]
