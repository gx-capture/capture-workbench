import { CaptureRuntimeProtocolError } from './errors.js';
import type { RuntimeInstallKind } from './contracts.js';

const INSTALL_KINDS: ReadonlySet<unknown> = new Set<RuntimeInstallKind>(['install', 'update', 'reuse']);

/** A requirement names a known requirement as its kind, and an install kind only when installable. */
export function validateRuntimeRequirement(
  record: Record<string, unknown>,
  requirementIds: ReadonlySet<unknown>,
): void {
  if (!requirementIds.has(record['requirementId']) || record['kind'] !== record['requirementId']) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid RuntimeRequirement identity.');
  }
  validateInstallKind(record, 'RuntimeRequirement');
  if (record['installKind'] === 'reuse' && record['downloadBytes'] != null) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned RuntimeRequirement downloadBytes for a reuse.');
  }
  if (record['installKind'] != null && record['status'] !== 'installable') {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned RuntimeRequirement installKind when status is not installable.',
    );
  }
}

/** An installation names a known requirement; download bytes come as a pair within the total. */
export function validateRuntimeInstallation(
  record: Record<string, unknown>,
  requirementIds: ReadonlySet<unknown>,
): void {
  if (!requirementIds.has(record['requirementId'])) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned invalid RuntimeInstallation requirement identifier.',
    );
  }
  const total = record['downloadBytes'] ?? null;
  const done = record['downloadedBytes'] ?? null;
  if (
    (total !== null || done !== null) &&
    (!isSafeIntegerAtLeast(total, 1) || !isSafeIntegerAtLeast(done, 0) || done > total)
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime returned invalid RuntimeInstallation download bytes.',
    );
  }
  validateInstallKind(record, 'RuntimeInstallation');
  if (record['installKind'] === 'reuse' && total !== null) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned RuntimeInstallation download bytes for a reuse.');
  }
}

function validateInstallKind(
  record: Record<string, unknown>,
  model: 'RuntimeRequirement' | 'RuntimeInstallation',
): void {
  const installKind = record['installKind'];
  if (installKind != null && !INSTALL_KINDS.has(installKind)) {
    throw new CaptureRuntimeProtocolError(`Capture Runtime returned invalid ${model} installKind.`);
  }
}

function isSafeIntegerAtLeast(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum;
}
