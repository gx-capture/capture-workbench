import { CaptureRuntimeProtocolError } from './errors.js';

export function asRecord(value: unknown, label: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${label}.`);
  }
  return value as Record<string, unknown>;
}

export function assertExactFields(record: Record<string, unknown>, required: readonly string[], label: string, optional: readonly string[] = []): void {
  const allowed = new Set([...required, ...optional]);
  const unknown = Object.keys(record).find((key) => !allowed.has(key));
  if (unknown) throw new CaptureRuntimeProtocolError(`Capture Runtime returned unknown ${label} field: ${unknown}.`);
  const missing = required.find((key) => !(key in record));
  if (missing) throw new CaptureRuntimeProtocolError(`Capture Runtime returned ${label} without required field: ${missing}.`);
}

export function isSafeIntegerAtLeast(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}
