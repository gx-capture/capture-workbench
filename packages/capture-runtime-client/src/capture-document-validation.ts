import { CaptureRuntimeProtocolError } from './errors.js';
import type { RecognitionIssueCode } from './contracts.js';

const RECOGNITION_ISSUE_CODES: ReadonlySet<unknown> = new Set<RecognitionIssueCode>([
  'generation_limit_reached',
  'repetition_stopped',
]);

export function validateCaptureExtraction(
  record: Record<string, unknown>,
  model: 'RawCapture' | 'CaptureDocument',
  requirementIds: ReadonlySet<unknown>,
): void {
  const suggested = record['suggestedRequirementIds'];
  if (
    suggested !== undefined &&
    (!Array.isArray(suggested) || suggested.some((id) => !requirementIds.has(id)))
  ) {
    throw new CaptureRuntimeProtocolError(
      `Capture Runtime returned invalid ${model} recommendations.`,
    );
  }
  const issues = record['recognitionIssues'];
  if (
    issues !== undefined &&
    (!Array.isArray(issues) || issues.length > 1_000 || !issues.every(isRecognitionIssue))
  ) {
    throw new CaptureRuntimeProtocolError(
      `Capture Runtime returned invalid ${model} recognition issues.`,
    );
  }
}

function isRecognitionIssue(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const issue = value as Record<string, unknown>;
  return (
    Object.keys(issue).length === 2 &&
    RECOGNITION_ISSUE_CODES.has(issue['code']) &&
    (issue['locator'] === null || isTimeLocator(issue['locator']))
  );
}

function isTimeLocator(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const locator = value as Record<string, unknown>;
  const { kind, startMs, endMs } = locator;
  return (
    Object.keys(locator).every((key) => ['kind', 'startMs', 'endMs'].includes(key)) &&
    (kind === undefined || kind === 'time') &&
    typeof startMs === 'number' &&
    typeof endMs === 'number' &&
    Number.isInteger(startMs) &&
    Number.isInteger(endMs) &&
    startMs >= 0 &&
    endMs > startMs
  );
}

export function validateCaptureDocument(record: Record<string, unknown>): void {
  const segments = record['rawSegments'];
  const blocks = record['blocks'];
  if (!Array.isArray(segments) || !Array.isArray(blocks) || segments.length !== blocks.length) {
    throw new CaptureRuntimeProtocolError('CaptureDocument blocks must cover every raw segment.');
  }
  const empty = blocks.length === 0;
  const engine = record['structuringEngine'];
  if (empty ? engine !== null : !engine || typeof engine !== 'object' || Array.isArray(engine)) {
    throw new CaptureRuntimeProtocolError('CaptureDocument structuringEngine must match its blocks.');
  }
  for (const field of ['sourceText', 'targetText']) {
    const text = record[field];
    if (typeof text !== 'string' || (empty ? text !== '' : !text.trim())) {
      throw new CaptureRuntimeProtocolError(`CaptureDocument has invalid ${field}.`);
    }
  }
}
