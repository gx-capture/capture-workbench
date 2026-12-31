"""Pydantic wire contracts for the Capture Runtime v2 API."""

from __future__ import annotations

import math
import unicodedata
from datetime import datetime
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Any, Final, Literal, Self, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from capture_runtime.constants import API_VERSION, CAPTURE_DOCUMENT_SCHEMA_VERSION

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CaptureText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000_000)
]
ProjectedText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8_000_000)
]
# The whole text of a raw capture or document, joined from its segments or
# blocks: empty exactly when recognition found no text.
ProjectedDocumentText = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=8_000_000)
]
WarningText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
EngineDigest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
# The contract fixes the shape of a release version, not its value, so a new
# release does not change the contract hash. Compatibility is decided by the
# contract hash and the major/minor version, not by this field being equal.
RuntimeVersionText = Annotated[
    str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32)
]
SpeakerLabel = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,32}$")]
SpeakerName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
# A one-based page number of the source PDF. OCR pages, page locators and page
# selections all use it, so a selected page keeps its number in every result.
PdfPageNumber = Annotated[int, Field(ge=1)]
# The languages speech recognition can be told an audio capture is spoken in: those the
# forced aligner can time, as lower-case ISO 639 codes ("yue" is Cantonese).
SpokenLanguage = Literal["zh", "yue", "en", "ja", "ko", "fr", "de", "it", "pt", "ru", "es"]
SPOKEN_LANGUAGES: Final[frozenset[str]] = frozenset(get_args(SpokenLanguage))


def _validate_expected_term(value: str) -> str:
    if any(unicodedata.category(character) in {"Cc", "Cs", "Zl", "Zp"} for character in value):
        raise ValueError("Expected terms must contain neither control characters nor line breaks.")
    if value != value.strip():
        raise ValueError("Expected terms must not begin or end with whitespace.")
    return value


def _unique_expected_terms(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError("Expected terms must be unique.")
    return values


# The published schema's approximation of _validate_expected_term: it rejects C0 and C1
# control characters and the line and paragraph separators. A JSON Schema regex cannot
# reject lone surrogates (Cs) or surrounding whitespace the same way in every engine, so
# the validator stays the rule that runs.
EXPECTED_TERM_SCHEMA_PATTERN: Final = r"^[^\u0000-\u001F\u007F-\u009F\u2028\u2029]*$"
# A term is checked as sent, never trimmed, so the schema's minLength, maxLength and
# uniqueItems state the same rule as the validator.
ExpectedTerm = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=False, min_length=1, max_length=64),
    Field(json_schema_extra={"pattern": EXPECTED_TERM_SCHEMA_PATTERN}),
    AfterValidator(_validate_expected_term),
]
ExpectedTerms = Annotated[
    list[ExpectedTerm],
    Field(strict=True, min_length=1, max_length=20, json_schema_extra={"uniqueItems": True}),
    AfterValidator(_unique_expected_terms),
]
# mypy cannot type an Annotated list as TypeAdapter's argument under every pydantic
# release the client allows; the adapter's own type parameter states what it validates.
_OPTIONAL_EXPECTED_TERMS: Any = ExpectedTerms | None
EXPECTED_TERMS_ADAPTER: Final = TypeAdapter[list[str] | None](
    _OPTIONAL_EXPECTED_TERMS, config=ConfigDict(hide_input_in_errors=True)
)

# Far above any page seen (27 lines). A page with more reports none rather than a part.
MAX_UNWRITTEN_LINES: Final = 10_000


def _ascending_page_numbers(values: list[int]) -> bool:
    """Each page number is greater than the one before: sorted, without duplicates."""

    return all(earlier < later for earlier, later in pairwise(values))


class StrictModel(BaseModel):
    """Reject unexpected wire fields and expose camelCase JSON aliases."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


def _runtime_version_is_always_sent(schema: dict[str, Any]) -> None:
    """Keep runtimeVersion last among the required fields, as the schema publishes it.

    The field has no default: whoever builds the payload supplies the runtime's
    version, because the engine workers that share these models do not carry it.
    """

    required = schema.setdefault("required", [])
    if "runtimeVersion" in required:
        required.remove("runtimeVersion")
    required.append("runtimeVersion")


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value


class CaptureSourceKind(StrEnum):
    PDF = "pdf"
    IMAGE = "image"
    RECORDING = "recording"


class StructuringMode(StrEnum):
    RUNTIME = "runtime"
    HOST = "host"


class RuntimeInstallationStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    MANUAL_ACTION_REQUIRED = "manual_action_required"


class StructuringModelOptionStatus(StrEnum):
    NOT_INSTALLED = "not-installed"
    ACTIVE = "active"


class RuntimeRequirementStatus(StrEnum):
    READY = "ready"
    MISSING = "missing"
    INSTALLABLE = "installable"
    MANUAL_ACTION_REQUIRED = "manual_action_required"
    UNAVAILABLE = "unavailable"


class RuntimeInstallKind(StrEnum):
    """What installing a runtime-catalog engine does on this computer.

    ``install``: nothing of the requirement is installed. ``update``: an earlier
    delivery is installed and the new one differs, so the changed files are
    downloaded. ``reuse``: an earlier delivery with the same content is
    installed; installing checks its files again and downloads nothing.
    """

    INSTALL = "install"
    UPDATE = "update"
    REUSE = "reuse"


class OcrComputeMode(StrEnum):
    GPU = "gpu"
    CPU_FALLBACK = "cpu-fallback"


class OcrAdapterClass(StrEnum):
    DEDICATED = "dedicated"
    INTEGRATED = "integrated"
    UNKNOWN = "unknown"


class OcrComputeReasonCode(StrEnum):
    NO_COMPATIBLE_GPU = "no_compatible_gpu"
    GPU_PROVIDER_UNAVAILABLE = "gpu_provider_unavailable"


class OcrComputeNoticeCode(StrEnum):
    CPU_FALLBACK = "ocr_cpu_fallback"


CaptureRequirementId = Literal[
    "text-recognition",
    "speech-recognition",
    "speech-recognition-high-accuracy",
    "speaker-diarization",
    "vertical-japanese-reader",
    "structuring-runtime",
    "structuring-model",
]


class PageLocator(StrictModel):
    kind: Literal["page"] = "page"
    page: int = Field(ge=1)
    bounding_box: tuple[float, float, float, float] | None = None


class TimeLocator(StrictModel):
    kind: Literal["time"] = "time"
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        if self.end_ms <= self.start_ms:
            raise ValueError("endMs must be greater than startMs")
        return self


CaptureLocator = Annotated[PageLocator | TimeLocator, Field(discriminator="kind")]


class CaptureSource(StrictModel):
    sha256: Sha256Hex
    file_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    media_type: NonEmptyString
    bytes: int = Field(ge=1)


class CaptureEngine(StrictModel):
    engine: NonEmptyString
    model: NonEmptyString
    digest: EngineDigest
    device: NonEmptyString | None = None
    device_name: NonEmptyString | None = None
    elapsed_ms: int | None = Field(default=None, ge=0)
    stage_ms: dict[NonEmptyString, Annotated[int, Field(ge=0)]] | None = None
    expected_term_count: int | None = Field(
        default=None,
        strict=True,
        ge=1,
        exclude_if=lambda value: value is None,
        description="Number of expected terms used by speech recognition, or null when unused.",
    )


class StructuringSessionStatus(StrEnum):
    """Durable lifecycle states for a pull-based structuring session."""

    OPEN = "open"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StructuringBatchStatus(StrEnum):
    """Durable lifecycle states for one provider-ready semantic batch."""

    READY = "ready"
    ACCEPTED = "accepted"
    FAILED = "failed"


class StructuringProviderCapability(StrictModel):
    """Provider identity and schema dialect negotiated for one session."""

    provider: CaptureEngine
    schema_dialect: NonEmptyString


class OpenStructuringSession(StrictModel):
    """Authenticated request to open or replay a pull structuring session.

    The capture comes from the route and the idempotency key from the
    X-Idempotency-Key header; the body names neither.
    """

    protocol_version: Literal["2"] = "2"
    target_language: str | None = None
    # The structuring profile the batches are planned for. The provider's model
    # is its own name and does not select the profile.
    profile_id: NonEmptyString
    provider_capability: StructuringProviderCapability
    schema_dialect: NonEmptyString

    @field_validator("target_language")
    @classmethod
    def validate_target_language(cls, value: str | None) -> str | None:
        if value is not None and not 1 <= len(value) <= 64:
            raise ValueError("targetLanguage must be 1 to 64 characters")
        return value

    @model_validator(mode="after")
    def validate_schema_dialect(self) -> Self:
        if self.provider_capability.schema_dialect != self.schema_dialect:
            raise ValueError("schemaDialect must match providerCapability.schemaDialect")
        return self


class StructuringSession(StrictModel):
    """Current durable pull-session snapshot."""

    protocol_version: Literal["2"] = "2"
    session_id: NonEmptyString
    capture_id: NonEmptyString
    source_sha256: Sha256Hex
    contract_set_sha256: Sha256Hex
    target_language: str | None = None
    provider_capability: StructuringProviderCapability
    schema_dialect: NonEmptyString
    batch_count: int = Field(ge=1)
    next_batch_index: int = Field(ge=0)
    session_digest: Sha256Hex
    status: StructuringSessionStatus
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    _aware_times = field_validator("created_at", "updated_at", "completed_at")(
        lambda value: None if value is None else _require_aware(value)
    )

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        if self.provider_capability.schema_dialect != self.schema_dialect:
            raise ValueError("schemaDialect must match providerCapability.schemaDialect")
        if self.next_batch_index > self.batch_count:
            raise ValueError("nextBatchIndex must not exceed batchCount")
        terminal = {
            StructuringSessionStatus.COMPLETED,
            StructuringSessionStatus.FAILED,
            StructuringSessionStatus.CANCELLED,
        }
        if (self.status in terminal) != (self.completed_at is not None):
            raise ValueError("terminal structuring sessions must have completedAt")
        if self.status is StructuringSessionStatus.COMPLETED and (
            self.next_batch_index != self.batch_count
        ):
            raise ValueError("completed structuring sessions must accept every batch")
        return self


class StructuringBatch(StrictModel):
    """Provider-ready prompt/schema projection for one ordered batch."""

    protocol_version: Literal["2"] = "2"
    session_id: NonEmptyString
    capture_id: NonEmptyString
    batch_index: int = Field(ge=0)
    batch_count: int = Field(ge=1)
    source_segment_ids: list[NonEmptyString] = Field(min_length=1)
    provider_prompt: dict[str, object]
    provider_schema: dict[str, object]
    num_ctx: int = Field(gt=0)
    num_predict: int = Field(gt=0)
    batch_digest: Sha256Hex
    status: StructuringBatchStatus

    @model_validator(mode="after")
    def validate_index(self) -> Self:
        if self.batch_index >= self.batch_count:
            raise ValueError("batchIndex must be less than batchCount")
        return self


class StructuringSemanticBlock(StrictModel):
    """Minimal semantic block accepted from a pull-session provider."""

    source_segment_id: NonEmptyString
    type: Literal["heading", "paragraph", "list-item", "table", "quote", "transcript"]
    target_text: CaptureText | None = None


class SubmitStructuringBatch(StrictModel):
    """Strict minimal semantic batch submission body."""

    protocol_version: Literal["2"] = "2"
    batch_digest: Sha256Hex
    blocks: list[StructuringSemanticBlock] = Field(min_length=1)


class RawCaptureSegment(StrictModel):
    segment_id: NonEmptyString
    order: int = Field(ge=0)
    locator: CaptureLocator
    text: CaptureText
    # Anonymous label from speaker diarization; None when it did not run or
    # could not decide between speakers.
    speaker: SpeakerLabel | None = None
    # More than one person is audible in this segment.
    speaker_overlap: bool = False


class CaptureSpeaker(StrictModel):
    """An anonymous speaker and a stretch of the source to listen to and name them."""

    speaker_id: SpeakerLabel
    sample: TimeLocator | None = None
    # The name a person gave this speaker. The runtime never sets it; the
    # workbench UI fills it in and the host stores the named document.
    display_name: SpeakerName | None = None


class OcrPageScope(StrictModel):
    """Public evidence describing which PDF pages entered OCR.

    Page numbers are the source PDF's, in ascending order. A selection may
    leave pages out, so the source can have more pages than were read.
    """

    source_page_count: int = Field(ge=1)
    requested_page_numbers: list[PdfPageNumber] = Field(min_length=1, max_length=500)
    processed_page_numbers: list[PdfPageNumber] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_page_scope(self) -> Self:
        if not _ascending_page_numbers(self.requested_page_numbers):
            raise ValueError("requested PDF pages must be ascending without duplicates")
        if self.requested_page_numbers[-1] > self.source_page_count:
            raise ValueError("requested PDF pages must exist in the source")
        if self.processed_page_numbers != self.requested_page_numbers:
            raise ValueError("processed PDF pages must equal requested PDF pages")
        return self


def project_source_text(segments: list[RawCaptureSegment]) -> str:
    return "\n".join(segment.text for segment in segments)


class RawCapture(StrictModel):
    schema_version: Literal["2"] = CAPTURE_DOCUMENT_SCHEMA_VERSION
    diagnostic_only: Literal[True] = True
    source: CaptureSource
    segments: list[RawCaptureSegment] = Field(max_length=10_000)
    source_text: ProjectedDocumentText
    extraction_engine: CaptureEngine
    diarization_engine: CaptureEngine | None = None
    speakers: list[CaptureSpeaker] = Field(default_factory=list, max_length=64)
    # Optional units that are not installed and would have read part of this
    # source better; the host may offer to install them and capture again.
    suggested_requirement_ids: list[CaptureRequirementId] = Field(
        default_factory=list, max_length=8
    )
    warnings: list[WarningText] = Field(default_factory=list, max_length=1_000)
    ocr_page_scope: OcrPageScope | None = None
    created_at: datetime

    _aware_created_at = field_validator("created_at")(_require_aware)

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        expected_orders = list(range(len(self.segments)))
        if [segment.order for segment in self.segments] != expected_orders:
            raise ValueError("raw segment order must be contiguous and match list order")
        if self.source_text != project_source_text(self.segments):
            raise ValueError("sourceText must be the exact raw segment projection")
        identifiers = [segment.segment_id for segment in self.segments]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("raw segmentId values must be unique")
        speaker_ids = [speaker.speaker_id for speaker in self.speakers]
        if len(speaker_ids) != len(set(speaker_ids)):
            raise ValueError("speakerId values must be unique")
        if self.speakers and self.diarization_engine is None:
            raise ValueError("speakers require a diarization engine")
        if any(
            segment.speaker is not None and segment.speaker not in speaker_ids
            for segment in self.segments
        ):
            raise ValueError("every segment speaker must be listed in speakers")
        return self


class CaptureBlock(StrictModel):
    block_id: NonEmptyString
    order: int = Field(ge=0)
    type: Literal["heading", "paragraph", "list-item", "table", "quote", "transcript"]
    source_segment_id: NonEmptyString
    locator: CaptureLocator
    source_text: CaptureText
    target_text: CaptureText


class CaptureDocument(StrictModel):
    schema_version: Literal["2"] = CAPTURE_DOCUMENT_SCHEMA_VERSION
    source: CaptureSource
    raw_segments: list[RawCaptureSegment] = Field(min_length=0, max_length=10_000)
    blocks: list[CaptureBlock] = Field(min_length=0, max_length=10_000)
    source_text: ProjectedDocumentText
    target_text: ProjectedDocumentText
    extraction_engine: CaptureEngine
    diarization_engine: CaptureEngine | None = None
    speakers: list[CaptureSpeaker] = Field(default_factory=list, max_length=64)
    suggested_requirement_ids: list[CaptureRequirementId] = Field(
        default_factory=list, max_length=8
    )
    structuring_engine: CaptureEngine | None
    warnings: list[WarningText] = Field(default_factory=list, max_length=1_000)
    created_at: datetime
    completed_at: datetime

    _aware_created_at = field_validator("created_at")(_require_aware)
    _aware_completed_at = field_validator("completed_at")(_require_aware)

    @model_validator(mode="after")
    def validate_structuring_state(self) -> Self:
        if bool(self.blocks) != (self.structuring_engine is not None):
            raise ValueError("structuringEngine must be present exactly when blocks are non-empty")
        if self.raw_segments and (not self.source_text or not self.target_text):
            raise ValueError(
                "documents with raw segments require non-empty sourceText and targetText"
            )
        return self

    @model_validator(mode="after")
    def validate_document(self) -> Self:
        if self.completed_at < self.created_at:
            raise ValueError("completedAt must not precede createdAt")
        if [segment.order for segment in self.raw_segments] != list(range(len(self.raw_segments))):
            raise ValueError("raw segment order must be contiguous and match list order")
        if [block.order for block in self.blocks] != list(range(len(self.blocks))):
            raise ValueError("block order must be contiguous and match list order")
        segment_ids = [segment.segment_id for segment in self.raw_segments]
        if len(segment_ids) != len(set(segment_ids)):
            raise ValueError("raw segmentId values must be unique")
        block_ids = [block.block_id for block in self.blocks]
        if len(block_ids) != len(set(block_ids)):
            raise ValueError("blockId values must be unique")
        segments_by_id = {segment.segment_id: segment for segment in self.raw_segments}
        if len(self.blocks) != len(self.raw_segments):
            raise ValueError("blocks must cover every raw segment exactly once")
        for index, block in enumerate(self.blocks):
            expected_segment = self.raw_segments[index]
            segment = segments_by_id.get(block.source_segment_id)
            if segment is None:
                raise ValueError("every block must reference a raw source segment")
            if block.source_segment_id != expected_segment.segment_id:
                raise ValueError("block sequence must follow raw segment order")
            if block.locator != segment.locator:
                raise ValueError("block locator must equal its raw source segment locator")
            if block.source_text != segment.text:
                raise ValueError("block sourceText must equal its raw source segment text")
        if self.source_text != project_source_text(self.raw_segments):
            raise ValueError("sourceText must be the exact raw segment projection")
        expected_target = "\n".join(block.target_text for block in self.blocks)
        if self.target_text != expected_target:
            raise ValueError("targetText must be the exact block target projection")
        speaker_ids = [speaker.speaker_id for speaker in self.speakers]
        if len(speaker_ids) != len(set(speaker_ids)):
            raise ValueError("speakerId values must be unique")
        if self.speakers and self.diarization_engine is None:
            raise ValueError("speakers require a diarization engine")
        if any(
            segment.speaker is not None and segment.speaker not in speaker_ids
            for segment in self.raw_segments
        ):
            raise ValueError("every segment speaker must be listed in speakers")
        return self


class RuntimeArtifactDescriptor(StrictModel):
    artifact_url: NonEmptyString
    artifact_file_name: NonEmptyString
    bytes: int = Field(ge=1, le=536_870_912)
    sha256: Sha256Hex


class RuntimeRequirement(StrictModel):
    requirement_id: CaptureRequirementId
    kind: CaptureRequirementId
    display_name: NonEmptyString
    status: RuntimeRequirementStatus
    required_for: list[str]
    install_strategy: NonEmptyString
    # An optional unit adds a capability; captures that do not ask for it
    # work without it, so a host may leave it uninstalled.
    optional: bool = False
    detail: str | None = None
    artifact: RuntimeArtifactDescriptor | None = None
    # Bytes a fresh install downloads (worker archive plus model files), so a
    # host can show the size before the user agrees. Absent when the install
    # strategy has no size the runtime knows, such as winget or a manual step.
    download_bytes: int | None = Field(default=None, ge=1)
    # Present only on an installable runtime-catalog engine. A host words its
    # offer by it: install, update, or a check of the installed files.
    install_kind: RuntimeInstallKind | None = None

    @model_validator(mode="after")
    def _validate_kind(self) -> Self:
        if self.kind != self.requirement_id:
            raise ValueError("kind must equal requirementId")
        if self.install_kind is not None and self.status != RuntimeRequirementStatus.INSTALLABLE:
            raise ValueError("installKind is present only when status is installable")
        if self.install_kind == RuntimeInstallKind.REUSE and self.download_bytes is not None:
            raise ValueError("a reuse downloads nothing, so it has no downloadBytes")
        return self


class RuntimeRequirements(StrictModel):
    items: list[RuntimeRequirement]


# Requirement IDs a 0.10.x host may still send, each with the ID that replaced
# it. Spelled out here because the generated SDK models copy this module.
_RETIRED_REQUIREMENT_IDS: Final = {
    "windowsml-ocr": "text-recognition",
    "ollama-runtime": "structuring-runtime",
    "capture-ollama-model": "structuring-model",
}


# The requirements a general installation installs: every requirement id except
# the structuring model, which is chosen and installed through structuring model
# installation. Queries and results keep the full CaptureRequirementId.
InstallableRequirementId = Literal[
    "text-recognition",
    "speech-recognition",
    "speech-recognition-high-accuracy",
    "speaker-diarization",
    "vertical-japanese-reader",
    "structuring-runtime",
]


class StartRuntimeInstallation(StrictModel):
    requirement_id: InstallableRequirementId
    consent: Literal[True]

    @field_validator("requirement_id", mode="before")
    @classmethod
    def reject_retired_requirement(cls, value: object) -> object:
        replacement = _RETIRED_REQUIREMENT_IDS.get(value) if isinstance(value, str) else None
        if value == "structuring-model" or replacement == "structuring-model":
            raise ValueError(
                f"{value} is installed through structuring model installation, "
                "not general installation"
            )
        if replacement is not None:
            raise ValueError(f"{value} is retired; use {replacement}")
        return value


class StructuringModelOption(StrictModel):
    option_id: NonEmptyString
    display_name: NonEmptyString
    model_reference: NonEmptyString
    expected_digest: Sha256Hex | None = None
    download_bytes: int | None = Field(default=None, ge=1)
    profile_id: NonEmptyString
    profile_spec_sha256: Sha256Hex
    status: StructuringModelOptionStatus


class StructuringModelOptions(StrictModel):
    catalog_sha256: Sha256Hex
    items: list[StructuringModelOption]


class StartStructuringModelInstallation(StrictModel):
    option_id: NonEmptyString
    consent: Literal[True]


class StructuringModelInstallation(StrictModel):
    installation_id: str
    option_id: NonEmptyString
    status: RuntimeInstallationStatus
    progress: float = Field(ge=0, le=1)
    error: OperationFailure | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    _aware_times = field_validator("created_at", "updated_at", "completed_at")(
        lambda value: None if value is None else _require_aware(value)
    )


class StructuringModelInstallations(StrictModel):
    items: list[StructuringModelInstallation]


class RuntimeInstallation(StrictModel):
    installation_id: str
    requirement_id: CaptureRequirementId
    status: RuntimeInstallationStatus
    progress: float = Field(ge=0, le=1)
    error: OperationFailure | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    # Bytes downloaded so far out of downloadBytes, once the install has
    # started downloading. Installs without a known size never set them.
    download_bytes: int | None = Field(default=None, ge=1)
    downloaded_bytes: int | None = Field(default=None, ge=0)
    # What the installation does, fixed when it starts. The runtime starts a
    # reuse installation by itself after an application update.
    install_kind: RuntimeInstallKind | None = None

    _aware_times = field_validator("created_at", "updated_at", "completed_at")(
        lambda value: None if value is None else _require_aware(value)
    )

    @model_validator(mode="after")
    def _validate_download(self) -> Self:
        if (self.download_bytes is None) != (self.downloaded_bytes is None):
            raise ValueError("downloadBytes and downloadedBytes are set together")
        if self.install_kind == RuntimeInstallKind.REUSE and self.download_bytes is not None:
            raise ValueError("a reuse downloads nothing, so it has no downloadBytes")
        if (
            self.download_bytes is not None
            and self.downloaded_bytes is not None
            and self.downloaded_bytes > self.download_bytes
        ):
            raise ValueError("downloadedBytes cannot exceed downloadBytes")
        return self


class RuntimeInstallations(StrictModel):
    items: list[RuntimeInstallation]


class IngestionMode(StrEnum):
    FILE = "file"


class IngestionStatus(StrEnum):
    OPEN = "open"
    READY = "ready"
    CANCELLED = "cancelled"
    FAILED = "failed"


class CaptureStatus(StrEnum):
    WAITING_INPUT = "waiting_input"
    EXTRACTING = "extracting"
    AWAITING_STRUCTURING = "awaiting_structuring"
    STRUCTURING = "structuring"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CaptureEventType(StrEnum):
    ACCEPTED = "accepted"
    INPUT_CHECKPOINT = "input_checkpoint"
    HEARTBEAT = "heartbeat"
    SEGMENT = "segment"
    CHECKPOINT = "checkpoint"
    RESYNC_REQUIRED = "resync_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OpenIngestion(StrictModel):
    protocol_version: Literal["2"] = "2"
    kind: CaptureSourceKind
    mode: IngestionMode = IngestionMode.FILE
    client_request_id: NonEmptyString
    file_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    media_type: NonEmptyString
    total_bytes: int = Field(gt=0)
    source_sha256: Sha256Hex | None = None


class Ingestion(StrictModel):
    protocol_version: Literal["2"] = "2"
    kind: CaptureSourceKind
    ingestion_id: NonEmptyString
    status: IngestionStatus
    file_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    media_type: NonEmptyString
    total_bytes: int = Field(gt=0)
    received_bytes: int = Field(ge=0)
    contiguous_bytes: int = Field(ge=0)
    next_chunk_index: int = Field(ge=0)
    next_offset: int = Field(ge=0)
    source_sha256: Sha256Hex | None = None
    finalized_sha256: Sha256Hex | None = None
    expires_at: datetime

    _aware_expires_at = field_validator("expires_at")(_require_aware)

    @model_validator(mode="after")
    def validate_progress(self) -> Self:
        if self.received_bytes > self.total_bytes:
            raise ValueError("receivedBytes must not exceed totalBytes")
        if self.contiguous_bytes > self.received_bytes:
            raise ValueError("contiguousBytes must not exceed receivedBytes")
        if self.next_offset != self.contiguous_bytes:
            raise ValueError("nextOffset must equal contiguousBytes")
        if self.status is IngestionStatus.READY:
            if self.received_bytes != self.total_bytes or self.finalized_sha256 is None:
                raise ValueError("ready ingestion must be complete and checksummed")
        return self


class StartCapture(StrictModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    protocol_version: Literal["2"] = "2"
    client_request_id: NonEmptyString
    ingestion_id: NonEmptyString
    structuring_mode: StructuringMode
    target_language: str | None = None
    start_policy: Literal["eager"] = "eager"
    pdf_page_numbers: list[PdfPageNumber] | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description=(
            "PDF only: the source pages to read, one-based, ascending and without "
            "duplicates, for example [3, 7, 8, 20]. OCR results keep these page "
            "numbers. Omit it to read every page."
        ),
    )
    # Recordings only: label who speaks each segment. Needs the speaker-diarization
    # unit, and the capture reports no partial transcript while it runs.
    identify_speakers: bool = False
    # Recordings only: run speech recognition on the GPU, without CPU fallback, even
    # when the runtime would otherwise prefer the CPU. The capture fails with
    # speech_recognition_gpu_unavailable when it cannot. Speaker diarization is unaffected.
    require_speech_recognition_gpu: bool = Field(default=False, strict=True)
    # Recordings only: the language spoken in the recording. Omit it for Chinese, the
    # speech model's default.
    spoken_language: SpokenLanguage | None = None
    expected_terms: ExpectedTerms | None = Field(
        default=None,
        repr=False,
        exclude_if=lambda value: value is None,
        description=(
            "Expected terms likely to occur in this Chinese recording (zh or omitted language). "
            "Supply 1 to 20 distinct terms, each 1 to 64 characters, without surrounding "
            "whitespace, control characters or line breaks; terms are checked as sent, never "
            "trimmed. The item pattern approximates the character rule; the runtime validator "
            "is the authority. The effect was measured only on Chinese. "
            "Omit or send null to use no terms."
        ),
    )

    @field_validator("target_language")
    @classmethod
    def validate_target_language(cls, value: str | None) -> str | None:
        if value is not None and not 1 <= len(value) <= 64:
            raise ValueError("targetLanguage must be 1 to 64 characters")
        return value

    @field_validator("pdf_page_numbers")
    @classmethod
    def validate_pdf_page_numbers(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and not _ascending_page_numbers(value):
            raise ValueError("pdfPageNumbers must be ascending without duplicates")
        return value


class FinalizeIngestion(StrictModel):
    protocol_version: Literal["2"] = "2"
    total_bytes: int = Field(gt=0)
    sha256: Sha256Hex


class OperationFailure(StrictModel):
    code: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    stage: NonEmptyString | None = None
    retryable: bool = False


class OcrProjectionStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


class OcrPageStatus(StrEnum):
    RECOGNIZED = "recognized"
    EMPTY = "empty"
    FAILED = "failed"


class OcrProvenanceStatus(StrEnum):
    RESOLVED = "resolved"
    UNAVAILABLE = "unavailable"


class OcrProvenanceUnavailableReason(StrEnum):
    MODEL_UNAVAILABLE = "model_unavailable"
    WORKER_CRASHED = "worker_crashed"
    WORKER_TIMEOUT = "worker_timeout"
    PROTOCOL_FAILURE = "protocol_failure"


class OcrProvenanceResolved(StrictModel):
    """Concrete OCR identity available after model/provider resolution."""

    status: Literal["resolved"]
    engine: Literal["text-recognition"]
    model: NonEmptyString
    model_digest: EngineDigest = Field(json_schema_extra={"not": {"const": "sha256:" + "0" * 64}})
    device: NonEmptyString
    profile_id: NonEmptyString
    profile_spec_sha256: Sha256Hex

    @field_validator("model_digest")
    @classmethod
    def reject_unknown_model_digest(cls, value: str) -> str:
        if value == "sha256:" + "0" * 64:
            raise ValueError("modelDigest must identify a resolved model")
        return value


class OcrProvenanceUnavailable(StrictModel):
    """Profile identity retained when model identity is not yet available."""

    status: Literal["unavailable"]
    profile_id: NonEmptyString
    profile_spec_sha256: Sha256Hex
    reason: OcrProvenanceUnavailableReason


OcrProvenancePayload = Annotated[
    OcrProvenanceResolved | OcrProvenanceUnavailable,
    Field(discriminator="status"),
]


class OcrProvenance(RootModel[OcrProvenancePayload]):
    """Discriminated OCR provenance without fake model/device placeholders."""

    root: OcrProvenancePayload

    def __init__(self, root: OcrProvenancePayload | None = None, **data: Any) -> None:
        if root is None:
            # mypy cannot type an Annotated union as TypeAdapter's argument;
            # the adapter's own type parameter states what it validates.
            payload_type: Any = OcrProvenancePayload
            adapter = TypeAdapter[OcrProvenanceResolved | OcrProvenanceUnavailable](payload_type)
            root = adapter.validate_python(data)
        elif data:
            raise TypeError("OcrProvenance accepts either root or wire fields, not both")
        elif isinstance(root, OcrProvenance):
            root = root.root
        super().__init__(root=root)

    @property
    def status(self) -> Literal["resolved", "unavailable"]:
        return self.root.status

    @property
    def is_resolved(self) -> bool:
        return isinstance(self.root, OcrProvenanceResolved)

    @property
    def profile_id(self) -> str:
        return self.root.profile_id

    @property
    def profile_spec_sha256(self) -> str:
        return self.root.profile_spec_sha256

    @property
    def reason(self) -> OcrProvenanceUnavailableReason:
        if not isinstance(self.root, OcrProvenanceUnavailable):
            raise AttributeError("resolved OCR provenance has no unavailable reason")
        return self.root.reason

    @property
    def engine(self) -> str:
        if not isinstance(self.root, OcrProvenanceResolved):
            raise AttributeError("unavailable OCR provenance has no engine")
        return self.root.engine

    @property
    def model(self) -> str:
        if not isinstance(self.root, OcrProvenanceResolved):
            raise AttributeError("unavailable OCR provenance has no model")
        return self.root.model

    @property
    def model_digest(self) -> str:
        if not isinstance(self.root, OcrProvenanceResolved):
            raise AttributeError("unavailable OCR provenance has no model digest")
        return self.root.model_digest

    @property
    def device(self) -> str:
        if not isinstance(self.root, OcrProvenanceResolved):
            raise AttributeError("unavailable OCR provenance has no device")
        return self.root.device


class OcrRaster(StrictModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    scale: float = Field(gt=0, le=8)
    coordinate_system: Literal["pixel"]


class OcrPoint(StrictModel):
    """One predictor-input pixel coordinate in polygon order."""

    x: float = Field(ge=0)
    y: float = Field(ge=0)

    @field_validator("x", "y")
    @classmethod
    def validate_coordinate(cls, value: float) -> float:
        if not math.isfinite(value) or value < 0:
            raise ValueError("OCR polygon coordinates must be finite and non-negative")
        return value


class OcrBox(StrictModel):
    """A text region retaining the predictor polygon without rectangle loss."""

    polygon: list[OcrPoint] = Field(min_length=4, max_length=256)
    text: ProjectedText
    confidence: float | None = Field(..., ge=0, le=1)

    @field_validator("confidence")
    @classmethod
    def validate_confidence(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("OCR box confidence must be finite")
        return value

    @property
    def x(self) -> int:
        return math.floor(min(point.x for point in self.polygon))

    @property
    def y(self) -> int:
        return math.floor(min(point.y for point in self.polygon))

    @property
    def width(self) -> int:
        return max(1, math.ceil(max(point.x for point in self.polygon)) - self.x)

    @property
    def height(self) -> int:
        return max(1, math.ceil(max(point.y for point in self.polygon)) - self.y)


class OcrTextPosition(StrictModel):
    """A place in the recognized text of a page: a text box, and a place between its characters."""

    box_index: int = Field(ge=0, description="Counts from 0 in the boxes of the same page.")
    offset: int = Field(
        ge=0,
        description=(
            "The place is before the character with this number in the text of that box, "
            "counted from 0; the length of the text is the place after its last character. "
            "Counted in Unicode code points. A JavaScript string counts UTF-16 units, where "
            "characters outside the Basic Multilingual Plane take two."
        ),
    )


class OcrUnwrittenLine(StrictModel):
    """A printed horizontal line beside text, with nothing written on it.

    Such a line may be a blank to fill in, the line of a form field, the rule above a
    footnote or a rule of a table: what it is for is the host's decision.
    """

    start: OcrPoint = Field(
        description="The end that comes first in reading direction, on the page as given."
    )
    end: OcrPoint = Field(description="The other end of the line, on the page as given.")
    text_position: OcrTextPosition | None = Field(
        ...,
        description="Where the line stands in the recognized text; null without text on its row.",
    )


class OcrPageProjection(StrictModel):
    # Recognized pages carry the pipeline's arithmetic-mean score rounded to
    # four decimal places, or 0.0 when text is legal without numeric region
    # scores. None is reserved for empty and failed pages on the wire.
    page: int = Field(ge=1)
    status: OcrPageStatus
    raster: OcrRaster
    text: Annotated[str, StringConstraints(max_length=8_000_000)] = ""
    boxes: list[OcrBox] = Field(default_factory=list, max_length=100_000)
    # ``null`` is a terminal empty/failed-page value; recognized pages are
    # validated below and receive either the rounded mean or the no-score 0.0.
    confidence: float | None = Field(default=None, ge=0, le=1)
    unwritten_lines: list[OcrUnwrittenLine] = Field(
        default_factory=list,
        max_length=MAX_UNWRITTEN_LINES,
        description=(
            "Printed horizontal lines beside text with nothing written on them, in the order "
            "of the text they stand at; those without a textPosition come last. The text and "
            "the boxes do not contain them. An empty list does not say that the page has none: "
            "vertical text, light text on a dark ground and small letters are not judged."
        ),
    )
    provenance: OcrProvenance
    failure: OperationFailure | None = None

    @model_validator(mode="after")
    def validate_page_payload(self) -> Self:
        if self.status is not OcrPageStatus.FAILED and not self.provenance.is_resolved:
            raise ValueError("recognized and empty OCR pages require resolved provenance")
        raster = self.raster
        for box in self.boxes:
            if any(point.x > raster.width or point.y > raster.height for point in box.polygon):
                raise ValueError("OCR polygon must stay inside the raw raster bounds")
        self._validate_unwritten_lines()
        if self.status is OcrPageStatus.RECOGNIZED:
            if not self.text.strip() or self.failure is not None or self.confidence is None:
                raise ValueError("recognized OCR pages require text, confidence, and no failure")
        elif self.status is OcrPageStatus.EMPTY:
            if (
                self.text.strip()
                or self.boxes
                or self.confidence is not None
                or self.failure is not None
            ):
                raise ValueError(
                    "empty OCR pages must not contain text, boxes, confidence, or failure"
                )
        else:
            if (
                self.text.strip()
                or self.boxes
                or self.confidence is not None
                or self.failure is None
            ):
                raise ValueError("failed OCR pages require only a typed failure")
        return self

    def _validate_unwritten_lines(self) -> None:
        if self.unwritten_lines and self.status is not OcrPageStatus.RECOGNIZED:
            raise ValueError("only recognized OCR pages have unwritten lines")
        for line in self.unwritten_lines:
            if any(
                point.x > self.raster.width or point.y > self.raster.height
                for point in (line.start, line.end)
            ):
                raise ValueError("unwritten lines must stay inside the raw raster bounds")
            position = line.text_position
            if position is not None and (
                position.box_index >= len(self.boxes)
                or position.offset > len(self.boxes[position.box_index].text)
            ):
                raise ValueError("unwritten lines must stand in the text of a box of their page")


class CaptureOcrProjection(StrictModel):
    """The page-addressable OCR result of a capture.

    Each page carries its source page number, in ascending order: every page of
    the source, or exactly the pages the capture's pdfPageNumbers selected.
    """

    api_version: Literal["2.0"]
    schema_version: Literal["3"]
    capture_id: NonEmptyString
    status: OcrProjectionStatus
    source: CaptureSource | None = None
    # The wire projection always carries a page collection, including the
    # empty collection used by a failed run before a safe page count exists.
    # Requiring the member here keeps JSON Schema and runtime construction
    # semantics aligned while still allowing ``pages=[]``.
    pages: list[OcrPageProjection] = Field(..., max_length=500)
    processed_page_count: int = Field(ge=0, le=500)
    runtime_version: RuntimeVersionText
    contract_set_sha256: Sha256Hex
    provenance: OcrProvenance
    warnings: list[WarningText] = Field(default_factory=list, max_length=1_000)
    failure: OperationFailure | None = None
    created_at: datetime

    _aware_created_at = field_validator("created_at")(_require_aware)

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        if self.processed_page_count != len(self.pages):
            raise ValueError("processedPageCount must equal the number of OCR pages")
        if not _ascending_page_numbers([page.page for page in self.pages]):
            raise ValueError("OCR pages must be in ascending source page order")
        if self.status is OcrProjectionStatus.COMPLETED:
            if not self.pages or self.failure is not None or self.source is None:
                raise ValueError(
                    "completed OCR projections require pages, source, provenance, and no failure"
                )
            if not self.provenance.is_resolved:
                raise ValueError("completed OCR projections require resolved provenance")
            if any(page.status is OcrPageStatus.FAILED for page in self.pages):
                raise ValueError("completed OCR projections must not contain failed pages")
            if any(
                page.provenance is None or page.provenance != self.provenance for page in self.pages
            ):
                raise ValueError(
                    "completed OCR pages require provenance matching the document provenance"
                )
        elif self.failure is None:
            raise ValueError("failed OCR projections require a typed failure")
        for page in self.pages:
            if page.provenance != self.provenance:
                raise ValueError("page OCR provenance must match document provenance")
        return self


class ReportStructuringFailure(StrictModel):
    protocol_version: Literal["2"] = "2"
    code: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


_DOCUMENT_KINDS = frozenset({CaptureSourceKind.PDF, CaptureSourceKind.IMAGE})


def _validate_capture_progress(
    kind: CaptureSourceKind,
    *,
    pages_done: int | None,
    pages_total: int | None,
    duration_ms: int | None,
    covered_until_ms: int | None,
) -> None:
    """Page counts belong to documents and come as a pair; media times to audio."""

    if (pages_done is None) != (pages_total is None):
        raise ValueError("pagesDone and pagesTotal are set together")
    if pages_total is not None:
        if kind not in _DOCUMENT_KINDS:
            raise ValueError("pagesDone and pagesTotal are only for document captures")
        if pages_done is not None and pages_done > pages_total:
            raise ValueError("pagesDone cannot exceed pagesTotal")
    if (duration_ms is not None or covered_until_ms is not None) and (
        kind is not CaptureSourceKind.RECORDING
    ):
        raise ValueError("durationMs and coveredUntilMs are only for recordings")


class CaptureOperation(StrictModel):
    protocol_version: Literal["2"] = "2"
    capture_id: NonEmptyString
    ingestion_id: NonEmptyString
    kind: CaptureSourceKind
    status: CaptureStatus
    progress: float | None = Field(default=None, ge=0, le=1)
    partial_revision: int = Field(ge=0)
    last_event_sequence: int = Field(ge=0)
    source: CaptureSource | None = None
    error: OperationFailure | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    # Document captures: pages done out of the pages to process (the selected
    # PDF pages, 1 for an image), set together once that count is known.
    pages_total: int | None = Field(default=None, ge=1)
    pages_done: int | None = Field(default=None, ge=0)
    # Audio captures: the media length once probed, and how far transcription
    # has got (the coveredUntilMs the partial and events carry).
    duration_ms: int | None = Field(default=None, ge=0)
    covered_until_ms: int | None = Field(default=None, ge=0)

    _aware_times = field_validator("created_at", "updated_at", "completed_at")(
        lambda value: None if value is None else _require_aware(value)
    )

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        terminal = {
            CaptureStatus.COMPLETED,
            CaptureStatus.FAILED,
            CaptureStatus.CANCELLED,
        }
        if (self.status in terminal) != (self.completed_at is not None):
            raise ValueError("terminal streaming captures must have completedAt")
        _validate_capture_progress(
            self.kind,
            pages_done=self.pages_done,
            pages_total=self.pages_total,
            duration_ms=self.duration_ms,
            covered_until_ms=self.covered_until_ms,
        )
        return self


class CaptureResult(StrictModel):
    operation: CaptureOperation
    raw: RawCapture
    result: CaptureDocument

    @model_validator(mode="after")
    def validate_source_identity(self) -> Self:
        if self.raw.source != self.result.source:
            raise ValueError("raw and structured result source identity must match")
        if self.operation.source is not None and self.operation.source != self.raw.source:
            raise ValueError("operation and result source identity must match")
        return self


class PartialCapture(StrictModel):
    protocol_version: Literal["2"] = "2"
    capture_id: NonEmptyString
    source: CaptureSource
    revision: int = Field(ge=0)
    # Recordings only: how far transcription has got. Absent for a document,
    # and for a recording whose coverage is unknown.
    covered_until_ms: int | None = Field(default=None, ge=0)
    segments: list[RawCaptureSegment] = Field(default_factory=list, max_length=10_000)
    source_text: Annotated[str, StringConstraints(max_length=8_000_000)] = ""
    extraction_engine: CaptureEngine | None = None
    updated_at: datetime

    _aware_updated_at = field_validator("updated_at")(_require_aware)

    @model_validator(mode="after")
    def validate_projection(self) -> Self:
        if [segment.order for segment in self.segments] != list(range(len(self.segments))):
            raise ValueError("partial segment order must be contiguous")
        expected_text = project_source_text(self.segments) if self.segments else ""
        if self.source_text != expected_text:
            raise ValueError("sourceText must be the exact partial segment projection")
        return self


class CaptureEvent(StrictModel):
    protocol_version: Literal["2"] = "2"
    event_id: NonEmptyString
    sequence: int = Field(ge=0)
    capture_id: NonEmptyString
    kind: CaptureSourceKind
    event_type: CaptureEventType
    stage: NonEmptyString
    progress: float | None = Field(default=None, ge=0, le=1)
    partial_revision: int | None = Field(default=None, ge=0)
    covered_until_ms: int | None = Field(default=None, ge=0)
    segments: list[RawCaptureSegment] = Field(default_factory=list, max_length=1_000)
    error: OperationFailure | None = None
    created_at: datetime
    # The operation's page and media progress, on the events that change it.
    pages_done: int | None = Field(default=None, ge=0)
    pages_total: int | None = Field(default=None, ge=1)
    duration_ms: int | None = Field(default=None, ge=0)

    _aware_created_at = field_validator("created_at")(_require_aware)

    @model_validator(mode="after")
    def validate_event_payload(self) -> Self:
        if self.event_type is CaptureEventType.SEGMENT and not self.segments:
            raise ValueError("segment events must contain at least one segment")
        if self.event_type is CaptureEventType.FAILED and self.error is None:
            raise ValueError("failed events must contain an error")
        if self.event_type is not CaptureEventType.FAILED and self.error is not None:
            raise ValueError("only failed events may contain an error")
        _validate_capture_progress(
            self.kind,
            pages_done=self.pages_done,
            pages_total=self.pages_total,
            duration_ms=self.duration_ms,
            # Events carried coveredUntilMs before kinds were checked, so
            # only the fields added with the kind rule follow it.
            covered_until_ms=None,
        )
        return self


class RuntimeCapabilities(StrictModel):
    """What this runtime accepts: capture kinds, structuring modes and upload limits."""

    capture_kinds: list[CaptureSourceKind] = Field(min_length=1)
    structuring_modes: list[StructuringMode] = Field(min_length=1)
    supports_cancellation: bool
    supports_raw_diagnostics: bool
    max_upload_bytes: int = Field(gt=0)
    max_chunk_bytes: int = Field(gt=0, le=4 * 1024 * 1024)
    checkpoint_interval_ms: int = Field(gt=0)
    heartbeat_interval_ms: int = Field(gt=0)
    stall_timeout_ms: int = Field(gt=0)
    # Whether the packaged decoder that transcribes a finalized recording window
    # by window, publishing partial results as it goes, can load in this runtime.
    supports_progressive_recording: bool


class OcrComputePreflight(StrictModel):
    """Runtime-owned pre-OCR compute selection and user-notice contract."""

    model_config = ConfigDict(json_schema_extra=_runtime_version_is_always_sent)

    api_version: Literal["2.0"] = API_VERSION
    schema_version: Literal["1"] = "1"
    service: Literal["capture-runtime"] = "capture-runtime"
    runtime_version: RuntimeVersionText
    contract_set_version: Literal["2"] = "2"
    contract_set_sha256: Sha256Hex
    # The worker computes this digest from its own executable. It is absent
    # for the setup-time decision seam before a worker is installed, while
    # production engine-manager probes require it to match the catalog.
    worker_sha256: Sha256Hex | None = None
    mode: OcrComputeMode
    adapter_class: OcrAdapterClass
    reason_code: OcrComputeReasonCode | None = None
    user_notice_required: bool
    notice_code: OcrComputeNoticeCode | None = None

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        if self.mode is OcrComputeMode.GPU:
            if (
                self.reason_code is not None
                or self.user_notice_required
                or self.notice_code is not None
            ):
                raise ValueError("gpu cannot carry a fallback reason or notice")
        elif (
            self.reason_code is None
            or not self.user_notice_required
            or self.notice_code is not OcrComputeNoticeCode.CPU_FALLBACK
        ):
            raise ValueError("cpu-fallback requires a reason and user notice")
        return self


class RuntimeReady(StrictModel):
    """General v2 readiness payload shared by runtime clients."""

    model_config = ConfigDict(json_schema_extra=_runtime_version_is_always_sent)

    ready: bool
    service: Literal["capture-runtime"] = "capture-runtime"
    api_version: Literal["2.0"] = API_VERSION
    runtime_version: RuntimeVersionText
    capture_document_schema_version: Literal["2"] = CAPTURE_DOCUMENT_SCHEMA_VERSION
    capture_document_schema_sha256: Sha256Hex | None = None
    contract_set_version: Literal["2"] = "2"
    capabilities: RuntimeCapabilities
    ocr_compute: OcrComputePreflight | None = None
    message: str | None = None


class ErrorBody(StrictModel):
    code: NonEmptyString
    message: NonEmptyString
    details: dict[str, Any] | None = None


class ErrorEnvelope(StrictModel):
    error: ErrorBody
