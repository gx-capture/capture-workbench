"""Generate shared wire-contract schemas and TypeScript declarations.

``capture_runtime.contracts`` remains the single source of wire truth. This
script emits schema artifacts and typed SDK projections for host adapters.
Semantic invariants that JSON Schema cannot express are recorded in the
generated manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, get_args

import pydantic
import pydantic_core
from pydantic import BaseModel

import capture_runtime.contracts as contracts
from capture_runtime.constants import (
    API_VERSION,
    CAPTURE_DOCUMENT_SCHEMA_VERSION,
)
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contract_set import canonical_json_bytes, default_contract_bundle
from capture_runtime.release import (
    CAPTURE_DOCUMENT_SCHEMA_ID,
    CAPTURE_DOCUMENT_SCHEMA_RELEASE_SHA256,
    capture_document_schema_release_bytes,
)

ROOT = Path(__file__).resolve().parents[3]
RUNTIME_ASSET_DIR = ROOT / "packages" / "capture-runtime" / "src" / "capture_runtime" / "assets"
OCR_PROFILE_SOURCE = (
    ROOT
    / "packages"
    / "capture-runtime"
    / "model-sources"
    / "text-recognition"
    / "model"
    / "pipeline.json"
)
OCR_PROFILE_ASSET_NAME = "ocr-profile.json"
CONSUMER_ROOT = ROOT
DEFAULT_OUTPUT: Path | None = None
PINNED_PYDANTIC_VERSION = "2.13.4"
PINNED_PYDANTIC_CORE_VERSION = "2.46.4"


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _runtime_asset_files(output: Path) -> dict[Path, bytes]:
    """Return the canonical runtime bundle and its adjacent digest file."""

    bundle = canonical_json_bytes(default_contract_bundle())
    digest = hashlib.sha256(bundle).hexdigest()
    return {
        output / "contract-set.json": bundle,
        output / "contract-set.sha256": f"{digest}\n".encode("ascii"),
    }


def _ocr_profile_asset(output: Path) -> dict[Path, bytes]:
    """Package the exact canonical OCR profile for pre-inference provenance."""

    try:
        profile = OCR_PROFILE_SOURCE.read_bytes()
        parsed = json.loads(profile)
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Canonical OCR profile is unreadable: {OCR_PROFILE_SOURCE}") from error
    if not isinstance(parsed, dict) or not isinstance(parsed.get("algorithm"), str):
        raise RuntimeError("Canonical OCR profile must contain an algorithm identity")
    return {output / OCR_PROFILE_ASSET_NAME: profile}


def _model_types() -> dict[str, type[BaseModel]]:
    return {
        name: value
        for name, value in vars(contracts).items()
        if inspect.isclass(value)
        and issubclass(value, BaseModel)
        and value is not BaseModel
        and name not in {"StrictModel", "RootModel"}
    }


def _enum_values() -> dict[str, list[str]]:
    return {
        name: [str(item.value) for item in value]
        for name, value in vars(contracts).items()
        if (inspect.isclass(value) and issubclass(value, StrEnum) and value is not StrEnum)
    }


def _model_schema(name: str, model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema(by_alias=True, ref_template="#/$defs/{model}")
    if name == "CaptureDocument":
        # The release schema is a pinned public artifact. Keep it byte-identical
        # while the other generated model schemas remain inspectable snapshots.
        return json.loads(capture_document_schema_release_bytes())
    return schema


def _filename(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower() + ".schema.json"


def _ts_literal(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _ts_identifier(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_$]", "_", value)
    return result if result and not result[0].isdigit() else f"_{result}"


def _ts_type(schema: Any) -> str:
    if isinstance(schema, bool):
        return "unknown" if schema else "never"
    if not isinstance(schema, dict):
        return "unknown"
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "const" in schema:
        return _ts_literal(schema["const"])
    if "enum" in schema:
        return " | ".join(_ts_literal(item) for item in schema["enum"])
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return " | ".join(dict.fromkeys(_ts_type(item) for item in schema[key]))
    if "allOf" in schema:
        return " & ".join(_ts_type(item) for item in schema["allOf"])
    if "prefixItems" in schema:
        prefix_items = schema["prefixItems"]
        if isinstance(prefix_items, list):
            return "readonly [" + ", ".join(_ts_type(item) for item in prefix_items) + "]"
    if schema.get("type") == "array":
        return f"readonly ({_ts_type(schema.get('items', {}))})[]"
    if schema.get("type") == "object":
        properties = schema.get("properties")
        if isinstance(properties, dict):
            fields = "; ".join(
                f"{_ts_identifier(key)}: {_ts_type(value)}" for key, value in properties.items()
            )
            return f"{{ {fields} }}"
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            return f"Record<string, {_ts_type(additional)}>"
        return "Record<string, unknown>"
    return {
        "string": "string",
        "integer": "number",
        "number": "number",
        "boolean": "boolean",
        "null": "null",
    }.get(str(schema.get("type")), "unknown")


def _ts_decl(name: str, schema: dict[str, Any]) -> str:
    properties = schema.get("properties")
    if schema.get("type") != "object" or not isinstance(properties, dict):
        return f"export type {_ts_identifier(name)} = {_ts_type(schema)};"
    required = set(schema.get("required", []))
    lines = [f"export interface {_ts_identifier(name)} {{"]
    for field, field_schema in properties.items():
        # Pydantic omits fields with defaults from JSON Schema's required list,
        # but a const/default field is still present on every wire instance.
        required_by_default = field_schema.get("const") is not None or (
            field_schema.get("type") == "array" and "default" in field_schema
        )
        optional = "" if field in required or required_by_default else "?"
        description = field_schema.get("description") if isinstance(field_schema, dict) else None
        if isinstance(description, str):
            lines.append(f"  /** {description.replace('*/', '* /')} */")
        lines.append(f"  readonly {_ts_identifier(field)}{optional}: {_ts_type(field_schema)};")
    lines.append("}")
    return "\n".join(lines)


def _typescript_source(
    models: dict[str, dict[str, Any]],
    enums: dict[str, list[str]],
    aliases: list[dict[str, str]],
    invariants: list[dict[str, str]],
) -> bytes:
    lines = [
        "// Generated by packages/capture-runtime/scripts/generate_contracts.py. Do not edit.",
        "",
        "export const CONTRACT_MANIFEST_VERSION = '1' as const;",
        f"export const RUNTIME_VERSION = {_ts_literal(RUNTIME_VERSION)} as const;",
        "export const CAPTURE_RUNTIME_VERSION = RUNTIME_VERSION;",
        f"export const API_VERSION = {_ts_literal(API_VERSION)} as const;",
        "export const CAPTURE_API_VERSION = API_VERSION;",
        "export const CAPTURE_DOCUMENT_SCHEMA_VERSION = "
        f"{_ts_literal(CAPTURE_DOCUMENT_SCHEMA_VERSION)} as const;",
        "export const CAPTURE_DOCUMENT_SCHEMA_ID = "
        f"{_ts_literal(CAPTURE_DOCUMENT_SCHEMA_ID)} as const;",
        "export const CAPTURE_DOCUMENT_SCHEMA_SHA256 = "
        f"{_ts_literal(CAPTURE_DOCUMENT_SCHEMA_RELEASE_SHA256)} as const;",
        "",
    ]
    for name, values in sorted(enums.items()):
        lines.extend(
            [
                "/** Wire enum. */",
                f"export type {_ts_identifier(name)} = "
                + " | ".join(_ts_literal(value) for value in values)
                + ";",
                "",
            ]
        )
    for alias in aliases:
        lines.extend(
            [
                f"export type {_ts_identifier(alias['name'])} = {alias['type']};",
                "",
            ]
        )
    for name, schema in sorted(models.items()):
        lines.extend([_ts_decl(name, schema), ""])
    lines.append(
        "export type CaptureContractName = "
        + " | ".join(_ts_literal(name) for name in sorted(models))
        + ";"
    )
    lines.extend(
        [
            "",
            "export type CaptureContractInvariant = {",
            "  readonly id: string;",
            "  readonly models: string;",
            "  readonly description: string;",
            "};",
            "",
            "export const CAPTURE_CONTRACT_INVARIANTS = [",
        ]
    )
    for invariant in invariants:
        lines.extend(
            [
                "  {",
                f"    id: {_ts_literal(invariant['id'])},",
                f"    models: {_ts_literal(invariant['models'])},",
                f"    description: {_ts_literal(invariant['description'])},",
                "  },",
            ]
        )
    lines.extend(
        [
            "] as const satisfies readonly CaptureContractInvariant[];",
            "",
            "export type CaptureContractExtraPolicy = 'allow' | 'forbid';",
            "",
            "export const CAPTURE_CONTRACT_EXTRA_POLICIES = {",
        ]
    )
    for name, schema in sorted(models.items()):
        extra_policy = "forbid" if schema.get("additionalProperties") is False else "allow"
        lines.append(f"  {_ts_literal(name)}: {_ts_literal(extra_policy)},")
    lines.extend(
        [
            "} as const satisfies Readonly<Record<"
            "CaptureContractName, CaptureContractExtraPolicy>>;",
        ]
    )
    return "\n".join(lines).encode("utf-8") + b"\n"


def _typescript_document_schema_source() -> bytes:
    schema = json.loads(capture_document_schema_release_bytes())
    return (
        "// Generated by packages/capture-runtime/scripts/generate_contracts.py. Do not edit.\n"
        "\n"
        "export const GENERATED_CAPTURE_DOCUMENT_JSON_SCHEMA = "
        + json.dumps(schema, ensure_ascii=False, indent=2)
        + " as const;\n"
    ).encode("utf-8")


def _python_models_source() -> bytes:
    """Emit host-side Pydantic models from the canonical runtime module."""

    source = inspect.getsource(contracts)
    source = source.replace(
        "from typing import Annotated, Any, Literal, Self",
        "from typing import Annotated, Any, Final, Literal, Self",
        1,
    )
    source = re.sub(
        (
            r"from capture_runtime\.constants import \(.*?\)\n"
            r"|from capture_runtime\.constants import [^\n]+\n"
        ),
        "\n".join(
            [
                f"API_VERSION: Final = {API_VERSION!r}",
                (f"CAPTURE_DOCUMENT_SCHEMA_VERSION: Final = {CAPTURE_DOCUMENT_SCHEMA_VERSION!r}"),
                f"RUNTIME_VERSION: Final = {RUNTIME_VERSION!r}",
                "",
            ]
        )
        + "\n",
        source,
        count=1,
        flags=re.DOTALL,
    )
    # Mypy accepts literal values in a ``Literal[...]`` parameter, but not a
    # Final variable reference.  Keep the canonical runtime model dynamic
    # while rendering the generated SDK field as the release's literal.
    source = source.replace(
        "runtime_version: Literal[RUNTIME_VERSION]  # type: ignore[valid-type]",
        f"runtime_version: Literal[{RUNTIME_VERSION!r}]",
        1,
    )
    source = source.replace(
        "runtime_version: Literal[RUNTIME_VERSION] = RUNTIME_VERSION  # type: ignore[valid-type]",
        f"runtime_version: Literal[{json.dumps(RUNTIME_VERSION)}] = RUNTIME_VERSION",
    )
    source = source.replace(
        '"""Pydantic wire contracts for the Capture Runtime v2 API."""',
        '"""Generated host-side Pydantic models for the Capture Runtime v2 API."""',
        1,
    )
    public_names = [
        "StrictModel",
        "NonEmptyString",
        "CaptureText",
        "ProjectedText",
        "ProjectedDocumentText",
        "WarningText",
        "Sha256Hex",
        "EngineDigest",
        "CaptureLocator",
        "CaptureRequirementId",
        "project_source_text",
        *_model_types().keys(),
        *_enum_values().keys(),
    ]
    source += "\n\n# Generated public names. Do not edit.\n__all__ = [\n"
    for name in dict.fromkeys(public_names):
        source += f"    {name!r},\n"
    source += "]\n"
    return (
        "# Generated by packages/capture-runtime/scripts/generate_contracts.py. Do not edit.\n\n"
        + source
    ).encode("utf-8")


def _consumer_files(
    consumer_root: Path,
    models: dict[str, dict[str, Any]],
    manifest: dict[str, Any],
    asset_files: dict[Path, bytes],
) -> dict[Path, bytes]:
    """Render the checked-in TypeScript/Python SDK contract inputs.

    The SDKs deliberately keep generated code private, but those files are
    still release artifacts. Including them in the same generator/check pass
    prevents a client from silently consuming a stale OCR schema or asset.
    """

    ts_root = consumer_root / "packages" / "capture-runtime-client"
    python_root = (
        consumer_root
        / "packages"
        / "capture-runtime-client-python"
        / "src"
        / "capture_runtime_client"
        / "private"
    )
    files: dict[Path, bytes] = {
        ts_root / "src" / "private" / "generated-contracts.ts": _typescript_source(
            models, _enum_values(), manifest["aliases"], manifest["invariants"]
        ),
        ts_root
        / "src"
        / "private"
        / "capture-document-schema.ts": _typescript_document_schema_source(),
        python_root / "generated_models.py": _python_models_source(),
    }
    for path, content in asset_files.items():
        if path.name not in {"contract-set.json", "contract-set.sha256"}:
            continue
        files[ts_root / "src" / "private" / "assets" / path.name] = content
        files[python_root / "assets" / path.name] = content
    for name, schema in models.items():
        content = (
            capture_document_schema_release_bytes()
            if name == "CaptureDocument"
            else _json_bytes(schema)
        )
        files[python_root / "schemas" / _filename(name)] = content
    return files


def _invariants() -> list[dict[str, str]]:
    return [
        {
            "id": "empty-document-structuring-provenance",
            "models": "CaptureDocument",
            "description": (
                "Empty rawSegments and blocks require empty sourceText and targetText and null "
                "structuringEngine; non-empty blocks require a structuringEngine "
                "and non-empty text."
            ),
        },
        {
            "id": "raw-segment-ids-unique",
            "models": "RawCapture, CaptureDocument",
            "description": "segmentId values are unique within the raw segment list.",
        },
        {
            "id": "raw-segment-order-contiguous",
            "models": "RawCapture, CaptureDocument",
            "description": ("segment order values are contiguous and match list order."),
        },
        {
            "id": "block-source-segment-unique-coverage",
            "models": "CaptureDocument",
            "description": (
                "blocks[].sourceSegmentId values are unique and reference every "
                "rawSegments[].segmentId exactly once, in raw order."
            ),
        },
        {
            "id": "block-order-contiguous",
            "models": "CaptureDocument",
            "description": "block order values are contiguous and match list order.",
        },
        {
            "id": "block-provenance-locator-and-source-text",
            "models": "CaptureDocument",
            "description": (
                "each block locator equals its raw segment locator and each block "
                "sourceText equals its raw segment text."
            ),
        },
        {
            "id": "source-text-exact-projection",
            "models": "RawCapture, CaptureDocument",
            "description": ("sourceText is the exact newline projection of segment texts."),
        },
        {
            "id": "target-text-exact-projection",
            "models": "CaptureDocument",
            "description": (
                "targetText is the exact newline projection of block targetText values."
            ),
        },
        {
            "id": "completion-after-creation",
            "models": "CaptureDocument",
            "description": "completedAt must not precede createdAt.",
        },
        {
            "id": "terminal-jobs-have-completion-time",
            "models": "CaptureOperation",
            "description": "terminal capture operations must carry completedAt.",
        },
        {
            "id": "time-locator-interval-valid",
            "models": "TimeLocator",
            "description": "endMs must be greater than startMs.",
        },
        {
            "id": "ocr-compute-preflight-mode",
            "models": "OcrComputePreflight",
            "description": (
                "gpu carries no fallback reason or notice; cpu-fallback carries "
                "a stable reason and user notice."
            ),
        },
        {
            "id": "ocr-compute-preflight-identity",
            "models": "OcrComputePreflight",
            "description": (
                "pre-OCR compute decisions carry API, schema, runtime, contract-set, "
                "and exact contract digest identity."
            ),
        },
        {
            "id": "pdf-page-selection-ascending",
            "models": "StartCapture, OcrPageScope",
            "description": (
                "pdfPageNumbers and requestedPageNumbers list one-based source pages "
                "in ascending order without duplicates; processedPageNumbers equals "
                "requestedPageNumbers and every page exists in the source."
            ),
        },
        {
            "id": "ocr-pages-keep-source-page-numbers",
            "models": "CaptureOcrProjection, RawCapture",
            "description": (
                "OCR pages and page locators carry source page numbers in ascending "
                "order: every page of the source, or exactly the selected pdfPageNumbers."
            ),
        },
        {
            "id": "ocr-unwritten-lines-stand-on-their-page",
            "models": "OcrPageProjection",
            "description": (
                "only recognized pages carry unwrittenLines; both ends lie inside the "
                "raster, boxIndex names a box of the same page and offset lies between 0 "
                "and the number of Unicode code points in the text of that box."
            ),
        },
        {
            "id": "timestamps-timezone-aware",
            "models": "RawCapture, CaptureDocument, CaptureOperation, RuntimeInstallation",
            "description": "timestamp fields must include a timezone.",
        },
        {
            "id": "installation-download-bytes-paired",
            "models": "RuntimeInstallation",
            "description": (
                "downloadBytes and downloadedBytes are both present or both absent, "
                "and downloadedBytes never exceeds downloadBytes."
            ),
        },
        {
            "id": "capture-pages-paired-for-documents",
            "models": "CaptureOperation, CaptureEvent",
            "description": (
                "pagesDone and pagesTotal are both present or both absent, only for pdf "
                "and image captures, and pagesDone never exceeds pagesTotal."
            ),
        },
        {
            "id": "capture-media-time-for-recording",
            "models": "CaptureOperation, CaptureEvent",
            "description": (
                "durationMs, and coveredUntilMs on a capture operation, are only for recordings."
            ),
        },
    ]


def _manifest(models: dict[str, dict[str, Any]]) -> dict[str, Any]:
    model_entries = []
    for name, schema in sorted(models.items()):
        model_entries.append(
            {
                "name": name,
                "schemaFile": _filename(name),
                "schemaSha256": hashlib.sha256(
                    _json_bytes(schema)
                    if name != "CaptureDocument"
                    else capture_document_schema_release_bytes()
                ).hexdigest(),
                "extraPolicy": (
                    "forbid" if schema.get("additionalProperties") is False else "allow"
                ),
                "strStripWhitespace": bool(
                    contracts.StrictModel.model_config.get("str_strip_whitespace", False)
                ),
            }
        )
    return {
        "manifestVersion": "1",
        "packageVersion": RUNTIME_VERSION,
        "runtimeVersion": RUNTIME_VERSION,
        "apiVersion": API_VERSION,
        "captureDocumentSchemaVersion": CAPTURE_DOCUMENT_SCHEMA_VERSION,
        "captureDocumentSchemaId": CAPTURE_DOCUMENT_SCHEMA_ID,
        "captureDocumentSchemaSha256": CAPTURE_DOCUMENT_SCHEMA_RELEASE_SHA256,
        "models": model_entries,
        "enums": [
            {"name": name, "values": values} for name, values in sorted(_enum_values().items())
        ],
        "aliases": [
            {"name": "CaptureLocator", "type": "PageLocator | TimeLocator"},
            {
                "name": "CaptureRequirementId",
                "type": " | ".join(
                    repr(value) for value in get_args(contracts.CaptureRequirementId)
                ),
            },
        ],
        "invariants": _invariants(),
    }


def _expected_files(
    output: Path | None,
    asset_output: Path,
    consumer_root: Path | None,
    *,
    include_runtime_files: bool = True,
) -> dict[Path, bytes]:
    models = {name: _model_schema(name, model) for name, model in sorted(_model_types().items())}
    manifest = _manifest(models)
    generator_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    manifest["generator"] = {
        "script": "packages/capture-runtime/scripts/generate_contracts.py",
        "generatorSha256": generator_hash,
        "schemaGenerator": "pydantic.model_json_schema",
        "pydanticVersion": pydantic.__version__,
        "pydanticCoreVersion": pydantic_core.__version__,
    }
    if pydantic.__version__ != PINNED_PYDANTIC_VERSION:
        raise RuntimeError(
            "Pydantic version drifted: "
            f"expected {PINNED_PYDANTIC_VERSION}, found {pydantic.__version__}"
        )
    if pydantic_core.__version__ != PINNED_PYDANTIC_CORE_VERSION:
        raise RuntimeError(
            "pydantic-core version drifted: "
            f"expected {PINNED_PYDANTIC_CORE_VERSION}, found {pydantic_core.__version__}"
        )
    runtime_files = _runtime_asset_files(asset_output)
    files: dict[Path, bytes] = dict(runtime_files) if include_runtime_files else {}
    if include_runtime_files:
        files.update(_ocr_profile_asset(asset_output))
    if consumer_root is not None:
        files.update(_consumer_files(consumer_root, models, manifest, runtime_files))
    if output is None:
        return files
    files.update(
        {
            output / "src" / "generated" / "contracts.ts": _typescript_source(
                models, _enum_values(), manifest["aliases"], manifest["invariants"]
            ),
            output
            / "src"
            / "generated"
            / "capture-document-schema.ts": _typescript_document_schema_source(),
            output / "src" / "generated" / "contract-manifest.json": _json_bytes(manifest),
            output
            / "python"
            / "src"
            / "capture_runtime_private"
            / "generated_models.py": _python_models_source(),
            output
            / "python"
            / "src"
            / "capture_runtime_private"
            / "contract-manifest.json": _json_bytes(manifest),
        }
    )
    for name, schema in models.items():
        content = (
            capture_document_schema_release_bytes()
            if name == "CaptureDocument"
            else _json_bytes(schema)
        )
        files[output / "src" / "generated" / "schemas" / _filename(name)] = content
        files[
            output / "python" / "src" / "capture_runtime_private" / "schemas" / _filename(name)
        ] = content
    return files


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _managed_schema_dirs(output: Path | None, consumer_root: Path | None) -> tuple[Path, ...]:
    directories: list[Path] = []
    if consumer_root is not None:
        directories.append(
            consumer_root
            / "packages"
            / "capture-runtime-client-python"
            / "src"
            / "capture_runtime_client"
            / "private"
            / "schemas"
        )
    if output is not None:
        directories.append(output / "src" / "generated" / "schemas")
        directories.append(output / "python" / "src" / "capture_runtime_private" / "schemas")
    return tuple(directories)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Optional consumer SDK output directory; runtime assets are always emitted.",
    )
    parser.add_argument(
        "--asset-output",
        type=Path,
        default=RUNTIME_ASSET_DIR,
        help="Runtime-owned contract asset directory.",
    )
    parser.add_argument(
        "--consumer-output",
        type=Path,
        default=CONSUMER_ROOT,
        help="Workspace root containing the checked-in TypeScript/Python SDK outputs.",
    )
    parser.add_argument(
        "--no-consumer-output",
        action="store_true",
        help="Skip checked-in SDK outputs when rendering an isolated generated-artifact directory.",
    )
    parser.add_argument(
        "--consumer-only",
        action="store_true",
        help=("Render only the checked-in TypeScript/Python SDK outputs; preserve runtime files."),
    )
    parser.add_argument("--check", action="store_true")
    arguments = parser.parse_args()
    if arguments.consumer_only and arguments.no_consumer_output:
        parser.error(
            "--consumer-only requires --consumer-output and cannot use --no-consumer-output"
        )
    output = arguments.output.resolve() if arguments.output is not None else None
    asset_output = arguments.asset_output.resolve()
    consumer_root = None if arguments.no_consumer_output else arguments.consumer_output.resolve()
    expected = _expected_files(
        output,
        asset_output,
        consumer_root,
        include_runtime_files=not arguments.consumer_only,
    )
    mismatches = []
    for path, content in expected.items():
        if arguments.check:
            if not path.is_file() or path.read_bytes() != content:
                mismatches.append(_display_path(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    for schema_dir in _managed_schema_dirs(output, consumer_root):
        if not schema_dir.is_dir():
            continue
        for existing in sorted(schema_dir.glob("*.schema.json")):
            if existing in expected:
                continue
            if arguments.check:
                mismatches.append(f"{_display_path(existing)} (stale)")
            else:
                existing.unlink()
    if mismatches:
        raise SystemExit("Generated contract artifacts are stale:\n- " + "\n- ".join(mismatches))
    print(
        "Generated contract artifacts are synchronized."
        if arguments.check
        else f"Generated {len(expected)} shared contract artifacts."
    )


if __name__ == "__main__":
    main()
