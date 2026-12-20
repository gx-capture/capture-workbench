# @gx-capture/capture-runtime-client

Framework-neutral Capture Runtime client SDK.  The package owns endpoint
discovery, compatibility/hash negotiation, transport adapters, protocol
decoding, and common errors.  Angular, desktop, and other hosts can build a
thin adapter over the same client without importing generated wire contracts.

The HTTP adapter is for a backend or trusted local process. Browser code must
not receive a sidecar URL or Bearer token; expose a host-backend adapter (or a
trusted local-process bridge) to the browser instead. Bearer credentials are
only attached after the destination has been validated as an HTTP loopback
origin. Requests always omit browser credentials and reject redirects.

A failed capture's `error.retryable` is true only when trying the same capture
again, without changing its input or the environment, may succeed: the cause
is transient by nature, such as an interrupted capture or a worker that timed
out. A recording whose speech recognition ran out of memory fails with
`speech_recognition_memory_exhausted` (`retryable: true`); starting the capture
again can succeed. A failure the same input repeats, or whose cause the runtime cannot tell,
reports false, so a host that resends on `retryable` does not loop.

## Speech recognition on the GPU

A recording upload may set `requireSpeechRecognitionGpu: true`. That capture
then runs speech recognition on the GPU or fails: it ignores the runtime's CPU
preference and never falls back to the CPU. When the installed speech content
is the CPU pack, no GPU can be used, or the GPU run fails, the capture ends
`failed` with `speech_recognition_gpu_unavailable`; for a PDF or image it ends
with `invalid_speech_recognition_gpu_requirement`. Speaker identification keeps
its own device. The client sends the field only when it is `true`.

```ts
await client.startCapture({
  fileName: 'hearing.m4a',
  body,
  mediaType: 'audio/mp4',
  sourceKind: 'recording',
  clientRequestId,
  requireSpeechRecognitionGpu: true,
});
```

## Recovering a capture after a lost start response

Retry a start whose response was lost with the same `clientRequestId`, upload
and options. While the first ingestion still exists the runtime returns the
same capture. If the first ingestion has been deleted, the retry uploads a new
ingestion of the same source and the runtime refuses it with
`409 capture_ingestion_mismatch`. `startCapture` then:

1. looks the capture up once with `GET /v2/captures/by-client-request-id`;
2. checks its source (digest, size, file name, media type and kind) against
   this upload and the runtime's record of it;
3. deletes the refused ingestion, never the recovered capture or its ingestion;
4. returns the recovered capture, whatever its status, including `completed`
   and `failed`.

If the lookup fails, the capture was deleted or pruned, or its source differs,
`startCapture` throws `CaptureRecoveryError` with the runtime's 409 in
`conflict` and the lookup failure, if any, in `lookupError`. It never starts the
capture again. Every other conflict (`idempotency_conflict`), authentication
failures and aborts reach the caller unchanged. Between the 409 and the lookup
the request id can be released (deleted or pruned) and reused by another start;
the source check is what guards against returning that capture.

When a start fails for any other reason, the client deletes the ingestion only
when this call created it and no capture can be using it: the failure came
before the start was sent, or the runtime refused the start with a 4xx other
than a conflict. It keeps the ingestion after `idempotency_conflict`, a 5xx,
a lost response or an abort after the start was sent, and never deletes an
ingestion the open returned from an earlier attempt with the same request id;
the runtime's ingestion expiry removes what is left. The cleanup is one request
without retries, and its failure never replaces the original error.

A host can also find or delete the capture of a request id directly:

```ts
const operation = await client.getCaptureByClientRequestId(clientRequestId);
await client.deleteCaptureByClientRequestId(clientRequestId);
```

Both send the id in `X-Idempotency-Key`. The runtime answers
`404 capture_not_found` once the capture is deleted or pruned (terminal
captures are kept for `CAPTURE_RETENTION_HOURS`, 24 by default); a lookup does
not extend that.
