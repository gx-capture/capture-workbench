import type {
  CaptureOperation,
  CaptureUpload,
  Ingestion,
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

/** What the client knows about the upload whose start the runtime rejected. */
export interface RejectedStart {
  readonly upload: CaptureUpload;
  readonly digest: string;
  readonly byteLength: number;
  /** The ingestion this call created and finalized; the runtime refused to start it. */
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
 * Delete an ingestion this call created, without the caller's signal so an
 * abort still cleans up. A failure here never replaces the caller's error.
 */
export async function deleteIngestionQuietly(
  json: RuntimeJson,
  ingestionId: string,
): Promise<void> {
  await json({
    path: `/v2/ingestions/${encodeURIComponent(ingestionId)}`,
    method: 'DELETE',
  }).catch(() => undefined);
}

/**
 * Return the capture an earlier start with the same client request id created,
 * after the runtime refused this call's replacement ingestion. One lookup, no
 * new start. The replacement ingestion is deleted; the recovered capture and
 * its own ingestion are left alone. Aborts and authentication failures of the
 * lookup propagate as they are; every other doubt is a `CaptureRecoveryError`.
 */
export async function recoverStartedCapture(
  json: RuntimeJson,
  rejected: RejectedStart,
): Promise<CaptureOperation> {
  let recovered: CaptureOperation;
  try {
    recovered = await json<CaptureOperation>(
      captureByClientRequestId(
        rejected.upload.clientRequestId,
        'GET',
        rejected.upload.signal,
      ),
      'CaptureOperation',
    );
  } catch (error) {
    await deleteIngestionQuietly(json, rejected.replacement.ingestionId);
    if (rejected.upload.signal?.aborted || error instanceof CaptureAuthenticationError)
      throw error;
    throw new CaptureRecoveryError(
      'The capture this request started earlier could not be found.',
      rejected.conflict,
      error,
    );
  }
  // A runtime that names the replacement as the original contradicts its own
  // conflict; deleting that ingestion could remove the recovered capture's source.
  if (recovered.ingestionId !== rejected.replacement.ingestionId)
    await deleteIngestionQuietly(json, rejected.replacement.ingestionId);
  const doubt = sourceDoubt(recovered, rejected);
  if (doubt !== undefined)
    throw new CaptureRecoveryError(doubt, rejected.conflict);
  return recovered;
}

/**
 * Why the recovered capture may not be this upload's, or `undefined`. Between
 * the conflict and the lookup the request id can be released and reused, so
 * the source check is the guard.
 */
function sourceDoubt(
  recovered: CaptureOperation,
  rejected: RejectedStart,
): string | undefined {
  const { replacement } = rejected;
  if (recovered.ingestionId === replacement.ingestionId)
    return 'The runtime named the refused ingestion as the original capture.';
  if (recovered.kind !== rejected.upload.sourceKind || recovered.kind !== replacement.kind)
    return 'The capture found for this request id has a different source kind.';
  const source = recovered.source;
  if (!source)
    return 'The capture found for this request id does not name its source.';
  if (
    source.sha256.toLowerCase() !== rejected.digest ||
    source.bytes !== rejected.byteLength
  )
    return 'The capture found for this request id has different content.';
  if (
    source.fileName !== replacement.fileName ||
    source.mediaType !== replacement.mediaType
  )
    return 'The capture found for this request id has a different file name or media type.';
  return undefined;
}
