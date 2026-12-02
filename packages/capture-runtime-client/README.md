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
out. A failure the same input repeats, or whose cause the runtime cannot tell,
reports false, so a host that resends on `retryable` does not loop.
