from __future__ import annotations

import asyncio
import hashlib
import json
import stat
import zipfile
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

import capture_runtime.provisioning.infrastructure.engine_installation as engine_installation
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.provisioning.infrastructure._engine_installation_download import (
    NetworkOutageRetry,
)
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    EngineArtifactDescriptor,
    EngineCatalogError,
    EngineModelDeliveryDescriptor,
    EngineModelFileDescriptor,
)
from capture_runtime.provisioning.infrastructure.engine_installation import (
    MAX_FILES_MANIFEST_BYTES,
    EngineInstallationError,
    HttpArtifactDownloader,
    HttpModelFileDownloader,
    LocalModelFileDownloader,
    safe_extract_artifact,
)


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], *, fail_after: int | None = None) -> None:
        self.chunks = chunks
        self.fail_after = fail_after

    async def __aiter__(self):
        for index, chunk in enumerate(self.chunks):
            if self.fail_after == index:
                raise httpx.ReadError("interrupted")
            yield chunk

    async def aclose(self) -> None:
        return None


class BareOSErrorStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        raise OSError("injected Windows transport abort")
        yield b""

    async def aclose(self) -> None:
        return None


def _manifest(files: dict[str, bytes]) -> bytes:
    return (
        json.dumps(
            {
                "manifestVersion": "1",
                "files": [
                    {
                        "path": name,
                        "bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                    }
                    for name, content in sorted(files.items())
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode()


def _archive(
    path: Path,
    files: dict[str, bytes],
    *,
    extra: list[tuple[str, bytes, int]] | None = None,
    compression: int = zipfile.ZIP_STORED,
    manifest_override: bytes | None = None,
) -> tuple[EngineArtifactDescriptor, bytes]:
    manifest = manifest_override if manifest_override is not None else _manifest(files)
    with zipfile.ZipFile(path, "w", compression=compression) as destination:
        for name, content in files.items():
            destination.writestr(name, content)
        destination.writestr("files-manifest.json", manifest)
        for name, content, external_attr in extra or []:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = external_attr
            info.compress_type = compression
            destination.writestr(info, content)
    with zipfile.ZipFile(path) as source:
        extracted_bytes = sum(item.file_size for item in source.infolist())
    descriptor = EngineArtifactDescriptor.from_dict(
        {
            "role": "worker",
            "requirementId": "text-recognition",
            "artifactVersion": RUNTIME_VERSION,
            "workerProtocolVersion": "1",
            "platform": "windows",
            "arch": "x86_64",
            "fileName": path.name,
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "extractedBytes": extracted_bytes,
            "entryPoint": next(iter(files)),
            "filesManifestSha256": hashlib.sha256(manifest).hexdigest(),
            "url": f"https://downloads.example.test/{path.name}",
        }
    )
    return descriptor, manifest


def test_safe_engine_zip_accepts_only_manifested_regular_files(tmp_path: Path) -> None:
    archive = tmp_path / "worker.zip"
    descriptor, _manifest_bytes = _archive(
        archive, {"capture-engine-ocr.exe": b"worker", "data/model.txt": b"model"}
    )
    destination = tmp_path / "output"
    safe_extract_artifact(archive, destination, descriptor, cancel_event=asyncio.Event())
    assert (destination / "capture-engine-ocr.exe").read_bytes() == b"worker"
    assert (destination / "data" / "model.txt").read_bytes() == b"model"


@pytest.mark.parametrize(
    "name",
    [
        "../escape.exe",
        "/absolute.exe",
        "C:/drive.exe",
        "//server/share.exe",
        "folder/../../escape.exe",
    ],
)
def test_safe_engine_zip_rejects_rooted_and_traversal_paths(tmp_path: Path, name: str) -> None:
    archive = tmp_path / "unsafe.zip"
    descriptor, _ = _archive(
        archive,
        {"capture-engine-ocr.exe": b"worker"},
        extra=[(name, b"escape", stat.S_IFREG << 16)],
    )
    with pytest.raises(EngineInstallationError, match="path|rooted|drive|manifest"):
        safe_extract_artifact(
            archive, tmp_path / "output", descriptor, cancel_event=asyncio.Event()
        )


@pytest.mark.parametrize(
    "name",
    [
        "data/model.bin:stream",
        "control\u0001name.bin",
        "trailing-dot./model.bin",
        "trailing-space /model.bin",
        "CON",
        "prn.txt",
        "directory/AuX.bin",
        "nul.json",
        "COM1",
        "com9.log",
        "LPT1",
        "lpt9.txt",
        "Con/",
    ],
)
def test_safe_engine_zip_rejects_windows_unsafe_components(
    tmp_path: Path,
    name: str,
) -> None:
    archive = tmp_path / "windows-unsafe.zip"
    descriptor, _ = _archive(
        archive,
        {"capture-engine-ocr.exe": b"worker"},
        extra=[(name, b"unsafe", stat.S_IFREG << 16)],
    )
    with pytest.raises(EngineInstallationError, match="Windows-unsafe"):
        safe_extract_artifact(
            archive,
            tmp_path / "output",
            descriptor,
            cancel_event=asyncio.Event(),
        )


def test_safe_engine_zip_rejects_oversized_manifest_before_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "oversized-manifest.zip"
    descriptor, _ = _archive(
        archive,
        {"capture-engine-ocr.exe": b"worker"},
        manifest_override=b" " * (MAX_FILES_MANIFEST_BYTES + 1),
    )

    def reject_read(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("oversized files manifest must not be read")

    monkeypatch.setattr(zipfile.ZipFile, "read", reject_read)
    with pytest.raises(EngineInstallationError, match="manifest exceeds size limit"):
        safe_extract_artifact(
            archive,
            tmp_path / "output",
            descriptor,
            cancel_event=asyncio.Event(),
        )


def test_safe_engine_zip_rejects_symlink_case_collision_and_unlisted_file(
    tmp_path: Path,
) -> None:
    cases = [
        [("link", b"target", (stat.S_IFLNK | 0o777) << 16)],
        [("CAPTURE-ENGINE-OCR.EXE", b"other", stat.S_IFREG << 16)],
        [("unlisted.bin", b"other", stat.S_IFREG << 16)],
    ]
    for index, extra in enumerate(cases):
        archive = tmp_path / f"unsafe-{index}.zip"
        descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"worker"}, extra=extra)
        with pytest.raises(EngineInstallationError):
            safe_extract_artifact(
                archive,
                tmp_path / f"output-{index}",
                descriptor,
                cancel_event=asyncio.Event(),
            )


def test_safe_engine_zip_rejects_checksum_and_cancellation(tmp_path: Path) -> None:
    archive = tmp_path / "worker.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"worker"})
    bad = replace(descriptor, sha256="0" * 64)
    with pytest.raises(EngineInstallationError, match="catalog descriptor"):
        safe_extract_artifact(archive, tmp_path / "bad", bad, cancel_event=asyncio.Event())
    cancelled = asyncio.Event()
    cancelled.set()
    with pytest.raises(asyncio.CancelledError):
        safe_extract_artifact(archive, tmp_path / "cancelled", descriptor, cancel_event=cancelled)


def test_worker_archive_entry_ceiling_remains_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_installation, "MAX_SINGLE_EXTRACTED_FILE_BYTES", 512)
    archive = tmp_path / "worker-large.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"x" * 513})
    with pytest.raises(EngineInstallationError, match="file exceeds size limit"):
        safe_extract_artifact(
            archive,
            tmp_path / "worker-large",
            descriptor,
            cancel_event=asyncio.Event(),
        )


@pytest.mark.parametrize(
    ("response_bytes", "declared", "message"),
    [
        (b"abcd", "4", "Content-Length"),
        (b"abcd", None, "byte count"),
    ],
)
def test_http_downloader_rejects_size_drift(
    tmp_path: Path,
    response_bytes: bytes,
    declared: str | None,
    message: str,
) -> None:
    archive = tmp_path / "expected.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"x"})
    headers = {"content-length": declared} if declared else {}
    downloader = HttpArtifactDownloader(
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    headers=headers,
                    stream=ChunkStream([response_bytes]),
                    request=request,
                )
            )
        )
    )
    with pytest.raises(EngineInstallationError, match=message):
        asyncio.run(
            downloader.download(
                descriptor,
                tmp_path / "download.zip",
                cancel_event=asyncio.Event(),
                progress=lambda _copied: None,
            )
        )
    assert not (tmp_path / "download.zip").exists()


def _ranged_transport(
    payload: bytes,
    *,
    supports_ranges: bool = True,
    corrupt_segments: bool = False,
    requested: list[str] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        byte_range = request.headers.get("range")
        if requested is not None and byte_range:
            requested.append(byte_range)
        if not byte_range or not supports_ranges:
            return httpx.Response(
                200,
                headers={"content-length": str(len(payload))},
                content=payload,
                request=request,
            )
        start, end = (int(value) for value in byte_range.removeprefix("bytes=").split("-"))
        reported = f"bytes {start}-{end}/{len(payload)}"
        if corrupt_segments and byte_range != "bytes=0-0":
            reported = f"bytes 0-{end - start}/{len(payload)}"
        return httpx.Response(
            206,
            headers={"content-range": reported},
            content=payload[start : end + 1],
            request=request,
        )

    return httpx.MockTransport(handler)


def test_http_downloader_fetches_large_artifacts_as_byte_ranges(tmp_path: Path) -> None:
    archive = tmp_path / "expected.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"x" * 4096})
    payload = archive.read_bytes()
    requested: list[str] = []
    reported: list[int] = []
    downloader = HttpArtifactDownloader(
        lambda: httpx.AsyncClient(transport=_ranged_transport(payload, requested=requested)),
        parallel_min_bytes=1,
        parallel_segments=4,
    )

    asyncio.run(
        downloader.download(
            descriptor,
            tmp_path / "download.zip",
            cancel_event=asyncio.Event(),
            progress=reported.append,
        )
    )

    assert (tmp_path / "download.zip").read_bytes() == payload
    assert requested[0] == "bytes=0-0"
    assert len(requested) == 5
    assert reported[-1] == len(payload)


def test_http_downloader_streams_when_ranges_are_unsupported(tmp_path: Path) -> None:
    archive = tmp_path / "expected.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"x" * 4096})
    payload = archive.read_bytes()
    downloader = HttpArtifactDownloader(
        lambda: httpx.AsyncClient(transport=_ranged_transport(payload, supports_ranges=False)),
        parallel_min_bytes=1,
    )

    asyncio.run(
        downloader.download(
            descriptor,
            tmp_path / "download.zip",
            cancel_event=asyncio.Event(),
            progress=lambda _copied: None,
        )
    )

    assert (tmp_path / "download.zip").read_bytes() == payload


def test_http_downloader_rejects_mismatched_range_responses(tmp_path: Path) -> None:
    archive = tmp_path / "expected.zip"
    descriptor, _ = _archive(archive, {"capture-engine-ocr.exe": b"x" * 4096})
    payload = archive.read_bytes()
    downloader = HttpArtifactDownloader(
        lambda: httpx.AsyncClient(transport=_ranged_transport(payload, corrupt_segments=True)),
        parallel_min_bytes=1,
    )

    with pytest.raises(EngineInstallationError, match="range response"):
        asyncio.run(
            downloader.download(
                descriptor,
                tmp_path / "download.zip",
                cancel_event=asyncio.Event(),
                progress=lambda _copied: None,
            )
        )
    assert not (tmp_path / "download.zip").exists()


def _direct_model_file(
    content: bytes,
    *,
    path: str = "model/model.bin",
    kind: str = "source",
    redirect_hosts: list[str] | None = None,
) -> EngineModelFileDescriptor:
    revision = "a" * 40
    return EngineModelFileDescriptor.from_dict(
        {
            "bytes": len(content),
            "derivation": None,
            "kind": kind,
            "licensePath": "licenses/LICENSE.txt",
            "noticePath": "notices/NOTICE.txt",
            "owner": "test-owner",
            "path": path,
            "redirectHosts": redirect_hosts or [],
            "revision": revision,
            "sha256": hashlib.sha256(content).hexdigest(),
            "spdx": "MIT",
            "url": f"https://models.example.test/{revision}/model.bin",
        }
    )


def test_direct_model_catalog_rejects_initial_host_in_redirect_allowlist() -> None:
    payload = _direct_model_file(b"model").to_dict()
    payload["redirectHosts"] = ["models.example.test"]
    with pytest.raises(EngineCatalogError, match="extra hosts"):
        EngineModelFileDescriptor.from_dict(payload)


@pytest.mark.parametrize(
    "path",
    [
        "model/NUL",
        "model/file.",
        "model/file ",
        "model/file:stream",
    ],
)
def test_direct_model_catalog_rejects_windows_unsafe_paths(path: str) -> None:
    payload = _direct_model_file(b"model").to_dict()
    payload["path"] = path
    with pytest.raises(EngineCatalogError, match="Windows-unsafe"):
        EngineModelFileDescriptor.from_dict(payload)


def test_direct_model_catalog_rejects_case_colliding_paths() -> None:
    source = _direct_model_file(b"model").to_dict()
    alias = {**source, "path": "model/MODEL.bin"}
    files = [
        {
            **source,
            "kind": "license",
            "licensePath": None,
            "noticePath": None,
            "path": "licenses/LICENSE.txt",
        },
        alias,
        source,
        {
            **source,
            "kind": "notice",
            "licensePath": None,
            "noticePath": None,
            "path": "notices/NOTICE.txt",
        },
    ]
    with pytest.raises(EngineCatalogError, match="sorted and unique"):
        EngineModelDeliveryDescriptor.from_dict(
            {
                "artifactVersion": RUNTIME_VERSION,
                "entryCount": len(files),
                "entryPoint": "model",
                "extractedBytes": sum(item["bytes"] for item in files),
                "files": files,
                "manifestSha256": "0" * 64,
                "sourceLockSha256": "1" * 64,
            }
        )


@pytest.mark.parametrize(
    "backoff_seconds",
    [(-1,), (61,), (True,), (0,) * 9, (30,) * 5],
)
def test_network_outage_backoff_is_a_short_bounded_wait(
    backoff_seconds: tuple[object, ...],
) -> None:
    with pytest.raises(ValueError, match="network outage backoff"):
        NetworkOutageRetry(backoff_seconds)  # type: ignore[arg-type]


def test_direct_model_download_validates_allowlisted_signed_redirect_before_streaming(
    tmp_path: Path,
) -> None:
    content = b"direct model"
    descriptor = _direct_model_file(
        content,
        redirect_hosts=["cdn.example.test"],
    )
    requested: list[str] = []
    encodings: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        encodings.append(request.headers.get("accept-encoding"))
        if request.url.host == "models.example.test":
            return httpx.Response(
                302,
                headers={"location": "https://cdn.example.test/signed/model.bin?signature=locked"},
                request=request,
            )
        return httpx.Response(
            200,
            headers={"content-length": str(len(content))},
            content=content,
            request=request,
        )

    downloader = HttpModelFileDownloader(
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
        ),
        retry=NetworkOutageRetry(()),
    )
    destination = tmp_path / "model.bin"
    asyncio.run(
        downloader.download(
            descriptor,
            destination,
            cancel_event=asyncio.Event(),
            progress=lambda _copied: None,
        )
    )
    assert destination.read_bytes() == content
    assert requested == [
        descriptor.url,
        "https://cdn.example.test/signed/model.bin?signature=locked",
    ]
    assert encodings == ["identity", "identity"]


@pytest.mark.parametrize(
    "location",
    [
        "http://cdn.example.test/model.bin",
        "https://user:password@cdn.example.test/model.bin",
        "https://unapproved.example.test/model.bin",
        "https://models.example.test/model.bin?signature=not-allowed",
        "mailto:model@example.test",
    ],
)
def test_direct_model_rejects_redirect_before_contacting_unapproved_target(
    tmp_path: Path,
    location: str,
) -> None:
    content = b"direct model"
    descriptor = _direct_model_file(
        content,
        redirect_hosts=["cdn.example.test"],
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": location},
            request=request,
        )

    downloader = HttpModelFileDownloader(
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        retry=NetworkOutageRetry(()),
    )
    with pytest.raises(EngineInstallationError, match="redirect"):
        asyncio.run(
            downloader.download(
                descriptor,
                tmp_path / "rejected.bin",
                cancel_event=asyncio.Event(),
                progress=lambda _copied: None,
            )
        )
    assert requested == [descriptor.url]
    assert not (tmp_path / "rejected.bin").exists()


@pytest.mark.parametrize(
    ("chunks", "expected_message"),
    [
        ([b"tampered byte"], "checksum"),
        ([b"partial"], "byte count"),
    ],
)
def test_direct_model_rejects_tamper_and_partial_download(
    tmp_path: Path,
    chunks: list[bytes],
    expected_message: str,
) -> None:
    expected = b"expected byte"
    descriptor = _direct_model_file(expected)
    downloader = HttpModelFileDownloader(
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    stream=ChunkStream(chunks),
                    request=request,
                )
            )
        ),
        retry=NetworkOutageRetry(()),
    )
    destination = tmp_path / "drift.bin"
    with pytest.raises(EngineInstallationError, match=expected_message):
        asyncio.run(
            downloader.download(
                descriptor,
                destination,
                cancel_event=asyncio.Event(),
                progress=lambda _copied: None,
            )
        )
    assert not destination.exists()


def test_direct_model_retries_bare_oserror_from_windows_transport(
    tmp_path: Path,
) -> None:
    content = b"recovered model"
    descriptor = _direct_model_file(content)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(200, stream=BareOSErrorStream(), request=request)
        return httpx.Response(
            200,
            headers={"content-length": str(len(content))},
            content=content,
            request=request,
        )

    downloader = HttpModelFileDownloader(
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        retry=NetworkOutageRetry((0, 0)),
    )
    destination = tmp_path / "recovered.bin"
    asyncio.run(
        downloader.download(
            descriptor,
            destination,
            cancel_event=asyncio.Event(),
            progress=lambda _copied: None,
        )
    )
    assert attempts == 3
    assert destination.read_bytes() == content


def test_direct_model_cancellation_keeps_the_partial_file_and_its_resume_record(
    tmp_path: Path,
) -> None:
    content = b"expected byte"
    descriptor = _direct_model_file(content)
    cancelled = asyncio.Event()
    downloader = HttpModelFileDownloader(
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    stream=ChunkStream([b"expected", b" byte"]),
                    request=request,
                )
            )
        ),
        retry=NetworkOutageRetry(()),
    )
    destination = tmp_path / "cancelled.bin"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            downloader.download(
                descriptor,
                destination,
                cancel_event=cancelled,
                progress=lambda _copied: cancelled.set(),
            )
        )
    # The next download resumes after the bytes that arrived before the cancel.
    assert not destination.exists()
    partial = destination.with_name(destination.name + ".part")
    record = destination.with_name(destination.name + ".part.json")
    assert partial.read_bytes() == b"expected"
    resume = json.loads(record.read_text(encoding="utf-8"))
    assert resume["sha256"] == descriptor.sha256
    assert resume["parts"][0]["segments"][0]["received"] == len(b"expected")


def test_local_model_downloader_copies_only_locked_root_file(
    tmp_path: Path,
) -> None:
    content = b"local locked model"
    source_root = tmp_path / "model-source"
    source = source_root / "model" / "model.bin"
    source.parent.mkdir(parents=True)
    source.write_bytes(content)
    descriptor = _direct_model_file(content)
    destination = tmp_path / "destination" / "model.bin"

    asyncio.run(
        LocalModelFileDownloader(source_root).download(
            descriptor,
            destination,
            cancel_event=asyncio.Event(),
            progress=lambda _copied: None,
        )
    )

    assert destination.read_bytes() == content
