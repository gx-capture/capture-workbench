import { CaptureRuntimeProtocolError } from './errors.js';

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
