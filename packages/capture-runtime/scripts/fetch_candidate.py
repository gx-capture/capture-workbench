"""Fetch members of a GitHub Actions candidate artifact with parallel HTTP range requests."""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import fnmatch
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from uuid import uuid4

from capture_runtime.file_lock import replace_with_retry
from capture_runtime.provisioning.infrastructure._engine_download_cache import (
    default_cache_root,
    download_cache_of,
    with_shared_cache,
)

DEFAULT_REPO = "gx-capture/capture-workbench"
DEFAULT_API_BASE_URL = "https://api.github.com"
RANGE_CHUNK_BYTES = 4 << 20
STREAM_CHUNK_BYTES = 8 << 20
MAX_RANGE_ATTEMPTS = 10
MAX_RANGE_WORKERS = 16
BLOB_URL_MAX_AGE_SECONDS = 240.0
_GATE_PREFIXES = frozenset({"checksums", "contracts", "package", "python", "crate", "runtime"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

type CandidateKind = Literal["runtime", "release"]


class FetchError(RuntimeError):
    """Raised when fetching or verifying a candidate artifact fails."""


class _FatalApiError(FetchError):
    """Raised on non-retryable GitHub API HTTP status codes (401, 403, 404)."""


@dataclass(frozen=True, slots=True)
class ZipMemberSpec:
    path: str
    bytes: int | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DownloadDescriptor:
    label: str
    sha256: str
    bytes: int
    members: tuple[ZipMemberSpec, ...]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def read_gh_token() -> str:
    result = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True)
    token = result.stdout.strip()
    if not token:
        raise FetchError("gh auth token returned an empty token")
    return token


def _api_json(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise FetchError(f"GitHub API request failed: HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise FetchError(f"GitHub API request failed: {type(error).__name__}") from None
    if not isinstance(payload, dict):
        raise FetchError("GitHub API returned an unexpected payload")
    return payload


def _find_candidate_artifact(
    *, api_base_url: str, repo: str, run_id: int, kind: CandidateKind, token: str
) -> dict[str, Any]:
    url = f"{api_base_url.rstrip('/')}/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"
    artifacts = _api_json(url, token).get("artifacts")
    if not isinstance(artifacts, list):
        raise FetchError("GitHub API artifacts response is missing 'artifacts'")
    suffix = f"-{run_id}"
    matching = [
        item
        for item in artifacts
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and item["name"].endswith(suffix)
        and (
            item["name"].startswith("capture-runtime-candidate-")
            if kind == "runtime"
            else item["name"].startswith("capture-candidate-")
            and not item["name"].startswith("capture-candidate-verification-")
        )
    ]
    if len(matching) != 1:
        raise FetchError(
            f"expected 1 {kind} candidate artifact for run {run_id}, found {len(matching)}"
        )
    return matching[0]


class RangeClient:
    """Thread-safe ranged reader for a GitHub Actions artifact zip."""

    def __init__(
        self,
        *,
        api_base_url: str,
        repo: str,
        artifact_id: int,
        token: str,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_base_url = api_base_url.rstrip("/")
        self._repo = repo
        self._artifact_id = artifact_id
        self._token = token
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._blob_url: str | None = None
        self._blob_url_at = 0.0
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def _fetch_blob_url(self) -> str:
        redirect = urllib.request.Request(
            f"{self._api_base_url}/repos/{self._repo}/actions/artifacts/{self._artifact_id}/zip",
            headers={"Authorization": f"Bearer {self._token}"},
        )
        try:
            urllib.request.build_opener(_NoRedirect).open(redirect, timeout=60)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                location = error.headers.get("Location")
                if location:
                    return str(location)
            if error.code in (401, 403, 404):
                raise _FatalApiError(
                    f"artifact download redirect failed: HTTP {error.code}"
                ) from None
            raise FetchError(f"artifact download redirect failed: HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise FetchError(f"artifact download redirect failed: {type(error).__name__}") from None
        raise FetchError("expected a redirect to the artifact blob URL")

    def _get_blob_url(self, *, invalidate: str | None = None) -> str:
        with self._lock:
            expired = self._clock() - self._blob_url_at > BLOB_URL_MAX_AGE_SECONDS
            if self._blob_url is None or expired or self._blob_url == invalidate:
                self._blob_url = self._fetch_blob_url()
                self._blob_url_at = self._clock()
            return self._blob_url

    def _invalidate_blob_url(self, failed_url: str | None) -> None:
        if failed_url is None:
            return
        with self._lock:
            if self._blob_url == failed_url:
                self._blob_url = None

    def get_range(
        self,
        start: int,
        end: int,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> bytes:
        expected_len = end - start + 1
        for attempt in range(MAX_RANGE_ATTEMPTS):
            if self._cancel.is_set() or (cancel_event is not None and cancel_event.is_set()):
                self._cancel.set()
                raise FetchError("range request cancelled")
            url: str | None = None
            try:
                url = self._get_blob_url()
                request = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
                with urllib.request.urlopen(request, timeout=180) as response:
                    data = bytes(response.read())
                if len(data) != expected_len:
                    raise ConnectionError("short read")
                return data
            except _FatalApiError:
                self._cancel.set()
                raise
            except (
                FetchError,
                urllib.error.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                OSError,
            ) as error:
                self._invalidate_blob_url(url)
                if attempt == MAX_RANGE_ATTEMPTS - 1:
                    self._cancel.set()
                    raise FetchError(
                        f"range request failed after {MAX_RANGE_ATTEMPTS} attempts "
                        f"({type(error).__name__})"
                    ) from None
                self._sleep(min(30.0, 3.0 * (attempt + 1)))
        raise FetchError("range request failed")

    def probe_size(self) -> int:
        for attempt in range(MAX_RANGE_ATTEMPTS):
            url: str | None = None
            try:
                url = self._get_blob_url()
                request = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    content_range = response.headers.get("Content-Range", "")
                if "/" not in content_range:
                    raise FetchError("artifact blob response missing Content-Range size")
                return int(content_range.rsplit("/", 1)[-1])
            except _FatalApiError:
                raise
            except (
                FetchError,
                urllib.error.HTTPError,
                urllib.error.URLError,
                TimeoutError,
                OSError,
            ) as error:
                self._invalidate_blob_url(url)
                if attempt == MAX_RANGE_ATTEMPTS - 1:
                    raise FetchError(
                        f"failed to probe archive size: {type(error).__name__}"
                    ) from None
                self._sleep(min(30.0, 3.0 * (attempt + 1)))
        raise FetchError("failed to probe archive size")


class _RangeFile(io.RawIOBase):
    """Seekable read-only file backed by HTTP range requests for ZipFile."""

    def __init__(self, client: RangeClient) -> None:
        super().__init__()
        self._client = client
        self._position = 0
        self._size = client.probe_size()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        target = base + offset
        if target < 0:
            raise ValueError("negative seek position")
        self._position = target
        return self._position

    def readinto(self, buffer: Any) -> int:
        if self._position >= self._size:
            return 0
        view = memoryview(buffer).cast("B")
        end = min(self._position + len(view), self._size) - 1
        data = self._client.get_range(self._position, end)
        count = len(data)
        view[:count] = data
        self._position += count
        return count


def safe_member_path(root: Path, member_path: str) -> Path:
    """Resolve `member_path` inside `root`, rejecting traversal, drives, or backslashes."""

    if not member_path or "\\" in member_path or member_path.startswith("/"):
        raise FetchError(f"unsafe member path: {member_path}")
    posix = PurePosixPath(member_path)
    if posix.is_absolute() or any(part in {"", ".", ".."} or ":" in part for part in posix.parts):
        raise FetchError(f"unsafe member path: {member_path}")
    root_resolved = root.resolve()
    target = (root_resolved / posix).resolve()
    if target == root_resolved or not target.is_relative_to(root_resolved):
        raise FetchError(f"unsafe member path: {member_path}")
    return target


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class _RangeZipDownloader:
    """Inner downloader with the `download(descriptor, destination, ...)` contract."""

    def __init__(self, client: RangeClient, infos: dict[str, zipfile.ZipInfo]) -> None:
        self._client = client
        self._infos = infos
        self.network_labels: set[str] = set()

    async def download(
        self,
        descriptor: DownloadDescriptor,
        destination: Path,
        *,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> None:
        await asyncio.to_thread(
            self._download_sync, descriptor, destination, cancel_event, progress
        )

    def _download_sync(
        self,
        descriptor: DownloadDescriptor,
        destination: Path,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> None:
        self.network_labels.add(descriptor.label)
        destination.parent.mkdir(parents=True, exist_ok=True)
        token_id = uuid4().hex
        out_temp = destination.with_name(f".{destination.name}.{token_id}.out.tmp")
        whole_digest = hashlib.sha256()
        whole_bytes = 0
        try:
            with out_temp.open("xb") as out_file:
                for index, member in enumerate(descriptor.members):
                    part_bytes, part_sha256, _crc = self.fetch_member_into(
                        member.path,
                        out_file,
                        temp_dir=destination.parent,
                        temp_prefix=f".{destination.name}.{token_id}.{index}",
                        whole_digest=whole_digest,
                        cancel_event=cancel_event,
                    )
                    if member.bytes is not None and part_bytes != member.bytes:
                        raise FetchError(f"{member.path}: byte count mismatch")
                    if member.sha256 is not None and part_sha256 != member.sha256:
                        raise FetchError(f"{member.path}: SHA-256 mismatch")
                    whole_bytes += part_bytes
                out_file.flush()
                os.fsync(out_file.fileno())
            if whole_bytes != descriptor.bytes:
                raise FetchError(
                    f"{descriptor.label}: expected {descriptor.bytes} bytes, got {whole_bytes}"
                )
            if whole_digest.hexdigest() != descriptor.sha256:
                raise FetchError(f"{descriptor.label}: SHA-256 mismatch")
            replace_with_retry(out_temp, destination)
            progress(whole_bytes)
        finally:
            out_temp.unlink(missing_ok=True)

    def fetch_member_into(
        self,
        member_path: str,
        out_file: Any,
        *,
        temp_dir: Path,
        temp_prefix: str,
        whole_digest: Any | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str, int]:
        if cancel_event is not None and cancel_event.is_set():
            raise FetchError("download cancelled")
        info = self._infos.get(member_path)
        if info is None:
            raise FetchError(f"artifact has no member {member_path}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise FetchError(f"unsupported compression {info.compress_type} for {member_path}")

        header = self._client.get_range(
            info.header_offset, info.header_offset + 29, cancel_event=cancel_event
        )
        name_length, extra_length = struct.unpack("<HH", header[26:30])
        data_start = int(info.header_offset + 30 + name_length + extra_length)
        raw_temp = temp_dir / f"{temp_prefix}.raw.tmp"
        try:
            self._fetch_compressed_member(
                raw_temp, data_start, info.compress_size, cancel_event=cancel_event
            )
            part_bytes, part_sha256, part_crc = self._inflate_member(
                raw_temp, out_file, compress_type=info.compress_type, whole_digest=whole_digest
            )
        finally:
            raw_temp.unlink(missing_ok=True)
        if part_bytes != info.file_size or part_crc != info.CRC:
            raise FetchError(f"{member_path}: size or CRC mismatch")
        return part_bytes, part_sha256, part_crc

    def _fetch_compressed_member(
        self,
        raw_temp: Path,
        data_start: int,
        size: int,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        with raw_temp.open("xb") as raw_file:
            raw_file.truncate(size)
        if size == 0:
            return
        ranges = [
            (offset, min(offset + RANGE_CHUNK_BYTES, size) - 1)
            for offset in range(0, size, RANGE_CHUNK_BYTES)
        ]

        def fetch_chunk(item: tuple[int, int]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                self._client.cancel()
                raise FetchError("download cancelled")
            offset, end = item
            data = self._client.get_range(
                data_start + offset, data_start + end, cancel_event=cancel_event
            )
            with raw_temp.open("r+b") as raw_file:
                raw_file.seek(offset)
                raw_file.write(data)

        with ThreadPoolExecutor(max_workers=MAX_RANGE_WORKERS) as pool:
            futures = [pool.submit(fetch_chunk, item) for item in ranges]
            try:
                for future in concurrent.futures.as_completed(futures):
                    future.result()
            except BaseException:
                self._client.cancel()
                for future in futures:
                    future.cancel()
                raise

    @staticmethod
    def _inflate_member(
        raw_temp: Path,
        out_file: Any,
        *,
        compress_type: int,
        whole_digest: Any | None,
    ) -> tuple[int, str, int]:
        part_digest = hashlib.sha256()
        part_crc = 0
        part_bytes = 0
        inflater = zlib.decompressobj(-15) if compress_type == zipfile.ZIP_DEFLATED else None
        with raw_temp.open("rb") as raw_file:
            while chunk := raw_file.read(STREAM_CHUNK_BYTES):
                data = inflater.decompress(chunk) if inflater else chunk
                if data:
                    out_file.write(data)
                    part_digest.update(data)
                    if whole_digest is not None:
                        whole_digest.update(data)
                    part_crc = zlib.crc32(data, part_crc)
                    part_bytes += len(data)
            if inflater is not None:
                tail = inflater.flush()
                if tail:
                    out_file.write(tail)
                    part_digest.update(tail)
                    if whole_digest is not None:
                        whole_digest.update(tail)
                    part_crc = zlib.crc32(tail, part_crc)
                    part_bytes += len(tail)
        return part_bytes, part_digest.hexdigest(), part_crc


def select_gate_members(manifest: dict[str, Any]) -> list[str]:
    """Return the manifest paths needed for consumer gate pre-runs (plus contract-impact.json)."""

    try:
        selected: list[str] = []
        for entry in manifest["artifacts"]:
            path = str(entry["path"])
            if path.split("/", 1)[0] not in _GATE_PREFIXES:
                continue
            name = PurePosixPath(path).name
            if fnmatch.fnmatchcase(
                name, "capture-engine-speech-recognition*.zip*"
            ) or fnmatch.fnmatchcase(name, "capture-engine-diarization*.zip"):
                continue
            selected.append(path)
        selected.append("contract-impact.json")
        return selected
    except (KeyError, TypeError) as error:
        raise FetchError(f"malformed candidate-manifest.json: {error}") from None


def _descriptors_from_delivery(
    artifacts: list[dict[str, Any]], *, label_prefix: str
) -> list[DownloadDescriptor]:
    result: list[DownloadDescriptor] = []
    for artifact in artifacts:
        file_name = str(artifact["fileName"])
        whole_bytes = int(artifact["bytes"])
        whole_sha256 = str(artifact["sha256"])
        parts = artifact.get("parts")
        if parts:
            members = tuple(
                ZipMemberSpec(
                    path=f"runtime/{part['fileName']}",
                    bytes=int(part["bytes"]),
                    sha256=str(part["sha256"]),
                )
                for part in parts
            )
        else:
            members = (
                ZipMemberSpec(path=f"runtime/{file_name}", bytes=whole_bytes, sha256=whole_sha256),
            )
        result.append(
            DownloadDescriptor(
                label=f"{label_prefix} ({file_name})",
                sha256=whole_sha256,
                bytes=whole_bytes,
                members=members,
            )
        )
    return result


def _catalog_engine_descriptors(
    catalog: dict[str, Any], requested_ids: Sequence[str]
) -> list[DownloadDescriptor]:
    try:
        entries: list[tuple[str, str | None, DownloadDescriptor]] = []
        for req in catalog["requirements"]:
            req_id = str(req["requirementId"])
            contents = req.get("contents")
            if contents:
                for content in contents:
                    content_id = str(content["id"])
                    for d in _descriptors_from_delivery(
                        content["artifacts"], label_prefix=f"{req_id}:{content_id}"
                    ):
                        entries.append((req_id, content_id, d))
            else:
                for d in _descriptors_from_delivery(req["artifacts"], label_prefix=req_id):
                    entries.append((req_id, None, d))
    except (KeyError, TypeError, ValueError) as error:
        raise FetchError(f"malformed capture-engine-catalog.json: {error}") from None

    if not requested_ids:
        selected = [d for _, _, d in entries]
    else:
        selected = []
        for req in requested_ids:
            if ":" in req:
                req_id, content_id = req.split(":", 1)
                matched = [d for r, c, d in entries if r == req_id and c == content_id]
            else:
                matched = [d for r, _, d in entries if r == req]
            if not matched:
                raise FetchError(f"unknown engine id in catalog: {req}")
            selected.extend(matched)

    deduped: list[DownloadDescriptor] = []
    seen_sha: set[str] = set()
    for descriptor in selected:
        if descriptor.sha256 not in seen_sha:
            seen_sha.add(descriptor.sha256)
            deduped.append(descriptor)
    return deduped


def _fetch_unlisted_member(
    *,
    inner: _RangeZipDownloader,
    member_path: str,
    target: Path,
    expected_sha256: str | None = None,
) -> tuple[int, str, float]:
    began = time.monotonic()
    if target.exists() and not target.is_file():
        raise FetchError(f"existing path is not a file: {target}")
    if target.exists() and expected_sha256 is not None:
        if _sha256_file(target) == expected_sha256:
            return target.stat().st_size, "cache", time.monotonic() - began
        raise FetchError(f"existing file has wrong SHA-256: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    token_id = uuid4().hex
    temp_path = target.with_name(f".{target.name}.{token_id}.tmp")
    try:
        with temp_path.open("xb") as out_file:
            written, actual_sha256, _crc = inner.fetch_member_into(
                member_path,
                out_file,
                temp_dir=target.parent,
                temp_prefix=f".{target.name}.{token_id}",
            )
            out_file.flush()
            os.fsync(out_file.fileno())
        if expected_sha256 is not None and actual_sha256 != expected_sha256:
            raise FetchError(
                f"{member_path}: expected SHA-256 {expected_sha256}, got {actual_sha256}"
            )
        if target.exists():
            if _sha256_file(target) == actual_sha256:
                return written, "cache", time.monotonic() - began
            raise FetchError(f"existing file has wrong SHA-256: {target}")
        replace_with_retry(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)
    return written, "network", time.monotonic() - began


def _open_artifact(
    *,
    api_base_url: str,
    repo: str,
    run_id: int,
    kind: CandidateKind,
    token: str,
    output: Path,
    manifest_sha256: str | None,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    environ: dict[str, str] | None,
    record: Callable[[str, int, str, float], None],
) -> tuple[dict[str, Any], dict[str, tuple[int, str]], _RangeZipDownloader, Any]:
    artifact = _find_candidate_artifact(
        api_base_url=api_base_url, repo=repo, run_id=run_id, kind=kind, token=token
    )
    range_client = RangeClient(
        api_base_url=api_base_url,
        repo=repo,
        artifact_id=int(artifact["id"]),
        token=token,
        sleep=sleep,
        clock=clock,
    )
    with zipfile.ZipFile(io.BufferedReader(_RangeFile(range_client), buffer_size=64 << 10)) as zf:
        infos = {info.filename: info for info in zf.infolist()}

    inner = _RangeZipDownloader(range_client, infos)
    downloader = with_shared_cache(inner, environ)
    output.mkdir(parents=True, exist_ok=True)
    manifest_target = safe_member_path(output, "candidate-manifest.json")
    size, source, elapsed = _fetch_unlisted_member(
        inner=inner,
        member_path="candidate-manifest.json",
        target=manifest_target,
        expected_sha256=manifest_sha256,
    )
    record("candidate-manifest.json", size, source, elapsed)
    manifest = json.loads(manifest_target.read_text(encoding="utf-8"))
    try:
        manifest_entries = {
            str(entry["path"]): (int(entry["bytes"]), str(entry["sha256"]))
            for entry in manifest["artifacts"]
        }
    except (KeyError, TypeError, ValueError) as error:
        raise FetchError(f"malformed candidate-manifest.json: {error}") from None
    return manifest, manifest_entries, inner, downloader


def _fetch_members(
    *,
    output: Path,
    manifest: dict[str, Any],
    manifest_entries: dict[str, tuple[int, str]],
    inner: _RangeZipDownloader,
    downloader: Any,
    members: Sequence[str],
    files: str | None,
    record: Callable[[str, int, str, float], None],
) -> None:
    wanted: list[str] = []
    if files == "gate":
        wanted.extend(select_gate_members(manifest))
    elif files is not None:
        raise FetchError(f"unsupported --files selection: {files}")
    wanted.extend(members)

    seen = {"candidate-manifest.json"}
    for member_path in wanted:
        if member_path in seen:
            continue
        seen.add(member_path)
        target = safe_member_path(output, member_path)
        entry = manifest_entries.get(member_path)
        if entry is None:
            size, source, elapsed = _fetch_unlisted_member(
                inner=inner, member_path=member_path, target=target
            )
            record(member_path, size, source, elapsed)
            continue

        expected_bytes, expected_sha256 = entry
        began = time.monotonic()
        if target.exists():
            if not target.is_file():
                raise FetchError(f"existing path is not a file: {target}")
            if target.stat().st_size == expected_bytes and _sha256_file(target) == expected_sha256:
                record(member_path, expected_bytes, "cache", time.monotonic() - began)
                continue
            raise FetchError(f"existing file has wrong SHA-256: {target}")

        descriptor = DownloadDescriptor(
            label=member_path,
            sha256=expected_sha256,
            bytes=expected_bytes,
            members=(
                ZipMemberSpec(path=member_path, bytes=expected_bytes, sha256=expected_sha256),
            ),
        )
        asyncio.run(
            downloader.download(
                descriptor, target, cancel_event=asyncio.Event(), progress=lambda _n: None
            )
        )
        source = "network" if descriptor.label in inner.network_labels else "cache"
        record(member_path, expected_bytes, source, time.monotonic() - began)


def _seed_engines(
    *,
    output: Path,
    manifest_entries: dict[str, tuple[int, str]],
    inner: _RangeZipDownloader,
    downloader: Any,
    seed_engines: Sequence[str],
    record: Callable[[str, int, str, float], None],
) -> None:
    catalog_path = "runtime/capture-engine-catalog.json"
    catalog_entry = manifest_entries.get(catalog_path)
    if catalog_entry is None:
        raise FetchError(f"candidate-manifest.json is missing {catalog_path}")
    catalog_bytes, catalog_sha256 = catalog_entry
    cache = download_cache_of(downloader)
    assert cache is not None
    catalog_temp = output / f".catalog.{uuid4().hex}.tmp"
    try:
        asyncio.run(
            downloader.download(
                DownloadDescriptor(
                    label=catalog_path,
                    sha256=catalog_sha256,
                    bytes=catalog_bytes,
                    members=(
                        ZipMemberSpec(
                            path=catalog_path, bytes=catalog_bytes, sha256=catalog_sha256
                        ),
                    ),
                ),
                catalog_temp,
                cancel_event=asyncio.Event(),
                progress=lambda _n: None,
            )
        )
        catalog = json.loads(catalog_temp.read_text(encoding="utf-8"))
    finally:
        catalog_temp.unlink(missing_ok=True)

    descriptors = _catalog_engine_descriptors(catalog, seed_engines)
    for descriptor in descriptors:
        for member in descriptor.members:
            manifest_entry = manifest_entries.get(member.path)
            if manifest_entry is None:
                raise FetchError(f"candidate-manifest.json is missing {member.path}")
            if manifest_entry != (member.bytes, member.sha256):
                raise FetchError(f"catalog and manifest disagree on {member.path} bytes or SHA-256")

    for descriptor in descriptors:
        began = time.monotonic()
        cache_entry = cache._entry(descriptor.sha256)
        assert cache_entry is not None
        cache_entry.parent.mkdir(parents=True, exist_ok=True)
        seed_temp = cache_entry.with_name(f".seed-{uuid4().hex}.tmp")
        try:
            asyncio.run(
                downloader.download(
                    descriptor, seed_temp, cancel_event=asyncio.Event(), progress=lambda _n: None
                )
            )
        finally:
            seed_temp.unlink(missing_ok=True)
        source = "network" if descriptor.label in inner.network_labels else "cache"
        record(descriptor.label, descriptor.bytes, source, time.monotonic() - began)


def fetch_candidate(
    *,
    run_id: int,
    kind: CandidateKind,
    output: Path,
    repo: str = DEFAULT_REPO,
    manifest_sha256: str | None = None,
    members: Sequence[str] = (),
    files: str | None = None,
    seed_engines: Sequence[str] | None = None,
    api_base_url: str = DEFAULT_API_BASE_URL,
    token: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    environ: dict[str, str] | None = None,
    out_stream: Any = None,
) -> tuple[int, int]:
    """Fetch selected candidate members to `output` and/or seed engine archives into the cache."""

    stream = sys.stdout if out_stream is None else out_stream
    normalized_manifest_sha: str | None = None
    if manifest_sha256 is not None:
        normalized_manifest_sha = manifest_sha256.strip().lower()
        if not _SHA256_RE.fullmatch(normalized_manifest_sha):
            raise FetchError("--manifest-sha256 must be 64 hexadecimal characters")

    if seed_engines is not None and default_cache_root(environ) is None:
        raise FetchError(
            "cannot use --seed-engines when CAPTURE_ENGINE_CACHE_DIR=off "
            "(the machine-wide cache is disabled)"
        )

    network_bytes = 0
    cache_bytes = 0

    def record(path_label: str, size: int, source: str, elapsed: float) -> None:
        nonlocal network_bytes, cache_bytes
        if source == "network":
            network_bytes += size
        else:
            cache_bytes += size
        print(f"{path_label} {size} {source} {elapsed:.2f}s", file=stream, flush=True)

    manifest, manifest_entries, inner, downloader = _open_artifact(
        api_base_url=api_base_url,
        repo=repo,
        run_id=run_id,
        kind=kind,
        token=read_gh_token() if token is None else token,
        output=output,
        manifest_sha256=normalized_manifest_sha,
        sleep=sleep,
        clock=clock,
        environ=environ,
        record=record,
    )
    _fetch_members(
        output=output,
        manifest=manifest,
        manifest_entries=manifest_entries,
        inner=inner,
        downloader=downloader,
        members=members,
        files=files,
        record=record,
    )
    if seed_engines is not None:
        _seed_engines(
            output=output,
            manifest_entries=manifest_entries,
            inner=inner,
            downloader=downloader,
            seed_engines=seed_engines,
            record=record,
        )

    print(
        f"total: {network_bytes} bytes from network, {cache_bytes} bytes from cache",
        file=stream,
        flush=True,
    )
    return network_bytes, cache_bytes


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch candidate artifact files using parallel HTTP range requests."
    )
    parser.add_argument("--run-id", type=int, required=True, help="GitHub Actions run ID.")
    parser.add_argument(
        "--kind", choices=("runtime", "release"), required=True, help="Candidate artifact kind."
    )
    parser.add_argument("--output", type=Path, required=True, help="Output directory.")
    parser.add_argument(
        "--repo",
        default=DEFAULT_REPO,
        help=f"GitHub repository OWNER/NAME (default: {DEFAULT_REPO}).",
    )
    parser.add_argument("--manifest-sha256", default=None, help="Expected manifest SHA-256.")
    parser.add_argument(
        "--member", action="append", default=[], help="Candidate member path to fetch."
    )
    parser.add_argument("--files", choices=("gate",), default=None, help="Named file preset.")
    parser.add_argument(
        "--seed-engines",
        nargs="*",
        default=None,
        help="Seed engine archives into the machine-wide cache (all if no IDs given).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        fetch_candidate(
            run_id=args.run_id,
            kind=args.kind,
            output=args.output,
            repo=args.repo,
            manifest_sha256=args.manifest_sha256,
            members=args.member,
            files=args.files,
            seed_engines=args.seed_engines,
        )
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except FetchError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
