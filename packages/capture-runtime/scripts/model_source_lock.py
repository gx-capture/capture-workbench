"""Fail-closed validation for the current direct-model source lock."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

LOCK_VERSION = "2"
TEXT_RECOGNITION_SOURCE_COMMIT = "8bb52b551fc6dd766ef29b5fa2d7dbe472707afe"
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
# Release CI invokes this script with --no-project before installing the runtime.
# Read the repository's declared owner without importing the runtime package.
RELEASE_VERSION = json.loads(
    (REPOSITORY_ROOT / "release" / "version.json").read_text(encoding="utf-8")
)["releaseVersion"]
FIRST_PARTY_REPOSITORY_ROOT = "packages/capture-runtime/model-sources/text-recognition"
FIRST_PARTY_ROOT = (
    "https://raw.githubusercontent.com/gx-capture/capture-workbench/"
    f"{TEXT_RECOGNITION_SOURCE_COMMIT}/{FIRST_PARTY_REPOSITORY_ROOT}"
)
TEXT_RECOGNITION_PROVENANCE = "provenance/text-recognition.json"
MAX_ENTRIES = 4096
# Admit pinned TEA primary (~4 GB), mini and aligner while bounding all downloads.
MAX_SINGLE_FILE_BYTES = 4 * 1024**3
MAX_TOTAL_BYTES = 8 * 1024**3
MAX_SOURCE_LOCK_TOTAL_BYTES = 10 * 1024**3
REQUIREMENT_IDS = ("text-recognition", "speech-recognition")
# Units a host may leave uninstalled. A lock lists them after the required
# ones, in this order, or leaves them out.
OPTIONAL_REQUIREMENT_IDS = ("speaker-diarization", "vertical-japanese-reader")
CORE_ONLY_RELEASE_MODE = "core-only"
MODEL_ENABLED_RELEASE_MODE = "model-enabled"
PENDING_SPEECH_FREEZE_BLOCKER = (
    "Freeze private speech model/device pair and normalized output digest "
    "from two identical production runs."
)
# The lock is published: an approval names the role that approved it, never a
# person's machine account.
APPROVER_ROLE = "release-owner"
HEX = frozenset("0123456789abcdef")
WINDOWS_FORBIDDEN_PATH_CHARACTERS = frozenset('<>:"|?*')
WINDOWS_RESERVED_DEVICE_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
OCR_FIXTURE_SHA256 = "7d61f4835837c4c387a0d46c4f21f7442fe22aab3f14f330b86f6857f5f3bc82"
OCR_FIXTURE_BYTES = 2157
OCR_PDF_SHA256 = "5eec85d2b2e98e06577cb5310d1b3037ca26f03d06d85a292ae78b68d4c57f30"
OCR_PDF_BYTES = 2421
PRIVATE_SPEECH_FIXTURE_BYTES = 39_199_307
PRIVATE_SPEECH_FIXTURE_SHA256 = "9801672552693524aa6e325e0afe4f3cec7920f4625de4bd8c5a35a40be3b7f7"


class ModelSourceLockError(ValueError):
    """Raised when direct model delivery metadata is incomplete or unsafe."""


def canonical_json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _exact(value: object, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        found = sorted(value) if isinstance(value, dict) else type(value).__name__
        raise ModelSourceLockError(f"{label} fields must be {sorted(keys)}; found {found}")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelSourceLockError(f"{label} must be a non-empty string")
    return value


def _sha256(value: object, label: str, *, allow_pending: bool = False) -> str | None:
    if allow_pending and value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in HEX for character in value)
    ):
        raise ModelSourceLockError(f"{label} must be 64 lowercase hexadecimal characters")
    return value


def _safe_path(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ModelSourceLockError(f"{label} must be a POSIX relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ModelSourceLockError(f"{label} must not escape its requirement root")
    for part in path.parts:
        if (
            part.endswith((".", " "))
            or any(
                character in WINDOWS_FORBIDDEN_PATH_CHARACTERS
                or unicodedata.category(character) == "Cc"
                for character in part
            )
            or part.split(".", 1)[0].rstrip(" .").upper() in WINDOWS_RESERVED_DEVICE_BASENAMES
        ):
            raise ModelSourceLockError(f"{label} contains a Windows-unsafe path component")
    return path.as_posix()


def _https_url(value: object, label: str) -> tuple[str, str]:
    url = _text(value, label)
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ModelSourceLockError(
            f"{label} must be absolute HTTPS without credentials, query, or fragment"
        )
    return url, parsed.hostname.lower()


def _first_party_url(value: object, relative: str, label: str) -> str:
    url, host = _https_url(value, label)
    expected = f"{FIRST_PARTY_ROOT}/{relative}"
    if host != "raw.githubusercontent.com" or url != expected:
        raise ModelSourceLockError(f"{label} must bind the exact Text recognition raw URL")
    return url


def _is_first_party_repository_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.hostname is not None
        and parsed.hostname.lower() == "raw.githubusercontent.com"
        and parsed.path.startswith("/gx-capture/capture-workbench/")
    )


def _read_first_party_git_blob(
    revision: str, relative: str, label: str, repository_root: Path
) -> bytes:
    blob_path = f"{FIRST_PARTY_REPOSITORY_ROOT}/{relative}"
    try:
        result = subprocess.run(
            ["git", "-C", str(repository_root), "cat-file", "blob", f"{revision}:{blob_path}"],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ModelSourceLockError(
            f"{label} first-party Git blob is unavailable for {revision}:{relative}"
        ) from error
    return result.stdout


def _first_party_git_blob(
    *,
    revision: str,
    relative: str,
    expected_bytes: int,
    expected_sha256: str,
    label: str,
    repository_root: Path = REPOSITORY_ROOT,
) -> None:
    """Check lock metadata against the immutable first-party Git blob."""

    actual = _read_first_party_git_blob(revision, relative, label, repository_root)
    actual_sha256 = hashlib.sha256(actual).hexdigest()
    if len(actual) != expected_bytes or actual_sha256 != expected_sha256:
        raise ModelSourceLockError(
            f"{label} first-party Git blob does not match lock bytes/SHA for {revision}:{relative}"
        )


def _redirect_hosts(value: object, initial_host: str, label: str) -> list[str]:
    if (
        not isinstance(value, list)
        or value != sorted(set(value))
        or any(
            not isinstance(host, str)
            or not host
            or host != host.lower()
            or "@" in host
            or "/" in host
            for host in value
        )
        or initial_host in value
    ):
        raise ModelSourceLockError(f"{label} must be sorted unique extra hosts")
    return value


def _derivation(value: object, label: str, *, known_paths: set[str]) -> None:
    payload = _exact(
        value,
        {"algorithm", "generator", "inputs", "sourceCommit", "toolVersions"},
        label,
    )
    _text(payload["algorithm"], f"{label}.algorithm")
    _text(payload["generator"], f"{label}.generator")
    if payload["sourceCommit"] != TEXT_RECOGNITION_SOURCE_COMMIT:
        raise ModelSourceLockError(
            f"{label}.sourceCommit must equal the text recognition source commit"
        )
    inputs = payload["inputs"]
    if not isinstance(inputs, list) or not inputs:
        raise ModelSourceLockError(f"{label}.inputs must be non-empty")
    for index, item in enumerate(inputs):
        path = _safe_path(item, f"{label}.inputs[{index}]")
        if path not in known_paths:
            raise ModelSourceLockError(f"{label} input is not locked: {path}")
    if inputs != sorted(set(inputs)):
        raise ModelSourceLockError(f"{label}.inputs must be sorted and unique")
    versions = payload["toolVersions"]
    if (
        not isinstance(versions, dict)
        or not versions
        or any(
            not isinstance(key, str) or not key or not isinstance(item, str) or not item
            for key, item in versions.items()
        )
    ):
        raise ModelSourceLockError(f"{label}.toolVersions must pin exact versions")


def _validate_file(
    raw_file: object,
    *,
    requirement_id: str,
    index: int,
    known_paths: set[str],
) -> dict[str, Any]:
    item = _exact(
        raw_file,
        {
            "bytes",
            "derivation",
            "kind",
            "licensePath",
            "noticePath",
            "owner",
            "path",
            "redirectHosts",
            "revision",
            "sha256",
            "spdx",
            "url",
        },
        f"{requirement_id}.files[{index}]",
    )
    path = _safe_path(item["path"], f"{requirement_id}.files[{index}].path")
    kind = item["kind"]
    if kind not in {"derived", "license", "notice", "provenance", "source"}:
        raise ModelSourceLockError(f"{requirement_id}.{path}.kind is invalid")
    size = item["bytes"]
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        raise ModelSourceLockError(f"{requirement_id}.{path}.bytes must be positive")
    if size > MAX_SINGLE_FILE_BYTES:
        raise ModelSourceLockError(f"{requirement_id}.{path} exceeds 4 GiB single-file limit")
    _sha256(item["sha256"], f"{requirement_id}.{path}.sha256")
    _text(item["owner"], f"{requirement_id}.{path}.owner")
    _text(item["spdx"], f"{requirement_id}.{path}.spdx")
    revision = _text(item["revision"], f"{requirement_id}.{path}.revision")
    if len(revision) != 40 or any(character not in HEX for character in revision):
        raise ModelSourceLockError(f"{requirement_id}.{path}.revision must be a full lowercase SHA")
    url, initial_host = _https_url(item["url"], f"{requirement_id}.{path}.url")
    if revision not in url:
        raise ModelSourceLockError(f"{requirement_id}.{path}.url must contain its revision")
    _redirect_hosts(item["redirectHosts"], initial_host, f"{requirement_id}.{path}.redirectHosts")
    if kind == "derived":
        _derivation(
            item["derivation"], f"{requirement_id}.{path}.derivation", known_paths=known_paths
        )
    elif item["derivation"] is not None:
        raise ModelSourceLockError("only derived entries may define derivation metadata")
    if kind in {"license", "notice"}:
        if item["licensePath"] is not None or item["noticePath"] is not None:
            raise ModelSourceLockError("license/NOTICE entries cannot reference themselves")
    else:
        _safe_path(item["licensePath"], f"{requirement_id}.{path}.licensePath")
        _safe_path(item["noticePath"], f"{requirement_id}.{path}.noticePath")
    return item


def _validate_requirement(
    raw_requirement: object, index: int, *, other_unit_paths: frozenset[str] = frozenset()
) -> dict[str, Any]:
    requirement = _exact(
        raw_requirement,
        {"artifactVersion", "entryPoint", "files", "requirementId"},
        f"requirement[{index}]",
    )
    requirement_id = _text(requirement["requirementId"], f"requirement[{index}].requirementId")
    if requirement["artifactVersion"] != RELEASE_VERSION:
        raise ModelSourceLockError(f"{requirement_id} artifactVersion is unsynchronized")
    if requirement["entryPoint"] != "model":
        raise ModelSourceLockError(f"{requirement_id} entryPoint must remain model")
    files = requirement["files"]
    if not isinstance(files, list) or not files or len(files) > MAX_ENTRIES:
        raise ModelSourceLockError(f"{requirement_id} files are missing or excessive")
    previous = ""
    folded: set[str] = set()
    total = 0
    licenses: set[str] = set()
    notices: set[str] = set()
    # A derived file may be built from files that another unit delivers: the OCR
    # profile declares the vertical reader, whose models are an optional unit.
    known_paths = {
        _safe_path(item["path"], f"{requirement_id}.files.path")
        for item in files
        if isinstance(item, dict) and "path" in item
    } | other_unit_paths
    validated: list[dict[str, Any]] = []
    for file_index, raw_file in enumerate(files):
        item = _validate_file(
            raw_file,
            requirement_id=requirement_id,
            index=file_index,
            known_paths=known_paths,
        )
        path = _safe_path(item["path"], f"{requirement_id}.files[{file_index}].path")
        if path <= previous or path.casefold() in folded:
            raise ModelSourceLockError(f"{requirement_id} file paths must be sorted and unique")
        previous = path
        folded.add(path.casefold())
        if item["kind"] == "license":
            licenses.add(path)
        elif item["kind"] == "notice":
            notices.add(path)
        total += item["bytes"]
        if total > MAX_TOTAL_BYTES:
            raise ModelSourceLockError(f"{requirement_id} exceeds aggregate 8 GiB model limit")
        validated.append(item)
    if not licenses or not notices:
        raise ModelSourceLockError(f"{requirement_id} must pin license and NOTICE files")
    for item in validated:
        if item["kind"] not in {"license", "notice"} and (
            item["licensePath"] not in licenses or item["noticePath"] not in notices
        ):
            raise ModelSourceLockError(
                f"{requirement_id} entries must reference license and NOTICE"
            )
    if requirement_id == "text-recognition":
        pipeline = next((item for item in validated if item["path"] == "model/pipeline.json"), None)
        if pipeline is None or pipeline["kind"] != "derived":
            raise ModelSourceLockError("OCR requirement needs derived model/pipeline.json")
    for item in validated:
        path = item["path"]
        if _is_first_party_repository_url(item["url"]):
            _first_party_url(item["url"], path, f"{requirement_id}.{path}.url")
            _first_party_git_blob(
                revision=item["revision"],
                relative=path,
                expected_bytes=item["bytes"],
                expected_sha256=item["sha256"],
                label=f"{requirement_id}.{path}",
            )
    return requirement


def _validate_ocr_fixture(value: object) -> dict[str, Any]:
    fixture = _exact(
        value,
        {
            "bytes",
            "expectedDevice",
            "expectedEngine",
            "expectedModel",
            "expectedText",
            "id",
            "kind",
            "licenseBytes",
            "licensePath",
            "licenseSha256",
            "licenseUrl",
            "mediaType",
            "noticeBytes",
            "noticePath",
            "noticeSha256",
            "noticeUrl",
            "owner",
            "pdfBytes",
            "pdfSha256",
            "pdfUrl",
            "redistributable",
            "revision",
            "sha256",
            "spdx",
            "url",
        },
        "ocr fixture",
    )
    if fixture["kind"] != "ocr" or fixture["id"] != "ocr-reference":
        raise ModelSourceLockError("OCR fixture identity is invalid")
    if (
        fixture["bytes"] != OCR_FIXTURE_BYTES
        or fixture["sha256"] != OCR_FIXTURE_SHA256
        or fixture["mediaType"] != "image/png"
        or fixture["expectedEngine"] != "text-recognition"
        or fixture["expectedModel"] != "pp-ocrv6-medium"
        or fixture["expectedDevice"] != "directml"
        or fixture["expectedText"] != "CAPTURE OCR FIXTURE"
        or fixture["pdfBytes"] != OCR_PDF_BYTES
        or fixture["pdfSha256"] != OCR_PDF_SHA256
        or fixture["redistributable"] is not True
    ):
        raise ModelSourceLockError(
            "OCR fixture bytes/text/provenance are not the text recognition fixture"
        )
    revision = fixture["revision"]
    if revision != TEXT_RECOGNITION_SOURCE_COMMIT:
        raise ModelSourceLockError("OCR fixture must bind the text recognition source commit")
    for key in ("sha256", "licenseSha256", "noticeSha256", "pdfSha256"):
        _sha256(fixture[key], f"ocr fixture {key}")
    # The NOTICE's byte count is not fixed here; the text recognition blob check
    # below binds its bytes and SHA.
    if fixture["licenseBytes"] != 1087:
        raise ModelSourceLockError("OCR fixture license bytes drifted")
    _first_party_url(fixture["url"], "fixtures/ocr-reference.png", "OCR fixture url")
    _first_party_git_blob(
        revision=revision,
        relative="fixtures/ocr-reference.png",
        expected_bytes=fixture["bytes"],
        expected_sha256=fixture["sha256"],
        label="OCR fixture",
    )
    _first_party_url(fixture["pdfUrl"], "fixtures/ocr-scanned.pdf", "OCR fixture pdfUrl")
    _first_party_git_blob(
        revision=revision,
        relative="fixtures/ocr-scanned.pdf",
        expected_bytes=fixture["pdfBytes"],
        expected_sha256=fixture["pdfSha256"],
        label="OCR fixture PDF",
    )
    _first_party_url(fixture["licenseUrl"], "licenses/LICENSE.txt", "OCR fixture licenseUrl")
    _first_party_git_blob(
        revision=revision,
        relative="licenses/LICENSE.txt",
        expected_bytes=fixture["licenseBytes"],
        expected_sha256=fixture["licenseSha256"],
        label="OCR fixture license",
    )
    _first_party_url(fixture["noticeUrl"], "licenses/NOTICE.txt", "OCR fixture noticeUrl")
    _first_party_git_blob(
        revision=revision,
        relative="licenses/NOTICE.txt",
        expected_bytes=fixture["noticeBytes"],
        expected_sha256=fixture["noticeSha256"],
        label="OCR fixture NOTICE",
    )
    if (
        fixture["licensePath"] != "licenses/LICENSE.txt"
        or fixture["noticePath"] != "licenses/NOTICE.txt"
    ):
        raise ModelSourceLockError("OCR fixture license/NOTICE paths are invalid")
    return fixture


def _validate_private_speech_fixture(value: object, *, require_approved: bool) -> dict[str, Any]:
    fixture = _exact(
        value,
        {
            "bytes",
            "expectedDevice",
            "expectedEngine",
            "expectedModel",
            "expectedNormalizedOutputSha256",
            "expectedSegmentCount",
            "id",
            "kind",
            "mediaType",
            "monotonicSegments",
            "preferGpu",
            "sha256",
        },
        "private speech fixture",
    )
    if (
        fixture["kind"] != "speech-recognition"
        or fixture["id"] != "speech-recognition-private-reference"
    ):
        raise ModelSourceLockError("private speech fixture identity is invalid")
    if (
        fixture["bytes"] != PRIVATE_SPEECH_FIXTURE_BYTES
        or fixture["sha256"] != PRIVATE_SPEECH_FIXTURE_SHA256
        or fixture["mediaType"] != "audio/mp4"
        or fixture["expectedEngine"] != "speech-recognition"
        or fixture["monotonicSegments"] is not True
    ):
        raise ModelSourceLockError("private speech fixture bytes/provenance are invalid")
    if not isinstance(fixture["preferGpu"], bool):
        raise ModelSourceLockError("private speech GPU preference is invalid")
    expected_model = fixture["expectedModel"]
    expected_device = fixture["expectedDevice"]
    if expected_model is None or expected_device is None:
        if require_approved:
            raise ModelSourceLockError("private speech model/device pair is pending two-run freeze")
        if expected_model is not None or expected_device is not None:
            raise ModelSourceLockError("private speech model/device pair must be frozen together")
    elif (expected_model, expected_device) not in {
        # Shipping runs tea-asr-1.1 on CUDA when a GPU is present, and the same
        # checkpoint on CPU when it is not (2026-11-04).
        ("tea-asr-1.1", "cuda"),
        ("tea-asr-1.1", "cpu"),
        ("tea-asr-1.1-mini", "cpu"),
    }:
        raise ModelSourceLockError("private speech model/device pair is unsupported")
    count = _exact(fixture["expectedSegmentCount"], {"maximum", "minimum"}, "speech segment count")
    if count["minimum"] != 1 or count["maximum"] != 10_000:
        raise ModelSourceLockError("private speech segment count bounds are invalid")
    digest = _sha256(
        fixture["expectedNormalizedOutputSha256"],
        "private speech expectedNormalizedOutputSha256",
        allow_pending=True,
    )
    if require_approved and digest is None:
        raise ModelSourceLockError("private speech output digest is pending two-run freeze")
    return fixture


def validate_source_lock(
    payload: object,
    *,
    require_approved: bool = True,
) -> dict[str, Any]:
    lock = _exact(
        payload,
        {"approval", "fixtures", "lockVersion", "releaseVersion", "requirements"},
        "model source lock",
    )
    if lock["lockVersion"] != LOCK_VERSION or lock["releaseVersion"] != RELEASE_VERSION:
        raise ModelSourceLockError("model source lock version is unsupported or unsynchronized")
    approval = _exact(
        lock["approval"],
        {"approvedAt", "approvedBy", "blockers", "status"},
        "model source lock approval",
    )
    blockers = approval["blockers"]
    if not isinstance(blockers, list) or any(
        not isinstance(item, str) or not item.strip() for item in blockers
    ):
        raise ModelSourceLockError("model source lock blockers must be non-empty strings")
    if approval["status"] == "approved":
        _text(approval["approvedAt"], "approval.approvedAt")
        if approval["approvedBy"] != APPROVER_ROLE:
            raise ModelSourceLockError(f"approval.approvedBy must be the role {APPROVER_ROLE!r}")
        if blockers:
            raise ModelSourceLockError("approved source lock cannot retain blockers")
    elif approval["status"] == "blocked":
        if approval["approvedAt"] is not None or approval["approvedBy"] is not None or not blockers:
            raise ModelSourceLockError("blocked source lock must identify unresolved blockers")
    else:
        raise ModelSourceLockError("model source lock approval status is invalid")

    requirements = lock["requirements"]
    if not isinstance(requirements, list):
        raise ModelSourceLockError("model source lock requirements must be a list")
    core_only = not requirements
    if core_only:
        if lock["fixtures"]:
            raise ModelSourceLockError("core-only source lock cannot contain fixtures")
        return lock
    if approval["status"] == "blocked" and approval["blockers"] != [PENDING_SPEECH_FREEZE_BLOCKER]:
        raise ModelSourceLockError(
            "blocked model source lock must contain only the private speech two-run freeze blocker"
        )
    requirement_ids = tuple(
        item.get("requirementId") for item in requirements if isinstance(item, dict)
    )
    optional_ids = requirement_ids[len(REQUIREMENT_IDS) :]
    if requirement_ids[: len(REQUIREMENT_IDS)] != REQUIREMENT_IDS or optional_ids != tuple(
        item for item in OPTIONAL_REQUIREMENT_IDS if item in optional_ids
    ):
        raise ModelSourceLockError(
            "requirements must be ordered text-recognition then speech-recognition, "
            "then any optional units in their fixed order"
        )
    validated_requirements: list[dict[str, Any]] = []
    total_locked_bytes = 0
    for index, requirement in enumerate(requirements):
        validated = _validate_requirement(
            requirement,
            index,
            other_unit_paths=frozenset(
                item["path"]
                for other in requirements
                if other is not requirement and isinstance(other, dict)
                for item in other.get("files", [])
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            ),
        )
        validated_requirements.append(validated)
        total_locked_bytes += sum(item["bytes"] for item in validated["files"])
    if total_locked_bytes > MAX_SOURCE_LOCK_TOTAL_BYTES:
        raise ModelSourceLockError("model source lock exceeds aggregate 10 GiB model limit")
    fixtures = lock["fixtures"]
    if not isinstance(fixtures, list) or len(fixtures) != 2:
        raise ModelSourceLockError(
            "model-enabled source lock needs OCR and private speech fixtures"
        )
    if [item.get("kind") for item in fixtures if isinstance(item, dict)] != [
        "ocr",
        "speech-recognition",
    ]:
        raise ModelSourceLockError("fixtures must be ordered OCR then private speech")
    _validate_ocr_fixture(fixtures[0])
    _validate_private_speech_fixture(fixtures[1], require_approved=require_approved)
    if require_approved and approval["status"] != "approved":
        raise ModelSourceLockError("model source lock is blocked: " + "; ".join(blockers))
    return lock


def load_source_lock(path: Path, *, require_approved: bool = True) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ModelSourceLockError(f"model source lock is unreadable: {path}") from error
    lock = validate_source_lock(payload, require_approved=require_approved)
    if raw != canonical_json_bytes(lock):
        raise ModelSourceLockError("model source lock must be canonical sorted-key UTF-8 JSON")
    return lock


def source_lock_sha256(lock: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(lock)).hexdigest()


def release_mode(lock: dict[str, Any]) -> str:
    return CORE_ONLY_RELEASE_MODE if not lock["requirements"] else MODEL_ENABLED_RELEASE_MODE


def model_delivery(lock: dict[str, Any], requirement_id: str) -> dict[str, Any]:
    requirement = next(
        item for item in lock["requirements"] if item["requirementId"] == requirement_id
    )
    manifest = {
        "artifactVersion": requirement["artifactVersion"],
        "entryPoint": requirement["entryPoint"],
        "files": requirement["files"],
        "manifestVersion": "1",
    }
    return {
        "artifactVersion": requirement["artifactVersion"],
        "entryCount": len(requirement["files"]),
        "entryPoint": requirement["entryPoint"],
        "extractedBytes": sum(item["bytes"] for item in requirement["files"]),
        "files": requirement["files"],
        "manifestSha256": hashlib.sha256(canonical_json_bytes(manifest)).hexdigest(),
        "sourceLockSha256": source_lock_sha256(lock),
    }


# CPU speech publishes the mini checkpoint, its architecture directory, and the
# aligner. These names are the files that content cannot ship without. The
# speech worker is not imported here: catalog generation must not load it.
_CPU_SPEECH_MODEL_ROOTS = (
    "model/aligner",
    "model/fallback",
    "model/fallback-architecture",
)
_CPU_SPEECH_FORBIDDEN_ROOTS = (
    "model/primary",
    "model/primary-architecture",
)
_CPU_SPEECH_EXPECTED_PATHS = frozenset(
    {
        "model/aligner/chat_template.jinja",
        "model/aligner/config.json",
        "model/aligner/model.safetensors",
        "model/aligner/processor_config.json",
        "model/aligner/tokenizer.json",
        "model/aligner/tokenizer_config.json",
        "model/fallback-architecture/chat_template.jinja",
        "model/fallback-architecture/config.json",
        "model/fallback-architecture/processor_config.json",
        "model/fallback-architecture/tokenizer.json",
        "model/fallback-architecture/tokenizer_config.json",
        "model/fallback/added_tokens.json",
        "model/fallback/generation_config.json",
        "model/fallback/model.safetensors",
        "model/fallback/special_tokens_map.json",
        "model/fallback/tokenizer.json",
        "model/fallback/tokenizer_config.json",
    }
)


def _path_under(path: str, root: str) -> bool:
    return path == root or path.startswith(f"{root}/")


def cpu_speech_model_delivery(lock: dict[str, Any]) -> dict[str, Any]:
    """Speech model files for the ``cpu`` content.

    The list is the locked ``speech-recognition`` paths under
    ``model/fallback``, ``model/fallback-architecture`` and ``model/aligner``,
    plus the license and notice files those entries reference. Each file keeps
    the lock entry's byte count and sha256. No new locked file is created.
    """

    try:
        full = model_delivery(lock, "speech-recognition")
    except StopIteration as error:
        raise ModelSourceLockError(
            "speech-recognition cpu model delivery requires the speech-recognition unit"
        ) from error
    files = full["files"]
    by_path = {item["path"]: item for item in files}
    selected_paths = {
        item["path"]
        for item in files
        if any(_path_under(item["path"], root) for root in _CPU_SPEECH_MODEL_ROOTS)
    }
    for path in list(selected_paths):
        item = by_path[path]
        for field in ("licensePath", "noticePath"):
            referenced = item[field]
            if referenced is None:
                continue
            if not isinstance(referenced, str) or referenced not in by_path:
                raise ModelSourceLockError(
                    "speech-recognition cpu model delivery references a path that is "
                    f"not locked: {referenced}"
                )
            selected_paths.add(referenced)
    missing = sorted(_CPU_SPEECH_EXPECTED_PATHS - selected_paths)
    if missing:
        raise ModelSourceLockError(
            "speech-recognition cpu model delivery is missing locked paths: " + ", ".join(missing)
        )
    forbidden = sorted(
        path
        for path in selected_paths
        if any(_path_under(path, root) for root in _CPU_SPEECH_FORBIDDEN_ROOTS)
    )
    if forbidden:
        raise ModelSourceLockError(
            "speech-recognition cpu model delivery must not include primary paths: "
            + ", ".join(forbidden)
        )
    selected = [item for item in files if item["path"] in selected_paths]
    manifest = {
        "artifactVersion": full["artifactVersion"],
        "entryPoint": full["entryPoint"],
        "files": selected,
        "manifestVersion": "1",
    }
    return {
        "artifactVersion": full["artifactVersion"],
        "entryCount": len(selected),
        "entryPoint": full["entryPoint"],
        "extractedBytes": sum(item["bytes"] for item in selected),
        "files": selected,
        "manifestSha256": hashlib.sha256(canonical_json_bytes(manifest)).hexdigest(),
        "sourceLockSha256": full["sourceLockSha256"],
    }


def repin_text_recognition(lock_path: Path) -> None:
    """Refresh the OCR source lock against the committed first-party snapshot."""
    lock = json.loads(lock_path.read_bytes())
    requirement = next(
        item
        for item in lock["requirements"]
        if any(file["path"] == "model/pipeline.json" for file in item["files"])
    )
    requirement["requirementId"] = "text-recognition"
    revision = TEXT_RECOGNITION_SOURCE_COMMIT

    def pin(relative: str) -> tuple[int, str, str]:
        blob = _read_first_party_git_blob(revision, relative, relative, REPOSITORY_ROOT)
        return len(blob), hashlib.sha256(blob).hexdigest(), f"{FIRST_PARTY_ROOT}/{relative}"

    for item in requirement["files"]:
        if item["kind"] == "provenance":
            item["path"] = TEXT_RECOGNITION_PROVENANCE
        elif item["path"] == "model/pipeline.json":
            item["derivation"].update(
                generator="packages/capture-runtime/scripts/generate_text_recognition_sources.py",
                sourceCommit=revision,
                toolVersions={
                    "generator": "text-recognition-source-v2",
                    "python": platform.python_version(),
                },
            )
        else:
            continue
        item["bytes"], item["sha256"], item["url"] = pin(item["path"])
        item["revision"] = revision

    fixture = next(item for item in lock["fixtures"] if item["kind"] == "ocr")
    fixture.update(
        revision=revision,
        expectedEngine="text-recognition",
        expectedModel="pp-ocrv6-medium",
        expectedDevice="directml",
    )
    fixture["bytes"], fixture["sha256"], fixture["url"] = pin("fixtures/ocr-reference.png")
    fixture["pdfBytes"], fixture["pdfSha256"], fixture["pdfUrl"] = pin("fixtures/ocr-scanned.pdf")
    fixture["licenseBytes"], fixture["licenseSha256"], fixture["licenseUrl"] = pin(
        fixture["licensePath"]
    )
    fixture["noticeBytes"], fixture["noticeSha256"], fixture["noticeUrl"] = pin(
        fixture["noticePath"]
    )
    validate_source_lock(lock, require_approved=False)
    lock_path.write_bytes(canonical_json_bytes(lock))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("classify", "repin-text-recognition", "validate"))
    parser.add_argument(
        "--lock",
        type=Path,
        default=Path(__file__).resolve().parents[1]
        / "model-sources"
        / "release-model-source-lock.json",
    )
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    if arguments.operation == "repin-text-recognition":
        if arguments.output is not None:
            parser.error("--output is supported only by classify")
        repin_text_recognition(arguments.lock)
        return
    lock = load_source_lock(arguments.lock, require_approved=arguments.operation == "validate")
    if arguments.operation == "classify":
        content = canonical_json_bytes({"releaseMode": release_mode(lock)})
        if arguments.output is None:
            print(content.decode("utf-8"), end="")
        else:
            arguments.output.parent.mkdir(parents=True, exist_ok=True)
            arguments.output.write_bytes(content)
    elif arguments.output is not None:
        raise SystemExit("--output is supported only by classify")


if __name__ == "__main__":
    main()
