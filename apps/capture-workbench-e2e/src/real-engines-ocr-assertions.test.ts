import assert from 'node:assert/strict';
import test from 'node:test';

import type {
  DesktopLibraryDetailRecord,
  OcrEvidencePageRecord,
  OcrEvidenceRecord,
  RawSegmentRecord,
} from './real-engines-journey.ts';
import {
  assertRealOcrDocumentResult,
  computeOcrEvidenceDigest,
} from './real-engines-ocr-assertions.ts';

const FILE_SHA = 'a'.repeat(64);
const OTHER_SHA = 'b'.repeat(64);
const CONTRACT_SHA = 'c'.repeat(64);
const PROFILE_SPEC_SHA = 'd'.repeat(64);
const WORKER_SHA = 'e'.repeat(64);
const MODEL_DIGEST = `sha256:${'f'.repeat(64)}`;

function buildEvidence(
  pages: readonly OcrEvidencePageRecord[],
  overrides: Partial<Omit<OcrEvidenceRecord, 'digest'>> = {},
): OcrEvidenceRecord {
  const withoutDigest: Omit<OcrEvidenceRecord, 'digest'> = {
    schemaVersion: 1,
    captureId: 'synthetic-capture-1',
    sourceSha256: FILE_SHA,
    status: 'completed',
    pageCount: pages.length,
    pages,
    summary: {
      normalizedCharCount: pages.reduce((sum, page) => sum + page.normalizedCharCount, 0),
      boxCount: pages.reduce((sum, page) => sum + page.boxCount, 0),
      confidenceSummary: {
        scoreState: 'numeric',
        numericCount: pages.reduce((sum, page) => sum + page.confidenceSummary.numericCount, 0),
        min: 0.9,
        max: 0.95,
        mean: 0.925,
      },
    },
    provenance: {
      status: 'resolved',
      runtimeVersion: '0.0.0-synthetic',
      contractSha256: CONTRACT_SHA,
      engine: 'text-recognition',
      model: 'synthetic-ocr-model',
      modelDigest: MODEL_DIGEST,
      device: 'directml',
      profileId: 'synthetic-profile',
      profileSpecSha256: PROFILE_SPEC_SHA,
      workerSha256: WORKER_SHA,
    },
    ...overrides,
  };
  return {
    ...withoutDigest,
    digest: computeOcrEvidenceDigest(withoutDigest),
  };
}

function recognizedPage(page: number): OcrEvidencePageRecord {
  return {
    page,
    status: 'recognized',
    raster: { width: 800, height: 1200 },
    normalizedCharCount: 12,
    boxCount: 2,
    confidence: 0.925,
    confidenceSummary: {
      scoreState: 'numeric',
      numericCount: 2,
      min: 0.9,
      max: 0.95,
      mean: 0.925,
    },
  };
}

function emptyPage(page: number): OcrEvidencePageRecord {
  return {
    page,
    status: 'empty',
    raster: { width: 800, height: 1200 },
    normalizedCharCount: 0,
    boxCount: 0,
    confidence: null,
    confidenceSummary: {
      scoreState: 'none',
      numericCount: 0,
      min: null,
      max: null,
      mean: null,
    },
  };
}

function validImageDetail(): DesktopLibraryDetailRecord {
  const segments: readonly RawSegmentRecord[] = [
    {
      segmentId: 'seg-1',
      order: 0,
      locator: { kind: 'page', page: 1, boundingBox: null },
      text: 'synthetic line one',
      speaker: null,
      speakerOverlap: false,
    },
    {
      segmentId: 'seg-2',
      order: 1,
      locator: { kind: 'page', page: 1, boundingBox: [1, 2, 3, 4] },
      text: 'synthetic line two',
    },
  ];
  return {
    documentId: 'doc-image-1',
    fileName: 'synthetic.png',
    mediaType: 'image/png',
    status: 'awaiting_confirmation',
    stage: 'awaiting_structuring',
    hasRaw: true,
    pageCount: 1,
    raw: {
      source: { sha256: FILE_SHA },
      segments,
      sourceText: 'synthetic line one\nsynthetic line two',
    },
    ocrEvidence: buildEvidence([recognizedPage(1)]),
  };
}

function validTwoPagePdfDetail(): DesktopLibraryDetailRecord {
  const segments: readonly RawSegmentRecord[] = [
    {
      segmentId: 'seg-1',
      order: 0,
      locator: { kind: 'page', page: 1, boundingBox: null },
      text: 'synthetic page one',
      speaker: null,
      speakerOverlap: false,
    },
    {
      segmentId: 'seg-2',
      order: 1,
      locator: { kind: 'page', page: 1 },
      text: '   ',
    },
    {
      segmentId: 'seg-3',
      order: 2,
      locator: { kind: 'page', page: 2 },
      text: 'synthetic page two',
    },
  ];
  return {
    documentId: 'doc-pdf-1',
    fileName: 'synthetic.pdf',
    mediaType: 'application/pdf',
    status: 'awaiting_confirmation',
    stage: 'awaiting_structuring',
    hasRaw: true,
    pageCount: 2,
    raw: {
      source: { sha256: FILE_SHA },
      segments,
      // Producer rule (project_source_text): joins all segments, including whitespace-only ones.
      sourceText: 'synthetic page one\n   \nsynthetic page two',
      ocrPageScope: {
        sourcePageCount: 5,
        requestedPageNumbers: [1, 2],
        processedPageNumbers: [1, 2],
      },
    },
    ocrEvidence: buildEvidence([recognizedPage(1), recognizedPage(2)]),
  };
}

test('valid synthetic image and two-page PDF records pass all assertions', () => {
  const imageResult = assertRealOcrDocumentResult({
    detail: validImageDetail(),
    sourceSha256: FILE_SHA,
    sourceKind: 'image',
    screenPageTexts: ['synthetic line one\nsynthetic line two'],
  });
  assert.equal(imageResult.pageCount, 1);
  assert.equal(imageResult.segmentCount, 2);

  const pdfResult = assertRealOcrDocumentResult({
    detail: validTwoPagePdfDetail(),
    sourceSha256: FILE_SHA,
    sourceKind: 'pdf',
    screenPageTexts: ['synthetic page one', 'synthetic page two'],
  });
  assert.equal(pdfResult.pageCount, 2);
  assert.equal(pdfResult.segmentCount, 3);
});

test('segment validation rejects empty, duplicate, out-of-order, or invalid-locator segments', () => {
  const noSegments = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...noSegments, raw: { ...noSegments.raw!, segments: [] } },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: [''],
      }),
    /at least one segment/u,
  );

  const allEmpty = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...allEmpty,
          raw: {
            ...allEmpty.raw!,
            segments: [{ segmentId: 'seg-1', order: 0, locator: { kind: 'page', page: 1 }, text: '   ' }],
            sourceText: '   ',
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: [''],
      }),
    /at least one non-empty segment/u,
  );

  const emptyId = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...emptyId,
          raw: {
            ...emptyId.raw!,
            segments: [{ ...emptyId.raw!.segments![0], segmentId: '  ' }, emptyId.raw!.segments![1]],
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /segmentId must be a non-empty string/u,
  );

  const duplicateId = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...duplicateId,
          raw: {
            ...duplicateId.raw!,
            segments: [duplicateId.raw!.segments![0], { ...duplicateId.raw!.segments![1], segmentId: 'seg-1' }],
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /segmentId must be unique/u,
  );

  const badOrder = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...badOrder,
          raw: {
            ...badOrder.raw!,
            segments: [badOrder.raw!.segments![0], { ...badOrder.raw!.segments![1], order: 5 }],
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /order must equal its index/u,
  );

  const timeLocator = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...timeLocator,
          raw: {
            ...timeLocator.raw!,
            segments: [
              { ...timeLocator.raw!.segments![0], locator: { kind: 'time', startMs: 0, endMs: 100 } },
              timeLocator.raw!.segments![1],
            ],
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /locator\.kind must be page/u,
  );

  const zeroPage = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...zeroPage,
          raw: {
            ...zeroPage.raw!,
            segments: [
              { ...zeroPage.raw!.segments![0], locator: { kind: 'page', page: 0 } },
              zeroPage.raw!.segments![1],
            ],
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /locator\.page must be an integer >= 1/u,
  );
});

test('sourceText and source.sha256 rules match the producer contract without leaking text', () => {
  const skippedEmpty = validTwoPagePdfDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...skippedEmpty,
          raw: { ...skippedEmpty.raw!, sourceText: 'synthetic page one\nsynthetic page two' },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one', 'synthetic page two'],
      }),
    (error: unknown) => {
      assert.ok(error instanceof Error);
      assert.match(error.message, /sourceText must equal the segment texts joined with newlines/u);
      assert.doesNotMatch(error.message, /synthetic page/u);
      return true;
    },
  );

  const wrongSha = validImageDetail();
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...wrongSha, raw: { ...wrongSha.raw!, source: { sha256: OTHER_SHA } } },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /source SHA-256 did not match/u,
  );
});

test('ocrEvidence validates schemaVersion, sourceSha256, pageCount, digest, provenance, and content', () => {
  const image = validImageDetail();
  const baseEvidence = image.ocrEvidence!;

  const badSchema = buildEvidence([recognizedPage(1)], { schemaVersion: 2 });
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: badSchema },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /schemaVersion must be 1/u,
  );

  const badSha = buildEvidence([recognizedPage(1)], { sourceSha256: OTHER_SHA });
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: badSha },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /evidence sourceSha256 did not match/u,
  );

  const badDigest = { ...baseEvidence, digest: OTHER_SHA };
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: badDigest },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /evidence digest did not match/u,
  );

  const allEmptyEvidence = buildEvidence([emptyPage(1)]);
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: allEmptyEvidence },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /at least one recognized page/u,
  );

  const twoPageImageEvidence = buildEvidence([recognizedPage(1), recognizedPage(2)]);
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: twoPageImageEvidence },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /Image OCR evidence must have exactly 1 recognized page/u,
  );

  const zeroRaster = buildEvidence([
    { ...recognizedPage(1), raster: { width: 0, height: 1200 } },
  ]);
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: zeroRaster },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /raster width must be a positive integer/u,
  );

  const noBoxes = buildEvidence([{ ...recognizedPage(1), boxCount: 0 }]);
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: noBoxes },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /must have characters, boxes, and numeric confidence/u,
  );

  const badModelDigest = buildEvidence([recognizedPage(1)], {
    provenance: { ...baseEvidence.provenance, modelDigest: 'invalid' },
  });
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: badModelDigest },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /modelDigest/u,
  );

  const badWorkerSha = buildEvidence([recognizedPage(1)], {
    provenance: { ...baseEvidence.provenance, workerSha256: 'bad' },
  });
  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: { ...image, ocrEvidence: badWorkerSha },
        sourceSha256: FILE_SHA,
        sourceKind: 'image',
        screenPageTexts: ['synthetic line one\nsynthetic line two'],
      }),
    /workerSha256/u,
  );
});

test('PDF ocrPageScope and screen text assertions enforce prefix, processed pages, and exact page text', () => {
  const pdf = validTwoPagePdfDetail();

  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...pdf,
          raw: {
            ...pdf.raw!,
            ocrPageScope: {
              sourcePageCount: 501,
              requestedPageNumbers: [1, 2],
              processedPageNumbers: [1, 2],
            },
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one', 'synthetic page two'],
      }),
    /sourcePageCount must be an integer between 1 and 500/u,
  );

  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...pdf,
          raw: {
            ...pdf.raw!,
            ocrPageScope: {
              sourcePageCount: 5,
              requestedPageNumbers: [1, 3],
              processedPageNumbers: [1, 3],
            },
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one', 'synthetic page two'],
      }),
    /ordered prefix starting at 1/u,
  );

  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: {
          ...pdf,
          raw: {
            ...pdf.raw!,
            ocrPageScope: {
              sourcePageCount: 5,
              requestedPageNumbers: [1, 2],
              processedPageNumbers: [1],
            },
          },
        },
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one', 'synthetic page two'],
      }),
    /processedPageNumbers must equal requestedPageNumbers/u,
  );

  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: pdf,
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one'],
      }),
    /Screen page count \(1\) must equal PDF processedPageNumbers length \(2\)/u,
  );

  assert.throws(
    () =>
      assertRealOcrDocumentResult({
        detail: pdf,
        sourceSha256: FILE_SHA,
        sourceKind: 'pdf',
        screenPageTexts: ['synthetic page one', 'wrong text'],
      }),
    (error: unknown) => {
      assert.ok(error instanceof Error);
      assert.match(error.message, /Screen text on page 2 did not match/u);
      assert.doesNotMatch(error.message, /wrong text|synthetic page/u);
      return true;
    },
  );
});
