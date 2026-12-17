# Capture Runtime test levels

The directory is intentionally split by failure boundary:

- `unit/`: hermetic functions, validators, adapters, and deterministic contract fixtures.
- `integration/`: multiple runtime components wired together with controlled downloaders, workers, processes, or API clients.

Nx targets collect one level at a time:

```text
capture-runtime:test-unit
capture-runtime:test-integration
```

## PDF OCR evidence

`capture-workbench-desktop:smoke-real-media` checks page coverage
and page-specific anchors using `<pdf>.expected.json`. Set
`CAPTURE_REAL_MEDIA_REQUIRE_PDF_PAGE_COVERAGE=1` to require the file.
Only an absent optional file yields `pdfPageComparison: skipped`. A valid
comparison yields `compared`. Missing keys or unknown keys fail preflight.

`tests/integration/test_engine_installation.py` proves the worker download when
a server answers 416 to `Range: bytes=0-0`: one complete download follows, and
a damaged body of the same length fails the catalog checksum.
