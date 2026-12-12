"""Synchronous Capture Runtime v2 client."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict, Unpack, get_args
from uuid import UUID

import httpx
from pydantic import ValidationError

from ._capture_recovery import (
    CAPTURE_BY_CLIENT_REQUEST_ID_PATH,
    RejectedStart,
    is_definite_rejection,
    is_ingestion_mismatch,
    is_new_ingestion,
    recover_started_capture,
)
from ._discovery import (
    RuntimeDiscovery,
    assert_compatible,
    assert_compatible_payload,
    validate_contract_bundle,
    validate_contract_index,
)
from ._discovery import (
    discover as discover_runtime,
)
from ._discovery import (
    handshake as handshake_runtime,
)
from ._error_mapping import (
    decode_capture_operation,
    decode_capture_result,
    decode_response,
)
from ._retry import RetryPolicy
from ._transport import create_http_runtime_transport
from .codec import decode_model, iter_sse
from .contracts import (
    CAPTURE_CONTRACT_SET_SHA256,
    CaptureDocument,
    CaptureEvent,
    CaptureOcrProjection,
    CaptureOperation,
    CaptureRequirementId,
    CaptureSourceKind,
    Ingestion,
    InstallableRequirementId,
    OpenStructuringSession,
    PartialCapture,
    RawCapture,
    RuntimeInstallation,
    RuntimeReady,
    RuntimeRequirement,
    RuntimeRequirements,
    StructuringBatch,
    StructuringMode,
    StructuringModelInstallation,
    StructuringModelOptions,
    StructuringSession,
    SubmitStructuringBatch,
)
from .errors import CaptureRuntimeError, CaptureRuntimeProtocolError, CaptureTransportError
from .transport import RuntimeTransport


@dataclass(frozen=True, slots=True)
class CaptureUpload:
    """One source file to capture: its bytes, source kind, and capture options."""

    file_name: str
    content: bytes
    source_kind: CaptureSourceKind | str
    media_type: str = "application/octet-stream"
    structuring_mode: StructuringMode | str = StructuringMode.RUNTIME
    target_language: str | None = None
    pdf_page_numbers: Sequence[int] | None = None
    # Audio only: label who speaks each segment. Needs the optional
    # speaker-diarization unit; the capture then reports no partial transcript.
    identify_speakers: bool = False
    # Audio only: the language spoken in the recording, one of zh, yue, en, ja,
    # ko, fr, de, it, pt, ru or es. Omit it for Chinese, the speech model's default.
    spoken_language: str | None = None
    # Chinese recordings only: up to 20 distinct terms likely to occur in the recording.
    expected_terms: list[str] | None = field(default=None, repr=False)
    # Audio only: run speech recognition on the GPU or not at all. The capture
    # then ignores the runtime's CPU preference and never falls back to the CPU;
    # when no GPU can be used it fails with speech_recognition_gpu_unavailable.
    # Speaker identification keeps its own device. Sent only when True.
    require_speech_recognition_gpu: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "pdf_page_numbers",
            _normalize_pdf_page_numbers(self.pdf_page_numbers),
        )


@dataclass(frozen=True, slots=True)
class CaptureResult:
    """Terminal capture state with its raw extraction and structured document."""

    operation: CaptureOperation
    raw: RawCapture
    result: CaptureDocument


class _RecordingSpeechOptions(TypedDict, total=False):
    spoken_language: str | None
    expected_terms: list[str] | None
    require_speech_recognition_gpu: bool


class CaptureRuntimeClient:
    """Public synchronous facade for authenticated Capture Runtime v2 calls.

    Discovery, retry, transport, and response mapping remain private so
    consumers keep the established import path and method contracts.
    """

    def __init__(
        self,
        *,
        transport: RuntimeTransport | None = None,
        base_url: str | int | None = None,
        bearer_token: str | None = None,
        timeout_seconds: float = 30,
        expected_contract_set_sha256: str | None = None,
        allowed_contract_set_sha256: Collection[str] | None = None,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.0,
    ) -> None:
        retry_policy = RetryPolicy(max_retries, retry_backoff_seconds)
        if transport is None:
            if base_url is None or bearer_token is None:
                raise ValueError("base_url and bearer_token are required without a transport")
            transport = create_http_runtime_transport(
                base_url=base_url,
                bearer_token=bearer_token,
                timeout_seconds=timeout_seconds,
            )
        self._transport = transport
        self._retry_policy = retry_policy
        self._allowed_contract_set_sha256 = frozenset(
            allowed_contract_set_sha256
            or (expected_contract_set_sha256 or CAPTURE_CONTRACT_SET_SHA256,)
        )
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._discovery: RuntimeDiscovery | None = None
        self._discovering = False

    def handshake(self) -> RuntimeReady:
        """Read ``/v2/health/ready`` and check the runtime's API and contract identity."""
        return handshake_runtime(self._request)

    def discover(self) -> RuntimeDiscovery:
        """Discover and verify the runtime contract set once, then reuse the cached result."""
        if self._discovery is not None:
            return self._discovery
        if self._discovering:
            raise CaptureRuntimeProtocolError("Capture Runtime contract discovery re-entered.")
        self._discovering = True
        try:
            self._discovery = discover_runtime(
                self._request,
                allowed_contract_set_sha256=self._allowed_contract_set_sha256,
            )
            return self._discovery
        finally:
            self._discovering = False

    def get_requirements(self) -> RuntimeRequirements:
        """List the runtime requirements (OCR, Whisper, Ollama) and their install status."""
        return decode_model(self._request("GET", "/v2/runtime/requirements"), RuntimeRequirements)

    def start_installation(
        self, requirement_id: InstallableRequirementId, *, idempotency_key: UUID | str
    ) -> RuntimeInstallation:
        """Start installing a requirement with user consent; the key makes retries idempotent.

        The structuring model is installed with `start_model_installation`.
        """
        if requirement_id not in get_args(InstallableRequirementId):
            raise ValueError(
                f"{requirement_id} is not installed by a general installation; "
                "install the structuring model with start_model_installation."
            )
        return decode_model(
            self._request(
                "POST",
                "/v2/runtime/installations",
                headers={"X-Idempotency-Key": str(idempotency_key)},
                json={"requirementId": requirement_id, "consent": True},
            ),
            RuntimeInstallation,
        )

    def list_installations(self) -> list[RuntimeInstallation]:
        """List requirement installations known to the runtime, including active ones."""
        payload = decode_response(self._request("GET", "/v2/runtime/installations"))
        if not isinstance(payload, Mapping) or not isinstance(payload.get("items"), list):
            raise CaptureRuntimeProtocolError("Capture Runtime installations response is invalid.")
        try:
            return [RuntimeInstallation.model_validate(item) for item in payload["items"]]
        except ValidationError as error:
            raise CaptureRuntimeProtocolError(
                "Capture Runtime installations response is invalid."
            ) from error

    def get_installation(self, installation_id: str) -> RuntimeInstallation:
        """Read one requirement installation's status and progress."""
        return decode_model(
            self._request("GET", f"/v2/runtime/installations/{_safe_id(installation_id)}"),
            RuntimeInstallation,
        )

    def cancel_installation(self, installation_id: str) -> RuntimeInstallation:
        """Cancel a queued or running requirement installation."""
        return decode_model(
            self._request("POST", f"/v2/runtime/installations/{_safe_id(installation_id)}/cancel"),
            RuntimeInstallation,
        )

    def uninstall_requirement(self, requirement_id: CaptureRequirementId) -> RuntimeRequirement:
        """Remove an installed engine to free disk space; return the requirement, not installed.

        Uninstalling a requirement that is not installed returns it unchanged.
        """
        return decode_model(
            self._request(
                "DELETE", f"/v2/runtime/requirements/{_safe_id(requirement_id)}/installation"
            ),
            RuntimeRequirement,
        )

    def get_model_options(self) -> StructuringModelOptions:
        """List the structuring model options the runtime allows."""
        return decode_model(
            self._request("GET", "/v2/runtime/structuring-model-options"),
            StructuringModelOptions,
        )

    def start_model_installation(
        self, option_id: str, *, idempotency_key: UUID | str
    ) -> StructuringModelInstallation:
        """Start installing the selected structuring model with user consent."""
        return decode_model(
            self._request(
                "POST",
                "/v2/runtime/structuring-model-installations",
                headers={"X-Idempotency-Key": str(idempotency_key)},
                json={"optionId": option_id, "consent": True},
            ),
            StructuringModelInstallation,
        )

    def get_model_installation(self, installation_id: str) -> StructuringModelInstallation:
        """Read one structuring model installation's status."""
        return decode_model(
            self._request(
                "GET", f"/v2/runtime/structuring-model-installations/{_safe_id(installation_id)}"
            ),
            StructuringModelInstallation,
        )

    def cancel_model_installation(self, installation_id: str) -> StructuringModelInstallation:
        """Cancel a structuring model installation."""
        return decode_model(
            self._request(
                "POST",
                f"/v2/runtime/structuring-model-installations/{_safe_id(installation_id)}/cancel",
            ),
            StructuringModelInstallation,
        )

    def start_capture(self, upload: CaptureUpload, *, client_request_id: str) -> CaptureOperation:
        """Upload a file through a chunked ingestion and start its capture.

        Chunks stay within the readiness ``maxChunkBytes``. A failure deletes
        the ingestion only when this call created it and no capture can be using
        it: the start was never sent, or the runtime refused it with a 4xx other
        than a conflict. A failure of that deletion never replaces the original
        error, and an interrupt is never followed by a network cleanup.

        When the runtime refuses the start with ``409 capture_ingestion_mismatch``
        (an earlier start with this ``client_request_id`` used another ingestion
        of the same source, which may since have been deleted), the client looks
        that capture up once, checks its source against this upload, deletes the
        new ingestion and returns the earlier capture, whatever its status. Any
        doubt raises ``CaptureRecoveryError``; nothing is started again.
        """
        content = upload.content
        digest = hashlib.sha256(content).hexdigest()
        kind = CaptureSourceKind(upload.source_kind)
        ingestion = decode_model(
            self._request(
                "POST",
                "/v2/ingestions",
                headers={"X-Idempotency-Key": f"{client_request_id}-ingestion"},
                json={
                    "protocolVersion": "2",
                    "kind": kind.value,
                    "mode": "file",
                    "clientRequestId": f"{client_request_id}-ingestion",
                    "fileName": upload.file_name,
                    "mediaType": upload.media_type,
                    "totalBytes": len(content),
                    "sourceSha256": digest,
                },
            ),
            Ingestion,
        )
        created = is_new_ingestion(ingestion)
        starting = False
        try:
            ingestion = self._send_chunks(ingestion, content)
            ingestion = decode_model(
                self._request(
                    "POST",
                    f"/v2/ingestions/{ingestion.ingestion_id}/finalize",
                    json={"protocolVersion": "2", "totalBytes": len(content), "sha256": digest},
                ),
                Ingestion,
            )
            starting = True
            return decode_model(
                self._request(
                    "POST",
                    "/v2/captures",
                    headers={"X-Idempotency-Key": client_request_id},
                    json=_start_capture_payload(upload, client_request_id, ingestion.ingestion_id),
                ),
                CaptureOperation,
            )
        except Exception as error:
            replacement_id = ingestion.ingestion_id
            # Only the start itself is recovered; an upload step never is.
            if starting and isinstance(error, CaptureRuntimeError) and is_ingestion_mismatch(error):
                return recover_started_capture(
                    RejectedStart(
                        kind=kind,
                        file_name=upload.file_name,
                        media_type=upload.media_type,
                        digest=digest,
                        byte_length=len(content),
                        replacement=ingestion,
                        conflict=error,
                    ),
                    lookup=lambda: self.get_capture_by_client_request_id(client_request_id),
                    delete_replacement=lambda: self._delete_ingestion_quietly(replacement_id),
                )
            # Delete only an ingestion this call created that no capture can use.
            if created and (not starting or is_definite_rejection(error)):
                self._delete_ingestion_quietly(replacement_id)
            raise

    def _send_chunks(self, ingestion: Ingestion, content: bytes) -> Ingestion:
        """Send ``content`` from the ingestion's next offset in readiness-sized chunks."""
        capabilities = self._ensure_discovered().ready.capabilities
        chunk_size = min(1024 * 1024, capabilities.max_chunk_bytes)
        for offset in range(ingestion.next_offset, len(content), chunk_size):
            chunk = content[offset : offset + chunk_size]
            ingestion = decode_model(
                self._request(
                    "PUT",
                    f"/v2/ingestions/{ingestion.ingestion_id}/chunks/{ingestion.next_chunk_index}",
                    headers={
                        "Content-Range": (
                            f"bytes {offset}-{offset + len(chunk) - 1}/{len(content)}"
                        ),
                        "Digest": f"sha-256={hashlib.sha256(chunk).hexdigest()}",
                        "X-Idempotency-Key": (
                            f"{ingestion.ingestion_id}-{ingestion.next_chunk_index}"
                        ),
                    },
                    content=chunk,
                ),
                Ingestion,
            )
        return ingestion

    def _delete_ingestion_quietly(self, ingestion_id: str) -> None:
        """Best-effort cleanup of an ingestion this client created; never raises."""
        try:
            self._transport.request("DELETE", f"/v2/ingestions/{ingestion_id}")
        except Exception:  # noqa: BLE001 - cleanup must not replace the caller's error
            return

    def upload_path(
        self,
        path: Path,
        *,
        source_kind: CaptureSourceKind | str,
        client_request_id: str,
        media_type: str = "application/octet-stream",
        structuring_mode: StructuringMode | str = StructuringMode.RUNTIME,
        target_language: str | None = None,
        pdf_page_numbers: Sequence[int] | None = None,
        identify_speakers: bool = False,
        **speech_options: Unpack[_RecordingSpeechOptions],
    ) -> CaptureOperation:
        """Read a local file and start a capture for it (see :meth:`start_capture`).

        Recordings accept ``spoken_language`` and ``require_speech_recognition_gpu``.
        Chinese recordings also accept ``expected_terms``.
        """
        return self.start_capture(
            CaptureUpload(
                path.name,
                path.read_bytes(),
                source_kind,
                media_type,
                structuring_mode=structuring_mode,
                target_language=target_language,
                pdf_page_numbers=pdf_page_numbers,
                identify_speakers=identify_speakers,
                **speech_options,
            ),
            client_request_id=client_request_id,
        )

    def get_capture(self, capture_id: str) -> CaptureOperation:
        """Read a capture operation and check that it matches ``capture_id``."""
        return self._decode_capture_operation(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}"), capture_id
        )

    def cancel_capture(self, capture_id: str) -> CaptureOperation:
        """Request cancellation of a capture operation."""
        return self._decode_capture_operation(
            self._request("POST", f"/v2/captures/{_safe_id(capture_id)}/cancel"), capture_id
        )

    def get_raw(self, capture_id: str) -> RawCapture:
        """Read the raw extraction of a capture."""
        return decode_model(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}/raw"), RawCapture
        )

    def get_ocr(self, capture_id: str) -> CaptureOcrProjection:
        """Read the page-addressable OCR projection of a capture."""
        return decode_model(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}/ocr"),
            CaptureOcrProjection,
        )

    def get_result(self, capture_id: str) -> CaptureResult:
        """Read the terminal capture state, raw extraction, and structured document."""
        operation, raw, result = decode_capture_result(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}/result"),
            capture_id,
        )
        return CaptureResult(operation=operation, raw=raw, result=result)

    def open_structuring_session(
        self,
        capture_id: str,
        request: OpenStructuringSession | Mapping[str, Any],
        *,
        idempotency_key: UUID | str,
    ) -> StructuringSession:
        """Open a pull-based structuring session for the route's capture.

        The idempotency key identifies the request: repeating it with the same
        body returns the same session.
        """
        try:
            payload = (
                request
                if isinstance(request, OpenStructuringSession)
                else OpenStructuringSession.model_validate(request)
            )
        except ValidationError as error:
            raise CaptureRuntimeProtocolError(
                "Structuring session request is invalid.", error.errors(include_url=False)
            ) from error
        key = str(idempotency_key)
        if not key:
            raise CaptureRuntimeProtocolError(
                "Opening a structuring session needs an X-Idempotency-Key."
            )
        return decode_model(
            self._request(
                "POST",
                f"/v2/captures/{_safe_id(capture_id)}/structure/session",
                headers={
                    "Content-Type": "application/json",
                    "X-Idempotency-Key": key,
                },
                json=payload.model_dump(mode="json", by_alias=True),
            ),
            StructuringSession,
        )

    def get_structuring_session(self, capture_id: str) -> StructuringSession:
        """Read the structuring session of a capture."""
        return decode_model(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}/structure/session"),
            StructuringSession,
        )

    def get_structuring_batch(self, capture_id: str, batch_index: int) -> StructuringBatch:
        """Read one batch of a structuring session."""
        return decode_model(
            self._request(
                "GET",
                f"/v2/captures/{_safe_id(capture_id)}/structure/session/batches/{_safe_batch_index(batch_index)}",
            ),
            StructuringBatch,
        )

    def submit_structuring_batch(
        self,
        capture_id: str,
        batch_index: int,
        submission: SubmitStructuringBatch | Mapping[str, Any],
        *,
        idempotency_key: UUID | str,
    ) -> StructuringSession:
        """Submit a host's result for one structuring batch; requires an idempotency key."""
        try:
            payload = (
                submission
                if isinstance(submission, SubmitStructuringBatch)
                else SubmitStructuringBatch.model_validate(submission)
            )
        except ValidationError as error:
            raise CaptureRuntimeProtocolError(
                "Structuring batch submission is invalid.", error.errors(include_url=False)
            ) from error
        key = str(idempotency_key)
        if not key:
            raise CaptureRuntimeProtocolError(
                "Structuring batch submissions require X-Idempotency-Key."
            )
        return decode_model(
            self._request(
                "PUT",
                f"/v2/captures/{_safe_id(capture_id)}/structure/session/batches/{_safe_batch_index(batch_index)}",
                headers={
                    "Content-Type": "application/json",
                    "X-Idempotency-Key": key,
                },
                json=payload.model_dump(mode="json", by_alias=True),
            ),
            StructuringSession,
        )

    def get_partial(self, capture_id: str) -> PartialCapture:
        """Read the partial result a capture has produced so far."""
        partial = decode_model(
            self._request("GET", f"/v2/captures/{_safe_id(capture_id)}/partial"), PartialCapture
        )
        if partial.capture_id != capture_id:
            raise CaptureRuntimeProtocolError(
                "Capture Runtime returned an invalid capture identity."
            )
        return partial

    def capture_events(
        self,
        capture_id: str,
        *,
        last_event_id: int | str | None = None,
        max_reconnects: int = 2,
        on_activity: Callable[[], None] | None = None,
    ) -> Iterator[CaptureEvent]:
        """Yield capture events from the SSE stream until a terminal event.

        Reconnects up to ``max_reconnects`` times, resuming after the last seen
        event; out-of-order or foreign events raise ``CaptureRuntimeProtocolError``.
        """
        if max_reconnects < 0:
            raise ValueError("max_reconnects must be non-negative")
        self._ensure_discovered()
        previous = int(last_event_id) if last_event_id is not None else -1
        reconnects = 0
        while True:
            headers = {"Accept": "text/event-stream"}
            if previous >= 0:
                headers["Last-Event-ID"] = str(previous)
            try:
                with self._transport.stream(
                    "GET", f"/v2/captures/{_safe_id(capture_id)}/events", headers=headers
                ) as response:
                    if response.status_code >= 400:
                        decode_response(response)
                    content_type = response.headers.get("content-type", "")
                    if not content_type.lower().startswith("text/event-stream"):
                        raise CaptureRuntimeProtocolError(
                            "Capture Runtime event stream has an invalid content type."
                        )

                    def chunks() -> Iterator[bytes]:
                        for chunk in response.iter_bytes():
                            if on_activity is not None:
                                on_activity()
                            yield chunk

                    for frame in iter_sse(chunks()):
                        try:
                            event = CaptureEvent.model_validate(json.loads(frame["data"]))
                        except (KeyError, json.JSONDecodeError, ValidationError) as error:
                            raise CaptureRuntimeProtocolError(
                                "Capture Runtime returned an invalid event frame."
                            ) from error
                        if event.capture_id != capture_id or event.sequence <= previous:
                            raise CaptureRuntimeProtocolError(
                                "Capture Runtime returned an invalid event identity or sequence."
                            )
                        previous = event.sequence
                        yield event
                        if event.event_type.value in {"completed", "failed", "cancelled"}:
                            return
            except CaptureRuntimeProtocolError:
                raise
            except (UnicodeDecodeError, ValueError) as error:
                raise CaptureRuntimeProtocolError(
                    "Capture Runtime returned an invalid event stream."
                ) from error
            except (CaptureTransportError, httpx.HTTPError):
                if reconnects >= max_reconnects:
                    raise
                reconnects += 1
                continue
            if reconnects >= max_reconnects:
                return
            reconnects += 1

    def commit_structure(
        self,
        capture_id: str,
        candidate: str | bytes | Mapping[str, object] | CaptureDocument,
        *,
        idempotency_key: UUID | str,
    ) -> CaptureOperation:
        """Commit the final structured document (JSON text, bytes, mapping, or model)."""
        headers = {
            "Content-Type": "application/json",
            "X-Idempotency-Key": str(idempotency_key),
        }
        if isinstance(candidate, CaptureDocument):
            kwargs: dict[str, Any] = {"json": candidate.model_dump(mode="json", by_alias=True)}
        elif isinstance(candidate, Mapping):
            kwargs = {"json": dict(candidate)}
        else:
            kwargs = {
                "content": candidate.encode("utf-8") if isinstance(candidate, str) else candidate
            }
        return self._decode_capture_operation(
            self._request(
                "POST",
                f"/v2/captures/{_safe_id(capture_id)}/structure/commit",
                headers=headers,
                **kwargs,
            ),
            capture_id,
        )

    def report_structuring_failure(
        self, capture_id: str, *, code: str, message: str, idempotency_key: UUID | str
    ) -> CaptureOperation:
        """Report that host-side structuring failed for a capture."""
        return self._decode_capture_operation(
            self._request(
                "POST",
                f"/v2/captures/{_safe_id(capture_id)}/structure/failure",
                headers={"X-Idempotency-Key": str(idempotency_key)},
                json={"protocolVersion": "2", "code": code, "message": message},
            ),
            capture_id,
        )

    def delete_capture(self, capture_id: str) -> None:
        """Delete a capture and its stored artifacts from the runtime.

        The uploaded source goes with it once no other capture uses it.
        """
        decode_response(self._request("DELETE", f"/v2/captures/{_safe_id(capture_id)}"))

    def get_capture_by_client_request_id(self, client_request_id: str) -> CaptureOperation:
        """Read the capture a start request created, by that request's ``client_request_id``.

        Works for every status. The runtime answers ``404 capture_not_found`` once
        the capture is deleted or pruned; reading it does not extend its retention.
        """
        return decode_model(
            self._request(
                "GET",
                CAPTURE_BY_CLIENT_REQUEST_ID_PATH,
                headers={"X-Idempotency-Key": client_request_id},
            ),
            CaptureOperation,
        )

    def delete_capture_by_client_request_id(self, client_request_id: str) -> None:
        """Delete the capture a start request created, by that request's ``client_request_id``.

        Same as :meth:`delete_capture`: active work is cancelled first.
        """
        decode_response(
            self._request(
                "DELETE",
                CAPTURE_BY_CLIENT_REQUEST_ID_PATH,
                headers={"X-Idempotency-Key": client_request_id},
            )
        )

    def delete_ingestion(self, ingestion_id: str) -> None:
        """Delete an uploaded source; refused while a capture using it is unfinished."""
        decode_response(self._request("DELETE", f"/v2/ingestions/{_safe_id(ingestion_id)}"))

    def close(self) -> None:
        """Close the underlying transport."""
        close = getattr(self._transport, "close", None)
        if callable(close):
            close()

    def __enter__(self) -> CaptureRuntimeClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if path.startswith("/v2/") and path != "/v2/health/ready" and not self._discovering:
            self._ensure_discovered()
        return self._retry_policy.request(self._transport, method, path, **kwargs)

    def _ensure_discovered(self) -> RuntimeDiscovery:
        if self._discovery is not None:
            return self._discovery
        if self._discovering:
            raise CaptureRuntimeProtocolError("Capture Runtime contract discovery re-entered.")
        return self.discover()

    @staticmethod
    def _decode_capture_operation(
        response: httpx.Response, requested_capture_id: str
    ) -> CaptureOperation:
        return decode_capture_operation(response, requested_capture_id)

    @staticmethod
    def _assert_compatible(ready: RuntimeReady) -> None:
        assert_compatible(ready)

    @staticmethod
    def _assert_compatible_payload(payload: Mapping[str, Any]) -> None:
        assert_compatible_payload(payload)

    @staticmethod
    def _validate_contract_index(index: Mapping[str, Any], ready: RuntimeReady) -> None:
        validate_contract_index(index, ready)

    @staticmethod
    def _validate_contract_bundle(bundle: Any, digest: str) -> str:
        return validate_contract_bundle(bundle, digest)


def _start_capture_payload(
    upload: CaptureUpload, client_request_id: str, ingestion_id: str
) -> dict[str, object]:
    """Build the start request; optional options are sent only when set."""
    payload: dict[str, object] = {
        "protocolVersion": "2",
        "clientRequestId": client_request_id,
        "ingestionId": ingestion_id,
        "structuringMode": StructuringMode(upload.structuring_mode).value,
        "targetLanguage": upload.target_language,
        "startPolicy": "eager",
    }
    if upload.pdf_page_numbers is not None:
        payload["pdfPageNumbers"] = list(upload.pdf_page_numbers)
    if upload.identify_speakers:
        payload["identifySpeakers"] = True
    if upload.spoken_language is not None:
        payload["spokenLanguage"] = upload.spoken_language
    if upload.expected_terms is not None:
        payload["expectedTerms"] = upload.expected_terms
    if upload.require_speech_recognition_gpu:
        payload["requireSpeechRecognitionGpu"] = True
    return payload


def _safe_id(value: str) -> str:
    if (
        not value
        or len(value) > 128
        or any(
            char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            for char in value
        )
    ):
        raise ValueError("Capture Runtime identifier is invalid")
    return value


_PDF_PAGE_SELECTION_ERROR = (
    "pdf_page_numbers must list source pages in ascending order without duplicates"
)


def _normalize_pdf_page_numbers(
    value: Sequence[int] | None,
) -> tuple[int, ...] | None:
    """Freeze an optional PDF page selection: one-based source pages, ascending.

    ``(3, 7, 8, 20)`` reads those four pages; OCR pages and page locators keep
    the same numbers. A prefix such as ``(1,)`` is the same rule.
    """

    if value is None:
        return None
    if isinstance(value, (str, bytes, bytearray)):
        raise ValueError(_PDF_PAGE_SELECTION_ERROR)
    try:
        normalized = tuple(value)
    except TypeError as error:
        raise ValueError(_PDF_PAGE_SELECTION_ERROR) from error
    if not 1 <= len(normalized) <= 500:
        raise ValueError("pdf_page_numbers must contain 1 to 500 pages")
    previous = 0
    for page_number in normalized:
        if type(page_number) is not int or page_number <= previous:
            raise ValueError(_PDF_PAGE_SELECTION_ERROR)
        previous = page_number
    return normalized


def _safe_batch_index(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("Capture Runtime batch index is invalid")
    return value


__all__ = ["CaptureResult", "CaptureRuntimeClient", "CaptureUpload", "RuntimeDiscovery"]
