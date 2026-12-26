# capture-runtime-client

Backend-side Capture Runtime client SDK.  It owns loopback endpoint
validation, readiness/schema-hash negotiation, authenticated HTTP and
deterministic in-memory transports, canonical v2 request methods, SSE decoding, and
redacted common errors. Generated Pydantic models are private SDK build input;
consumers import them from `capture_runtime_client`, never from a generated
contracts package.

Supported Python versions: 3.12 to 3.15.

A failed capture's `error.retryable` is true only when trying the same capture
again, without changing its input or the environment, may succeed: the cause
is transient by nature, such as an interrupted capture or a worker that timed
out. A recording whose speech recognition ran out of memory fails with
`speech_recognition_memory_exhausted` (`retryable: true`); starting the capture
again can succeed. A failure the same input repeats, or whose cause the runtime cannot tell,
reports false, so a host that resends on `retryable` does not loop.

## Sharing one client between threads

Several threads may share one `CaptureRuntimeClient`. Before its first request
below `/v2/` other than readiness, the client discovers and checks the
runtime's contract:

- threads that need it at the same time wait for one discovery and share its
  result, and none of their requests goes out before the check succeeded;
- if the discovery fails, every waiting call raises that same error, without
  trying again on its own; the next call starts a new discovery. An interrupt
  is not shared: a waiting call takes the discovery over;
- only the discovery makes other calls wait. `handshake()`, uploads, event
  streams and slow requests hold up no other thread;
- `close()` does not wait either: calls still running in other threads fail,
  so close the client when they are done.

A custom transport must accept requests from several threads, and must not call
the client from inside a discovery request; that is reported as `re-entered`.
Read one `capture_events` iterator from one thread at a time.

## Speech recognition on the GPU

A recording upload may set `require_speech_recognition_gpu=True` (on
`CaptureUpload` or as a keyword of `upload_path`). That capture then runs
speech recognition on the GPU or fails: it ignores the runtime's CPU preference
and never falls back to the CPU. When the installed speech content is the CPU
pack, no GPU can be used, or the GPU run fails, the capture ends `failed` with
`speech_recognition_gpu_unavailable`; for a PDF or image it ends with
`invalid_speech_recognition_gpu_requirement`. Speaker identification keeps its
own device. The client sends the field only when it is true.

```python
operation = client.upload_path(
    Path("hearing.m4a"),
    source_kind="recording",
    client_request_id=client_request_id,
    media_type="audio/mp4",
    require_speech_recognition_gpu=True,
)
```

## Recovering a capture after a lost start response

Retry a start whose response was lost with the same `client_request_id`,
upload and options. While the first ingestion still exists the runtime returns
the same capture. If the first ingestion has been deleted, the retry uploads a
new ingestion of the same source and the runtime refuses it with
`409 capture_ingestion_mismatch`. `start_capture` then:

1. looks the capture up once with `GET /v2/captures/by-client-request-id`;
2. checks its source (digest, size, file name, media type and kind) against
   this upload and the runtime's record of it;
3. deletes the refused ingestion, never the recovered capture or its ingestion;
4. returns the recovered capture, whatever its status, including `completed`
   and `failed`.

If the lookup fails, the capture was deleted or pruned, or its source differs,
`start_capture` raises `CaptureRecoveryError` with the runtime's 409 in
`conflict` and the lookup failure, if any, as `__cause__`. It never starts the
capture again. Every other conflict (`idempotency_conflict`), authentication
failures and interrupts reach the caller unchanged; an interrupt is never
followed by a network cleanup. Between the 409 and the lookup
the request id can be released (deleted or pruned) and reused by another start;
the source check is what guards against returning that capture.

When a start fails for any other reason, the client deletes the ingestion only
when this call created it and no capture can be using it: the failure came
before the start was sent, or the runtime refused the start with a 4xx other
than a conflict. It keeps the ingestion after `idempotency_conflict`, a 5xx
or a lost response, and never deletes an ingestion the open returned from an
earlier attempt with the same request id; the runtime's ingestion expiry
removes what is left. The cleanup is one request without retries, and its
failure never replaces the original error.

A host can also find or delete the capture of a request id directly:

```python
operation = client.get_capture_by_client_request_id(client_request_id)
client.delete_capture_by_client_request_id(client_request_id)
```

Both send the id in `X-Idempotency-Key`. The runtime answers
`404 capture_not_found` once the capture is deleted or pruned (terminal
captures are kept for `CAPTURE_RETENTION_HOURS`, 24 by default); a lookup does
not extend that.
