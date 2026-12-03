import { validateCaptureDocument } from './capture-document-validation.js';
import { RUNTIME_VERSION } from './contracts.js';
import {
  CaptureAuthenticationError,
  CaptureRemoteError,
  CaptureRuntimeError,
  CaptureRuntimeProtocolError,
} from './errors.js';
import type {
  CaptureOcrProjection,
  CaptureRequirementId,
  ErrorEnvelope,
  RuntimeTransport,
  SubmitStructuringBatch,
} from './contracts.js';

const REQUIREMENT_IDS: ReadonlySet<unknown> = new Set<CaptureRequirementId>([
  'text-recognition',
  'speech-recognition',
  'speaker-diarization',
  'vertical-japanese-reader',
  'structuring-runtime',
  'structuring-model',
]);

/** Generated wire models whose top-level fields are checked before casting. */
export type RuntimeResponseModel =
  | 'RuntimeReady'
  | 'RuntimeRequirement'
  | 'RuntimeRequirements'
  | 'RuntimeInstallation'
  | 'RuntimeInstallations'
  | 'StructuringModelInstallation'
  | 'StructuringModelOptions'
  | 'StructuringModelOption'
  | 'RawCapture'
  | 'CaptureOcrProjection'
  | 'CaptureDocument'
  | 'CaptureOperation'
  | 'Ingestion'
  | 'PartialCapture'
  | 'CaptureResult'
  | 'StructuringSession'
  | 'StructuringBatch';

const MODEL_FIELDS: Record<RuntimeResponseModel, { readonly required: readonly string[]; readonly optional: readonly string[] }> = {
  RuntimeReady: { required: ['ready', 'service', 'apiVersion', 'runtimeVersion', 'captureDocumentSchemaVersion', 'capabilities'], optional: ['message', 'captureDocumentSchemaSha256', 'contractSetVersion', 'ocrCompute'] },
  RuntimeRequirement: { required: ['requirementId', 'kind', 'displayName', 'status', 'requiredFor', 'installStrategy'], optional: ['optional', 'detail', 'artifact', 'downloadBytes'] },
  RuntimeRequirements: { required: ['items'], optional: [] },
  RuntimeInstallation: { required: ['installationId', 'requirementId', 'status', 'progress', 'createdAt', 'updatedAt'], optional: ['error', 'completedAt', 'downloadBytes', 'downloadedBytes'] },
  RuntimeInstallations: { required: ['items'], optional: [] },
  StructuringModelInstallation: { required: ['installationId', 'optionId', 'status', 'progress', 'createdAt', 'updatedAt'], optional: ['error', 'completedAt'] },
  StructuringModelOptions: { required: ['catalogSha256', 'items'], optional: [] },
  StructuringModelOption: { required: ['optionId', 'displayName', 'modelReference', 'profileId', 'profileSpecSha256', 'status'], optional: ['expectedDigest', 'downloadBytes'] },
  RawCapture: { required: ['schemaVersion', 'diagnosticOnly', 'source', 'segments', 'sourceText', 'extractionEngine', 'createdAt'], optional: ['diarizationEngine', 'speakers', 'suggestedRequirementIds', 'warnings', 'ocrPageScope'] },
  CaptureOcrProjection: { required: ['apiVersion', 'schemaVersion', 'captureId', 'status', 'pages', 'processedPageCount', 'runtimeVersion', 'contractSetSha256', 'provenance', 'createdAt'], optional: ['source', 'warnings', 'failure'] },
  CaptureDocument: { required: ['blocks', 'completedAt', 'createdAt', 'extractionEngine', 'rawSegments', 'schemaVersion', 'source', 'sourceText', 'structuringEngine', 'targetText'], optional: ['diarizationEngine', 'speakers', 'suggestedRequirementIds', 'warnings'] },
  CaptureOperation: { required: ['protocolVersion', 'captureId', 'ingestionId', 'kind', 'status', 'partialRevision', 'lastEventSequence', 'createdAt', 'updatedAt'], optional: ['progress', 'source', 'error', 'completedAt', 'pagesTotal', 'pagesDone', 'durationMs', 'coveredUntilMs'] },
  Ingestion: { required: ['protocolVersion', 'kind', 'ingestionId', 'status', 'fileName', 'mediaType', 'totalBytes', 'receivedBytes', 'contiguousBytes', 'nextChunkIndex', 'nextOffset', 'expiresAt'], optional: ['sourceSha256', 'finalizedSha256'] },
  PartialCapture: { required: ['protocolVersion', 'captureId', 'source', 'revision', 'updatedAt'], optional: ['coveredUntilMs', 'segments', 'sourceText', 'extractionEngine'] },
  CaptureResult: { required: ['operation', 'raw', 'result'], optional: [] },
  StructuringSession: { required: ['protocolVersion', 'sessionId', 'captureId', 'sourceSha256', 'contractSetSha256', 'providerCapability', 'schemaDialect', 'batchCount', 'nextBatchIndex', 'sessionDigest', 'status', 'createdAt', 'updatedAt'], optional: ['targetLanguage', 'completedAt'] },
  StructuringBatch: { required: ['protocolVersion', 'sessionId', 'captureId', 'batchIndex', 'batchCount', 'sourceSegmentIds', 'providerPrompt', 'providerSchema', 'numCtx', 'numPredict', 'batchDigest', 'status'], optional: [] },
};

export async function decodeJson<T>(response: Response, transport?: RuntimeTransport, model?: RuntimeResponseModel): Promise<T> {
  if (!response.ok) throw await decodeError(response);
  if (response.status === 204) return undefined as T;
  let value: unknown;
  try {
    value = await response.json();
  } catch (error) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid JSON.', error);
  }
  if (value === undefined) throw new CaptureRuntimeProtocolError('Capture Runtime returned an empty response.');
  if (model) validateModelShape(value, model);
  return value as T;
}

/** Validate an already-decoded OCR projection at a host-owned transport seam. */
export function parseCaptureOcrProjection(value: unknown): CaptureOcrProjection {
  validateModelShape(value, 'CaptureOcrProjection');
  return value as CaptureOcrProjection;
}

function validateModelShape(value: unknown, model: RuntimeResponseModel): void {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${model} data.`);
  }
  const record = value as Record<string, unknown>;
  const fields = MODEL_FIELDS[model];
  const allowed = new Set([...fields.required, ...fields.optional]);
  const unknown = Object.keys(record).find((key) => !allowed.has(key));
  if (unknown) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned unknown ${model} field: ${unknown}.`);
  }
  const missing = fields.required.find((key) => !(key in record));
  if (missing) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned ${model} without required field: ${missing}.`);
  }
  SPECIALIZED_MODEL_VALIDATORS[model]?.(record);
  if (model === 'RuntimeReady') {
    validateRuntimeReady(record);
    validateRuntimeCapabilities(asRecord(record['capabilities'], 'RuntimeReady capabilities'));
  }
  if (model === 'RuntimeInstallation') {
    if (!REQUIREMENT_IDS.has(record['requirementId'])) {
      throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid RuntimeInstallation requirement identifier.');
    }
    validateRuntimeInstallationDownload(record);
  }
  if (model === 'RuntimeInstallations') {
    if (!Array.isArray(record['items'])) {
      throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid RuntimeInstallations items.');
    }
    for (const item of record['items']) validateModelShape(item, 'RuntimeInstallation');
  }
  if (model === 'StructuringModelOptions') {
    if (!Array.isArray(record['items'])) {
      throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid StructuringModelOptions items.');
    }
    for (const item of record['items']) validateModelShape(item, 'StructuringModelOption');
  }
  if (model === 'CaptureOperation') assertCaptureProgress(record, 'CaptureOperation');
  if (model === 'Ingestion') assertCaptureKind(record['kind'], model);
  if (model === 'RuntimeRequirement' &&
      (!REQUIREMENT_IDS.has(record['requirementId']) || record['kind'] !== record['requirementId'])) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid RuntimeRequirement identity.');
  }
  if (model === 'RuntimeRequirements') {
    if (!Array.isArray(record['items'])) {
      throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid RuntimeRequirements items.');
    }
    for (const item of record['items']) validateModelShape(item, 'RuntimeRequirement');
  }
  if (model === 'RawCapture' || model === 'CaptureDocument') {
    const suggested = record['suggestedRequirementIds'];
    if (suggested !== undefined &&
        (!Array.isArray(suggested) || suggested.some((id) => !REQUIREMENT_IDS.has(id)))) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${model} recommendations.`);
    }
  }
  if (model === 'CaptureResult') {
    validateModelShape(record['operation'], 'CaptureOperation');
    validateModelShape(record['raw'], 'RawCapture');
    validateModelShape(record['result'], 'CaptureDocument');
  }
  if (model === 'StructuringSession') validateStructuringSession(record);
  if (model === 'StructuringBatch') validateStructuringBatch(record);
}

const SPECIALIZED_MODEL_VALIDATORS: Partial<Record<RuntimeResponseModel, (record: Record<string, unknown>) => void>> = {
  CaptureDocument: validateCaptureDocument,
  CaptureOcrProjection: validateCaptureOcrProjection,
};

function validateRuntimeReady(record: Record<string, unknown>): void {
  const preflight = record['ocrCompute'];
  if (preflight === undefined || preflight === null) return;

  const compute = asRecord(preflight, 'RuntimeReady ocrCompute');
  assertExactFields(
    compute,
    [
      'apiVersion',
      'schemaVersion',
      'service',
      'runtimeVersion',
      'contractSetVersion',
      'contractSetSha256',
      'mode',
      'adapterClass',
      'userNoticeRequired',
    ],
    'RuntimeReady ocrCompute',
    ['workerSha256', 'reasonCode', 'noticeCode'],
  );
  if (
    compute['apiVersion'] !== '2.0' ||
    compute['schemaVersion'] !== '1' ||
    compute['service'] !== 'capture-runtime' ||
    compute['runtimeVersion'] !== RUNTIME_VERSION ||
    compute['contractSetVersion'] !== '2' ||
    typeof compute['contractSetSha256'] !== 'string' ||
    !/^[0-9a-f]{64}$/u.test(compute['contractSetSha256']) ||
    (compute['workerSha256'] !== undefined &&
      compute['workerSha256'] !== null &&
      (typeof compute['workerSha256'] !== 'string' ||
        !/^[0-9a-f]{64}$/u.test(compute['workerSha256']))) ||
    !isOcrComputeMode(compute['mode']) ||
    !isOcrAdapterClass(compute['adapterClass']) ||
    typeof compute['userNoticeRequired'] !== 'boolean'
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an invalid OCR compute preflight.',
    );
  }

  const reasonCode = compute['reasonCode'];
  const noticeCode = compute['noticeCode'];
  if (
    reasonCode !== undefined &&
    reasonCode !== null &&
    !isOcrComputeReasonCode(reasonCode)
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an invalid OCR compute reason code.',
    );
  }
  if (
    noticeCode !== undefined &&
    noticeCode !== null &&
    noticeCode !== 'ocr_cpu_fallback'
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an invalid OCR compute notice code.',
    );
  }

  const hasFallbackReason = reasonCode !== undefined && reasonCode !== null;
  const hasNotice = noticeCode !== undefined && noticeCode !== null;
  if (compute['mode'] === 'gpu') {
    if (hasFallbackReason || compute['userNoticeRequired'] || hasNotice) {
      throw new CaptureRuntimeProtocolError(
        'GPU OCR compute preflight cannot carry a fallback reason or notice.',
      );
    }
    return;
  }

  if (
    !isOcrComputeReasonCode(reasonCode) ||
    compute['userNoticeRequired'] !== true ||
    noticeCode !== 'ocr_cpu_fallback'
  ) {
    throw new CaptureRuntimeProtocolError(
      'CPU-fallback OCR compute preflight requires a reason and user notice.',
    );
  }
}

function validateCaptureOcrProjection(record: Record<string, unknown>): void {
  if (record['apiVersion'] !== '2.0' || record['schemaVersion'] !== '3') {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an incompatible version.',
    );
  }
  if (typeof record['captureId'] !== 'string' || !record['captureId'].trim()) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an invalid captureId.',
    );
  }
  if (!isOcrProjectionStatus(record['status'])) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an invalid status.',
    );
  }
  if (!isTimestamp(record['createdAt'])) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an invalid createdAt.',
    );
  }
  if (
    !isSafeIntegerAtLeast(record['processedPageCount'], 0) ||
    (record['processedPageCount'] as number) > 500 ||
    record['processedPageCount'] !== (Array.isArray(record['pages']) ? record['pages'].length : -1)
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an invalid processedPageCount.',
    );
  }
  if (record['runtimeVersion'] !== RUNTIME_VERSION) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an incompatible runtimeVersion.',
    );
  }
  if (
    typeof record['contractSetSha256'] !== 'string' ||
    !/^[0-9a-f]{64}$/u.test(record['contractSetSha256'])
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned an OCR projection with an invalid contractSetSha256.',
    );
  }

  const source = record['source'];
  if (source !== undefined && source !== null) validateCaptureSource(source);
  const provenance = record['provenance'];
  validateOcrProvenance(provenance, 'OCR projection provenance');
  if (record['status'] === 'completed' && !isResolvedOcrProvenance(provenance)) {
    throw new CaptureRuntimeProtocolError(
      'Completed OCR projections require resolved provenance.',
    );
  }
  const failure = record['failure'];
  if (failure !== undefined && failure !== null)
    validateOperationFailure(failure, 'OCR projection failure');
  const warnings = record['warnings'];
  if (warnings !== undefined) {
    if (!Array.isArray(warnings) || warnings.length > 1_000) {
      throw new CaptureRuntimeProtocolError(
        'Capture Runtime returned invalid OCR projection warnings.',
      );
    }
    for (const warning of warnings) {
      if (typeof warning !== 'string' || warning.length > 500) {
        throw new CaptureRuntimeProtocolError(
          'Capture Runtime returned an invalid OCR projection warning.',
        );
      }
    }
  }

  const pages = record['pages'];
  if (!Array.isArray(pages) || pages.length > 500) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned invalid OCR projection pages.',
    );
  }
  const pageProjections: Record<string, unknown>[] = [];
  // Pages carry source page numbers: every page of the source, or the
  // selected pdfPageNumbers, in ascending order.
  let previousPage = 0;
  for (const value of pages) {
    const page = asRecord(value, 'OCR page projection');
    validateOcrPage(page, provenance);
    if ((page['page'] as number) <= previousPage) {
      throw new CaptureRuntimeProtocolError(
        'Capture Runtime OCR pages must be in ascending source page order.',
      );
    }
    previousPage = page['page'] as number;
    pageProjections.push(page);
  }

  if (record['status'] === 'completed') {
    if (
      pages.length === 0 ||
      source === undefined ||
      source === null ||
      failure !== undefined && failure !== null
    ) {
      throw new CaptureRuntimeProtocolError(
        'Completed OCR projections require pages, source, provenance, and no failure.',
      );
    }
    if (pageProjections.some((page) => page['status'] === 'failed')) {
      throw new CaptureRuntimeProtocolError(
        'Completed OCR projections must not contain failed pages.',
      );
    }
    if (
      pageProjections.some(
        (page) =>
          page['provenance'] === undefined ||
          page['provenance'] === null ||
          !sameOcrProvenance(page['provenance'], provenance),
      )
    ) {
      throw new CaptureRuntimeProtocolError(
        'Completed OCR pages require provenance matching the document provenance.',
      );
    }
  } else if (failure === undefined || failure === null) {
    throw new CaptureRuntimeProtocolError(
      'Failed OCR projections require a typed failure.',
    );
  }
}

function validateOcrPage(
  page: Record<string, unknown>,
  documentProvenance: unknown,
): void {
  assertExactFields(
    page,
    ['page', 'status', 'raster', 'provenance'],
    'OCR page projection',
    ['text', 'boxes', 'confidence', 'failure'],
  );
  if (!isSafeIntegerAtLeast(page['page'], 1) || !isOcrPageStatus(page['status'])) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned an invalid OCR page identity.');
  }
  validateOcrRaster(page['raster']);

  const text = page['text'];
  if (text !== undefined && typeof text !== 'string') {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR page text.');
  }
  if (typeof text === 'string' && text.length > 8_000_000) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned OCR page text over the limit.');
  }

  const boxes = page['boxes'];
  if (boxes !== undefined && (!Array.isArray(boxes) || boxes.length > 100_000)) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR page boxes.');
  }
  if (Array.isArray(boxes)) {
    for (const box of boxes) validateOcrBox(box, page['raster']);
  }

  const confidence = page['confidence'];
  if (
    confidence !== undefined &&
    confidence !== null &&
    (typeof confidence !== 'number' || !Number.isFinite(confidence) || confidence < 0 || confidence > 1)
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR page confidence.');
  }
  const provenance = page['provenance'];
  validateOcrProvenance(provenance, 'OCR page provenance');
  if (
    (page['status'] === 'recognized' || page['status'] === 'empty') &&
    !isResolvedOcrProvenance(provenance)
  ) {
    throw new CaptureRuntimeProtocolError(
      'Recognized and empty OCR pages require resolved provenance.',
    );
  }
  if (!sameOcrProvenance(provenance, documentProvenance)) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime page OCR provenance must match document provenance.',
    );
  }
  const failure = page['failure'];
  if (failure !== undefined && failure !== null)
    validateOperationFailure(failure, 'OCR page failure');

  const textValue = typeof text === 'string' ? text : '';
  const boxValues = Array.isArray(boxes) ? boxes : [];
  if (page['status'] === 'recognized') {
    if (
      !textValue.trim() ||
      typeof confidence !== 'number' ||
      !Number.isFinite(confidence) ||
      confidence < 0 ||
      confidence > 1 ||
      (failure !== undefined && failure !== null)
    ) {
      throw new CaptureRuntimeProtocolError(
        'Recognized OCR pages require text and no failure.',
      );
    }
  } else if (page['status'] === 'empty') {
    if (
      textValue.trim() ||
      boxValues.length > 0 ||
      confidence !== undefined && confidence !== null ||
      failure !== undefined && failure !== null
    ) {
      throw new CaptureRuntimeProtocolError(
        'Empty OCR pages must not contain text, boxes, confidence, or failure.',
      );
    }
  } else if (
    textValue.trim() ||
    boxValues.length > 0 ||
    confidence !== undefined && confidence !== null ||
    failure === undefined ||
    failure === null
  ) {
    throw new CaptureRuntimeProtocolError(
      'Failed OCR pages require only a typed failure.',
    );
  }
}

function validateOcrRaster(value: unknown): void {
  const raster = asRecord(value, 'OCR raster');
  assertExactFields(raster, ['width', 'height', 'scale', 'coordinateSystem'], 'OCR raster');
  if (
    !isSafeIntegerAtLeast(raster['width'], 1) ||
    !isSafeIntegerAtLeast(raster['height'], 1) ||
    typeof raster['scale'] !== 'number' ||
    !Number.isFinite(raster['scale']) ||
    raster['scale'] <= 0 ||
    raster['scale'] > 8 ||
    raster['coordinateSystem'] !== 'pixel'
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR raster bounds.');
  }
}

function validateOcrBox(value: unknown, rasterValue: unknown): void {
  const box = asRecord(value, 'OCR box');
  assertExactFields(box, ['polygon', 'text', 'confidence'], 'OCR box');
  const raster = asRecord(rasterValue, 'OCR raster');
  const polygon = box['polygon'];
  if (!Array.isArray(polygon) || polygon.length < 4 || polygon.length > 256) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime OCR boxes must contain between four and 256 polygon points.',
    );
  }
  for (const pointValue of polygon) {
    const point = asRecord(pointValue, 'OCR polygon point');
    assertExactFields(point, ['x', 'y'], 'OCR polygon point');
    if (
      typeof point['x'] !== 'number' ||
      !Number.isFinite(point['x']) ||
      point['x'] < 0 ||
      point['x'] > (raster['width'] as number) ||
      typeof point['y'] !== 'number' ||
      !Number.isFinite(point['y']) ||
      point['y'] < 0 ||
      point['y'] > (raster['height'] as number)
    ) {
      throw new CaptureRuntimeProtocolError(
        'Capture Runtime OCR polygon points must be finite, non-negative, and inside raster bounds.',
      );
    }
  }
  if (
    typeof box['text'] !== 'string' ||
    !box['text'].trim() ||
    box['text'].length > 8_000_000
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR box text.');
  }
  if (
    box['confidence'] !== null &&
    (typeof box['confidence'] !== 'number' ||
      !Number.isFinite(box['confidence']) ||
      box['confidence'] < 0 ||
      box['confidence'] > 1)
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR box confidence.');
  }
}

function validateCaptureSource(value: unknown): void {
  const source = asRecord(value, 'OCR source');
  assertExactFields(source, ['sha256', 'fileName', 'mediaType', 'bytes'], 'OCR source');
  if (
    typeof source['sha256'] !== 'string' ||
    !/^[0-9a-f]{64}$/u.test(source['sha256']) ||
    typeof source['fileName'] !== 'string' ||
    !source['fileName'].trim() ||
    source['fileName'].length > 255 ||
    typeof source['mediaType'] !== 'string' ||
    !source['mediaType'].trim() ||
    !isSafeIntegerAtLeast(source['bytes'], 1)
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR source metadata.');
  }
}

function validateOperationFailure(value: unknown, label: string): void {
  const failure = asRecord(value, label);
  assertExactFields(failure, ['code', 'message'], label, ['stage', 'retryable']);
  if (
    typeof failure['code'] !== 'string' ||
    !/^[a-z][a-z0-9_]{1,63}$/u.test(failure['code']) ||
    typeof failure['message'] !== 'string' ||
    !failure['message'].trim() ||
    failure['message'].length > 500 ||
    failure['stage'] !== undefined &&
      failure['stage'] !== null &&
      (typeof failure['stage'] !== 'string' || !failure['stage'].trim()) ||
    failure['retryable'] !== undefined && typeof failure['retryable'] !== 'boolean'
  ) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
  }
}

function asRecord(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
  }
  return value as Record<string, unknown>;
}

function isSafeIntegerAtLeast(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}

function isTimestamp(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    Number.isFinite(Date.parse(value)) &&
    /(?:Z|[+-]\d{2}:\d{2})$/u.test(value)
  );
}

function isOcrProjectionStatus(value: unknown): value is 'completed' | 'failed' {
  return value === 'completed' || value === 'failed';
}

function isOcrPageStatus(value: unknown): value is 'recognized' | 'empty' | 'failed' {
  return value === 'recognized' || value === 'empty' || value === 'failed';
}

function isOcrAdapterClass(
  value: unknown,
): value is 'dedicated' | 'integrated' | 'unknown' {
  return value === 'dedicated' || value === 'integrated' || value === 'unknown';
}

function isOcrComputeMode(value: unknown): value is 'gpu' | 'cpu-fallback' {
  return value === 'gpu' || value === 'cpu-fallback';
}

function isOcrComputeReasonCode(
  value: unknown,
): value is 'no_compatible_gpu' | 'gpu_provider_unavailable' {
  return value === 'no_compatible_gpu' || value === 'gpu_provider_unavailable';
}

function validateOcrProvenance(value: unknown, label: string): void {
  const provenance = asRecord(value, label);
  const status = provenance['status'];
  if (status === 'resolved') {
    assertExactFields(
      provenance,
      ['status', 'engine', 'model', 'modelDigest', 'device', 'profileId', 'profileSpecSha256'],
      label,
    );
    if (
      provenance['engine'] !== 'text-recognition' ||
      typeof provenance['model'] !== 'string' ||
      !provenance['model'].trim() ||
      typeof provenance['modelDigest'] !== 'string' ||
      !/^sha256:[0-9a-f]{64}$/u.test(provenance['modelDigest']) ||
      provenance['modelDigest'] === `sha256:${'0'.repeat(64)}` ||
      typeof provenance['device'] !== 'string' ||
      !provenance['device'].trim() ||
      typeof provenance['profileId'] !== 'string' ||
      !provenance['profileId'].trim() ||
      typeof provenance['profileSpecSha256'] !== 'string' ||
      !/^[0-9a-f]{64}$/u.test(provenance['profileSpecSha256'])
    ) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
    }
    return;
  }
  if (status === 'unavailable') {
    assertExactFields(provenance, ['status', 'profileId', 'profileSpecSha256', 'reason'], label);
    if (
      typeof provenance['profileId'] !== 'string' ||
      !provenance['profileId'].trim() ||
      typeof provenance['profileSpecSha256'] !== 'string' ||
      !/^[0-9a-f]{64}$/u.test(provenance['profileSpecSha256']) ||
      typeof provenance['reason'] !== 'string' ||
      !['model_unavailable', 'worker_crashed', 'worker_timeout', 'protocol_failure'].includes(
        provenance['reason'],
      )
    ) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
    }
    return;
  }
  throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
}

function isResolvedOcrProvenance(value: unknown): boolean {
  return asRecord(value, 'OCR provenance')['status'] === 'resolved';
}

function sameOcrProvenance(left: unknown, right: unknown): boolean {
  const leftRecord = asRecord(left, 'OCR page provenance');
  const rightRecord = asRecord(right, 'OCR projection provenance');
  return (
    leftRecord['status'] === rightRecord['status'] &&
    leftRecord['engine'] === rightRecord['engine'] &&
    leftRecord['model'] === rightRecord['model'] &&
    leftRecord['modelDigest'] === rightRecord['modelDigest'] &&
    leftRecord['device'] === rightRecord['device'] &&
    leftRecord['profileId'] === rightRecord['profileId'] &&
    leftRecord['profileSpecSha256'] === rightRecord['profileSpecSha256'] &&
    leftRecord['reason'] === rightRecord['reason']
  );
}

/**
 * Page counts come as a pair for a document capture, and the count never passes
 * the total; media times belong to a recording. Used for operations and
 * for SSE capture events, which carry the same progress fields.
 */
export function assertCaptureProgress(record: Record<string, unknown>, label: string): void {
  const kind = record['kind'];
  assertCaptureKind(kind, label);
  const done = record['pagesDone'] ?? null;
  const total = record['pagesTotal'] ?? null;
  if (done !== null || total !== null) {
    if (
      (kind !== 'pdf' && kind !== 'image') ||
      !isSafeIntegerAtLeast(total, 1) ||
      !isSafeIntegerAtLeast(done, 0) ||
      done > total
    ) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label} page progress.`);
    }
  }
  // Events carried coveredUntilMs before the kind rule; operations follow it.
  const mediaFields = label === 'CaptureOperation' ? ['durationMs', 'coveredUntilMs'] : ['durationMs'];
  for (const field of mediaFields) {
    const value = record[field] ?? null;
    if (value === null) continue;
    if (kind !== 'recording' || !isSafeIntegerAtLeast(value, 0)) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label} ${field}.`);
    }
  }
}

function assertCaptureKind(kind: unknown, label: string): void {
  if (kind !== 'pdf' && kind !== 'image' && kind !== 'recording') {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label} kind.`);
  }
}

/** The readiness capabilities: what the runtime accepts and its upload and event limits. */
const MAX_READINESS_CHUNK_BYTES = 4 * 1024 * 1024;

function validateRuntimeCapabilities(record: Record<string, unknown>): void {
  assertExactFields(
    record,
    [
      'captureKinds',
      'structuringModes',
      'supportsCancellation',
      'supportsRawDiagnostics',
      'maxUploadBytes',
      'maxChunkBytes',
      'checkpointIntervalMs',
      'heartbeatIntervalMs',
      'stallTimeoutMs',
      'supportsProgressiveRecording',
    ],
    'RuntimeReady capabilities',
  );
  const kinds = record['captureKinds'];
  if (!Array.isArray(kinds) || kinds.length < 1) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid readiness capture kinds.');
  }
  for (const kind of kinds) assertCaptureKind(kind, 'readiness capability');
  const modes = record['structuringModes'];
  if (
    !Array.isArray(modes) ||
    modes.length < 1 ||
    modes.some((mode) => mode !== 'runtime' && mode !== 'host')
  ) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid readiness structuring modes.');
  }
  for (const field of ['maxUploadBytes', 'maxChunkBytes', 'checkpointIntervalMs', 'heartbeatIntervalMs', 'stallTimeoutMs']) {
    if (!isSafeIntegerAtLeast(record[field], 1)) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid readiness ${field}.`);
    }
  }
  // The runtime schema bounds a chunk at 4 MiB.
  if ((record['maxChunkBytes'] as number) > MAX_READINESS_CHUNK_BYTES) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid readiness maxChunkBytes.');
  }
  for (const field of ['supportsCancellation', 'supportsRawDiagnostics', 'supportsProgressiveRecording']) {
    if (typeof record[field] !== 'boolean') {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid readiness ${field}.`);
    }
  }
}

/** Download bytes come as a pair, and the count never passes the total. */
function validateRuntimeInstallationDownload(record: Record<string, unknown>): void {
  const total = record['downloadBytes'] ?? null;
  const done = record['downloadedBytes'] ?? null;
  if (total === null && done === null) return;
  if (!isSafeIntegerAtLeast(total, 1) || !isSafeIntegerAtLeast(done, 0) || done > total) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned invalid RuntimeInstallation download bytes.',
    );
  }
}

function validateStructuringSession(record: Record<string, unknown>): void {
  const provider = record['providerCapability'];
  if (!provider || typeof provider !== 'object' || Array.isArray(provider)) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid StructuringSession provider capability.');
  }
  assertExactFields(provider as Record<string, unknown>, ['provider', 'schemaDialect'], 'StructuringSession provider capability');
  const engine = (provider as Record<string, unknown>)['provider'];
  if (!engine || typeof engine !== 'object' || Array.isArray(engine)) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid StructuringSession provider.');
  }
  assertExactFields(
    engine as Record<string, unknown>,
    ['engine', 'model', 'digest'],
    'StructuringSession provider',
    ['device', 'deviceName', 'elapsedMs', 'stageMs'],
  );
  for (const field of ['device', 'deviceName']) {
    const value = (engine as Record<string, unknown>)[field];
    if (
      value !== undefined &&
      value !== null &&
      (typeof value !== 'string' || value.length < 1)
    ) {
      throw new CaptureRuntimeProtocolError(
        `Capture Runtime returned invalid StructuringSession provider ${field}.`,
      );
    }
  }
  const elapsedMs = (engine as Record<string, unknown>)['elapsedMs'];
  const stageMs = (engine as Record<string, unknown>)['stageMs'];
  const milliseconds = (value: unknown): boolean =>
    typeof value === 'number' && Number.isInteger(value) && value >= 0;
  if (
    (elapsedMs !== undefined && elapsedMs !== null && !milliseconds(elapsedMs)) ||
    (stageMs !== undefined && stageMs !== null &&
      (typeof stageMs !== 'object' || Array.isArray(stageMs) ||
        Object.entries(stageMs).some(([name, value]) => !name.trim() || !milliseconds(value))))
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned invalid StructuringSession provider processing times.',
    );
  }
}

function validateStructuringBatch(record: Record<string, unknown>): void {
  const sourceSegmentIds = record['sourceSegmentIds'];
  if (!Array.isArray(sourceSegmentIds) || sourceSegmentIds.length < 1 || sourceSegmentIds.some((id) => typeof id !== 'string' || id.length === 0)) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid StructuringBatch sourceSegmentIds.');
  }
  for (const field of ['providerPrompt', 'providerSchema']) {
    const value = record[field];
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid StructuringBatch ${field}.`);
    }
  }
}

function assertExactFields(record: Record<string, unknown>, required: readonly string[], label: string, optional: readonly string[] = []): void {
  const allowed = new Set([...required, ...optional]);
  const unknown = Object.keys(record).find((key) => !allowed.has(key));
  if (unknown) throw new CaptureRuntimeProtocolError(`Capture Runtime returned unknown ${label} field: ${unknown}.`);
  const missing = required.find((key) => !(key in record));
  if (missing) throw new CaptureRuntimeProtocolError(`Capture Runtime returned ${label} without required field: ${missing}.`);
}

/** Validate the strict minimal semantic batch body before sending it. */
export function assertStructuringBatchSubmission(value: unknown): asserts value is SubmitStructuringBatch {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new CaptureRuntimeProtocolError('Capture Runtime structuring batch submission must be an object.');
  }
  const body = value as Record<string, unknown>;
  assertExactFields(body, ['batchDigest', 'blocks'], 'structuring batch submission', ['protocolVersion']);
  if (body['protocolVersion'] !== undefined && body['protocolVersion'] !== '2') {
    throw new CaptureRuntimeProtocolError('Capture Runtime structuring batch submission protocolVersion is invalid.');
  }
  if (typeof body['batchDigest'] !== 'string' || !/^[0-9a-f]{64}$/u.test(body['batchDigest'])) {
    throw new CaptureRuntimeProtocolError('Capture Runtime structuring batch submission batchDigest is invalid.');
  }
  const blocks = body['blocks'];
  if (!Array.isArray(blocks) || blocks.length < 1) {
    throw new CaptureRuntimeProtocolError('Capture Runtime structuring batch submission blocks are invalid.');
  }
  const blockTypes = new Set(['heading', 'paragraph', 'list-item', 'table', 'quote', 'transcript']);
  for (const block of blocks) {
    if (!block || typeof block !== 'object' || Array.isArray(block)) {
      throw new CaptureRuntimeProtocolError('Capture Runtime structuring batch submission block is invalid.');
    }
    const semantic = block as Record<string, unknown>;
    assertExactFields(semantic, ['sourceSegmentId', 'type'], 'structuring semantic block', ['targetText']);
    if (typeof semantic['sourceSegmentId'] !== 'string' || semantic['sourceSegmentId'].length === 0) {
      throw new CaptureRuntimeProtocolError('Capture Runtime structuring semantic block sourceSegmentId is invalid.');
    }
    if (typeof semantic['type'] !== 'string' || !blockTypes.has(semantic['type'])) {
      throw new CaptureRuntimeProtocolError('Capture Runtime structuring semantic block type is invalid.');
    }
    const targetText = semantic['targetText'];
    if (targetText !== undefined && targetText !== null && (typeof targetText !== 'string' || targetText.length < 1 || targetText.length > 2_000_000)) {
      throw new CaptureRuntimeProtocolError('Capture Runtime structuring semantic block targetText is invalid.');
    }
  }
}

export async function decodeError(response: Response): Promise<CaptureRuntimeError> {
  let envelope: ErrorEnvelope | undefined;
  try {
    envelope = (await response.json()) as ErrorEnvelope;
  } catch {
    // Keep a stable error shape when a proxy returns HTML or an empty body.
  }
  const error = envelope?.error as (ErrorEnvelope['error'] & {
    readonly category?: unknown;
    readonly retryable?: unknown;
    readonly issues?: unknown;
    readonly requestId?: unknown;
  }) | undefined;
  const details = error?.details;
  const detailsMap = details && typeof details === 'object' ? details as Record<string, unknown> : {};
  const category = typeof error?.category === 'string'
    ? error.category
    : typeof detailsMap['category'] === 'string' ? detailsMap['category'] : undefined;
  const retryable = typeof error?.retryable === 'boolean'
    ? error.retryable
    : typeof detailsMap['retryable'] === 'boolean' ? detailsMap['retryable'] : response.status >= 500;
  const issues = Array.isArray(error?.issues)
    ? error.issues.filter((issue): issue is Record<string, unknown> => !!issue && typeof issue === 'object')
    : Array.isArray(detailsMap['issues'])
      ? detailsMap['issues'].filter((issue): issue is Record<string, unknown> => !!issue && typeof issue === 'object')
      : undefined;
  const requestId = response.headers.get('x-request-id')
    ?? response.headers.get('x-correlation-id')
    ?? (typeof error?.requestId === 'string' ? error.requestId : typeof detailsMap['requestId'] === 'string' ? detailsMap['requestId'] as string : undefined);
  const status = response.status;
  const code = error?.code ?? `http_${status}`;
  const message = error?.message ?? `Capture Runtime request failed (${status}).`;
  // A 403 (origin_not_allowed) is an authorization refusal, not a bad token,
  // whatever code or category its body names.
  if (status === 403) {
    return new CaptureRemoteError(status, code, message, details, {
      category: 'authorization',
      retryable,
      issues,
      requestId,
    });
  }
  if (status === 401 || code === 'unauthorized') {
    return new CaptureAuthenticationError(message, status, details, requestId);
  }
  return new CaptureRemoteError(status, code, message, details, {
    category,
    retryable,
    issues,
    requestId,
  });
}

export interface SseFrame {
  readonly id?: string;
  readonly event?: string;
  readonly data: string;
}

/** Parse a complete SSE response while retaining protocol bounds. */
export async function* decodeSse(response: Response): AsyncGenerator<SseFrame> {
  if (!response.ok) throw await decodeError(response);
  const contentType = response.headers.get('content-type')?.toLowerCase() ?? '';
  if (!contentType.startsWith('text/event-stream')) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned an invalid event stream.');
  }
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let frame: { id?: string; event?: string; data: string[] } = { data: [] };
  const flush = (): SseFrame | undefined => {
    if (frame.data.length === 0) {
      frame = { data: [] };
      return undefined;
    }
    const result: SseFrame = { id: frame.id, event: frame.event, data: frame.data.join('\n') };
    frame = { data: [] };
    return result;
  };
  while (true) {
    const next = await reader.read();
    buffer += decoder.decode(next.value ?? new Uint8Array(), { stream: !next.done });
    let newline = buffer.indexOf('\n');
    while (newline >= 0) {
      let line = buffer.slice(0, newline);
      buffer = buffer.slice(newline + 1);
      if (line.endsWith('\r')) line = line.slice(0, -1);
      if (line === '') {
        const result = flush();
        if (result) yield result;
      } else if (line.startsWith(':')) {
        // Heartbeat comments intentionally do not produce a client event.
      } else {
        const separator = line.indexOf(':');
        const field = separator < 0 ? line : line.slice(0, separator);
        const value = separator < 0 ? '' : line.slice(separator + 1).replace(/^ /u, '');
        if (field === 'id') frame.id = value;
        else if (field === 'event') frame.event = value;
        else if (field === 'data') frame.data.push(value);
      }
      newline = buffer.indexOf('\n');
    }
    if (next.done) break;
  }
  if (buffer) {
    const line = buffer.replace(/\r$/u, '');
    if (line.startsWith('data:')) frame.data.push(line.slice(5).replace(/^ /u, ''));
  }
  const result = flush();
  if (result) yield result;
}

export function parseJsonFrame<T>(frame: SseFrame, label = 'event'): T {
  try {
    return JSON.parse(frame.data) as T;
  } catch (error) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label} JSON.`, error);
  }
}
