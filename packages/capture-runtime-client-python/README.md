# capture-runtime-client

Backend-side Capture Runtime client SDK.  It owns loopback endpoint
validation, readiness/schema-hash negotiation, authenticated HTTP and
deterministic in-memory transports, canonical v2 request methods, SSE decoding, and
redacted common errors. Generated Pydantic models are private SDK build input;
consumers import them from `capture_runtime_client`, never from a generated
contracts package.

A failed capture's `error.retryable` is true only when trying the same capture
again, without changing its input or the environment, may succeed: the cause
is transient by nature, such as an interrupted capture or a worker that timed
out. A failure the same input repeats, or whose cause the runtime cannot tell,
reports false, so a host that resends on `retryable` does not loop.
