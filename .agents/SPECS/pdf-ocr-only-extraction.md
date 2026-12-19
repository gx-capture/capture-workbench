# PDF OCR-only extraction spec

## Purpose

Make the rendered PDF page the only source of truth for PDF capture. Every
selected PDF page is rendered by PDFium and recognized by the existing
PaddleOCR 3.7 ONNX worker. Embedded PDF text is never read or returned.

## Non-goals

- Do not add another OCR engine or a second PDF parsing service.
- Do not preserve `pdf-embedded-text` or mixed embedded/OCR extraction modes.
- Keep existing Capture Runtime v2 fields compatible; the additive capture
  request page scope and raw page-scope evidence are explicit v2 fields.
- Do not claim a local candidate is published or installed-package evidence.

## Interfaces

- `StartCapture` accepts optional `pdfPageNumbers`: one-based source pages in
  ascending order without duplicates, at most 500, each within the PDF. OCR
  pages, page locators and `ocrPageScope` keep those source page numbers. The
  page limit counts the selected pages; a page past the end of the PDF or more
  pages than the limit fails the capture with `invalid_pdf_page_selection`.
  When it is omitted, the existing all-page behavior remains unchanged. The normal
  desktop app omits this field; only the feature-gated packaged Phase 1
  acceptance harness advertises `[1]` through the private native status seam.
  A missing or malformed status value is treated as omitted, so an ordinary
  PDF always remains an all-page `1..N` capture.
- `RawCapture` carries additive `ocrPageScope` evidence with the source page
  count and the requested/processed page numbers.
- The internal OCR worker PDF request receives `maxPages`, `renderScale`, and
  optional `pageNumbers` (the same selection); it renders only selected pages
  in source order and labels each with its source page number.
- PDF capture requires the `text-recognition` runtime requirement to be ready.
- Successful PDF extraction reports the existing `text-recognition` engine and
  PaddleOCR model/device provenance.
- Validated, consecutive OCR worker pages update the existing V2 `progress`
  field and `checkpoint` events while capture remains `extracting`. Progress
  is `0.9 * completed / requested`, including successfully processed empty
  pages; the final 10% remains reserved for structuring. These events contain
  counts expressed as a fraction, not OCR text or a success receipt. The
  capture also reports `pagesDone`/`pagesTotal` (both or neither). Raw text
  and terminal success still require complete result/provenance validation.

## Key decisions

- Remove `pypdf` from production dependencies and extraction code.
- Keep PDFium inside the separately packaged OCR worker; the core executable
  does not absorb PDF rendering or PaddleOCR dependencies.
- Reuse the existing bounded, cancellable, one-page-at-a-time worker path.
- Cert Prep rejects PDF capture before upload when text recognition is not ready,
  matching its existing image admission policy.

## Edge cases and failure modes

- Unreadable, empty, oversized, or over-page-limit PDFs fail in the OCR worker.
- Cancellation is checked before each page render and recognition operation.
- A page with no recognized text does not create an empty segment; a document
  with no non-empty OCR segments fails closed.
- Empty recognition regions are skipped only after their text type, score,
  polygon and array cardinality pass validation. Malformed metadata still
  rejects the result. Blank regions do not abort an otherwise readable page.
- Cancelled, failed, deleted or completed captures receive no further OCR
  progress. Malformed, duplicate, out-of-order or raster-mismatched worker
  frames cannot advance the public completed-page fraction.
- Worker/model unavailability is reported as the existing typed runtime
  requirement failure before Cert Prep dispatches the upload.

## Acceptance criteria

- No production source or dependency imports `pypdf`.
- A PDF with a non-empty but incorrect text layer still invokes PaddleOCR for
  every selected page and returns only OCR worker text.
- The packaged Phase 1 desktop journey for the canonical 46-page PDF proves
  `sourcePageCount: 46`, `requestedPageNumbers: [1]`, and
  `processedPageNumbers: [1]`; its visible raw and structured page locators
  contain no page 2 through 46.
- The OCR worker enforces the configured PDF page limit and preserves page
  order while holding at most one rendered page image at a time.
- Cert Prep blocks PDF and image capture when `text-recognition` is not ready.
- Separately collected Nx unit and integration targets pass without Nx cache.
- The real-media smoke must return OCR text for all 44 pages of the real
  2024-07 N1 PDF. Eight manually transcribed samples from rendered pages 2, 8, 15, 22,
  29, 36, 41, and 44 must match as exact substrings after NFKC normalization
  and whitespace removal; embedded-text provenance is rejected.

## Test boundaries

### Unit tests (`tests/unit`)

- Runtime tests fake worker dispatch for all-page routing and PDF limit
  validation; they do not constitute OCR acceptance.
- Cert Prep frontend/backend tests use fake runtime clients to prove PDF
  admission is OCR-gated and no upload is dispatched when unavailable.

### Integration tests (`tests/integration`)

- When the worker server rejects the initial byte range with HTTP 416, the
  installer makes one full download and checks its catalog digest.
- A paused OCR transport drives the real worker client, extractor, service
  and HTTP routes: page progress is visible before terminal output, raw text
  is unavailable until validation, and late frames after cancellation have
  no effect. Invalid terminal output remains a failure despite prior progress.

### Real PDF OCR

Run `capture-workbench-desktop:smoke-real-media` with
`CAPTURE_REAL_MEDIA_REQUIRE_PDF_PAGE_COVERAGE=1`. Supply the page count and
page-specific anchors in `<pdf>.expected.json`. Require `pdfPageComparison`
to be `compared` and verify the OCR provenance.
