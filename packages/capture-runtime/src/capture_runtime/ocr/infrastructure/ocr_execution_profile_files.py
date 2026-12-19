"""The ONNX Runtime profile files one OCR run owns, from ``end_profiling`` to proven absence.

Every OCR session writes its execution profile to a file named from one owned
prefix. This module ends each session's profile, gives timestamped files a
unique owned path, finds files a failed session left behind, deletes them all
and proves that none remains. What a profile proves about the device is the
evidence adapter's concern; this module never parses a profile.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_RELOCATE_FAILED = "profile_path_relocate_failed"
_DUPLICATE = "profile_path_duplicate"
_ORT_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:_\d+)?")

_ProfileFingerprint = tuple[int, int, str | None]
_Relocation = tuple[Path | None, str | None]


@dataclass(frozen=True, slots=True)
class OcrExecutionEvidenceFailure:
    """Sanitized failure collected while closing one ORT profile session."""

    code: str
    session_index: int | None = None


@dataclass(frozen=True, slots=True)
class OwnedProfiles:
    """The owned profile files of one close and the failures met gathering them.

    ``paths`` is every file to delete. ``readable`` holds the profiles whose
    contents count as evidence, each with the session that returned it; a
    copied-from source path is deleted but never counted twice. Callers append
    their own failures to ``failures`` before removal.
    """

    paths: tuple[Path, ...]
    readable: tuple[tuple[Path, int | None], ...]
    failures: list[OcrExecutionEvidenceFailure]


@dataclass(slots=True)
class _Relocations:
    """Timestamped source paths already moved while ending one set of sessions."""

    relocated_sources: set[str] = field(default_factory=set)
    source_fingerprints: dict[str, _ProfileFingerprint] = field(default_factory=dict)

    def missing_source(self, profile_path: Path, source_key: str) -> _Relocation:
        # A prior session may have returned this same timestamped path and
        # already moved it. A missing second file is therefore a duplicate
        # result, not an empty successful profile.
        if source_key in self.relocated_sources:
            return None, _DUPLICATE
        return profile_path, _RELOCATE_FAILED


class OcrOwnedProfileFiles:
    """End, relocate, discover, delete and prove absent the profiles under one prefix.

    A file is owned when its name starts with the prefix name and an
    underscore and it lies in the prefix's directory. Source paths that could
    only be copied stay recorded until a removal succeeds without failures, so
    a retried close deletes them as well.
    """

    def __init__(self, profile_file_prefix: Path) -> None:
        self._prefix = profile_file_prefix
        self._copied_sources: set[Path] = set()

    def gather(self, sessions: tuple[Any, ...]) -> OwnedProfiles:
        """End every session's profile and collect every owned file, with failures."""

        session_paths, failures = self._end_profiles(sessions)
        profile_paths, path_failures, session_by_key = self._unique_profile_paths(session_paths)
        failures.extend(path_failures)
        copied_keys = self._append_copied_sources(profile_paths)
        discovered_paths, discovery_failures = self._discover_owned_profiles()
        failures.extend(discovery_failures)
        known_keys = {key for key in map(self._key, profile_paths) if key is not None}
        for profile_path in discovered_paths:
            key = self._key(profile_path)
            if key is not None and key not in known_keys:
                profile_paths.append(profile_path)
                known_keys.add(key)
        readable: list[tuple[Path, int | None]] = []
        for profile_path in profile_paths:
            key = self._key(profile_path)
            if key in copied_keys:
                continue
            readable.append((profile_path, session_by_key.get(key) if key is not None else None))
        return OwnedProfiles(tuple(profile_paths), tuple(readable), failures)

    def remove(self, owned: OwnedProfiles) -> bool:
        """Delete every owned file and prove the prefix is clear; return whether it is.

        Deletion and absence failures are appended to ``owned.failures``. The
        recorded copied-from sources are forgotten only when the whole close,
        including the caller's reading, met no failure.
        """

        self._delete_profiles(owned.paths, owned.failures)
        cleanup_verified = self._prove_profiles_absent(owned.failures)
        if not owned.failures:
            self._copied_sources.clear()
        return cleanup_verified

    def _end_profiles(
        self,
        sessions: tuple[Any, ...],
    ) -> tuple[list[tuple[int, Path | None]], list[OcrExecutionEvidenceFailure]]:
        """Call ``end_profiling`` for every session, even after one raises."""

        paths: list[tuple[int, Path | None]] = []
        failures: list[OcrExecutionEvidenceFailure] = []
        relocations = _Relocations()
        for session_index, session in enumerate(sessions):
            profile_path, failure = self._end_profile(session, session_index, relocations)
            if failure is not None:
                failures.append(OcrExecutionEvidenceFailure(failure, session_index))
            paths.append((session_index, profile_path))
        return paths, failures

    def _end_profile(
        self, session: Any, session_index: int, relocations: _Relocations
    ) -> _Relocation:
        try:
            end_profiling = getattr(session, "end_profiling", None)
        except Exception:
            return None, "profile_end_unavailable"
        if not callable(end_profiling):
            return None, "profile_end_unavailable"
        try:
            profile_path_value = end_profiling()
        except Exception:
            return None, "profile_end_failed"
        if not isinstance(profile_path_value, str) or not profile_path_value:
            return None, "profile_path_invalid"
        profile_path = Path(profile_path_value)
        if not self._owns(profile_path):
            return None, "profile_path_foreign"
        source_key = self._key(profile_path)
        if source_key is None or not self._is_ort_timestamp_profile(profile_path):
            return profile_path, None
        return self._relocate_ort_profile(profile_path, session_index, source_key, relocations)

    def _is_ort_timestamp_profile(self, profile_path: Path) -> bool:
        """Recognize ORT's second-resolution profile filename, not arbitrary paths.

        ORT appends a second-resolution timestamp to the profile prefix, so
        sessions sharing one prefix can return the same path.  The default
        factory gives each OCR model its own prefix; a session left on the
        shared prefix is still handled here.  Restricting this normalization to ORT's known
        filename shape preserves the generic duplicate-path fail-closed rule.
        """

        prefix = self._prefix.name + "_"
        if not profile_path.name.casefold().startswith(prefix.casefold()):
            return False
        suffix = profile_path.name[len(prefix) :]
        if not suffix.casefold().endswith(".json"):
            return False
        return _ORT_TIMESTAMP.fullmatch(suffix[:-5]) is not None

    def _relocate_ort_profile(
        self,
        profile_path: Path,
        session_index: int,
        source_key: str,
        relocations: _Relocations,
    ) -> _Relocation:
        """Give each timestamped ORT profile a unique owned path before the next session ends."""

        refusal = _unready_or_duplicate(profile_path, source_key, relocations)
        if refusal is not None:
            return refusal
        destination = self._prefix.parent / f"{self._prefix.name}_session-{session_index + 1}.json"
        if not _path_is_free(destination):
            return profile_path, _RELOCATE_FAILED
        renamed = _rename_before_deadline(profile_path, destination)
        if renamed is None:
            return relocations.missing_source(profile_path, source_key)
        if renamed:
            relocations.relocated_sources.add(source_key)
            return destination, None
        return self._copy_open_profile(profile_path, destination, source_key, relocations)

    def _copy_open_profile(
        self,
        profile_path: Path,
        destination: Path,
        source_key: str,
        relocations: _Relocations,
    ) -> _Relocation:
        # Windows may keep ORT's profile handle open after it returns the
        # path.  A same-volume copy preserves the first session's bytes while
        # the original path remains an alias to delete after all sessions end.
        if not _path_is_free(destination):
            return profile_path, _RELOCATE_FAILED
        try:
            shutil.copyfile(profile_path, destination)
        except (OSError, RuntimeError, ValueError):
            return profile_path, _RELOCATE_FAILED
        fingerprint = _profile_fingerprint(destination)
        if fingerprint is None:
            return profile_path, _RELOCATE_FAILED
        self._copied_sources.add(profile_path)
        relocations.source_fingerprints[source_key] = fingerprint
        relocations.relocated_sources.add(source_key)
        return destination, None

    def _append_copied_sources(self, profile_paths: list[Path]) -> set[str]:
        """Include copied source paths for deletion without counting them twice."""

        copied_keys: set[str] = set()
        known_keys = {key for key in map(self._key, profile_paths) if key is not None}
        for source in self._copied_sources:
            if not self._owns(source):
                continue
            key = self._key(source)
            if key is None:
                continue
            copied_keys.add(key)
            if key not in known_keys:
                profile_paths.append(source)
                known_keys.add(key)
        return copied_keys

    def _unique_profile_paths(
        self,
        session_paths: list[tuple[int, Path | None]],
    ) -> tuple[list[Path], list[OcrExecutionEvidenceFailure], dict[str, int]]:
        profile_paths: list[Path] = []
        failures: list[OcrExecutionEvidenceFailure] = []
        session_by_key: dict[str, int] = {}
        for session_index, profile_path in session_paths:
            if profile_path is None:
                continue
            key = self._key(profile_path)
            if key is None:
                failures.append(
                    OcrExecutionEvidenceFailure("profile_path_unresolvable", session_index)
                )
                continue
            if key in session_by_key:
                failures.append(OcrExecutionEvidenceFailure(_DUPLICATE, session_index))
                continue
            session_by_key[key] = session_index
            profile_paths.append(profile_path)
        return profile_paths, failures, session_by_key

    def _discover_owned_profiles(
        self,
    ) -> tuple[list[Path], list[OcrExecutionEvidenceFailure]]:
        """Find profiles left behind by a session whose end call failed."""

        try:
            candidates = tuple(self._prefix.parent.iterdir())
        except FileNotFoundError:
            return [], []
        except Exception:
            return [], [OcrExecutionEvidenceFailure("profile_discovery_failed")]
        return [path for path in candidates if self._owns(path)], []

    def _delete_profiles(
        self,
        profile_paths: Iterable[Path],
        failures: list[OcrExecutionEvidenceFailure],
    ) -> None:
        """Attempt deletion for every path; an earlier deletion error is not terminal."""

        for profile_path in profile_paths:
            try:
                profile_path.unlink()
            except FileNotFoundError:
                pass
            except Exception:
                failures.append(OcrExecutionEvidenceFailure("profile_delete_failed"))

    def _prove_profiles_absent(
        self,
        failures: list[OcrExecutionEvidenceFailure],
    ) -> bool:
        """Prove every owned profile prefix is absent; unknown stat is failure."""

        try:
            candidates = tuple(self._prefix.parent.iterdir())
        except FileNotFoundError:
            return True
        except Exception:
            failures.append(OcrExecutionEvidenceFailure("profile_presence_unknown"))
            return False
        residue = False
        for path in candidates:
            if not self._owns(path):
                continue
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except Exception:
                failures.append(OcrExecutionEvidenceFailure("profile_presence_unknown"))
                residue = True
            else:
                failures.append(OcrExecutionEvidenceFailure("profile_residue"))
                residue = True
        return not residue

    def _key(self, profile_path: Path) -> str | None:
        try:
            return str(profile_path.resolve(strict=False)).casefold()
        except (OSError, RuntimeError, ValueError):
            return None

    def _owns(self, profile_path: Path) -> bool:
        try:
            return (
                profile_path.name.casefold().startswith((self._prefix.name + "_").casefold())
                and profile_path.parent.resolve() == self._prefix.parent.resolve()
            )
        except (OSError, RuntimeError, ValueError):
            return False


def _unready_or_duplicate(
    profile_path: Path, source_key: str, relocations: _Relocations
) -> _Relocation | None:
    """Refuse a profile ORT has not published, or the same file a prior session moved."""

    profile_state = _wait_for_profile(profile_path)
    if profile_state is False:
        return relocations.missing_source(profile_path, source_key)
    if profile_state is None:
        return profile_path, _RELOCATE_FAILED
    current_fingerprint = _profile_fingerprint(profile_path)
    previous_fingerprint = relocations.source_fingerprints.get(source_key)
    if previous_fingerprint is not None and (
        current_fingerprint is None or current_fingerprint == previous_fingerprint
    ):
        return None, _DUPLICATE
    return None


def _path_is_free(destination: Path) -> bool:
    try:
        destination.lstat()
    except FileNotFoundError:
        return True
    except (OSError, RuntimeError, ValueError):
        return False
    return False


def _rename_before_deadline(profile_path: Path, destination: Path) -> bool | None:
    """Rename within one second; None when the source vanished, False when it stayed locked."""

    deadline = time.monotonic() + 1.0
    while True:
        try:
            profile_path.rename(destination)
            return True
        except FileNotFoundError:
            return None
        except (OSError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)


def _profile_fingerprint(profile_path: Path) -> _ProfileFingerprint | None:
    try:
        profile_stat = profile_path.stat()
    except (OSError, RuntimeError, ValueError):
        return None
    digest: str | None
    try:
        digest = hashlib.sha256(profile_path.read_bytes()).hexdigest()
    except (OSError, RuntimeError, ValueError):
        digest = None
    return profile_stat.st_size, profile_stat.st_mtime_ns, digest


def _wait_for_profile(profile_path: Path) -> bool | None:
    """Allow ORT's end-profiling writer to publish its returned path."""

    deadline = time.monotonic() + 1.0
    while True:
        try:
            profile_path.lstat()
            return True
        except FileNotFoundError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        except (OSError, RuntimeError, ValueError):
            return None


__all__ = [
    "OcrExecutionEvidenceFailure",
    "OcrOwnedProfileFiles",
    "OwnedProfiles",
]
