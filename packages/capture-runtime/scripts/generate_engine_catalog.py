from __future__ import annotations

import argparse
import hashlib
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from model_source_lock import (
    CORE_ONLY_RELEASE_MODE,
    OPTIONAL_REQUIREMENT_IDS,
    PENDING_SPEECH_FREEZE_BLOCKER,
    load_source_lock,
    model_delivery,
    release_mode,
)

from capture_runtime.artifact_parts import JoinedParts, archive_parts
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.provisioning.infrastructure.engine_catalog import (
    EngineCatalog,
    canonical_json_bytes,
)
from capture_runtime.worker_contracts import WORKER_PROTOCOL_VERSION


def _write_catalog(output: Path, requirements: list[dict[str, object]]) -> None:
    payload = {
        "catalogVersion": "2",
        "runtimeVersion": RUNTIME_VERSION,
        "requirements": requirements,
    }
    EngineCatalog.from_dict(payload)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(canonical_json_bytes(payload))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def descriptor(
    *,
    requirement_id: str,
    role: str,
    archive: Path,
    manifest: Path,
    entry_point: str,
    release_base_url: str,
) -> dict[str, object]:
    if not manifest.is_file():
        raise FileNotFoundError(manifest)
    # A split archive is read through its parts, in order.
    parts = archive_parts(archive.parent, archive.name)
    manifest_bytes = manifest.read_bytes()
    with JoinedParts(parts) as joined, zipfile.ZipFile(joined) as source:
        inner = source.read("files-manifest.json")
        if inner != manifest_bytes:
            raise ValueError(f"{archive.name} inner files manifest does not match {manifest.name}")
        extracted_bytes = sum(info.file_size for info in source.infolist())
        names = {info.filename.rstrip("/") for info in source.infolist()}
        if entry_point not in names:
            prefix = f"{entry_point.rstrip('/')}/"
            if not any(name.startswith(prefix) for name in names):
                raise ValueError(f"{archive.name} does not contain entryPoint {entry_point}")
    whole = hashlib.sha256()
    with JoinedParts(parts) as joined:
        while chunk := joined.read(1024 * 1024):
            whole.update(chunk)
    base_url = release_base_url.rstrip("/")
    source: dict[str, object] = (
        {"url": f"{base_url}/{quote(archive.name)}"}
        if len(parts) == 1
        else {
            "parts": [
                {
                    "fileName": part.name,
                    "bytes": part.stat().st_size,
                    "sha256": sha256_file(part),
                    "url": f"{base_url}/{quote(part.name)}",
                }
                for part in parts
            ]
        }
    )
    return {
        "role": role,
        "requirementId": requirement_id,
        "artifactVersion": RUNTIME_VERSION,
        "workerProtocolVersion": WORKER_PROTOCOL_VERSION,
        "platform": "windows",
        "arch": "x86_64",
        "fileName": archive.name,
        "bytes": sum(part.stat().st_size for part in parts),
        "sha256": whole.hexdigest(),
        "extractedBytes": extracted_bytes,
        "entryPoint": entry_point,
        "filesManifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
        **source,
    }


def requirement(
    *,
    requirement_id: str,
    worker_archive: Path,
    worker_manifest: Path,
    worker_entry_point: str,
    direct_model_files: dict[str, object] | None,
    release_base_url: str,
) -> dict[str, object]:
    if direct_model_files is None:
        return {
            "requirementId": requirement_id,
            "artifacts": [],
            "modelFiles": None,
            "unavailableReason": (
                f"An approved exact {requirement_id} direct model source lock "
                "was not supplied at catalog generation time."
            ),
        }
    return {
        "requirementId": requirement_id,
        "artifacts": [
            descriptor(
                requirement_id=requirement_id,
                role="worker",
                archive=worker_archive,
                manifest=worker_manifest,
                entry_point=worker_entry_point,
                release_base_url=release_base_url,
            ),
        ],
        "modelFiles": direct_model_files,
        "unavailableReason": None,
    }


def _content(
    *,
    content_id: str,
    archive: Path,
    manifest: Path,
    entry_point: str,
    model_files: dict[str, Any],
    release_base_url: str,
) -> dict[str, object]:
    return {
        "id": content_id,
        "artifacts": [
            descriptor(
                requirement_id="speech-recognition",
                role="worker",
                archive=archive,
                manifest=manifest,
                entry_point=entry_point,
                release_base_url=release_base_url,
            )
        ],
        "modelFiles": model_files,
        "unavailableReason": None,
    }


def speech_contents(
    *,
    cuda_archive: Path,
    cuda_manifest: Path,
    cpu_archive: Path,
    cpu_manifest: Path,
    source_lock: dict[str, Any],
    release_base_url: str,
) -> dict[str, object]:
    """Speech as ``cuda`` then ``cpu``. Both workers use the runtime version.

    Both contents deliver the same model files: mini and the aligner. TEA-ASR-1.1
    is the optional high-accuracy unit, which only the ``cuda`` worker loads.
    """

    return {
        "requirementId": "speech-recognition",
        "contents": [
            _content(
                content_id="cuda",
                archive=cuda_archive,
                manifest=cuda_manifest,
                entry_point="capture-engine-speech-recognition.exe",
                model_files=model_delivery(source_lock, "speech-recognition"),
                release_base_url=release_base_url,
            ),
            _content(
                content_id="cpu",
                archive=cpu_archive,
                manifest=cpu_manifest,
                entry_point="capture-engine-speech-recognition-cpu.exe",
                model_files=model_delivery(source_lock, "speech-recognition"),
                release_base_url=release_base_url,
            ),
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--development-stub", action="store_true")
    parser.add_argument(
        "--release-base-url",
        default=(
            f"https://github.com/gx-capture/capture-workbench/releases/download/v{RUNTIME_VERSION}"
        ),
    )
    parser.add_argument("--ocr-worker-archive", type=Path)
    parser.add_argument("--ocr-worker-manifest", type=Path)
    parser.add_argument("--speech-recognition-worker-archive", type=Path)
    parser.add_argument("--speech-recognition-worker-manifest", type=Path)
    # Optional. Without these, speech stays one delivery. Release targets omit them.
    parser.add_argument("--speech-recognition-cpu-worker-archive", type=Path)
    parser.add_argument("--speech-recognition-cpu-worker-manifest", type=Path)
    # Read only when the model source lock contains the speaker-diarization unit.
    parser.add_argument("--diarization-worker-archive", type=Path)
    parser.add_argument("--diarization-worker-manifest", type=Path)
    parser.add_argument("--model-source-lock", type=Path)
    parser.add_argument(
        "--allow-pending-preflight",
        action="store_true",
        help="Allow only the blocked private-speech preflight lock; never use for release output.",
    )
    arguments = parser.parse_args()
    if arguments.development_stub:
        _write_catalog(
            arguments.output,
            [
                {
                    "requirementId": requirement_id,
                    "artifacts": [],
                    "modelFiles": None,
                    "unavailableReason": (
                        f"A release catalog with an exact {description} worker and approved "
                        "direct model source lock was not injected."
                    ),
                }
                for requirement_id, description in (
                    ("text-recognition", "OCR"),
                    ("speech-recognition", "speech recognition"),
                )
            ],
        )
        return
    for name in (
        "ocr_worker_archive",
        "ocr_worker_manifest",
        "speech_recognition_worker_archive",
        "speech_recognition_worker_manifest",
    ):
        if getattr(arguments, name) is None:
            parser.error(f"--{name.replace('_', '-')} is required for a worker catalog")
    source_lock = (
        None
        if arguments.model_source_lock is None
        else load_source_lock(
            arguments.model_source_lock,
            require_approved=not arguments.allow_pending_preflight,
        )
    )
    if arguments.allow_pending_preflight:
        if source_lock is None:
            raise SystemExit("Pending preflight requires the blocked model source lock.")
        approval = source_lock["approval"]
        if (
            approval["status"] != "blocked"
            or approval["blockers"] != [PENDING_SPEECH_FREEZE_BLOCKER]
            or [item["requirementId"] for item in source_lock["requirements"]][:2]
            != ["text-recognition", "speech-recognition"]
            or len(source_lock["fixtures"]) != 2
            or [item["kind"] for item in source_lock["fixtures"]] != ["ocr", "speech-recognition"]
        ):
            raise SystemExit(
                "Pending preflight requires the exact blocked private speech two-run freeze lock."
            )
        speech_fixture = next(
            (item for item in source_lock["fixtures"] if item.get("kind") == "speech-recognition"),
            None,
        )
        if speech_fixture is None or any(
            speech_fixture.get(field) is not None
            for field in ("expectedModel", "expectedDevice", "expectedNormalizedOutputSha256")
        ):
            raise SystemExit("Pending preflight requires an unfrozen private speech fixture.")
    if (
        arguments.speech_recognition_worker_archive.parent.resolve()
        != arguments.ocr_worker_archive.parent.resolve()
    ):
        raise SystemExit(
            "OCR and speech-recognition worker archives must share one engine directory"
        )
    cpu_archive = arguments.speech_recognition_cpu_worker_archive
    cpu_manifest = arguments.speech_recognition_cpu_worker_manifest
    if (cpu_archive is None) != (cpu_manifest is None):
        raise SystemExit(
            "The speech-recognition CPU worker archive and manifest must be passed together."
        )
    core_only = source_lock is not None and release_mode(source_lock) == CORE_ONLY_RELEASE_MODE
    if core_only:
        # Core-only publishes no speech unit. A target may always pass the CPU
        # archive; it is not an input of this catalog.
        cpu_archive = None
        cpu_manifest = None
    elif cpu_archive is not None and source_lock is None:
        raise SystemExit(
            "The speech-recognition CPU worker archive requires the speech model source lock."
        )
    if (
        cpu_archive is not None
        and cpu_archive.parent.resolve() != arguments.ocr_worker_archive.parent.resolve()
    ):
        raise SystemExit("Worker archives must share one engine directory")
    if core_only:
        speech: dict[str, object] | None = None
    elif cpu_archive is not None and cpu_manifest is not None and source_lock is not None:
        speech = speech_contents(
            cuda_archive=arguments.speech_recognition_worker_archive,
            cuda_manifest=arguments.speech_recognition_worker_manifest,
            cpu_archive=cpu_archive,
            cpu_manifest=cpu_manifest,
            source_lock=source_lock,
            release_base_url=arguments.release_base_url,
        )
    else:
        speech = requirement(
            requirement_id="speech-recognition",
            worker_archive=arguments.speech_recognition_worker_archive,
            worker_manifest=arguments.speech_recognition_worker_manifest,
            worker_entry_point="capture-engine-speech-recognition.exe",
            direct_model_files=(
                None if source_lock is None else model_delivery(source_lock, "speech-recognition")
            ),
            release_base_url=arguments.release_base_url,
        )
    requirements: list[dict[str, object]] = (
        []
        if speech is None
        else [
            requirement(
                requirement_id="text-recognition",
                worker_archive=arguments.ocr_worker_archive,
                worker_manifest=arguments.ocr_worker_manifest,
                worker_entry_point="capture-engine-ocr.exe",
                direct_model_files=(
                    None if source_lock is None else model_delivery(source_lock, "text-recognition")
                ),
                release_base_url=arguments.release_base_url,
            ),
            speech,
        ]
    )
    locked_ids = (
        set()
        if source_lock is None
        else {item["requirementId"] for item in source_lock["requirements"]}
    )
    if "speech-recognition-high-accuracy" in locked_ids:
        # Models only: TEA-ASR-1.1 runs inside the cuda speech recognition worker.
        requirements.append(
            {
                "requirementId": "speech-recognition-high-accuracy",
                "artifacts": [],
                "modelFiles": model_delivery(source_lock, "speech-recognition-high-accuracy"),
                "unavailableReason": None,
            }
        )
    if "speaker-diarization" in locked_ids:
        assert "speaker-diarization" in OPTIONAL_REQUIREMENT_IDS
        archive = arguments.diarization_worker_archive
        manifest = arguments.diarization_worker_manifest
        if archive is None or manifest is None:
            raise SystemExit(
                "The model source lock contains speaker-diarization; "
                "its worker archive and manifest are required."
            )
        if archive.parent.resolve() != arguments.ocr_worker_archive.parent.resolve():
            raise SystemExit("Worker archives must share one engine directory")
        requirements.append(
            requirement(
                requirement_id="speaker-diarization",
                worker_archive=archive,
                worker_manifest=manifest,
                worker_entry_point="capture-engine-diarization.exe",
                direct_model_files=model_delivery(source_lock, "speaker-diarization"),
                release_base_url=arguments.release_base_url,
            )
        )
    if "vertical-japanese-reader" in locked_ids:
        # Models only: the reader runs inside the OCR worker, so it has no archive.
        requirements.append(
            {
                "requirementId": "vertical-japanese-reader",
                "artifacts": [],
                "modelFiles": model_delivery(source_lock, "vertical-japanese-reader"),
                "unavailableReason": None,
            }
        )
    _write_catalog(arguments.output, requirements)


if __name__ == "__main__":
    main()
