"""Private recovery of a capture whose start response was lost."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .contracts import CaptureOperation, CaptureSourceKind, Ingestion, IngestionStatus
from .errors import CaptureAuthenticationError, CaptureRecoveryError, CaptureRuntimeError

CAPTURE_BY_CLIENT_REQUEST_ID_PATH = "/v2/captures/by-client-request-id"


@dataclass(frozen=True, slots=True, kw_only=True)
class RejectedStart:
    """What the client knows about the upload whose start the runtime refused."""

    kind: CaptureSourceKind
    file_name: str
    media_type: str
    digest: str
    byte_length: int
    # The ingestion this call finalized; the runtime refused to start it.
    replacement: Ingestion
    # The runtime's ``409 capture_ingestion_mismatch``.
    conflict: CaptureRuntimeError


def is_ingestion_mismatch(error: BaseException) -> bool:
    """Tell the one recoverable conflict from every other error.

    The runtime sends ``capture_ingestion_mismatch`` only when a repeated start
    differs from the first one in being a new ingestion of the same source.
    ``idempotency_conflict`` and every other error are not recoverable.
    """
    return (
        isinstance(error, CaptureRuntimeError)
        and error.status_code == 409
        and error.code == "capture_ingestion_mismatch"
    )


def is_definite_rejection(error: BaseException) -> bool:
    """Whether the runtime certainly refused a request without binding anything to it.

    That is a 4xx answer other than a conflict. A 5xx answer, a transport
    failure or an unreadable answer leaves open that a capture now uses the
    ingestion, and so does ``idempotency_conflict``, whose ingestion may be the
    original capture's.
    """
    return isinstance(error, CaptureRuntimeError) and (
        400 <= error.status_code < 500 and error.status_code != 409
    )


def is_new_ingestion(opened: Ingestion) -> bool:
    """Whether the runtime answered the ingestion open with a new ingestion.

    The open is keyed by the client request id, so a retry gets back the
    earlier ingestion, which an earlier capture may use; that one is never deleted.
    """
    return opened.status is IngestionStatus.OPEN and opened.received_bytes == 0


def recover_started_capture(
    rejected: RejectedStart,
    *,
    lookup: Callable[[], CaptureOperation],
    delete_replacement: Callable[[], None],
) -> CaptureOperation:
    """Return the capture an earlier start with the same client request id created.

    One lookup, no new start. ``delete_replacement`` removes the refused
    ingestion and must not raise; the recovered capture and its own ingestion
    are left alone. Authentication failures of the lookup propagate after that
    cleanup; an interrupt (a non-``Exception``) propagates at once, without a
    network cleanup, and the runtime's ingestion expiry removes the ingestion.
    Every other doubt is a ``CaptureRecoveryError`` carrying the original conflict.
    """
    try:
        recovered = lookup()
    except CaptureAuthenticationError:
        delete_replacement()
        raise
    except Exception as error:
        delete_replacement()
        raise CaptureRecoveryError(
            "The capture this request started earlier could not be found.",
            conflict=rejected.conflict,
        ) from error
    # A runtime that names the refused ingestion as the original contradicts its
    # own conflict; deleting it could remove the recovered capture's source.
    if not _same_ingestion(recovered.ingestion_id, rejected.replacement.ingestion_id):
        delete_replacement()
    doubt = _source_doubt(recovered, rejected)
    if doubt is not None:
        raise CaptureRecoveryError(doubt, conflict=rejected.conflict) from rejected.conflict
    return recovered


def _same_ingestion(left: str, right: str) -> bool:
    return left.lower() == right.lower()


def _source_doubt(recovered: CaptureOperation, rejected: RejectedStart) -> str | None:
    """Say why the recovered capture may not be this upload's, or return ``None``.

    Between the conflict and the lookup the request id can be released and
    reused, so this source check is the guard. File name and media type are
    compared with both the upload and the runtime's record of it (the runtime
    strips them).
    """
    replacement = rejected.replacement
    source = recovered.source
    if _same_ingestion(recovered.ingestion_id, replacement.ingestion_id):
        return "The runtime named the refused ingestion as the original capture."
    if recovered.kind != rejected.kind or recovered.kind != replacement.kind:
        return "The capture found for this request id has a different source kind."
    if source is None:
        return "The capture found for this request id does not name its source."
    if source.sha256.lower() != rejected.digest or source.bytes != rejected.byte_length:
        return "The capture found for this request id has different content."
    file_names = {rejected.file_name.strip(), replacement.file_name}
    media_types = {rejected.media_type.strip(), replacement.media_type}
    if file_names != {source.file_name} or media_types != {source.media_type}:
        return "The capture found for this request id has a different file name or media type."
    return None


__all__ = [
    "CAPTURE_BY_CLIENT_REQUEST_ID_PATH",
    "RejectedStart",
    "is_definite_rejection",
    "is_ingestion_mismatch",
    "is_new_ingestion",
    "recover_started_capture",
]
