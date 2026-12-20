"""TEA-ASR-1.1 as the optional unit speech-recognition-high-accuracy (issue #274).

Up to 0.14 the cuda speech content carried TEA-ASR-1.1. The runtime adopts
those installed files into the new unit without a download, before an update
of speech recognition can remove the earlier directory; nothing is deleted when
the adoption fails.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from capture_runtime.clock import SystemClock
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    RuntimeInstallationStatus,
    RuntimeInstallKind,
    RuntimeRequirementStatus,
)
from capture_runtime.provisioning.application.installation_service import (
    TERMINAL_INSTALLATION_STATUSES,
    InstallationService,
)
from capture_runtime.provisioning.infrastructure import _model_unit_adoption as adoption_module
from capture_runtime.provisioning.infrastructure._engine_download_cache import (
    CachingDownloader,
    VerifiedDownloadCache,
)
from capture_runtime.provisioning.infrastructure.engine_catalog import EngineCatalog
from capture_runtime.provisioning.infrastructure.engine_installation import (
    EngineInstallationError,
    EngineInstallationManager,
)
from capture_runtime.provisioning.infrastructure.installation_repository import (
    InstallationRepository,
)
from capture_runtime.provisioning.infrastructure.system_requirement_installer import (
    HIGH_ACCURACY_CPU_DETAIL,
    HIGH_ACCURACY_UNUSED_DETAIL,
)
from tests.integration.test_engine_installation import (
    CopyDownloader,
    CopyModelDownloader,
    FakeWorkerClient,
    _archive,
    _direct_delivery,
)
from tests.integration.test_installed_engine_reuse import (
    OfflineModelDownloader,
    _installer,
    _listed,
    _manager,
    _republish_model_files,
    _scan,
)

SPEECH = "speech-recognition"
HIGH = "speech-recognition-high-accuracy"
SHARED = {"licenses/LICENSE.txt": b"license", "notices/NOTICE.txt": b"notice"}
MINI = {"model/fallback/model.bin": b"mini-weights", "model/aligner/model.bin": b"aligner"}
HIGH_ACCURACY = {
    "model/primary/model.bin": b"high-accuracy-weights",
    "model/primary-architecture/config.json": b"architecture",
}
UNIT_ONLY = sorted(HIGH_ACCURACY)


def _speech_content(
    root: Path, sources: dict[str, Path], content_id: str, files: dict[str, bytes], worker: bytes
) -> dict[str, object]:
    name = f"capture-engine-speech-recognition-{content_id}-{worker.decode()}.zip"
    artifact = _archive(
        root,
        requirement_id=SPEECH,
        file_name=name,
        entry_point="capture-engine-speech-recognition.exe",
        payload=worker,
    )
    sources[name] = root / name
    return {
        "id": content_id,
        "artifacts": [artifact],
        "modelFiles": _direct_delivery(root, sources, {**SHARED, **files}),
        "unavailableReason": None,
    }


def _earlier_release(root: Path) -> tuple[EngineCatalog, dict[str, Path]]:
    """0.14: the cuda content holds TEA-ASR-1.1 beside mini; there is no unit."""

    sources: dict[str, Path] = {}
    contents = [
        _speech_content(root, sources, "cuda", {**MINI, **HIGH_ACCURACY}, b"worker-1"),
        _speech_content(root, sources, "cpu", MINI, b"cpu-worker-1"),
    ]
    return (
        EngineCatalog.from_dict(
            {
                "catalogVersion": "2",
                "runtimeVersion": RUNTIME_VERSION,
                "requirements": [{"requirementId": SPEECH, "contents": contents}],
            }
        ),
        sources,
    )


def _split_release(root: Path) -> tuple[EngineCatalog, dict[str, Path]]:
    """0.15: the speech pack is mini and the aligner; TEA-ASR-1.1 is its own unit."""

    sources: dict[str, Path] = {}
    contents = [
        _speech_content(root, sources, "cuda", MINI, b"worker-2"),
        _speech_content(root, sources, "cpu", MINI, b"cpu-worker-2"),
    ]
    unit = _direct_delivery(root, sources, {**SHARED, **HIGH_ACCURACY})
    payload: dict[str, object] = {
        "catalogVersion": "2",
        "runtimeVersion": RUNTIME_VERSION,
        "requirements": [
            {"requirementId": SPEECH, "contents": contents},
            {"requirementId": HIGH, "artifacts": [], "modelFiles": unit, "unavailableReason": None},
        ],
    }
    for requirement in payload["requirements"]:  # type: ignore[attr-defined]
        for delivery in requirement.get("contents", [requirement]):
            for artifact in delivery["artifacts"]:
                artifact["artifactVersion"] = "engine-2"
            _republish_model_files(delivery["modelFiles"], "engine-2")
    return EngineCatalog.from_dict(payload), sources


def _run(manager: EngineInstallationManager, requirement_id: str, *, reuse: bool) -> None:
    operation = manager.reuse if reuse else manager.install
    asyncio.run(
        operation(requirement_id, cancel_event=asyncio.Event(), report_progress=lambda _v: None)
    )


def _earlier_cuda_install(tmp_path: Path) -> Path:
    """Install the 0.14 cuda content; return its model folder."""

    catalog, sources = _earlier_release(tmp_path)
    manager, _worker, _model = _manager(tmp_path, catalog, sources)
    _run(manager, SPEECH, reuse=False)
    return tmp_path / "engines" / SPEECH / "versions" / "engine-1" / "model"


def _split(
    tmp_path: Path, *, offline: bool = True, speech_variant: str = "auto", driver: bool = True
) -> tuple[EngineInstallationManager, CopyDownloader, CopyModelDownloader]:
    """The 0.15 manager. Offline: any model download fails the test."""

    catalog, sources = _split_release(tmp_path)
    cache = VerifiedDownloadCache(tmp_path / "cache")
    worker = CopyDownloader(sources)
    model = (OfflineModelDownloader if offline else CopyModelDownloader)(sources)
    manager = EngineInstallationManager(
        tmp_path / "engines",
        catalog,
        worker_client=FakeWorkerClient(),  # type: ignore[arg-type]
        downloader=CachingDownloader(worker, cache),
        model_downloader=CachingDownloader(model, cache),
        download_cache=cache,
        speech_variant=speech_variant,
        nvidia_driver_present=lambda: driver,
    )
    return manager, worker, model


def _unit_files(tmp_path: Path) -> dict[str, bytes]:
    model = tmp_path / "engines" / HIGH / "versions" / "engine-2" / "model"
    return {
        path.relative_to(model).as_posix(): path.read_bytes()
        for path in model.rglob("*")
        if path.is_file()
    }


def _speech_versions(tmp_path: Path) -> list[str]:
    return sorted(path.name for path in (tmp_path / "engines" / SPEECH / "versions").iterdir())


@pytest.mark.parametrize("linked", [True, False], ids=["hard-links", "copies"])
def test_the_runtime_adopts_the_earlier_high_accuracy_model_without_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    earlier = _earlier_cuda_install(tmp_path)
    links: list[str] = []
    real_link = os.link

    def link(source: Path, target: Path) -> None:
        links.append(Path(target).name)
        if not linked:
            raise OSError(17, "not the same device")
        real_link(source, target)

    monkeypatch.setattr(adoption_module.os, "link", link)
    manager, worker, model = _split(tmp_path)
    listed = _listed(manager, HIGH)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.REUSE
    assert listed.download_bytes is None

    _run(manager, HIGH, reuse=True)

    assert worker.calls == 0 and model.calls == 0
    assert len(links) == len(SHARED) + len(HIGH_ACCURACY)
    assert _unit_files(tmp_path) == {**SHARED, **HIGH_ACCURACY}
    state = json.loads((tmp_path / "engines" / HIGH / "active-model.json").read_text())
    assert (state["artifactVersion"], state["installDirectory"]) == ("engine-2", "engine-2")
    assert manager.active_model_unit(HIGH) is not None
    assert _listed(manager, HIGH).status == RuntimeRequirementStatus.READY
    # The earlier install no longer holds the model; the licence it still uses stays.
    assert not any((earlier / path).exists() for path in UNIT_ONLY)
    assert (earlier / "model" / "fallback" / "model.bin").is_file()
    assert all((earlier / path).is_file() for path in SHARED)
    assert not [
        path
        for path in (tmp_path / "engines" / HIGH / "versions").iterdir()
        if path.name.startswith(".")
    ]


def _republished(tmp_path: Path, version: str) -> tuple[EngineCatalog, dict[str, Path]]:
    catalog, sources = _split_release(tmp_path)
    payload = catalog.to_dict()
    for requirement in payload["requirements"]:
        for delivery in requirement.get("contents", [requirement]):
            for artifact in delivery["artifacts"]:
                artifact["artifactVersion"] = version
            _republish_model_files(delivery["modelFiles"], version)
    return EngineCatalog.from_dict(payload), sources


@pytest.mark.parametrize("spare", [-1, 0], ids=["one-byte-short", "exactly-enough"])
def test_a_copy_needs_room_for_the_files_and_the_margin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spare: int
) -> None:
    earlier = _earlier_cuda_install(tmp_path)
    needed = sum(len(content) for content in {**SHARED, **HIGH_ACCURACY}.values())
    free = needed + adoption_module._FREE_SPACE_MARGIN_BYTES + spare

    def no_link(_source: Path, _target: Path) -> None:
        raise OSError(17, "not the same device")

    monkeypatch.setattr(adoption_module.os, "link", no_link)
    monkeypatch.setattr(
        adoption_module.shutil,
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(free * 2, free, free),
    )
    manager, _worker, _model = _split(tmp_path)

    if spare == 0:
        _run(manager, HIGH, reuse=True)
        assert manager.active_model_unit(HIGH) is not None
        return
    # A full disk says so, and is no reason to download: the adoption is retried.
    with pytest.raises(OSError, match="not enough free disk space") as raised:
        _run(manager, HIGH, reuse=True)
    assert raised.value.errno == errno.ENOSPC
    assert manager.active_model_unit(HIGH) is None
    assert all((earlier / path).is_file() for path in UNIT_ONLY)
    assert _listed(manager, HIGH).install_kind == RuntimeInstallKind.REUSE


def test_a_speech_update_on_a_full_disk_keeps_the_earlier_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = _earlier_cuda_install(tmp_path)

    def no_link(_source: Path, _target: Path) -> None:
        raise OSError(17, "not the same device")

    monkeypatch.setattr(adoption_module.os, "link", no_link)
    monkeypatch.setattr(
        adoption_module.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(1, 1, 0)
    )
    manager, _worker, _model = _split(tmp_path, offline=False)

    _run(manager, SPEECH, reuse=False)

    assert manager.active_engine(SPEECH) is not None
    assert _speech_versions(tmp_path) == ["engine-1", "engine-2"]
    assert all((earlier / path).is_file() for path in UNIT_ONLY)


def test_a_same_version_speech_update_keeps_the_files_it_could_not_adopt(
    tmp_path: Path,
) -> None:
    # A catalog that republishes the speech pack under the earlier artifactVersion
    # swaps versions/<version> in place; unadopted files must survive that swap.
    _earlier_cuda_install(tmp_path)
    earlier = tmp_path / "engines" / SPEECH / "versions" / "engine-1" / "model"
    changed = earlier / "model" / "primary" / "model.bin"
    changed.write_bytes(b"X" * len(HIGH_ACCURACY["model/primary/model.bin"]))
    catalog, sources = _republished(tmp_path, "engine-1")
    manager, _worker, _model = _manager(tmp_path, catalog, sources)

    _run(manager, SPEECH, reuse=False)

    assert manager.active_engine(SPEECH) is not None
    kept = [name for name in _speech_versions(tmp_path) if name != "engine-1"]
    assert len(kept) == 1 and kept[0].startswith("engine-1-unadopted-")
    held = tmp_path / "engines" / SPEECH / "versions" / kept[0] / "model"
    assert all((held / path).is_file() for path in UNIT_ONLY)
    assert manager.active_model_unit(HIGH) is None


def test_an_adoption_retry_first_removes_what_an_interrupted_one_moved_into_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _earlier_cuda_install(tmp_path)
    final = tmp_path / "engines" / HIGH / "versions" / "engine-2"
    final.mkdir(parents=True)
    (final / "left-behind.bin").write_bytes(b"x" * 64)
    seen: list[bool] = []
    real_stage = adoption_module.stage_model_unit_adoption

    def stage(root, *args, **kwargs):
        seen.append(final.exists())
        return real_stage(root, *args, **kwargs)

    monkeypatch.setattr(
        "capture_runtime.provisioning.infrastructure.engine_installation.stage_model_unit_adoption",
        stage,
    )
    manager, _worker, _model = _split(tmp_path)

    _run(manager, HIGH, reuse=True)

    # Gone before staging, so the disk check counts its space.
    assert seen == [False]
    assert manager.active_model_unit(HIGH) is not None
    assert not (final / "left-behind.bin").exists()


def test_an_installed_unit_stays_removable_where_speech_runs_on_the_cpu(tmp_path: Path) -> None:
    _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path)
    _run(manager, HIGH, reuse=True)
    # Speech recognition moves to the cpu content: the unit is not used, but stays listed.
    catalog, sources = _republished(tmp_path, "engine-3")
    cpu, _worker, _model = _manager(tmp_path, catalog, sources, speech_variant="cpu")
    _run(cpu, SPEECH, reuse=False)
    assert _listed(cpu, HIGH).status == RuntimeRequirementStatus.READY
    # After the next application update its record names an earlier release.
    catalog, sources = _republished(tmp_path, "engine-4")
    later, _worker, _model = _manager(tmp_path, catalog, sources, speech_variant="cpu")
    assert later.active_model_unit(HIGH) is None

    listed = _listed(later, HIGH)

    assert listed.status == RuntimeRequirementStatus.READY
    assert listed.detail == HIGH_ACCURACY_UNUSED_DETAIL
    assert listed.install_kind is None
    asyncio.run(later.uninstall(HIGH))
    assert _listed(later, HIGH).status == RuntimeRequirementStatus.UNAVAILABLE


def test_removing_speech_recognition_after_a_hard_link_adoption_keeps_the_unit(
    tmp_path: Path,
) -> None:
    _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path)
    _run(manager, HIGH, reuse=True)
    adopted = _unit_files(tmp_path)

    asyncio.run(manager.uninstall(SPEECH))

    assert not (tmp_path / "engines" / SPEECH / "versions").exists()
    assert _unit_files(tmp_path) == adopted
    fresh, _worker, _model = _split(tmp_path)
    assert fresh.active_model_unit(HIGH) is not None


def test_a_changed_file_is_not_adopted_and_the_speech_update_keeps_the_earlier_directory(
    tmp_path: Path,
) -> None:
    earlier = _earlier_cuda_install(tmp_path)
    changed = earlier / "model" / "primary" / "model.bin"
    changed.write_bytes(b"X" * len(HIGH_ACCURACY["model/primary/model.bin"]))
    manager, _worker, model = _split(tmp_path, offline=False)

    with pytest.raises(EngineInstallationError):
        _run(manager, HIGH, reuse=True)
    assert manager.active_model_unit(HIGH) is None
    assert _listed(manager, HIGH).install_kind == RuntimeInstallKind.UPDATE
    staged = tmp_path / "engines" / HIGH / "versions"
    assert not staged.exists() or not any(staged.iterdir())

    _run(manager, SPEECH, reuse=False)

    assert manager.active_engine(SPEECH) is not None
    # Nothing is deleted: the earlier directory with its model stays.
    assert _speech_versions(tmp_path) == ["engine-1", "engine-2"]
    assert changed.is_file() and all((earlier / path).is_file() for path in UNIT_ONLY)
    assert manager.active_model_unit(HIGH) is None


def test_an_adoption_interrupted_before_its_state_write_activates_nothing_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path)
    real_write = adoption_module.atomic_write_json

    def interrupted(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(adoption_module, "atomic_write_json", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run(manager, HIGH, reuse=True)

    assert not (tmp_path / "engines" / HIGH / "active-model.json").exists()
    assert manager.active_model_unit(HIGH) is None
    assert all((earlier / path).is_file() for path in UNIT_ONLY)

    monkeypatch.setattr(adoption_module, "atomic_write_json", real_write)
    retry, _worker, _model = _split(tmp_path)
    assert _listed(retry, HIGH).install_kind == RuntimeInstallKind.REUSE
    _run(retry, HIGH, reuse=True)

    assert retry.active_model_unit(HIGH) is not None
    assert _unit_files(tmp_path) == {**SHARED, **HIGH_ACCURACY}


def test_a_speech_update_after_the_adoption_removes_the_earlier_directory_only(
    tmp_path: Path,
) -> None:
    _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path, offline=False)
    _run(manager, HIGH, reuse=True)
    adopted = _unit_files(tmp_path)

    _run(manager, SPEECH, reuse=False)

    assert _speech_versions(tmp_path) == ["engine-2"]
    assert _unit_files(tmp_path) == adopted
    assert manager.active_model_unit(HIGH) is not None


def test_a_speech_update_before_the_adoption_adopts_first(tmp_path: Path) -> None:
    _earlier_cuda_install(tmp_path)
    # The speech pack's files come from the download cache; TEA-ASR-1.1 is adopted.
    manager, _worker, _model = _split(tmp_path)

    _run(manager, SPEECH, reuse=False)

    assert manager.active_model_unit(HIGH) is not None
    assert _unit_files(tmp_path) == {**SHARED, **HIGH_ACCURACY}
    assert _speech_versions(tmp_path) == ["engine-2"]


def test_the_runtime_start_adopts_the_high_accuracy_model_in_the_background(
    tmp_path: Path,
) -> None:
    _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path)
    service = InstallationService(
        InstallationRepository(tmp_path / "installations", clock=SystemClock(), retention_hours=24),
        installer=_installer(manager, SPEECH, HIGH),
        clock=SystemClock(),
    )

    asyncio.run(_scan(service, SPEECH, HIGH))

    jobs = {job.requirement_id: job for job in service.list()}
    # Speech recognition changed: its update waits for the user. The model is adopted.
    assert set(jobs) == {HIGH}
    assert jobs[HIGH].install_kind == RuntimeInstallKind.REUSE
    assert jobs[HIGH].status == RuntimeInstallationStatus.COMPLETED
    assert jobs[HIGH].status in TERMINAL_INSTALLATION_STATUSES
    assert manager.active_model_unit(HIGH) is not None


def test_a_removed_unit_is_not_adopted_again(tmp_path: Path) -> None:
    _earlier_cuda_install(tmp_path)
    manager, _worker, _model = _split(tmp_path)
    _run(manager, HIGH, reuse=True)

    asyncio.run(manager.uninstall(HIGH))

    listed = _listed(manager, HIGH)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.INSTALL


def test_without_an_earlier_install_the_unit_is_a_download(tmp_path: Path) -> None:
    manager, _worker, model = _split(tmp_path, offline=False)
    listed = _listed(manager, HIGH)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.INSTALL
    assert listed.download_bytes == sum(
        len(content) for content in {**SHARED, **HIGH_ACCURACY}.values()
    )

    _run(manager, HIGH, reuse=False)

    assert model.calls == len(SHARED) + len(HIGH_ACCURACY)
    assert manager.active_model_unit(HIGH) is not None


@pytest.mark.parametrize("variant", ["cpu", "no-driver"])
def test_the_unit_is_not_offered_where_speech_runs_on_the_cpu(tmp_path: Path, variant: str) -> None:
    # The cpu variant wins over a driver; without one, auto chooses cpu.
    manager, _worker, _model = _split(
        tmp_path, speech_variant="cpu" if variant == "cpu" else "auto", driver=variant == "cpu"
    )

    listed = _listed(manager, HIGH)

    assert listed.status == RuntimeRequirementStatus.UNAVAILABLE
    assert listed.detail == HIGH_ACCURACY_CPU_DETAIL
    assert listed.install_kind is None and listed.download_bytes is None


def test_an_installed_cpu_content_hides_the_unit_and_refuses_its_install(tmp_path: Path) -> None:
    manager, _worker, _model = _split(tmp_path, offline=False, speech_variant="cpu")
    _run(manager, SPEECH, reuse=False)
    assert manager.installed_content(SPEECH).content_id == "cpu"  # type: ignore[union-attr]
    # Even where a driver would choose cuda for a fresh install.
    driver, _worker, _model = _split(tmp_path, offline=False)

    assert _listed(driver, HIGH).status == RuntimeRequirementStatus.UNAVAILABLE
    with pytest.raises(EngineInstallationError, match="cuda speech recognition content"):
        asyncio.run(
            _installer(driver, HIGH).install(
                HIGH, cancel_event=asyncio.Event(), report_progress=lambda _v: None
            )
        )
    assert driver.active_model_unit(HIGH) is None
