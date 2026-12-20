"""Deterministic schema and release-manifest generation."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from capture_runtime.artifact_parts import JoinedParts, archive_parts
from capture_runtime.constants import (
    API_VERSION,
    CAPTURE_DOCUMENT_SCHEMA_VERSION,
)
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import CaptureDocument

if TYPE_CHECKING:
    from capture_runtime.provisioning.infrastructure.engine_catalog import (
        EngineCatalog,
        EngineContentDescriptor,
        EngineRequirementDescriptor,
    )

# A model-enabled release offers speech recognition as two packs: `cuda` for a
# machine with the NVIDIA driver and `cpu` for one without (issue #154, product
# owner 2026-11-11). A release that ships one of them would give some machines
# no pack, or the CUDA pack (about 6.4 GB with mini; TEA-ASR-1.1 is the optional
# unit speech-recognition-high-accuracy) where 3.7 GB would do.
RELEASE_SPEECH_CONTENT_IDS = frozenset({"cuda", "cpu"})

CAPTURE_DOCUMENT_SCHEMA_ID = (
    "https://github.com/gx-capture/capture-workbench/schema/capture-document-v2.schema.json"
)
CAPTURE_DOCUMENT_SCHEMA_RELEASE_SHA256 = (
    "8018a3f168269b233116fd3d754245e1f616ae77fe3e982d61404e84e32204e3"
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _catalog_deliveries(
    requirement: EngineRequirementDescriptor,
) -> tuple[EngineRequirementDescriptor | EngineContentDescriptor, ...]:
    """One legacy delivery, or every content of a requirement that publishes several."""

    if requirement.contents:
        return requirement.contents
    return (requirement,)


def assert_release_speech_contents(catalog: EngineCatalog) -> None:
    """Fail unless ``speech-recognition`` offers exactly the ``cuda`` and ``cpu`` contents.

    A legacy single delivery, the shape releases up to 0.9.0 published, fails
    too. The runtime's catalog parser still reads it; only a new release may not.
    """

    speech = next(
        (item for item in catalog.requirements if item.requirement_id == "speech-recognition"),
        None,
    )
    content_ids = [content.content_id for content in speech.contents] if speech else []
    if len(content_ids) != len(RELEASE_SPEECH_CONTENT_IDS) or (
        set(content_ids) != RELEASE_SPEECH_CONTENT_IDS
    ):
        raise ValueError(
            "release engine catalog must offer speech-recognition as the cuda and cpu contents"
        )


def _validated_engine_release_files(
    engine_dir: Path,
    engine_catalog: Path,
) -> tuple[Path, ...]:
    from capture_runtime.provisioning.infrastructure.engine_catalog import (
        EngineCatalog,
        canonical_json_bytes,
    )

    if not engine_dir.is_dir():
        raise FileNotFoundError(engine_dir)
    if not engine_catalog.is_file():
        raise FileNotFoundError(engine_catalog)
    catalog = EngineCatalog.from_dict(json.loads(engine_catalog.read_text(encoding="utf-8")))
    if engine_catalog.read_bytes() != canonical_json_bytes(catalog.to_dict()):
        raise ValueError("release engine catalog bytes are not canonical")
    requirement_ids = {item.requirement_id for item in catalog.requirements}
    if not requirement_ids:
        return ()
    required_ids = {"text-recognition", "speech-recognition"}
    optional_ids = {
        "speech-recognition-high-accuracy",
        "speaker-diarization",
        "vertical-japanese-reader",
    }
    if not required_ids <= requirement_ids <= required_ids | optional_ids:
        raise ValueError("release engine catalog requirement set is invalid")
    incomplete = [
        item.requirement_id
        for item in catalog.requirements
        if any(not delivery.complete for delivery in _catalog_deliveries(item))
    ]
    if incomplete:
        raise ValueError("release engine catalog is incomplete: " + ", ".join(incomplete))
    assert_release_speech_contents(catalog)

    manifests = tuple(
        item
        for item in engine_dir.iterdir()
        if item.is_file() and item.name.endswith("-files.json")
    )
    selected: set[Path] = set()
    for requirement in catalog.requirements:
        for delivery in _catalog_deliveries(requirement):
            for descriptor in delivery.artifacts:
                name = descriptor.file_name
                try:
                    parts = archive_parts(engine_dir, name)
                except FileNotFoundError as error:
                    raise ValueError(
                        f"catalog artifact is absent from engine directory: {name}"
                    ) from error
                published = [part.name for part in parts]
                expected = [part.file_name for part in descriptor.parts] or [name]
                if published != expected:
                    raise ValueError(f"catalog artifact parts differ from engine directory: {name}")
                for path, part in zip(parts, descriptor.parts, strict=False):
                    if path.stat().st_size != part.bytes or sha256_file(path) != part.sha256:
                        raise ValueError(f"catalog artifact part mismatch: {path.name}")
                if sum(path.stat().st_size for path in parts) != descriptor.bytes:
                    raise ValueError(f"catalog artifact byte count mismatch: {name}")
                whole = hashlib.sha256()
                with JoinedParts(parts) as joined:
                    while chunk := joined.read(1024 * 1024):
                        whole.update(chunk)
                if whole.hexdigest() != descriptor.sha256:
                    raise ValueError(f"catalog artifact checksum mismatch: {name}")
                matching_manifests = [
                    item
                    for item in manifests
                    if sha256_file(item) == descriptor.files_manifest_sha256
                ]
                if len(matching_manifests) != 1:
                    raise ValueError(
                        f"catalog artifact needs exactly one matching files manifest: {name}"
                    )
                manifest = matching_manifests[0]
                with JoinedParts(parts) as joined, zipfile.ZipFile(joined) as source:
                    if source.read("files-manifest.json") != manifest.read_bytes():
                        raise ValueError(
                            "archive inner manifest differs from the published files manifest: "
                            f"{name}"
                        )
                    if (
                        sum(item.file_size for item in source.infolist())
                        != descriptor.extracted_bytes
                    ):
                        raise ValueError(f"catalog extracted byte count mismatch: {name}")
                selected.update((*parts, manifest))

    engine_files = {
        item
        for item in engine_dir.iterdir()
        if item.is_file()
        and (
            item.suffix == ".zip"
            or re.fullmatch(r".+\.zip\.[0-9]{3}", item.name)
            or item.name.endswith("-files.json")
        )
    }
    if engine_files != selected:
        unexpected = ", ".join(sorted(item.name for item in engine_files - selected))
        raise ValueError(f"engine directory contains uncatalogued release artifacts: {unexpected}")
    return tuple(sorted(selected, key=lambda item: item.name))


def capture_document_schema() -> dict[str, Any]:
    """Return the authoritative semantic CaptureDocument JSON Schema."""

    schema = CaptureDocument.model_json_schema(by_alias=True)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = CAPTURE_DOCUMENT_SCHEMA_ID
    return schema


def capture_document_schema_release_bytes() -> bytes:
    """Serialize the v2 release schema with deterministic Windows CRLF bytes."""

    serialized = json.dumps(capture_document_schema(), ensure_ascii=False, indent=2, sort_keys=True)
    return (serialized.replace("\n", "\r\n") + "\r\n").encode("utf-8")


def write_capture_document_schema(output: Path) -> Path:
    schema_bytes = capture_document_schema_release_bytes()
    digest = hashlib.sha256(schema_bytes).hexdigest()
    if digest != CAPTURE_DOCUMENT_SCHEMA_RELEASE_SHA256:
        raise ValueError(
            "CaptureDocument schema bytes changed without an intentional schema release"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(schema_bytes)
    return output


def build_release_artifacts(
    *,
    executable: Path,
    schema: Path,
    output_dir: Path,
    engine_dir: Path | None = None,
    engine_catalog: Path | None = None,
) -> dict[str, Any]:
    if not executable.is_file():
        raise FileNotFoundError(executable)
    if not schema.is_file():
        raise FileNotFoundError(schema)
    json.loads(schema.read_text(encoding="utf-8"))
    engine_files: tuple[Path, ...] = ()
    if (engine_dir is None) != (engine_catalog is None):
        raise ValueError("release engine directory and catalog must be supplied together")
    if engine_dir is not None and engine_catalog is not None:
        engine_files = _validated_engine_release_files(engine_dir, engine_catalog)
    resolved_output_dir = output_dir.resolve()
    if resolved_output_dir == Path(resolved_output_dir.anchor):
        raise ValueError("release output directory cannot be a filesystem root")
    protected_inputs = (executable, schema, *engine_files)
    if engine_dir is not None:
        protected_inputs += (engine_dir,)
    if engine_catalog is not None:
        protected_inputs += (engine_catalog,)
    if any(item.resolve().is_relative_to(resolved_output_dir) for item in protected_inputs):
        raise ValueError("release output directory cannot contain release inputs")
    if output_dir.exists():
        if not output_dir.is_dir():
            raise NotADirectoryError(output_dir)
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    released_executable = output_dir / "capture-runtime-x86_64-pc-windows-msvc.exe"
    released_schema = output_dir / "capture-document-v2.schema.json"
    shutil.copy2(executable, released_executable)
    shutil.copy2(schema, released_schema)
    manifest: dict[str, Any] = {
        "manifestVersion": "1",
        "runtimeVersion": RUNTIME_VERSION,
        "apiVersion": API_VERSION,
        "captureDocumentSchemaVersion": CAPTURE_DOCUMENT_SCHEMA_VERSION,
        "platform": "windows",
        "arch": "x86_64",
        "fileName": released_executable.name,
        "bytes": released_executable.stat().st_size,
        "sha256": sha256_file(released_executable),
        "schemaFileName": released_schema.name,
        "schemaSha256": sha256_file(released_schema),
    }
    (output_dir / "capture-runtime-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if engine_files:
        for item in engine_files:
            shutil.copy2(item, output_dir / item.name)
    if engine_catalog is not None:
        shutil.copy2(engine_catalog, output_dir / "capture-engine-catalog.json")
    return manifest
