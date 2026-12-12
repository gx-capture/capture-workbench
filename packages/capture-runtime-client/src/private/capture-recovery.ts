import type {
  CaptureOperation,
  CaptureUpload,
  Ingestion,
  RuntimeTransport,
  RuntimeTransportRequest,
} from '../contracts.js';
import {
  CaptureAuthenticationError,
  CaptureRecoveryError,
  CaptureRuntimeError,
} from '../errors.js';
import type { RuntimeResponseModel } from './codec-plumbing.js';

type RuntimeJson = <T>(
  request: RuntimeTransportRequest,
  model?: RuntimeResponseModel,
) => Promise<T>;

/** What the client knows about the upload whose start the runtime refused. */
export interface RejectedStart {
  readonly upload: CaptureUpload;
  readonly digest: string;
  readonly byteLength: number;
  /** The ingestion this call finalized; the runtime refused to start it. */
  readonly replacement: Ingestion;
  /** The runtime's `409 capture_ingestion_mismatch`. */
  readonly conflict: CaptureRuntimeError;
}

/**
 * The runtime's distinct conflict for a repeated start that differs from the
 * first one only in being a new ingestion of the same source. Every other
 * conflict, including `idempotency_conflict`, is not recoverable.
 */
export function isIngestionMismatch(error: unknown): error is CaptureRuntimeError {
  return (
    error instanceof CaptureRuntimeError &&
    error.statusCode === 409 &&
    error.code === 'capture_ingestion_mismatch'
  );
}

/**
 * Whether the runtime certainly refused a request without binding anything to
 * it: a 4xx answer other than a conflict. A 5xx answer, a transport failure,
 * an abort or an unreadable answer leaves open that a capture now uses the
 * ingestion, and so does `idempotency_conflict`, whose ingestion may be the
 * original capture's.
 */
export function isDefiniteRejection(error: unknown): boolean {
  return (
    error instanceof CaptureRuntimeError &&
    error.statusCode >= 400 &&
    error.statusCode < 500 &&
    error.statusCode !== 409
  );
}

/**
 * Whether the runtime answered the ingestion open with a new ingestion. The
 * open is keyed by the client request id, so a retry gets back the earlier
 * ingestion, which an earlier capture may use; that one is never deleted.
 */
export function isNewIngestion(opened: Ingestion): boolean {
  return opened.status === 'open' && opened.receivedBytes === 0;
}

/** A request to the capture a start request created, keyed by its client request id. */
export function captureByClientRequestId(
  clientRequestId: string,
  method: 'GET' | 'DELETE',
  signal?: AbortSignal,
): RuntimeTransportRequest {
  return {
    path: '/v2/captures/by-client-request-id',
    method,
    signal,
    headers: { 'X-Idempotency-Key': clientRequestId },
  };
}

/**
 * Delete an ingestion this call created: one request, no retries, and without
 * the caller's signal so an abort still cleans up. A failure here never
 * replaces the caller's error; the runtime's ingestion expiry is the fallback.
 */
export async function deleteIngestionQuietly(
  transport: RuntimeTransport,
  ingestionId: string,
): Promise<void> {
  try {
    const response = await transport.request({
      path: `/v2/ingestions/${encodeURIComponent(ingestionId)}`,
      method: 'DELETE',
    });
    await response.body?.cancel().catch(() => undefined);
  } catch {
    // Best effort only.
  }
}

/**
 * Return the capture an earlier start with the same client request id created,
 * after the runtime refused this call's ingestion. One lookup, no new start.
 * The refused ingestion is deleted; the recovered capture and its own
 * ingestion are left alone. Aborts and authentication failures of the lookup
 * propagate as they are; every other doubt is a `CaptureRecoveryError`.
 */
export async function recoverStartedCapture(
  context: { readonly json: RuntimeJson; readonly transport: RuntimeTransport },
  rejected: RejectedStart,
): Promise<CaptureOperation> {
  let recovered: CaptureOperation;
  try {
    recovered = await context.json<CaptureOperation>(
      captureByClientRequestId(
        rejected.upload.clientRequestId,
        'GET',
        rejected.upload.signal,
      ),
      'CaptureOperation',
    );
  } catch (error) {
    // Read before the cleanup: an abort during the cleanup does not make a
    // failed lookup an aborted one.
    const aborted = rejected.upload.signal?.aborted === true;
    await deleteIngestionQuietly(context.transport, rejected.replacement.ingestionId);
    if (aborted || error instanceof CaptureAuthenticationError) throw error;
    throw new CaptureRecoveryError(
      'The capture this request started earlier could not be found.',
      rejected.conflict,
      error,
    );
  }
  // A runtime that names the refused ingestion as the original contradicts its
  // own conflict; deleting that ingestion could remove the recovered capture's source.
  if (!sameIngestion(recovered.ingestionId, rejected.replacement.ingestionId))
    await deleteIngestionQuietly(context.transport, rejected.replacement.ingestionId);
  const doubt = sourceDoubt(recovered, rejected);
  if (doubt !== undefined) throw new CaptureRecoveryError(doubt, rejected.conflict);
  return recovered;
}

function sameIngestion(left: string, right: string): boolean {
  return left.toLowerCase() === right.toLowerCase();
}

/**
 * Why the recovered capture may not be this upload's, or `undefined`. Between
 * the conflict and the lookup the request id can be released and reused, so
 * the source check is the guard. File name and media type are compared with
 * both the upload and the runtime's record of it (the runtime trims them).
 */
function sourceDoubt(
  recovered: CaptureOperation,
  rejected: RejectedStart,
): string | undefined {
  const { replacement, upload } = rejected;
  if (sameIngestion(recovered.ingestionId, replacement.ingestionId))
    return 'The runtime named the refused ingestion as the original capture.';
  if (recovered.kind !== upload.sourceKind || recovered.kind !== replacement.kind)
    return 'The capture found for this request id has a different source kind.';
  const source = recovered.source;
  if (!source) return 'The capture found for this request id does not name its source.';
  if (source.sha256.toLowerCase() !== rejected.digest || source.bytes !== rejected.byteLength)
    return 'The capture found for this request id has different content.';
  const fileNames = [upload.fileName.trim(), replacement.fileName];
  const mediaTypes = [(upload.mediaType ?? 'application/octet-stream').trim(), replacement.mediaType];
  if (
    fileNames.some((name) => name !== source.fileName) ||
    mediaTypes.some((type) => type !== source.mediaType)
  )
    return 'The capture found for this request id has a different file name or media type.';
  return undefined;
}
