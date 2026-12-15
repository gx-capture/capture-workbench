"""Machine-wide cache of verified engine and model downloads.

Every Capture host (Capture Workbench, Cert Prep, LAW) runs its own runtime
with its own app data, and tests start from fresh app data. Without a shared
cache each of them downloads the same worker archives and model files again.
Entries are named by their SHA-256 and re-verified on every read, so a
modified or partial entry is discarded instead of installed.

An entry is a hard link to the file it was stored from, and a restore links
it into the install, so a cached model costs no space beside its install
(0.7.1 kept a second 7.5 GB copy of the speech models). Where a link is not
possible, as across volumes, the bytes are copied as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import re
import stat
import time
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from capture_runtime.file_lock import lock_descriptor, replace_with_retry
from capture_runtime.install_progress import DownloadedBytes, DownloadProgress, NetworkDownload

from ._install_stop import InstallStop

CACHE_DIR_ENV = "CAPTURE_ENGINE_CACHE_DIR"
# An entry an install still links to costs no space and is kept. One that no
# install links to holds bytes of its own (a worker archive, deleted once
# extracted, or a file whose install was removed or lives on another volume):
# it is evicted after a week of disuse.
CACHE_ENTRY_MAX_IDLE_SECONDS = 7 * 24 * 60 * 60
_CHUNK_BYTES = 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _VerifiedDescriptor(Protocol):
    @property
    def sha256(self) -> str: ...

    @property
    def bytes(self) -> int: ...


class _Downloader[Descriptor: _VerifiedDescriptor](Protocol):
    async def download(
        self,
        descriptor: Descriptor,
        destination: Path,
        *,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> None: ...


def default_cache_root(environ: dict[str, str] | None = None) -> Path | None:
    """Resolve the cache root, or None when `CAPTURE_ENGINE_CACHE_DIR=off`."""

    source = os.environ if environ is None else environ
    configured = source.get(CACHE_DIR_ENV, "").strip()
    if configured.lower() == "off":
        return None
    if configured:
        return Path(configured)
    local_app_data = source.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        # Short on purpose: Windows MAX_PATH applies to these paths.
        return Path(local_app_data) / "gx-capture" / "engine-cache"
    return Path.home() / ".cache" / "gx-capture" / "engine-cache"


def _link(source: Path, target: Path) -> bool:
    """Hard-link `target` to `source`; False where the file system will not."""

    try:
        os.link(source, target)
    except OSError:
        return False
    return True


def _regular_size(entry: Path) -> int | None:
    """Size of a regular file, or None when it cannot count as a cache hit.

    A symlink, a missing path, or a stat failure is a miss. Hashing is left
    to restore; a listing must stay cheap and must not fail the request.
    """

    try:
        details = entry.lstat()
        return details.st_size if stat.S_ISREG(details.st_mode) else None
    except OSError:
        return None


class VerifiedDownloadCache:
    def __init__(
        self, root: Path, *, max_idle_seconds: float = CACHE_ENTRY_MAX_IDLE_SECONDS
    ) -> None:
        self._root = root
        self._max_idle_seconds = max_idle_seconds

    def _entry(self, sha256: str) -> Path | None:
        if not _SHA256.fullmatch(sha256):
            return None
        return self._root / sha256[:2] / sha256

    def held_bytes(self, sha256: str, size: int) -> int:
        """Bytes a listing can count without hashing or deleting.

        The same check restore uses before it hashes: the digest name is a
        regular file of the expected size. A wrong size is left in place.
        A resume sidecar is not this entry, so it is not counted.
        """

        entry = self._entry(sha256)
        if entry is None or _regular_size(entry) != size:
            return 0
        return size

    def restore(
        self,
        sha256: str,
        size: int,
        destination: Path,
        *,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> bool:
        """Link or copy a matching entry to `destination`; return False on any miss."""

        entry = self._entry(sha256)
        if entry is None:
            return False
        # Same name-and-size check a listing uses, then the digest.
        known = _regular_size(entry)
        try:
            if known != size:
                # A same-named file of the wrong length cannot be restored.
                # A missing path or a symlink is left alone.
                if known is not None:
                    entry.unlink(missing_ok=True)
                return False
            digest = hashlib.sha256()
            copied = 0
            destination.parent.mkdir(parents=True, exist_ok=True)
            linked = _link(entry, destination)
            if linked:
                with destination.open("rb") as reader:
                    while chunk := reader.read(_CHUNK_BYTES):
                        if cancel_event.is_set():
                            raise asyncio.CancelledError
                        digest.update(chunk)
                        copied += len(chunk)
            else:
                with entry.open("rb") as reader, destination.open("xb") as writer:
                    while chunk := reader.read(_CHUNK_BYTES):
                        if cancel_event.is_set():
                            raise asyncio.CancelledError
                        writer.write(chunk)
                        digest.update(chunk)
                        copied += len(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
            if copied != size or digest.hexdigest() != sha256:
                destination.unlink(missing_ok=True)
                entry.unlink(missing_ok=True)
                return False
            # A copy refreshes the entry so idle eviction keeps it. A link
            # already keeps it, and touching it would change the install's
            # timestamps, which the active-engine check watches.
            if not linked:
                os.utime(entry)
            self._evict_idle(keep=entry)
        except asyncio.CancelledError:
            destination.unlink(missing_ok=True)
            raise
        except OSError:
            destination.unlink(missing_ok=True)
            return False
        # A failed digest must leave progress untouched for the retry.
        progress(copied)
        return True

    def publish(
        self,
        source: Path,
        destination: Path,
        *,
        cancel_event: asyncio.Event,
    ) -> None:
        """Link or copy a finished cache entry into the install path."""

        if source == destination:
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        if cancel_event.is_set():
            raise asyncio.CancelledError
        if _link(source, destination):
            return
        created = False
        try:
            with source.open("rb") as reader, destination.open("xb") as writer:
                created = True
                while chunk := reader.read(_CHUNK_BYTES):
                    if cancel_event.is_set():
                        raise asyncio.CancelledError
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
        except BaseException:
            if created:
                destination.unlink(missing_ok=True)
            raise

    def store(self, sha256: str, source: Path) -> None:
        """Keep already verified bytes, linked where possible. Failures never fail an install."""

        entry = self._entry(sha256)
        if entry is None:
            return
        temporary = entry.with_name(f".{entry.name}.{uuid4().hex}.tmp")
        try:
            entry.parent.mkdir(parents=True, exist_ok=True)
            if not entry.is_file():
                if not _link(source, temporary):
                    with source.open("rb") as reader, temporary.open("xb") as writer:
                        while chunk := reader.read(_CHUNK_BYTES):
                            writer.write(chunk)
                        writer.flush()
                        os.fsync(writer.fileno())
                replace_with_retry(temporary, entry)
            self._evict_idle(keep=entry)
        except OSError:
            pass
        finally:
            temporary.unlink(missing_ok=True)

    def remove(self, sha256: str) -> None:
        """Delete one entry, for bytes whose only user was an uninstalled unit."""

        entry = self._entry(sha256)
        if entry is None:
            return
        with contextlib.suppress(OSError):
            entry.unlink(missing_ok=True)

    def _evict_idle(self, *, keep: Path) -> None:
        cutoff = time.time() - self._max_idle_seconds
        for path in self._root.glob("*/*"):
            try:
                if path.parent.name == ".locks" or path == keep or not path.is_file():
                    continue
                details = path.stat()
                if details.st_nlink == 1 and details.st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass


class CachingDownloader[Descriptor: _VerifiedDescriptor]:
    """Serve verified bytes from the shared cache before downloading them."""

    def __init__(self, inner: _Downloader[Descriptor], cache: VerifiedDownloadCache) -> None:
        self._inner = inner
        self._cache = cache

    async def download(
        self,
        descriptor: Descriptor,
        destination: Path,
        *,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> None:
        entry = self._cache._entry(descriptor.sha256)
        if entry is None:
            await self._inner.download(
                descriptor,
                destination,
                cancel_event=cancel_event,
                progress=progress,
            )
            await asyncio.to_thread(self._cache.store, descriptor.sha256, destination)
            return
        # The holder polls this, not the job's cancel event: a shutdown stops it
        # without recording a user cancellation.
        stop = InstallStop(cancel_event)
        async with self._entry_lock(descriptor.sha256, stop):
            # Cooperatively cancel and drain the holder: cancelling its task would
            # abandon to_thread work while the entry lock is being released.
            task = asyncio.create_task(
                self._download_locked(descriptor, destination, entry, stop, progress)
            )
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                stop.set()
                while not task.done():
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await asyncio.shield(task)
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    task.result()
                raise

    async def _download_locked(
        self,
        descriptor: Descriptor,
        destination: Path,
        entry: Path,
        cancel_event: asyncio.Event,
        progress: Callable[[int], None],
    ) -> None:
        if cancel_event.is_set():
            raise asyncio.CancelledError
        if await asyncio.to_thread(
            self._cache.restore,
            descriptor.sha256,
            descriptor.bytes,
            destination,
            cancel_event=cancel_event,
            progress=progress,
        ):
            return
        # The install destination lives in a staging directory that is removed
        # on cancel. Downloading into the cache entry keeps the partial file.
        await asyncio.to_thread(entry.parent.mkdir, parents=True, exist_ok=True)
        await self._inner.download(
            descriptor,
            entry,
            cancel_event=cancel_event,
            progress=progress,
        )
        await asyncio.to_thread(
            self._cache.publish,
            entry,
            destination,
            cancel_event=cancel_event,
        )
        await asyncio.to_thread(self._cache.store, descriptor.sha256, entry)

    @contextlib.asynccontextmanager
    async def _entry_lock(self, sha256: str, cancel_event: asyncio.Event) -> AsyncIterator[None]:
        path = self._cache._root / ".locks" / f"{sha256}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            # Independent descriptors also conflict within one process on both
            # platforms. Keep the file in place so all callers lock one inode.
            while True:
                if cancel_event.is_set():
                    raise asyncio.CancelledError
                try:
                    lock_descriptor(descriptor)
                    break
                except OSError as error:
                    if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                        raise
                await asyncio.sleep(0.25)
            yield
        finally:
            os.close(descriptor)


def download_cache_of(downloader: object) -> VerifiedDownloadCache | None:
    """The shared cache a downloader reads, when it is one of ours."""

    if isinstance(downloader, CachingDownloader):
        return downloader._cache
    return None


def network_download(
    files: Iterable[tuple[str, _VerifiedDescriptor, object]],
    report: DownloadProgress | None,
) -> NetworkDownload:
    """Freeze the total before any file moves, once per shared cache entry."""

    on_network: dict[str, int] = {}
    seen: set[Path] = set()
    for key, item, downloader in files:
        cache = download_cache_of(downloader)
        if cache is not None and (entry := cache._entry(item.sha256)) is not None:
            if entry in seen:
                continue
            seen.add(entry)
            if cache.held_bytes(item.sha256, item.bytes) == item.bytes:
                continue
        on_network[key] = item.bytes
    total = sum(on_network.values()) or None
    if total is not None and report is not None:
        report(DownloadedBytes(0, total))
    return NetworkDownload(total, on_network, {}, report)


def with_shared_cache[Descriptor: _VerifiedDescriptor](
    downloader: _Downloader[Descriptor], environ: dict[str, str] | None = None
) -> _Downloader[Descriptor]:
    root = default_cache_root(environ)
    return (
        downloader if root is None else CachingDownloader(downloader, VerifiedDownloadCache(root))
    )
