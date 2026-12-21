/** Pure assertions for stored OCR documents, evidence, page scope, and screen text. */
import { createHash } from 'node:crypto';
import type {
  DesktopLibraryDetailRecord,
  OcrEvidenceConfidenceSummaryRecord,
  OcrEvidencePageRecord,
  OcrEvidenceRecord,
  OcrPageScopeRecord,
  RawSegmentLocatorRecord,
  RawSegmentRecord,
} from './real-engines-journey.ts';

const SHA256_PATTERN = /^[a-f0-9]{64}$/u;
const MODEL_DIGEST_PATTERN = /^sha256:[a-f0-9]{64}$/u;
const ZERO_MODEL_DIGEST = `sha256:${'0'.repeat(64)}`;
const MAX_PDF_PAGES = 500;
const MAX_STRING_LENGTH = 256;

export interface RealOcrDocumentInput {
  readonly detail: DesktopLibraryDetailRecord;
  readonly sourceSha256: string;
  readonly sourceKind: 'image' | 'pdf';
  readonly screenPageTexts: readonly string[];
}

export interface RealOcrDocumentVerification {
  readonly evidenceDigest: string;
  readonly pageCount: number;
  readonly segmentCount: number;
}

export interface ExpectedVisibleOcrPage {
  readonly page: number;
  readonly text: string;
}

/**
 * Verifies one stored OCR document (image or PDF): segments, raw.sourceText,
 * raw.source.sha256, ocrEvidence structure and digest, PDF ocrPageScope, and
 * exact screen text per page. Error messages never include recognised text,
 * file names, or paths.
 */
export function assertRealOcrDocumentResult(
  input: RealOcrDocumentInput,
): RealOcrDocumentVerification {
  const { detail, sourceSha256, sourceKind, screenPageTexts } = input;
  if (!isSha256(sourceSha256)) {
    throw new Error('Expected source SHA-256 must be 64 lowercase hex characters.');
  }

  const raw = detail.raw;
  if (!raw) {
    throw new Error('Stored OCR record must include raw capture data.');
  }
  if (!isSha256(raw.source?.sha256) || raw.source.sha256 !== sourceSha256) {
    throw new Error('Stored OCR source SHA-256 did not match the supplied file.');
  }

  const segments = raw.segments;
  if (!Array.isArray(segments) || segments.length === 0) {
    throw new Error('Stored OCR record must contain at least one segment.');
  }
  assertValidOcrSegments(segments);

  if (typeof raw.sourceText !== 'string' || raw.sourceText.trim().length === 0) {
    throw new Error('Stored OCR sourceText must be a non-empty string.');
  }
  const expectedSourceText = segments.map((segment) => segment.text).join('\n');
  if (raw.sourceText !== expectedSourceText) {
    throw new Error('Stored OCR sourceText must equal the segment texts joined with newlines.');
  }

  const evidence = detail.ocrEvidence;
  if (!evidence) {
    throw new Error('Stored OCR record must include OCR evidence.');
  }
  assertValidOcrEvidence(evidence, sourceSha256, sourceKind);

  if (sourceKind === 'pdf') {
    const scope = assertValidPdfPageScope(raw.ocrPageScope);
    const processedSet = new Set(scope.processedPageNumbers);
    for (const [index, segment] of segments.entries()) {
      if (segment.locator.page === undefined || !processedSet.has(segment.locator.page)) {
        throw new Error(`Stored OCR segment[${index}] page was not in processedPageNumbers.`);
      }
    }
    if (screenPageTexts.length !== scope.processedPageNumbers.length) {
      throw new Error(
        `Screen page count (${screenPageTexts.length}) must equal PDF processedPageNumbers length (${scope.processedPageNumbers.length}).`,
      );
    }
  } else if (screenPageTexts.length !== 1) {
    throw new Error(`Image OCR must show exactly 1 page on screen, got ${screenPageTexts.length}.`);
  }

  const expectedPages = composeVisibleOcrPages(segments, raw.ocrPageScope);
  if (screenPageTexts.length !== expectedPages.length) {
    throw new Error(
      `Screen page count (${screenPageTexts.length}) must equal composed OCR page count (${expectedPages.length}).`,
    );
  }
  for (const [index, expectedPage] of expectedPages.entries()) {
    const actualNormalized = screenPageTexts[index].replace(/\r\n/gu, '\n');
    if (actualNormalized !== expectedPage.text) {
      throw new Error(
        `Screen text on page ${expectedPage.page} did not match the stored OCR segments.`,
      );
    }
  }

  return {
    evidenceDigest: evidence.digest,
    pageCount: evidence.pageCount,
    segmentCount: segments.length,
  };
}

/**
 * Composes visible OCR page texts the same way `groupRawOcrPages` in the
 * Workbench renders them: skips whitespace-only segments, includes empty
 * processed pages from `ocrPageScope`, sorts pages ascending, sorts segments
 * within a page by `order` ascending, and joins their `text` with `\n`.
 */
export function composeVisibleOcrPages(
  segments: readonly RawSegmentRecord[],
  ocrPageScope?: OcrPageScopeRecord | null,
): readonly ExpectedVisibleOcrPage[] {
  const pages = new Map<number, { readonly order: number; readonly text: string }[]>();
  for (const segment of segments) {
    if (segment.locator.kind !== 'page' || segment.locator.page === undefined) continue;
    if (segment.text.trim() === '') continue;
    const group = pages.get(segment.locator.page) ?? [];
    group.push({ order: segment.order, text: segment.text });
    pages.set(segment.locator.page, group);
  }
  for (const page of ocrPageScope?.processedPageNumbers ?? []) {
    if (Number.isSafeInteger(page) && page >= 1 && !pages.has(page)) {
      pages.set(page, []);
    }
  }
  return [...pages.entries()]
    .sort((left, right) => left[0] - right[0])
    .map(([page, pageSegments]) => ({
      page,
      text: [...pageSegments]
        .sort((left, right) => left.order - right.order)
        .map((segment) => segment.text)
        .join('\n'),
    }));
}

/** Computes the canonical SHA-256 digest of an OCR evidence record (excluding `digest`). */
export function computeOcrEvidenceDigest(evidence: Omit<OcrEvidenceRecord, 'digest'> | OcrEvidenceRecord): string {
  const payload: Record<string, unknown> = { ...(evidence as unknown as Record<string, unknown>) };
  delete payload['digest'];
  return createHash('sha256').update(canonicalJson(payload), 'utf8').digest('hex');
}

function assertValidOcrSegments(segments: readonly RawSegmentRecord[]): void {
  const seenIds = new Set<string>();
  let nonEmptyCount = 0;

  for (const [index, segment] of segments.entries()) {
    if (typeof segment.segmentId !== 'string' || segment.segmentId.trim().length === 0) {
      throw new Error(`Stored OCR segment[${index}] segmentId must be a non-empty string.`);
    }
    if (seenIds.has(segment.segmentId)) {
      throw new Error(`Stored OCR segment[${index}] segmentId must be unique.`);
    }
    seenIds.add(segment.segmentId);

    if (segment.order !== index) {
      throw new Error(`Stored OCR segment[${index}] order must equal its index (${index}).`);
    }
    if (typeof segment.text !== 'string') {
      throw new Error(`Stored OCR segment[${index}] text must be a string.`);
    }
    if (segment.text.trim().length > 0) {
      nonEmptyCount += 1;
    }
    if (segment.speaker !== undefined && segment.speaker !== null && typeof segment.speaker !== 'string') {
      throw new Error(`Stored OCR segment[${index}] speaker must be a string or null.`);
    }
    if (segment.speakerOverlap !== undefined && typeof segment.speakerOverlap !== 'boolean') {
      throw new Error(`Stored OCR segment[${index}] speakerOverlap must be a boolean.`);
    }

    assertValidPageLocator(segment.locator, index);
  }

  if (nonEmptyCount === 0) {
    throw new Error('Stored OCR record must contain at least one non-empty segment.');
  }
}

function assertValidPageLocator(locator: RawSegmentLocatorRecord, index: number): void {
  if (locator === null || typeof locator !== 'object' || Array.isArray(locator)) {
    throw new Error(`Stored OCR segment[${index}] locator must be an object.`);
  }
  if (locator.kind !== 'page') {
    throw new Error(`Stored OCR segment[${index}] locator.kind must be page.`);
  }
  if (!Number.isSafeInteger(locator.page) || Number(locator.page) < 1) {
    throw new Error(`Stored OCR segment[${index}] locator.page must be an integer >= 1.`);
  }
  for (const key of Object.keys(locator)) {
    if (key !== 'kind' && key !== 'page' && key !== 'boundingBox') {
      throw new Error(`Stored OCR segment[${index}] locator has unexpected field.`);
    }
  }
  if (locator.boundingBox !== undefined && locator.boundingBox !== null) {
    const box = locator.boundingBox;
    if (!Array.isArray(box) || box.length !== 4 || box.some((n) => typeof n !== 'number' || !Number.isFinite(n))) {
      throw new Error(`Stored OCR segment[${index}] locator.boundingBox must be null or 4 finite numbers.`);
    }
  }
}

function assertValidPdfPageScope(scope: OcrPageScopeRecord | null | undefined): OcrPageScopeRecord {
  if (scope === null || scope === undefined || typeof scope !== 'object' || Array.isArray(scope)) {
    throw new Error('Stored PDF raw OCR data must include ocrPageScope.');
  }
  if (
    !Number.isSafeInteger(scope.sourcePageCount)
    || scope.sourcePageCount < 1
    || scope.sourcePageCount > MAX_PDF_PAGES
  ) {
    throw new Error('Stored PDF sourcePageCount must be an integer between 1 and 500.');
  }
  const requested = scope.requestedPageNumbers;
  const processed = scope.processedPageNumbers;
  if (!isPositiveIntArray(requested) || requested.length > MAX_PDF_PAGES) {
    throw new Error('Stored PDF requestedPageNumbers must be a non-empty array of positive integers.');
  }
  if (!isPositiveIntArray(processed) || processed.length > MAX_PDF_PAGES) {
    throw new Error('Stored PDF processedPageNumbers must be a non-empty array of positive integers.');
  }
  for (const [index, page] of requested.entries()) {
    if (page !== index + 1) {
      throw new Error('Stored PDF requestedPageNumbers must be an ordered prefix starting at 1.');
    }
  }
  if (requested[requested.length - 1] > scope.sourcePageCount) {
    throw new Error('Stored PDF requestedPageNumbers exceeded sourcePageCount.');
  }
  if (
    processed.length !== requested.length
    || processed.some((page, index) => page !== requested[index])
  ) {
    throw new Error('Stored PDF processedPageNumbers must equal requestedPageNumbers.');
  }
  return scope;
}

function assertValidOcrEvidence(
  evidence: OcrEvidenceRecord,
  expectedSourceSha256: string,
  sourceKind: 'image' | 'pdf',
): void {
  const evidenceRecord = asRecord(evidence, 'OCR evidence');
  assertExactKeys(
    evidenceRecord,
    ['captureId', 'digest', 'pageCount', 'pages', 'provenance', 'schemaVersion', 'sourceSha256', 'status', 'summary'],
    'OCR evidence',
  );
  if (evidence.schemaVersion !== 1) {
    throw new Error('OCR evidence schemaVersion must be 1.');
  }
  assertNonEmptyString(evidence.captureId, 'OCR evidence captureId');
  if (!isSha256(evidence.sourceSha256) || evidence.sourceSha256 !== expectedSourceSha256) {
    throw new Error('OCR evidence sourceSha256 did not match the supplied file.');
  }
  if (evidence.status !== 'completed') {
    throw new Error('OCR evidence status must be completed.');
  }
  if (!isSha256(evidence.digest)) {
    throw new Error('OCR evidence digest must be 64 lowercase hex characters.');
  }
  if (computeOcrEvidenceDigest(evidence) !== evidence.digest) {
    throw new Error('OCR evidence digest did not match the canonical evidence payload.');
  }
  if (!Number.isSafeInteger(evidence.pageCount) || evidence.pageCount < 1 || evidence.pageCount > MAX_PDF_PAGES) {
    throw new Error('OCR evidence pageCount must be an integer between 1 and 500.');
  }
  if (!Array.isArray(evidence.pages) || evidence.pages.length !== evidence.pageCount) {
    throw new Error('OCR evidence pages length must equal pageCount.');
  }

  let recognizedCount = 0;
  for (const [index, page] of evidence.pages.entries()) {
    assertValidEvidencePage(page, index + 1);
    if (page.status === 'recognized') {
      recognizedCount += 1;
    }
  }
  if (recognizedCount === 0) {
    throw new Error('OCR evidence must contain at least one recognized page.');
  }
  if (sourceKind === 'image' && (evidence.pageCount !== 1 || evidence.pages[0]?.status !== 'recognized')) {
    throw new Error('Image OCR evidence must have exactly 1 recognized page.');
  }

  const summaryRecord = asRecord(evidence.summary, 'OCR evidence summary');
  assertExactKeys(summaryRecord, ['boxCount', 'confidenceSummary', 'normalizedCharCount'], 'OCR evidence summary');
  assertNonNegativeInteger(evidence.summary.normalizedCharCount, 'OCR evidence summary normalizedCharCount');
  assertNonNegativeInteger(evidence.summary.boxCount, 'OCR evidence summary boxCount');
  assertValidConfidenceSummary(evidence.summary.confidenceSummary, 'OCR evidence summary confidenceSummary');

  assertValidEvidenceProvenance(evidence.provenance);
}

function assertValidEvidencePage(page: OcrEvidencePageRecord, expectedPage: number): void {
  const label = `OCR evidence page ${expectedPage}`;
  const pageRecord = asRecord(page, label);
  assertExactKeys(
    pageRecord,
    ['boxCount', 'confidence', 'confidenceSummary', 'normalizedCharCount', 'page', 'raster', 'status'],
    label,
  );
  if (page.page !== expectedPage) {
    throw new Error(`${label} page number must equal ${expectedPage}.`);
  }
  if (page.status !== 'recognized' && page.status !== 'empty') {
    throw new Error(`${label} status must be recognized or empty.`);
  }
  const rasterRecord = asRecord(page.raster, `${label} raster`);
  assertExactKeys(rasterRecord, ['height', 'width'], `${label} raster`);
  if (!Number.isSafeInteger(page.raster.width) || page.raster.width <= 0) {
    throw new Error(`${label} raster width must be a positive integer.`);
  }
  if (!Number.isSafeInteger(page.raster.height) || page.raster.height <= 0) {
    throw new Error(`${label} raster height must be a positive integer.`);
  }
  assertNonNegativeInteger(page.normalizedCharCount, `${label} normalizedCharCount`);
  assertNonNegativeInteger(page.boxCount, `${label} boxCount`);
  assertValidConfidenceSummary(page.confidenceSummary, `${label} confidenceSummary`);

  if (page.status === 'recognized') {
    assertCanonicalConfidence(page.confidence, `${label} confidence`);
    if (page.normalizedCharCount <= 0 || page.boxCount <= 0 || page.confidenceSummary.numericCount <= 0) {
      throw new Error(`${label} recognized page must have characters, boxes, and numeric confidence.`);
    }
  } else if (page.confidence !== null || page.normalizedCharCount !== 0 || page.boxCount !== 0) {
    throw new Error(`${label} empty page must have null confidence and zero counts.`);
  }
}

function assertValidConfidenceSummary(summary: OcrEvidenceConfidenceSummaryRecord, label: string): void {
  const summaryRecord = asRecord(summary, label);
  assertExactKeys(summaryRecord, ['max', 'mean', 'min', 'numericCount', 'scoreState'], label);
  assertNonNegativeInteger(summary.numericCount, `${label} numericCount`);
  if (summary.scoreState !== 'numeric' && summary.scoreState !== 'none') {
    throw new Error(`${label} scoreState must be numeric or none.`);
  }
  if (summary.scoreState === 'none') {
    if (summary.numericCount !== 0 || summary.min !== null || summary.max !== null || summary.mean !== null) {
      throw new Error(`${label} with scoreState none must have zero count and null bounds.`);
    }
    return;
  }
  if (summary.numericCount <= 0) {
    throw new Error(`${label} with scoreState numeric must have numericCount > 0.`);
  }
  assertCanonicalConfidence(summary.min, `${label} min`);
  assertCanonicalConfidence(summary.max, `${label} max`);
  assertCanonicalConfidence(summary.mean, `${label} mean`);
}

function assertValidEvidenceProvenance(provenance: OcrEvidenceRecord['provenance']): void {
  const provRecord = asRecord(provenance, 'OCR evidence provenance');
  assertExactKeys(
    provRecord,
    [
      'contractSha256',
      'device',
      'engine',
      'model',
      'modelDigest',
      'profileId',
      'profileSpecSha256',
      'runtimeVersion',
      'status',
      'workerSha256',
    ],
    'OCR evidence provenance',
  );
  if (provenance.status !== 'resolved') {
    throw new Error('OCR evidence provenance status must be resolved.');
  }
  assertNonEmptyString(provenance.runtimeVersion, 'OCR evidence provenance runtimeVersion');
  if (!isSha256(provenance.contractSha256)) {
    throw new Error('OCR evidence provenance contractSha256 must be 64 lowercase hex characters.');
  }
  if (provenance.engine !== 'text-recognition') {
    throw new Error('OCR evidence provenance engine must be text-recognition.');
  }
  assertNonEmptyString(provenance.model, 'OCR evidence provenance model');
  if (
    typeof provenance.modelDigest !== 'string'
    || !MODEL_DIGEST_PATTERN.test(provenance.modelDigest)
    || provenance.modelDigest === ZERO_MODEL_DIGEST
  ) {
    throw new Error('OCR evidence provenance modelDigest must be sha256:<64 hex> and non-zero.');
  }
  assertNonEmptyString(provenance.device, 'OCR evidence provenance device');
  assertNonEmptyString(provenance.profileId, 'OCR evidence provenance profileId');
  if (!isSha256(provenance.profileSpecSha256)) {
    throw new Error('OCR evidence provenance profileSpecSha256 must be 64 lowercase hex characters.');
  }
  if (!isSha256(provenance.workerSha256)) {
    throw new Error('OCR evidence provenance workerSha256 must be 64 lowercase hex characters.');
  }
}

function isSha256(value: unknown): value is string {
  return typeof value === 'string' && SHA256_PATTERN.test(value);
}

function isPositiveIntArray(value: unknown): value is readonly number[] {
  return Array.isArray(value) && value.length > 0 && value.every((n) => Number.isSafeInteger(n) && Number(n) >= 1);
}

function assertNonEmptyString(value: unknown, label: string): void {
  if (typeof value !== 'string' || value.trim().length === 0 || value.length > MAX_STRING_LENGTH) {
    throw new Error(`${label} must be a non-empty string.`);
  }
}

function assertNonNegativeInteger(value: unknown, label: string): void {
  if (!Number.isSafeInteger(value) || Number(value) < 0) {
    throw new Error(`${label} must be a non-negative integer.`);
  }
}

function assertCanonicalConfidence(value: unknown, label: string): void {
  if (
    typeof value !== 'number'
    || !Number.isFinite(value)
    || value < 0
    || value > 1
    || round4(value) !== value
    || Object.is(value, -0)
  ) {
    throw new Error(`${label} must be a finite number in [0, 1] rounded to 4 decimals.`);
  }
}

function round4(value: number): number {
  return Math.round((value + Number.EPSILON) * 10_000) / 10_000;
}

function asRecord(value: unknown, label: string): Record<string, unknown> {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} must be an object.`);
  }
  return value as Record<string, unknown>;
}

function assertExactKeys(value: Record<string, unknown>, expected: readonly string[], label: string): void {
  const actual = Object.keys(value).sort();
  const keys = [...expected].sort();
  if (actual.length !== keys.length || actual.some((key, index) => key !== keys[index])) {
    throw new Error(`${label} has unexpected or missing fields.`);
  }
}

function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  const record = value as Record<string, unknown>;
  return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`).join(',')}}`;
}
