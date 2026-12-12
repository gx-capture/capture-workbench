import type {
  CaptureEvent,
  CaptureOperation,
  CaptureUpload,
  Ingestion,
  RuntimeDiscovery,
  RuntimeTransport,
  RuntimeTransportRequest,
} from '../contracts.js';
import {
  CaptureRuntimeError,
  CaptureRuntimeProtocolError,
  CaptureTransportError,
} from '../errors.js';
import {
  assertCaptureProgress,
  bodyBytes,
  decodeSse,
  parseJsonFrame,
  sha256,
  type RuntimeResponseModel,
} from './codec-plumbing.js';
import {
  deleteIngestionQuietly,
  isDefiniteRejection,
  isIngestionMismatch,
  isNewIngestion,
  recoverStartedCapture,
} from './capture-recovery.js';

const CHUNK_BYTES = 1024 * 1024;
const MAX_PDF_PAGE_SELECTION = 500;

type RuntimeJson = <T>(
  request: RuntimeTransportRequest,
  model?: RuntimeResponseModel,
) => Promise<T>;

interface CaptureRequestContext {
  readonly json: RuntimeJson;
  readonly discover: (signal?: AbortSignal) => Promise<RuntimeDiscovery>;
  readonly request: (request: RuntimeTransportRequest) => Promise<Response>;
  readonly transport: RuntimeTransport;
}

/**
 * Upload a file through a chunked ingestion, finalize it, and start its
 * capture. Chunks stay within the readiness `maxChunkBytes`.
 *
 * When the runtime refuses the start with `409 capture_ingestion_mismatch`
 * (an earlier start with this `clientRequestId` used another ingestion of the
 * same source, which may since have been deleted), the client looks that
 * capture up once, checks its source against this upload, deletes the refused
 * ingestion and returns the earlier capture, whatever its status. Any doubt is
 * a `CaptureRecoveryError`; nothing is started again.
 *
 * Otherwise a failure deletes the ingestion only when this call created it and
 * no capture can be using it: the start was never sent, or the runtime
 * refused it with a 4xx other than a conflict.
 */
export async function startCapture(
  context: Pick<CaptureRequestContext, 'json' | 'discover' | 'transport'>,
  upload: CaptureUpload,
): Promise<CaptureOperation> {
  const pdfPageNumbers = pdfPageSelection(upload.pdfPageNumbers);
  const bytes = await bodyBytes(upload.body);
  const digest = await sha256(bytes);
  const { capabilities } = (await context.discover(upload.signal)).ready;
  const maxChunk = Math.max(1, Math.min(CHUNK_BYTES, capabilities.maxChunkBytes));
  let ingestion = await context.json<Ingestion>(
    openIngestionRequest(upload, bytes.byteLength, digest),
    'Ingestion',
  );
  const created = isNewIngestion(ingestion);
  let starting = false;
  try {
    ingestion = await sendChunks({ json: context.json, signal: upload.signal, maxChunk }, ingestion, bytes);
    ingestion = await context.json<Ingestion>(
      finalizeRequest(upload, ingestion.ingestionId, bytes.byteLength, digest),
      'Ingestion',
    );
    starting = true;
    // Awaited here, so a rejected start reaches the recovery and cleanup below.
    return await context.json<CaptureOperation>(
      startCaptureRequest(upload, ingestion.ingestionId, pdfPageNumbers),
      'CaptureOperation',
    );
  } catch (error) {
    // Only the start itself is recovered; an upload step never is.
    if (starting && isIngestionMismatch(error)) {
      return recoverStartedCapture(context, {
        upload,
        digest,
        byteLength: bytes.byteLength,
        replacement: ingestion,
        conflict: error,
      });
    }
    if (created && (!starting || isDefiniteRejection(error)))
      await deleteIngestionQuietly(context.transport, ingestion.ingestionId);
    throw error;
  }
}

function finalizeRequest(
  upload: CaptureUpload,
  ingestionId: string,
  totalBytes: number,
  digest: string,
): RuntimeTransportRequest {
  return {
    path: `/v2/ingestions/${encodeURIComponent(ingestionId)}/finalize`,
    method: 'POST',
    signal: upload.signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ protocolVersion: '2', totalBytes, sha256: digest }),
  };
}

function openIngestionRequest(
  upload: CaptureUpload,
  totalBytes: number,
  digest: string,
): RuntimeTransportRequest {
  return {
    path: '/v2/ingestions',
    method: 'POST',
    signal: upload.signal,
    headers: {
      'Content-Type': 'application/json',
      'X-Idempotency-Key': `${upload.clientRequestId}-ingestion`,
    },
    body: JSON.stringify({
      protocolVersion: '2',
      kind: upload.sourceKind,
      mode: 'file',
      clientRequestId: `${upload.clientRequestId}-ingestion`,
      fileName: upload.fileName,
      mediaType: upload.mediaType ?? 'application/octet-stream',
      totalBytes,
      sourceSha256: digest,
    }),
  };
}

/** Send the bytes from the ingestion's next offset in chunks of at most `maxChunk`. */
async function sendChunks(
  {
    json,
    signal,
    maxChunk,
  }: { readonly json: RuntimeJson; readonly signal?: AbortSignal; readonly maxChunk: number },
  opened: Ingestion,
  bytes: Uint8Array,
): Promise<Ingestion> {
  let ingestion = opened;
  for (let offset = ingestion.nextOffset; offset < bytes.byteLength; offset += maxChunk) {
    const chunk = bytes.slice(offset, Math.min(offset + maxChunk, bytes.byteLength));
    ingestion = await json<Ingestion>(
      {
        path: `/v2/ingestions/${encodeURIComponent(ingestion.ingestionId)}/chunks/${ingestion.nextChunkIndex}`,
        method: 'PUT',
        signal,
        headers: {
          'Content-Range': `bytes ${offset}-${offset + chunk.byteLength - 1}/${bytes.byteLength}`,
          Digest: `sha-256=${await sha256(chunk)}`,
          'X-Idempotency-Key': `${ingestion.ingestionId}-${ingestion.nextChunkIndex}`,
        },
        body: chunk,
      },
      'Ingestion',
    );
  }
  return ingestion;
}

function startCaptureRequest(
  upload: CaptureUpload,
  ingestionId: string,
  pdfPageNumbers: readonly number[] | undefined,
): RuntimeTransportRequest {
  return {
    path: '/v2/captures',
    method: 'POST',
    signal: upload.signal,
    headers: {
      'Content-Type': 'application/json',
      'X-Idempotency-Key': upload.clientRequestId,
    },
    body: JSON.stringify({
      protocolVersion: '2',
      clientRequestId: upload.clientRequestId,
      ingestionId,
      structuringMode: upload.structuringMode ?? 'runtime',
      targetLanguage: upload.targetLanguage ?? null,
      startPolicy: 'eager',
      ...(pdfPageNumbers === undefined ? {} : { pdfPageNumbers }),
      ...(upload.identifySpeakers ? { identifySpeakers: true } : {}),
      ...(upload.requireSpeechRecognitionGpu
        ? { requireSpeechRecognitionGpu: true }
        : {}),
      spokenLanguage: upload.spokenLanguage || undefined,
      expectedTerms: upload.expectedTerms ?? undefined,
    }),
  };
}

/**
 * Check a PDF page selection before any bytes are sent: one-based source pages
 * in ascending order without duplicates, at most 500 of them.
 */
function pdfPageSelection(
  pages: readonly number[] | undefined,
): readonly number[] | undefined {
  if (pages === undefined) return undefined;
  if (
    !Array.isArray(pages) ||
    pages.length < 1 ||
    pages.length > MAX_PDF_PAGE_SELECTION
  ) {
    throw new CaptureRuntimeProtocolError(
      `pdfPageNumbers must contain 1 to ${MAX_PDF_PAGE_SELECTION} pages.`,
    );
  }
  let previous = 0;
  for (const page of pages) {
    if (!Number.isSafeInteger(page) || page <= previous) {
      throw new CaptureRuntimeProtocolError(
        'pdfPageNumbers must list source pages in ascending order without duplicates.',
      );
    }
    previous = page;
  }
  return [...pages];
}

/** Stream ordered SSE events and resume with the latest accepted sequence. */
export async function* captureEvents(
  context: Pick<CaptureRequestContext, 'request'>,
  id: string,
  options: {
    readonly lastEventId?: string | number;
    readonly signal?: AbortSignal;
    readonly maxReconnects?: number;
  } = {},
): AsyncGenerator<CaptureEvent> {
  const maxReconnects = options.maxReconnects ?? 2;
  if (maxReconnects < 0 || !Number.isInteger(maxReconnects))
    throw new CaptureRuntimeProtocolError(
      'maxReconnects must be a non-negative integer.',
    );
  let previous =
    options.lastEventId === undefined ? -1 : Number(options.lastEventId);
  let reconnects = 0;
  while (true) {
    const response = await context.request({
      path: `/v2/captures/${encodeURIComponent(id)}/events`,
      signal: options.signal,
      headers: {
        Accept: 'text/event-stream',
        ...(previous < 0 ? {} : { 'Last-Event-ID': String(previous) }),
      },
    });
    try {
      for await (const frame of decodeSse(response)) {
        const event = parseJsonFrame<CaptureEvent>(frame);
        if (event.captureId !== id || event.sequence <= previous)
          throw new CaptureRuntimeProtocolError(
            'Capture Runtime returned an invalid event identity or sequence.',
          );
        assertCaptureProgress(
          event as unknown as Record<string, unknown>,
          'CaptureEvent',
        );
        previous = event.sequence;
        yield event;
        if (['completed', 'failed', 'cancelled'].includes(event.eventType))
          return;
      }
    } catch (error) {
      const retryable =
        error instanceof CaptureTransportError ||
        (error instanceof CaptureRuntimeError && error.retryable);
      if (!retryable || reconnects >= maxReconnects) throw error;
      reconnects += 1;
      continue;
    }
    if (reconnects >= maxReconnects) return;
    reconnects += 1;
  }
}
