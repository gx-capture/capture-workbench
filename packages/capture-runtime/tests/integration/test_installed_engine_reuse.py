"""Installed engines across application updates (issue #579).

A release that delivers the same content reuses the installed files after a
full hash; any other change is an update that downloads only what is missing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest

import capture_runtime.provisioning.infrastructure.engine_installation as engine_installation_module
from capture_runtime.clock import SystemClock
from capture_runtime.contracts import (
    RuntimeInstallationStatus,
    RuntimeInstallKind,
    RuntimeRequirementStatus,
)
from capture_runtime.provisioning.application.installation_service import (
    TERMINAL_INSTALLATION_STATUSES,
    InstallationService,
)
from capture_runtime.provisioning.infrastructure import (
    _engine_installation_artifacts as artifacts_module,
)
from capture_runtime.provisioning.infrastructure._engine_download_cache import (
    CachingDownloader,
    VerifiedDownloadCache,
)
from capture_runtime.provisioning.infrastructure._engine_model_units import (
    commit_model_unit_reuse,
    verify_model_unit_for_reuse,
)
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    EngineCatalog,
    canonical_json_bytes,
)
from capture_runtime.provisioning.infrastructure.engine_installation import (
    EngineInstallationError,
    EngineInstallationManager,
)
from capture_runtime.provisioning.infrastructure.installation_repository import (
    InstallationRepository,
)
from capture_runtime.provisioning.infrastructure.system_requirement_installer import (
    SystemRequirementInstaller,
)
from capture_runtime.storage.common import IdempotencyConflictError
from tests.integration.test_engine_installation import (
    CopyDownloader,
    CopyModelDownloader,
    FakeStructuringRequirementInstaller,
    FakeWorkerClient,
    _catalog,
    _model_unit_catalog,
    _speech_contents_catalog,
)

TEXT = "text-recognition"
SPEECH = "speech-recognition"
READER = "vertical-japanese-reader"


def _release(catalog: EngineCatalog, version: str) -> EngineCatalog:
    """The same deliveries as another release publishes them: only artifactVersion differs."""

    payload = catalog.to_dict()
    for requirement in payload["requirements"]:
        for delivery in requirement.get("contents", [requirement]):
            for artifact in delivery["artifacts"]:
                artifact["artifactVersion"] = version
            _republish_model_files(delivery["modelFiles"], version)
    return EngineCatalog.from_dict(payload)


def _republish_model_files(model_files: dict[str, object], version: str) -> None:
    model_files["artifactVersion"] = version
    manifest = {
        "artifactVersion": version,
        "entryPoint": model_files["entryPoint"],
        "files": model_files["files"],
        "manifestVersion": "1",
    }
    model_files["manifestSha256"] = hashlib.sha256(canonical_json_bytes(manifest)).hexdigest()


class OfflineModelDownloader(CopyModelDownloader):
    async def download(self, descriptor, destination, *, cancel_event, progress) -> None:
        raise AssertionError("an offline reuse downloaded a model file")


def _manager(
    tmp_path: Path,
    catalog: EngineCatalog,
    sources: dict[str, Path],
    *,
    offline: bool = False,
    speech_variant: str = "auto",
) -> tuple[EngineInstallationManager, CopyDownloader, CopyModelDownloader]:
    cache = VerifiedDownloadCache(tmp_path / "cache")
    worker = CopyDownloader(sources, fail=offline)
    model = (OfflineModelDownloader if offline else CopyModelDownloader)(sources)
    manager = EngineInstallationManager(
        tmp_path / "engines",
        catalog,
        worker_client=FakeWorkerClient(),  # type: ignore[arg-type]
        downloader=CachingDownloader(worker, cache),
        model_downloader=CachingDownloader(model, cache),
        download_cache=cache,
        speech_variant=speech_variant,
        nvidia_driver_present=lambda: True,
    )
    return manager, worker, model


def _installer(manager: EngineInstallationManager, *requirement_ids: str):
    return SystemRequirementInstaller(
        FakeStructuringRequirementInstaller(),
        engine_manager=manager,
        enabled_requirement_ids=set(requirement_ids),
    )


def _listed(manager: EngineInstallationManager, requirement_id: str):
    installer = _installer(manager, requirement_id)
    return next(item for item in installer.requirements() if item.requirement_id == requirement_id)


def _run(manager: EngineInstallationManager, requirement_id: str, *, reuse: bool) -> list[float]:
    progress: list[float] = []
    operation = manager.reuse if reuse else manager.install
    asyncio.run(
        operation(requirement_id, cancel_event=asyncio.Event(), report_progress=progress.append)
    )
    return progress


def _state(tmp_path: Path, requirement_id: str) -> dict[str, object]:
    return json.loads((tmp_path / "engines" / requirement_id / "active.json").read_text())


def _no_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args, **_kwargs) -> None:
        raise AssertionError("a reuse extracted the worker archive")

    monkeypatch.setattr(engine_installation_module, "safe_extract_artifact", refuse)


@pytest.mark.parametrize("reuse", [True, False], ids=["runtime-reuse", "user-install"])
def test_identical_content_from_another_release_is_reused_offline_without_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reuse: bool
) -> None:
    first, sources = _catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, TEXT, reuse=False)
    before = _state(tmp_path, TEXT)
    assert before["stateVersion"] == "3"
    assert before["installDirectory"] == "engine-1"

    second = _release(first, "engine-2")
    manager, worker, model = _manager(tmp_path, second, sources, offline=True)
    listed = _listed(manager, TEXT)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.REUSE
    assert listed.download_bytes is None
    _no_extraction(monkeypatch)

    progress = _run(manager, TEXT, reuse=reuse)

    after = _state(tmp_path, TEXT)
    assert after["artifactVersion"] == "engine-2"
    assert after["installDirectory"] == "engine-1"
    assert after["contentSha256"] == before["contentSha256"]
    assert after["entryPoint"] == before["entryPoint"]
    assert worker.calls == 0 and model.calls == 0
    assert progress[-1] == 1 and progress == sorted(progress)
    versions = tmp_path / "engines" / TEXT / "versions"
    assert [path.name for path in versions.iterdir()] == ["engine-1"]
    record = json.loads((versions / "engine-1" / "verified-files.json").read_text())
    assert record["binding"]["artifactVersion"] == "engine-2"
    engine = manager.active_engine(TEXT)
    assert engine is not None and engine.artifact_version == "engine-2"
    ready = _listed(manager, TEXT)
    assert ready.status == RuntimeRequirementStatus.READY
    assert ready.install_kind is None
    # A new process reads the rewritten record without hashing everything again.
    fresh, _worker, _model = _manager(tmp_path, second, sources, offline=True)
    assert fresh.active_engine(TEXT) is not None


def _rewrite_in_place(path: Path) -> None:
    """Change the bytes but keep the size and the modification and access times."""

    metadata = path.stat()
    content = path.read_bytes()
    path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    assert path.stat().st_size == metadata.st_size
    assert path.stat().st_mtime_ns == metadata.st_mtime_ns


@pytest.mark.parametrize(
    "changed_file", ["model/model/model.bin", "worker/capture-engine-test.exe"]
)
def test_a_file_changed_in_place_with_the_same_size_and_times_is_not_reused(
    tmp_path: Path, changed_file: str
) -> None:
    first, sources = _catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, TEXT, reuse=False)
    record_before = (tmp_path / "engines" / TEXT / "active.json").read_bytes()
    _rewrite_in_place(tmp_path / "engines" / TEXT / "versions" / "engine-1" / changed_file)

    second = _release(first, "engine-2")
    manager, worker, model = _manager(tmp_path, second, sources)
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.REUSE

    with pytest.raises(EngineInstallationError, match="differ from this release"):
        _run(manager, TEXT, reuse=True)

    assert (tmp_path / "engines" / TEXT / "active.json").read_bytes() == record_before
    listed = _listed(manager, TEXT)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.UPDATE
    # Every file is still in the shared cache from the first install.
    assert listed.download_bytes is None
    assert worker.calls == 0 and model.calls == 0

    # The user's install downloads (here from the cache) and activates a new directory.
    _run(manager, TEXT, reuse=False)
    state = _state(tmp_path, TEXT)
    assert state["installDirectory"] == "engine-2"
    versions = tmp_path / "engines" / TEXT / "versions"
    assert [path.name for path in versions.iterdir()] == ["engine-2"]
    assert manager.active_engine(TEXT) is not None


@pytest.mark.parametrize("interruption", ["record write fails", "cancelled while hashing"])
def test_an_interrupted_reuse_keeps_the_previous_record_and_a_retry_reuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interruption: str
) -> None:
    first, sources = _catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, TEXT, reuse=False)
    record_path = tmp_path / "engines" / TEXT / "active.json"
    record_before = record_path.read_bytes()
    second = _release(first, "engine-2")
    manager, _worker, _model = _manager(tmp_path, second, sources, offline=True)

    if interruption == "record write fails":
        original = engine_installation_module._atomic_write_json

        def fail_once(path: Path, payload: object) -> None:
            monkeypatch.setattr(engine_installation_module, "_atomic_write_json", original)
            raise OSError("disk full")

        monkeypatch.setattr(engine_installation_module, "_atomic_write_json", fail_once)
        with pytest.raises(OSError, match="disk full"):
            _run(manager, TEXT, reuse=True)
    else:
        cancel = asyncio.Event()
        hashed: list[Path] = []
        real_sha256_file = artifacts_module.sha256_file

        def cancel_after_the_first_file(path: Path, **kwargs: object) -> str:
            # The cancel arrives while the files are hashed, not before.
            hashed.append(path)
            digest = real_sha256_file(path, **kwargs)  # type: ignore[arg-type]
            cancel.set()
            return digest

        monkeypatch.setattr(artifacts_module, "sha256_file", cancel_after_the_first_file)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(manager.reuse(TEXT, cancel_event=cancel, report_progress=lambda _: None))
        monkeypatch.setattr(artifacts_module, "sha256_file", real_sha256_file)
        # The second file's hash stopped at its first chunk; the rest were never opened.
        assert len(hashed) == 2
        assert len(first.requirement(TEXT).model_delivery().files) > 1

    assert record_path.read_bytes() == record_before
    assert manager.active_engine(TEXT) is None
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.REUSE

    _run(manager, TEXT, reuse=True)

    assert _state(tmp_path, TEXT)["artifactVersion"] == "engine-2"
    assert manager.active_engine(TEXT) is not None


@pytest.mark.parametrize("state_version", ["1", "2"])
def test_an_earlier_record_without_an_identity_is_reused_after_a_full_hash(
    tmp_path: Path, state_version: str
) -> None:
    catalog, sources = (
        _catalog(tmp_path) if state_version == "1" else _speech_contents_catalog(tmp_path)
    )
    requirement_id = TEXT if state_version == "1" else SPEECH
    installed, _worker, _model = _manager(tmp_path, catalog, sources)
    _run(installed, requirement_id, reuse=False)
    path = tmp_path / "engines" / requirement_id / "active.json"
    payload = json.loads(path.read_text())
    del payload["contentSha256"], payload["installDirectory"]
    payload["stateVersion"] = state_version
    path.write_text(json.dumps(payload))
    # A version 1 or 2 record with this release's delivery is still ready.
    assert _manager(tmp_path, catalog, sources)[0].active_engine(requirement_id) is not None

    manager, worker, model = _manager(
        tmp_path, _release(catalog, "engine-2"), sources, offline=True
    )
    assert _listed(manager, requirement_id).install_kind == RuntimeInstallKind.REUSE

    _run(manager, requirement_id, reuse=True)

    state = _state(tmp_path, requirement_id)
    assert state["stateVersion"] == "3"
    assert state["installDirectory"] == "engine-1"
    assert state["artifactVersion"] == "engine-2"
    assert state.get("contentId") == payload.get("contentId")
    assert worker.calls == 0 and model.calls == 0
    assert manager.active_engine(requirement_id) is not None


def test_an_earlier_record_whose_model_file_changed_is_an_update(tmp_path: Path) -> None:
    first, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], TEXT, reuse=False)
    path = tmp_path / "engines" / TEXT / "active.json"
    payload = json.loads(path.read_text())
    del payload["contentSha256"], payload["installDirectory"]
    payload["stateVersion"] = "1"
    path.write_text(json.dumps(payload))
    second, changed_bytes = _change_model_file(first, sources, tmp_path)
    manager, worker, model = _manager(tmp_path, second, sources)
    # A version 1 record names only the worker archive, which did not change.
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.REUSE

    with pytest.raises(EngineInstallationError, match="differ from this release"):
        _run(manager, TEXT, reuse=True)

    listed = _listed(manager, TEXT)
    assert listed.install_kind == RuntimeInstallKind.UPDATE
    assert listed.download_bytes == changed_bytes
    assert json.loads(path.read_text()) == payload
    assert worker.calls == 0 and model.calls == 0


class _FailingModelDownloader(CopyModelDownloader):
    async def download(self, descriptor, destination, *, cancel_event, progress) -> None:
        raise OSError("connection lost")


def test_a_record_this_runtime_cannot_read_is_an_install_that_keeps_the_newer_tree(
    tmp_path: Path,
) -> None:
    """How the previous runtime meets this runtime's record.

    0.14.x reads only the exact version 1 and 2 key sets, so a version 3 record
    is unreadable to it, like a later record version is to this runtime. Its
    install then goes into its own directory and removes the newer one only
    after its own activation.
    """

    catalog, sources = _catalog(tmp_path)
    root = tmp_path / "engines" / TEXT
    newer = root / "versions" / "engine-9" / "model"
    newer.mkdir(parents=True)
    (newer / "weights.bin").write_bytes(b"newer weights")
    (root / "active.json").write_text(
        json.dumps({"stateVersion": "4", "requirementId": TEXT, "installDirectory": "engine-9"})
    )
    manager, _worker, _model = _manager(tmp_path, catalog, sources)
    listed = _listed(manager, TEXT)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.INSTALL

    failing = EngineInstallationManager(
        tmp_path / "engines",
        catalog,
        worker_client=FakeWorkerClient(),  # type: ignore[arg-type]
        downloader=CopyDownloader(sources),
        model_downloader=_FailingModelDownloader(sources),
    )
    with pytest.raises(OSError, match="connection lost"):
        _run(failing, TEXT, reuse=False)
    assert (newer / "weights.bin").read_bytes() == b"newer weights"

    _run(manager, TEXT, reuse=False)

    assert not newer.exists()
    assert _state(tmp_path, TEXT)["installDirectory"] == "engine-1"


def _change_model_file(catalog: EngineCatalog, sources: dict[str, Path], root: Path):
    payload = catalog.to_dict()
    delivery = payload["requirements"][0]["modelFiles"]
    changed = next(item for item in delivery["files"] if item["path"] == "model/model.bin")
    content = b"model-retrained"
    source = root / "retrained-model.bin"
    source.write_bytes(content)
    sources["model/model.bin"] = source
    changed["bytes"] = len(content)
    changed["sha256"] = hashlib.sha256(content).hexdigest()
    delivery["extractedBytes"] = sum(item["bytes"] for item in delivery["files"])
    _republish_model_files(delivery, "engine-2")
    payload["requirements"][0]["artifacts"][0]["artifactVersion"] = "engine-2"
    return EngineCatalog.from_dict(payload), len(content)


def test_one_changed_model_file_is_an_update_that_downloads_only_that_file(
    tmp_path: Path,
) -> None:
    first, sources = _catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, TEXT, reuse=False)
    second, changed_bytes = _change_model_file(first, sources, tmp_path)
    manager, worker, model = _manager(tmp_path, second, sources)

    listed = _listed(manager, TEXT)
    assert listed.install_kind == RuntimeInstallKind.UPDATE
    assert listed.download_bytes == changed_bytes
    with pytest.raises(EngineInstallationError):
        _run(manager, TEXT, reuse=True)

    _run(manager, TEXT, reuse=False)

    assert worker.calls == 0 and model.calls == 1
    assert _state(tmp_path, TEXT)["installDirectory"] == "engine-2"
    versions = tmp_path / "engines" / TEXT / "versions"
    assert [path.name for path in versions.iterdir()] == ["engine-2"]


def _parted(catalog: EngineCatalog, sources: dict[str, Path], root: Path, *, tail: bytes):
    """Publish the worker archive in two parts; ``tail`` is appended to the second part."""

    payload = catalog.to_dict()
    worker = payload["requirements"][0]["artifacts"][0]
    archive = sources[worker["fileName"]].read_bytes() + tail
    name = f"parted-{len(tail)}-{worker['fileName']}"
    target = root / name
    target.write_bytes(archive)
    sources[name] = target
    half = len(archive) // 2
    del worker["url"]
    worker.update(
        fileName=name,
        bytes=len(archive),
        sha256=hashlib.sha256(archive).hexdigest(),
        parts=[
            {
                "fileName": f"{name}.{index:03d}",
                "bytes": len(chunk),
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "url": f"https://downloads.example.test/{name}.{index:03d}",
            }
            for index, chunk in enumerate((archive[:half], archive[half:]), start=1)
        ],
    )
    return EngineCatalog.from_dict(payload), len(archive)


def test_one_changed_archive_part_is_an_update_that_downloads_the_worker(
    tmp_path: Path,
) -> None:
    first, sources = _catalog(tmp_path)
    parted, _size = _parted(first, sources, tmp_path, tail=b"")
    installed, _worker, _model = _manager(tmp_path, parted, sources)
    _run(installed, TEXT, reuse=False)
    # A zip archive tolerates trailing bytes, so only the second part changes.
    changed, changed_size = _parted(_release(first, "engine-2"), sources, tmp_path, tail=b"!")
    manager, worker, model = _manager(tmp_path, changed, sources)

    listed = _listed(manager, TEXT)
    assert listed.install_kind == RuntimeInstallKind.UPDATE
    assert listed.download_bytes == changed_size

    _run(manager, TEXT, reuse=False)

    assert worker.calls == 1 and model.calls == 0
    assert _state(tmp_path, TEXT)["installDirectory"] == "engine-2"


def test_a_switch_from_cuda_to_cpu_is_an_update_sized_by_the_missing_cpu_files(
    tmp_path: Path,
) -> None:
    first, sources = _speech_contents_catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources, speech_variant="cuda")
    _run(installed, SPEECH, reuse=False)
    assert _state(tmp_path, SPEECH)["contentId"] == "cuda"

    second = _release(first, "engine-2")
    manager, worker, model = _manager(tmp_path, second, sources, speech_variant="cpu")
    cpu = second.requirement(SPEECH).find_content("cpu")
    assert cpu is not None
    fallback = next(
        item for item in cpu.model_delivery().files if item.path == "model/fallback.bin"
    )
    listed = _listed(manager, SPEECH)
    assert listed.install_kind == RuntimeInstallKind.UPDATE
    # The licence and notice files are shared with the installed cuda content.
    assert listed.download_bytes == cpu.worker_artifact().bytes + fallback.bytes

    _run(manager, SPEECH, reuse=False)

    state = _state(tmp_path, SPEECH)
    assert state["contentId"] == "cpu"
    assert worker.calls == 1 and model.calls == 1


def test_a_models_only_unit_from_another_release_is_reused_offline(tmp_path: Path) -> None:
    first, sources = _model_unit_catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, READER, reuse=False)
    manager, _worker, model = _manager(tmp_path, _release(first, "engine-2"), sources, offline=True)
    assert _listed(manager, READER).install_kind == RuntimeInstallKind.REUSE

    _run(manager, READER, reuse=True)

    state = json.loads((tmp_path / "engines" / READER / "active-model.json").read_text())
    assert state["artifactVersion"] == "engine-2"
    assert state["installDirectory"] == "engine-1"
    assert model.calls == 0
    assert manager.active_model_unit(READER) is not None
    assert _listed(manager, READER).status == RuntimeRequirementStatus.READY


def test_a_version_1_models_only_state_is_reused_and_recorded_as_version_2(
    tmp_path: Path,
) -> None:
    first, sources = _model_unit_catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], READER, reuse=False)
    path = tmp_path / "engines" / READER / "active-model.json"
    state = json.loads(path.read_text())
    del state["contentSha256"], state["installDirectory"]
    state["stateVersion"] = "1"
    path.write_text(json.dumps(state))
    assert _manager(tmp_path, first, sources)[0].active_model_unit(READER) is not None
    manager, _worker, model = _manager(tmp_path, _release(first, "engine-2"), sources, offline=True)
    assert _listed(manager, READER).install_kind == RuntimeInstallKind.REUSE

    _run(manager, READER, reuse=True)

    reused = json.loads(path.read_text())
    assert reused["stateVersion"] == "2"
    assert reused["installDirectory"] == "engine-1"
    assert reused["artifactVersion"] == "engine-2"
    assert model.calls == 0
    assert manager.active_model_unit(READER) is not None


def test_a_stop_after_the_models_only_check_activates_nothing(tmp_path: Path) -> None:
    first, sources = _model_unit_catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], READER, reuse=False)
    root = tmp_path / "engines" / READER
    before = (root / "active-model.json").read_bytes()
    second = _release(first, "engine-2")
    stop = asyncio.Event()
    reuse = verify_model_unit_for_reuse(root, second.requirement(READER), stop, lambda _value: None)
    stop.set()

    with pytest.raises(asyncio.CancelledError):
        commit_model_unit_reuse(root, reuse, stop)

    assert (root / "active-model.json").read_bytes() == before


async def _scan(service: InstallationService, *requirement_ids: str) -> None:
    service.start(set(requirement_ids), set())
    scan = service._reuse_scan
    assert scan is not None
    await scan
    for _ in range(400):
        if all(job.status in TERMINAL_INSTALLATION_STATUSES for job in service.list()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("reuse installations did not finish")


def _service(tmp_path: Path, manager: EngineInstallationManager) -> InstallationService:
    repository = InstallationRepository(
        tmp_path / "installations", clock=SystemClock(), retention_hours=24
    )
    return InstallationService(
        repository, installer=_installer(manager, TEXT, SPEECH), clock=SystemClock()
    )


@pytest.mark.parametrize("files", ["unchanged", "changed"])
def test_the_runtime_starts_a_reuse_installation_for_each_unchanged_engine(
    tmp_path: Path, files: str
) -> None:
    first, sources = _catalog(tmp_path)
    installed, _worker, _model = _manager(tmp_path, first, sources)
    _run(installed, TEXT, reuse=False)
    if files == "changed":
        _rewrite_in_place(
            tmp_path / "engines" / TEXT / "versions" / "engine-1" / "model" / "model" / "model.bin"
        )
    manager, worker, model = _manager(tmp_path, _release(first, "engine-2"), sources, offline=True)

    async def scenario() -> InstallationService:
        service = _service(tmp_path, manager)
        await _scan(service, TEXT)
        await service.shutdown()
        return service

    service = asyncio.run(scenario())

    [job] = service.list()
    assert job.requirement_id == TEXT
    assert job.install_kind == RuntimeInstallKind.REUSE
    assert job.download_bytes is None
    assert worker.calls == 0 and model.calls == 0
    listed = _listed(manager, TEXT)
    if files == "unchanged":
        assert job.status == RuntimeInstallationStatus.COMPLETED
        assert listed.status == RuntimeRequirementStatus.READY
    else:
        assert job.status == RuntimeInstallationStatus.FAILED
        assert job.error is not None and job.error.code == "installation_failed"
        assert listed.install_kind == RuntimeInstallKind.UPDATE


def test_no_reuse_installation_starts_when_nothing_was_installed_before(tmp_path: Path) -> None:
    catalog, sources = _catalog(tmp_path)
    manager, _worker, _model = _manager(tmp_path, catalog, sources)

    async def scenario() -> list[object]:
        service = _service(tmp_path, manager)
        await _scan(service, TEXT)
        await service.shutdown()
        return list(service.list())

    assert asyncio.run(scenario()) == []
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.INSTALL


@pytest.mark.parametrize(
    ("prepare", "expected"),
    [
        ("nothing installed", RuntimeInstallKind.INSTALL),
        ("another release installed", RuntimeInstallKind.REUSE),
        ("this release installed", None),
    ],
)
def test_an_installation_records_what_it_does_when_it_starts(
    tmp_path: Path, prepare: str, expected: RuntimeInstallKind | None
) -> None:
    first, sources = _catalog(tmp_path)
    second = _release(first, "engine-2")
    if prepare != "nothing installed":
        installed = second if prepare == "this release installed" else first
        _run(_manager(tmp_path, installed, sources)[0], TEXT, reuse=False)
    manager, _worker, _model = _manager(tmp_path, second, sources)

    async def scenario() -> InstallationService:
        service = _service(tmp_path, manager)
        job = await service.create(
            idempotency_key="install-text", request_fingerprint="fingerprint", requirement_id=TEXT
        )
        assert job.install_kind == expected
        for _ in range(400):
            if service.get(job.installation_id).status in TERMINAL_INSTALLATION_STATUSES:
                break
            await asyncio.sleep(0.01)
        await service.shutdown()
        return service

    service = asyncio.run(scenario())
    [job] = service.list()
    assert job.status == RuntimeInstallationStatus.COMPLETED
    assert job.install_kind == expected
    assert manager.active_engine(TEXT) is not None


def test_a_hosts_reuse_whose_files_differ_fails_without_downloading(tmp_path: Path) -> None:
    first, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], TEXT, reuse=False)
    _rewrite_in_place(
        tmp_path / "engines" / TEXT / "versions" / "engine-1" / "model" / "model" / "model.bin"
    )
    manager, worker, model = _manager(tmp_path, _release(first, "engine-2"), sources, offline=True)

    async def scenario() -> InstallationService:
        service = _service(tmp_path, manager)
        job = await service.create(
            idempotency_key="install-text", request_fingerprint="fingerprint", requirement_id=TEXT
        )
        assert job.install_kind == RuntimeInstallKind.REUSE
        for _ in range(400):
            if service.get(job.installation_id).status in TERMINAL_INSTALLATION_STATUSES:
                break
            await asyncio.sleep(0.01)
        await service.shutdown()
        return service

    [job] = asyncio.run(scenario()).list()
    assert job.status == RuntimeInstallationStatus.FAILED
    assert job.error is not None
    assert job.error.code == "installation_failed"
    assert job.error.retryable is True
    assert job.download_bytes is None and job.downloaded_bytes is None
    assert worker.calls == 0 and model.calls == 0
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.UPDATE


@pytest.mark.parametrize("files", ["unchanged", "changed"])
def test_a_hosts_install_during_the_background_reuse_answers_with_that_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: str
) -> None:
    first, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], TEXT, reuse=False)
    if files == "changed":
        _rewrite_in_place(
            tmp_path / "engines" / TEXT / "versions" / "engine-1" / "model" / "model" / "model.bin"
        )
    manager, worker, model = _manager(tmp_path, _release(first, "engine-2"), sources)
    real_reuse = manager.reuse
    release = asyncio.Event()

    async def held_reuse(*args: object, **kwargs: object) -> None:
        await release.wait()
        await real_reuse(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(manager, "reuse", held_reuse)
    request = {"idempotency_key": "install-text", "request_fingerprint": "fingerprint"}

    async def scenario() -> tuple[str, list[str], InstallationService]:
        service = _service(tmp_path, manager)
        service.start({TEXT}, set())
        scan = service._reuse_scan
        assert scan is not None
        await scan
        [background] = service.list()
        answered = [(await service.create(**request, requirement_id=TEXT)).installation_id]
        release.set()
        for _ in range(400):
            if all(job.status in TERMINAL_INSTALLATION_STATUSES for job in service.list()):
                break
            await asyncio.sleep(0.01)
        # A retry of the same request gets the same job, even after it ended.
        answered.append((await service.create(**request, requirement_id=TEXT)).installation_id)
        with pytest.raises(IdempotencyConflictError):
            await service.create(**request, requirement_id=SPEECH)
        await service.shutdown()
        return background.installation_id, answered, service

    background, answered, service = asyncio.run(scenario())
    assert answered == [background, background]
    [job] = service.list()
    assert worker.calls == 0 and model.calls == 0
    if files == "unchanged":
        assert job.status == RuntimeInstallationStatus.COMPLETED
        assert manager.active_engine(TEXT) is not None
    else:
        assert job.status == RuntimeInstallationStatus.FAILED
        assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.UPDATE


def test_a_reuse_that_finds_the_engine_uninstalled_ends_without_effect(tmp_path: Path) -> None:
    first, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], TEXT, reuse=False)
    manager, worker, model = _manager(tmp_path, _release(first, "engine-2"), sources)
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.REUSE
    # The uninstall ran while the reuse waited for the installation lock.
    asyncio.run(manager.uninstall(TEXT))

    progress = _run(manager, TEXT, reuse=True)

    assert progress == [1]
    assert not (tmp_path / "engines" / TEXT / "active.json").exists()
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.INSTALL
    assert worker.calls == 0 and model.calls == 0


def test_an_install_of_a_ready_engine_whose_preferred_content_changed_has_no_kind(
    tmp_path: Path,
) -> None:
    catalog, sources = _speech_contents_catalog(tmp_path)
    _run(_manager(tmp_path, catalog, sources, speech_variant="cpu")[0], SPEECH, reuse=False)
    manager, worker, model = _manager(tmp_path, catalog, sources, speech_variant="cuda")
    listed = _listed(manager, SPEECH)
    assert listed.status == RuntimeRequirementStatus.READY
    assert listed.install_kind is None

    job = _created(tmp_path, manager, SPEECH)

    assert job.install_kind is None
    assert job.status == RuntimeInstallationStatus.COMPLETED
    assert _state(tmp_path, SPEECH)["contentId"] == "cpu"
    assert worker.calls == 0 and model.calls == 0


def test_an_install_of_a_damaged_engine_is_the_update_the_requirement_lists(
    tmp_path: Path,
) -> None:
    catalog, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, catalog, sources)[0], TEXT, reuse=False)
    damaged = (
        tmp_path / "engines" / TEXT / "versions" / "engine-1" / "model" / "model" / "model.bin"
    )
    damaged.write_bytes(damaged.read_bytes() + b"!")
    manager, _worker, _model = _manager(tmp_path, catalog, sources)
    listed = _listed(manager, TEXT)
    assert listed.status == RuntimeRequirementStatus.INSTALLABLE
    assert listed.install_kind == RuntimeInstallKind.UPDATE

    job = _created(tmp_path, manager, TEXT)

    assert job.install_kind == RuntimeInstallKind.UPDATE
    assert job.status == RuntimeInstallationStatus.COMPLETED
    assert manager.active_engine(TEXT) is not None


def _created(tmp_path: Path, manager: EngineInstallationManager, requirement_id: str):
    async def scenario():
        service = _service(tmp_path, manager)
        job = await service.create(
            idempotency_key=f"install-{requirement_id}",
            request_fingerprint="fingerprint",
            requirement_id=requirement_id,
        )
        for _ in range(400):
            if service.get(job.installation_id).status in TERMINAL_INSTALLATION_STATUSES:
                break
            await asyncio.sleep(0.01)
        await service.shutdown()
        return service.get(job.installation_id)

    return asyncio.run(scenario())


class _StaleListing:
    """Lists a reuse that is no longer one when the scan asks again."""

    def __init__(self, manager: EngineInstallationManager) -> None:
        self._installer = _installer(manager, TEXT)

    def requirements(self, enabled_requirement_ids=None):
        return self._installer.requirements(enabled_requirement_ids)

    def install_kind(self, requirement_id: str) -> RuntimeInstallKind | None:
        del requirement_id
        return RuntimeInstallKind.INSTALL


def test_the_start_scan_asks_again_before_it_queues_a_reuse(tmp_path: Path) -> None:
    first, sources = _catalog(tmp_path)
    _run(_manager(tmp_path, first, sources)[0], TEXT, reuse=False)
    manager, _worker, _model = _manager(tmp_path, _release(first, "engine-2"), sources)
    assert _listed(manager, TEXT).install_kind == RuntimeInstallKind.REUSE

    async def scenario() -> list[object]:
        repository = InstallationRepository(
            tmp_path / "installations", clock=SystemClock(), retention_hours=24
        )
        service = InstallationService(
            repository,
            installer=_StaleListing(manager),  # type: ignore[arg-type]
            clock=SystemClock(),
        )
        await _scan(service, TEXT)
        await service.shutdown()
        return list(service.list())

    assert asyncio.run(scenario()) == []


def test_a_request_bound_to_a_running_reuse_keeps_its_key_after_a_restart(tmp_path: Path) -> None:
    root = tmp_path / "installations"
    repository = InstallationRepository(root, clock=SystemClock(), retention_hours=24)
    repository.initialize()
    reuse, _created = repository.create_or_get(
        idempotency_key="runtime-reuse",
        request_fingerprint="runtime-reuse:text-recognition",
        requirement_id=TEXT,
        install_kind=RuntimeInstallKind.REUSE,
    )
    request = {"idempotency_key": "host", "request_fingerprint": "host", "requirement_id": TEXT}
    assert repository.bind(**request, installation_id=reuse.job.installation_id) is reuse

    reloaded = InstallationRepository(root, clock=SystemClock(), retention_hours=24)
    reloaded.initialize()

    found = reloaded.find(**request)
    assert found is not None and found.job.installation_id == reuse.job.installation_id
    with pytest.raises(IdempotencyConflictError):
        reloaded.find(**{**request, "request_fingerprint": "another"})
