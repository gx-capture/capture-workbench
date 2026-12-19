from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from capture_runtime.contracts import RuntimeInstallation, RuntimeRequirement

NOW = datetime(2026, 11, 2, tzinfo=UTC)


def _installation(**download: int) -> dict[str, object]:
    return {
        "installationId": "installation-1",
        "requirementId": "speech-recognition",
        "status": "running",
        "progress": 0.4,
        "createdAt": NOW.isoformat(),
        "updatedAt": NOW.isoformat(),
        **download,
    }


def test_an_installation_without_a_known_size_has_no_download_bytes() -> None:
    job = RuntimeInstallation.model_validate(_installation())

    assert job.download_bytes is None
    assert job.downloaded_bytes is None


def test_download_bytes_round_trip_on_the_wire() -> None:
    job = RuntimeInstallation.model_validate(_installation(downloadBytes=1000, downloadedBytes=400))

    wire = job.model_dump(mode="json", by_alias=True)
    assert (wire["downloadBytes"], wire["downloadedBytes"]) == (1000, 400)


@pytest.mark.parametrize(
    "download",
    [
        {"downloadBytes": 1000},
        {"downloadedBytes": 400},
        {"downloadBytes": 1000, "downloadedBytes": 1001},
        {"downloadBytes": 0, "downloadedBytes": 0},
        {"downloadBytes": 1000, "downloadedBytes": -1},
    ],
)
def test_download_bytes_must_be_a_consistent_pair(download: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        RuntimeInstallation.model_validate(_installation(**download))


def _requirement(status: str, **fields: object) -> dict[str, object]:
    return {
        "requirementId": "text-recognition",
        "kind": "text-recognition",
        "displayName": "Text recognition",
        "status": status,
        "requiredFor": ["pdf"],
        "installStrategy": "runtime-catalog",
        **fields,
    }


@pytest.mark.parametrize("kind", ["install", "update", "reuse"])
def test_install_kind_round_trips_on_requirements_and_installations(kind: str) -> None:
    requirement = RuntimeRequirement.model_validate(_requirement("installable", installKind=kind))
    job = RuntimeInstallation.model_validate({**_installation(), "installKind": kind})

    assert requirement.model_dump(mode="json", by_alias=True)["installKind"] == kind
    assert job.model_dump(mode="json", by_alias=True)["installKind"] == kind


@pytest.mark.parametrize("status", ["ready", "unavailable", "manual_action_required", "missing"])
def test_install_kind_is_only_on_an_installable_requirement(status: str) -> None:
    assert RuntimeRequirement.model_validate(_requirement(status)).install_kind is None
    with pytest.raises(ValidationError, match="installKind"):
        RuntimeRequirement.model_validate(_requirement(status, installKind="update"))


def test_an_unknown_install_kind_is_rejected() -> None:
    with pytest.raises(ValidationError):
        RuntimeInstallation.model_validate({**_installation(), "installKind": "repair"})


def test_a_reuse_has_no_download_bytes() -> None:
    with pytest.raises(ValidationError, match="reuse downloads nothing"):
        RuntimeRequirement.model_validate(
            _requirement("installable", installKind="reuse", downloadBytes=1000)
        )
    with pytest.raises(ValidationError, match="reuse downloads nothing"):
        RuntimeInstallation.model_validate(
            _installation(downloadBytes=1000, downloadedBytes=0) | {"installKind": "reuse"}
        )
    update = RuntimeInstallation.model_validate(
        _installation(downloadBytes=1000, downloadedBytes=0) | {"installKind": "update"}
    )
    assert update.download_bytes == 1000
