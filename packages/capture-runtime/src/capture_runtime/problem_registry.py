"""Canonical remote error metadata for the Capture Runtime wire contract.

Two catalogues: HTTP problems (`problems`), the codes of error responses, and
job failure codes (`failureCodes`), the codes of the `error` a failed capture
or installation reports. A code is in both only when both paths emit it.

The HTTP adapters may choose the safe message/details for a particular
request, but they must not invent a second error taxonomy.  This small module
contains the immutable registry primitives; the runtime contract-set builder
owns the concrete release catalogs and serializes them into the discovery bundle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from capture_runtime.processing_error import CaptureProcessingError


class ProblemRegistryError(ValueError):
    """Raised when a problem catalog contains invalid or duplicate entries."""


@dataclass(frozen=True, slots=True)
class ProblemDefinition:
    """Machine-readable metadata for one remote error code."""

    code: str
    status: int
    message: str
    category: str
    retryable: bool = False
    details_schema: str | None = "ErrorDetails"

    def __post_init__(self) -> None:
        if not self.code or self.code != self.code.strip():
            raise ProblemRegistryError("problem code must be a non-empty trimmed string")
        if not (100 <= self.status <= 599):
            raise ProblemRegistryError(f"problem {self.code!r} has an invalid HTTP status")
        if not self.message or self.message != self.message.strip():
            raise ProblemRegistryError(f"problem {self.code!r} has an invalid message")
        if not self.category or self.category != self.category.strip():
            raise ProblemRegistryError(f"problem {self.code!r} has an invalid category")

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "status": self.status,
            "message": self.message,
            "category": self.category,
            "retryable": self.retryable,
            "detailsSchema": self.details_schema,
        }


class ProblemRegistry:
    """Immutable lookup and deterministic serialization for problem entries."""

    def __init__(
        self,
        definitions: Mapping[str, ProblemDefinition] | Iterable[ProblemDefinition],
    ) -> None:
        if isinstance(definitions, Mapping):
            values = list(definitions.values())
            keys = list(definitions.keys())
            if any(key != definition.code for key, definition in zip(keys, values, strict=True)):
                raise ProblemRegistryError("problem mapping keys must match definition codes")
        else:
            values = list(definitions)
        ordered: dict[str, ProblemDefinition] = {}
        for definition in values:
            if not isinstance(definition, ProblemDefinition):
                raise ProblemRegistryError(
                    "problem registry entries must be ProblemDefinition values"
                )
            if definition.code in ordered:
                raise ProblemRegistryError(f"duplicate problem code: {definition.code}")
            ordered[definition.code] = definition
        self._definitions = MappingProxyType({code: ordered[code] for code in sorted(ordered)})

    @property
    def definitions(self) -> Mapping[str, ProblemDefinition]:
        return self._definitions

    def get(self, code: str) -> ProblemDefinition | None:
        return self._definitions.get(code)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [definition.as_dict() for definition in self._definitions.values()]


def _definition(
    code: str,
    status: int,
    message: str,
    category: str = "remote",
    *,
    retryable: bool = False,
) -> ProblemDefinition:
    return ProblemDefinition(
        code=code,
        status=status,
        message=message,
        category=category,
        retryable=retryable,
    )


# One deterministic catalog is shared by every v2 route and by discovery.
DEFAULT_PROBLEM_REGISTRY = ProblemRegistry(
    [
        _definition("unauthorized", 401, "A valid Bearer token is required.", "authentication"),
        _definition("invalid_host", 400, "Request Host is not allowed.", "request"),
        _definition("origin_not_allowed", 403, "Request Origin is not allowed.", "authorization"),
        _definition("invalid_content_length", 400, "Content-Length is invalid.", "request"),
        _definition(
            "candidate_too_large", 413, "Structured candidate exceeds the size limit.", "request"
        ),
        _definition("validation_error", 422, "Request validation failed.", "validation"),
        _definition(
            "idempotency_conflict",
            409,
            "Idempotency key conflicts with an existing request.",
            "conflict",
        ),
        _definition(
            "capture_ingestion_mismatch",
            409,
            "The same capture used a different ingestion of the same source.",
            "conflict",
        ),
        _definition("capture_not_found", 404, "Capture operation was not found.", "not_found"),
        _definition("raw_unavailable", 409, "Raw extraction is not available.", "conflict"),
        _definition(
            "ocr_unavailable", 409, "Canonical OCR projection is not available.", "conflict"
        ),
        _definition("result_unavailable", 409, "Structured result is not available.", "conflict"),
        _definition(
            "invalid_structure",
            422,
            "Candidate failed strict schema or provenance validation.",
            "validation",
        ),
        _definition(
            "invalid_capture_state",
            409,
            "Capture is not in a state that accepts this operation.",
            "conflict",
        ),
        _definition("ingestion_not_found", 404, "Ingestion was not found.", "not_found"),
        _definition("invalid_chunk_headers", 422, "Chunk headers are invalid.", "validation"),
        _definition("chunk_too_large", 413, "Chunk exceeds the configured size limit.", "request"),
        _definition(
            "chunk_total_conflict", 409, "Chunk total does not match ingestion size.", "conflict"
        ),
        _definition(
            "chunk_length_mismatch", 422, "Chunk length does not match Content-Range.", "validation"
        ),
        _definition(
            "chunk_checksum_mismatch", 409, "Chunk checksum does not match the body.", "conflict"
        ),
        _definition(
            "chunk_conflict", 409, "Chunk conflicts with existing ingestion state.", "conflict"
        ),
        _definition("chunk_out_of_order", 409, "Chunk is out of order.", "conflict"),
        _definition("chunk_rejected", 409, "Chunk was rejected.", "conflict"),
        _definition(
            "ingestion_finalize_rejected", 409, "Ingestion finalization was rejected.", "conflict"
        ),
        _definition(
            "ingestion_delete_rejected", 409, "Ingestion deletion was rejected.", "conflict"
        ),
        _definition(
            "partial_unavailable",
            409,
            "Progressive partial capture is not available yet.",
            "conflict",
        ),
        _definition(
            "invalid_event_cursor", 422, "Last-Event-ID must be an integer cursor.", "validation"
        ),
        _definition(
            "requirement_disabled",
            422,
            "The requested runtime requirement is disabled.",
            "validation",
        ),
        _definition(
            "requirement_not_found",
            404,
            "The requested runtime requirement is unknown.",
            "not_found",
        ),
        _definition(
            "requirement_not_uninstallable",
            422,
            "The requested runtime requirement is not an engine that can be uninstalled.",
            "validation",
        ),
        _definition(
            "requirement_in_use",
            409,
            "The requirement cannot be uninstalled while an installation or capture is active.",
            "conflict",
            retryable=True,
        ),
        _definition("uninstall_failed", 500, "The requirement could not be uninstalled."),
        _definition(
            "requirement_unavailable",
            503,
            "The requested runtime requirement is unavailable.",
            retryable=True,
        ),
        _definition(
            "model_option_unknown", 422, "The model option is not allowlisted.", "validation"
        ),
        _definition("installation_not_found", 404, "Installation job was not found.", "not_found"),
        _definition(
            "structuring_invalid_output",
            422,
            "Structuring provider returned invalid output.",
            "validation",
        ),
        _definition(
            "structuring_session_not_found",
            404,
            "Structuring session was not found.",
            "not_found",
        ),
        _definition(
            "structuring_batch_not_found",
            404,
            "Structuring batch was not found.",
            "not_found",
        ),
        _definition(
            "structuring_batch_digest_conflict",
            409,
            "Structuring batch digest does not match the advertised batch.",
            "conflict",
        ),
        _definition(
            "structuring_session_corrupt",
            500,
            "Structuring session state is corrupt.",
            "integrity",
        ),
        _definition(
            "contract_bundle_not_found", 404, "Contract bundle was not found.", "not_found"
        ),
        _definition(
            "contract_bundle_integrity", 500, "Contract bundle integrity failed.", "integrity"
        ),
        _definition("not_found", 404, "Resource was not found.", "not_found"),
        _definition("http_400", 400, "Request failed.", "request"),
        _definition("http_404", 404, "Resource was not found.", "not_found"),
        _definition("http_409", 409, "Request failed.", "conflict"),
        _definition("http_415", 415, "Request failed.", "validation"),
        _definition("http_422", 422, "Request failed.", "validation"),
    ]
)


@dataclass(frozen=True, slots=True)
class FailureCodeDefinition:
    """One code a failed job reports, and whether trying the job again can succeed.

    `retryable` is true when trying the same job again, without changing its
    input or the environment, may succeed: the cause is transient by nature (a
    busy or interrupted resource, a timeout on something that normally
    answers, a cancelled dependency). It is false when the same input fails the
    same way, and when the cause cannot be told: a host that does not retry
    loses less than one that retries a failure for ever. `None` means each
    failure states the value where it fails; the entry's comment says why.

    The value is runtime knowledge, not part of the wire entry: a failure
    carries it in its own `retryable` field.
    """

    code: str
    message: str
    retryable: bool | None

    def __post_init__(self) -> None:
        if not self.code or self.code != self.code.strip():
            raise ProblemRegistryError("failure code must be a non-empty trimmed string")
        if not self.message or self.message != self.message.strip():
            raise ProblemRegistryError(f"failure code {self.code!r} has an invalid message")

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


class FailureCodeRegistry:
    """Immutable, deterministically ordered job failure codes."""

    def __init__(self, definitions: Iterable[FailureCodeDefinition]) -> None:
        ordered: dict[str, FailureCodeDefinition] = {}
        for definition in definitions:
            if definition.code in ordered:
                raise ProblemRegistryError(f"duplicate failure code: {definition.code}")
            ordered[definition.code] = definition
        self._definitions = MappingProxyType({code: ordered[code] for code in sorted(ordered)})

    @property
    def definitions(self) -> Mapping[str, FailureCodeDefinition]:
        return self._definitions

    def get(self, code: str) -> FailureCodeDefinition | None:
        return self._definitions.get(code)

    def retryable(self, code: str) -> bool:
        """The registered value of a code whose failures are all alike."""

        definition = self._definitions.get(code)
        if definition is None:
            raise ProblemRegistryError(f"unknown failure code: {code}")
        if definition.retryable is None:
            raise ProblemRegistryError(f"failure code {code!r} states retryable per failure")
        return definition.retryable

    def as_dicts(self) -> list[dict[str, Any]]:
        return [definition.as_dict() for definition in self._definitions.values()]


def _failure(code: str, message: str, *, retryable: bool | None) -> FailureCodeDefinition:
    return FailureCodeDefinition(code=code, message=message, retryable=retryable)


# Every code the runtime puts in a failed capture's, installation's or model
# installation's `error`, and in an OCR projection's failures, with whether
# trying again can succeed (see FailureCodeDefinition). A host's own
# structuring failure report keeps the code the host chose.
DEFAULT_FAILURE_CODE_REGISTRY = FailureCodeRegistry(
    [
        # Capture: input and request. The source and the request decide these.
        _failure(
            "ingestion_source_unavailable",
            "The ingested source is unavailable.",
            # The stored source is gone after a restart, or could not be
            # opened; the same capture reads the same file again.
            retryable=False,
        ),
        _failure(
            "unsupported_media_type",
            "The source content is not a supported kind.",
            retryable=False,
        ),
        _failure(
            "source_kind_mismatch",
            "The source content does not match its declared kind.",
            retryable=False,
        ),
        _failure(
            "invalid_expected_terms",
            "Expected terms are only valid for Chinese recordings.",
            retryable=False,
        ),
        _failure(
            "invalid_pdf_page_selection", "The PDF page selection is invalid.", retryable=False
        ),
        _failure(
            "invalid_speaker_identification",
            "Speakers are identified only in recordings.",
            retryable=False,
        ),
        _failure(
            "invalid_spoken_language",
            "A spoken language is valid only for recordings.",
            retryable=False,
        ),
        _failure(
            "invalid_speech_recognition_gpu_requirement",
            "GPU speech recognition can only be required for recordings.",
            retryable=False,
        ),
        _failure(
            "speech_recognition_gpu_unavailable",
            "Speech recognition cannot run on a GPU.",
            retryable=False,
        ),
        # Capture: extraction
        _failure(
            "capture_interrupted",
            "The capture was interrupted.",
            # Its task was stopped from outside, neither by a cancel request
            # nor by the runtime stopping.
            retryable=True,
        ),
        _failure(
            "extraction_failed",
            "Capture extraction failed.",
            # An error no other code names; its cause cannot be told.
            retryable=False,
        ),
        _failure(
            "extraction_output_invalid",
            "Extraction output failed strict validation.",
            retryable=False,
        ),
        _failure(
            "extraction_runtime_unavailable",
            "This runtime has no extractor for the capture kind.",
            retryable=False,
        ),
        _failure(
            "requirement_unavailable",
            "A runtime requirement the capture needs is unavailable.",
            # Per failure: an engine check that timed out can pass the next
            # time; an engine or speech model that is not installed and ready
            # needs an installation; an unavailable structuring provider has
            # causes of both kinds and is not. An OCR capture reports its
            # engine causes as ocr_runtime_unavailable.
            retryable=None,
        ),
        _failure(
            "speech_recognition_worker_failed",
            "The speech recognition worker failed.",
            # The worker's failure does not say whether its cause is transient;
            # a worker that ran out of memory reports
            # speech_recognition_memory_exhausted instead.
            retryable=False,
        ),
        _failure(
            "speech_recognition_memory_exhausted",
            "Speech recognition ran out of memory.",
            # The speech recognition worker, with or without speaker
            # identification, could not get the memory it needed: the system's
            # commit limit was reached (Windows error 1455), an allocation
            # failed, or the GPU ran out of memory where no CPU fallback
            # applies. Memory other programs held can be free the next time.
            retryable=True,
        ),
        _failure(
            "speaker_identification_worker_failed",
            "The speaker identification worker failed.",
            # The worker's failure does not say whether its cause is transient.
            retryable=False,
        ),
        _failure(
            "worker_failed",
            "A worker operation failed.",
            # The recording is longer than the runtime's audio limit.
            retryable=False,
        ),
        _failure("ocr_source_preflight_failed", "OCR source preflight failed.", retryable=False),
        _failure(
            "ocr_page_failed",
            "OCR page processing failed.",
            # A failed page fails the capture as ocr_worker_failed.
            retryable=False,
        ),
        _failure(
            "ocr_worker_failed",
            "The OCR worker failed before completing all pages.",
            # The worker's failure does not say whether its cause is transient.
            retryable=False,
        ),
        _failure(
            "ocr_worker_protocol",
            "The OCR worker returned an invalid response.",
            retryable=False,
        ),
        _failure(
            "ocr_worker_timeout",
            "The OCR worker timed out before completing all pages.",
            retryable=True,
        ),
        _failure(
            "ocr_runtime_unavailable",
            "The OCR runtime was unavailable before completing all pages.",
            # One code for an engine that is not installed and ready, a
            # compute plan that is unavailable or no longer valid, an engine
            # check that timed out and an engine runtime error: the cause
            # cannot be told.
            retryable=False,
        ),
        # Capture: progressive transcription of a recording. A worker that
        # stops answering can answer the next time; a worker that fails or
        # exits does not say why, and the rest repeat with the same recording.
        _failure(
            "progressive_decode_failed", "The recording could not be decoded.", retryable=False
        ),
        _failure(
            "progressive_decoder_init_failed",
            "The audio decoder could not be prepared.",
            retryable=False,
        ),
        _failure(
            "progressive_engine_resolution_failed",
            "The speech recognition engine could not be prepared.",
            retryable=False,
        ),
        _failure(
            "progressive_event_persist_failed",
            "A transcription event could not be saved.",
            retryable=False,
        ),
        _failure(
            "progressive_partial_invalid",
            "A partial transcript failed validation.",
            retryable=False,
        ),
        _failure(
            "progressive_session_failed", "The transcription session failed.", retryable=False
        ),
        _failure(
            "progressive_stall",
            "The transcription worker stopped making progress.",
            retryable=True,
        ),
        _failure(
            "progressive_worker_event_invalid",
            "The worker returned an invalid event.",
            retryable=False,
        ),
        _failure("progressive_worker_exit", "The transcription worker exited.", retryable=False),
        _failure(
            "progressive_worker_finish_failed",
            "The worker failed while finishing the session.",
            retryable=False,
        ),
        _failure(
            "progressive_worker_frame_read_failed",
            "A frame from the worker could not be read.",
            retryable=False,
        ),
        _failure(
            "progressive_worker_input_failed",
            "The worker failed while processing audio.",
            retryable=False,
        ),
        _failure(
            "progressive_worker_start_failed",
            "The transcription worker did not start.",
            retryable=False,
        ),
        # The transcription session protocol between the runtime and its
        # worker. A full buffer or a cancelled session can pass the next time;
        # the runtime sends credit before every input, so the other protocol
        # errors repeat.
        _failure(
            "session_backpressure", "The transcription session was over capacity.", retryable=True
        ),
        _failure("session_cancelled", "The transcription session was cancelled.", retryable=True),
        _failure(
            "session_closed", "The transcription session was already closed.", retryable=False
        ),
        _failure(
            "session_conflict",
            "The transcription session had already started.",
            retryable=False,
        ),
        _failure(
            "session_credit_invalid",
            "The transcription session credit was invalid.",
            retryable=False,
        ),
        _failure(
            "session_credit_required",
            "The transcription session had no credit.",
            retryable=False,
        ),
        _failure(
            "session_failed",
            "The transcription session failed.",
            # Unchanged since #525; a session worker that ran out of memory
            # reports speech_recognition_memory_exhausted instead.
            retryable=True,
        ),
        _failure(
            "session_frame_invalid",
            "A transcription session frame was invalid.",
            retryable=False,
        ),
        _failure(
            "session_frame_too_large",
            "A transcription session frame was too large.",
            retryable=False,
        ),
        _failure(
            "session_input_invalid",
            "Transcription session audio input was invalid.",
            retryable=False,
        ),
        _failure(
            "session_json_invalid",
            "A transcription session control payload was invalid.",
            retryable=False,
        ),
        _failure(
            "session_not_started",
            "The transcription session had not started.",
            retryable=False,
        ),
        _failure(
            "session_start_invalid",
            "The transcription session start was invalid.",
            retryable=False,
        ),
        # Capture: structuring by the runtime
        _failure(
            "structuring_failed",
            "Capture structuring failed.",
            # An error no other code names; its cause cannot be told.
            retryable=False,
        ),
        _failure(
            "structuring_invalid_output",
            "Structuring output failed strict schema or provenance validation.",
            # The structuring model runs at temperature 0: the same raw
            # capture gives the same output.
            retryable=False,
        ),
        # Installation and structuring model installation: each job states
        # retryable where it fails (provisioning and structuring model
        # installation services).
        _failure("installation_cancelled", "The installation was cancelled.", retryable=None),
        _failure(
            "runtime_restarted",
            "The runtime restarted while the installation was active.",
            retryable=None,
        ),
        _failure(
            "manual_action_required",
            "The installation requires a manual action.",
            retryable=None,
        ),
        _failure("installation_failed", "The installation failed.", retryable=None),
        _failure("installation_timeout", "An installation step timed out.", retryable=None),
        _failure(
            "installation_io_failed", "An installation file operation failed.", retryable=None
        ),
        _failure(
            "installation_unexpected", "The installation failed unexpectedly.", retryable=None
        ),
        _failure("direct_model_checksum", "Model checksum verification failed.", retryable=None),
        _failure(
            "worker_archive_integrity",
            "Engine archive integrity verification failed.",
            retryable=None,
        ),
        _failure("engine_probe_failed", "The installed engine probe failed.", retryable=None),
    ]
)


def failure_retryable(code: str) -> bool:
    """Whether a failure with this code can succeed when tried again.

    For a code whose failures are all alike; a code that states the value per
    failure (`retryable=None` in the registry) is refused, so its call site
    must decide.
    """

    return DEFAULT_FAILURE_CODE_REGISTRY.retryable(code)


def registered_failure(
    message: str, *, code: str, stage: str = "extraction"
) -> CaptureProcessingError:
    """A failure whose retryability is the registered value of its code."""

    return CaptureProcessingError(
        message, code=code, retryable=failure_retryable(code), stage=stage
    )


def reported_retryable(code: str, worker_value: bool) -> bool:
    """The value a host reads for a failure a worker process reported.

    The registered value of a code whose failures are all alike, whichever
    worker build is installed, so an older worker cannot report a stale value;
    a code the registry leaves to the call site, or does not know, keeps the
    worker's value.
    """

    definition = DEFAULT_FAILURE_CODE_REGISTRY.get(code)
    if definition is None or definition.retryable is None:
        return worker_value
    return definition.retryable


__all__ = [
    "DEFAULT_FAILURE_CODE_REGISTRY",
    "DEFAULT_PROBLEM_REGISTRY",
    "FailureCodeDefinition",
    "FailureCodeRegistry",
    "ProblemDefinition",
    "ProblemRegistry",
    "ProblemRegistryError",
    "failure_retryable",
    "registered_failure",
    "reported_retryable",
]
