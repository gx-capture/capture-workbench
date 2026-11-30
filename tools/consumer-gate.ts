import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import {
  exactKeys,
  requireFullSha,
  requireSha256,
} from './release/evidence-values.ts';

/** One entry of `.github/consumer-gates.json`. */
export type ConsumerGate = {
  readonly name: string;
  readonly repository: string;
  readonly workflowPath: string;
  readonly ref: string;
  readonly requiredWhen: 'contract';
};

export type ConsumerGateExpectation = {
  readonly repository: string;
  readonly workflowPath: string;
  readonly workflowRunId: number;
  readonly candidateId: string;
  readonly candidateManifestSha256: string;
};

export type ConsumerGateResult = {
  readonly schemaVersion: '1';
  readonly consumerRepository: string;
  readonly consumerCommit: string;
  readonly workflowPath: string;
  readonly workflowRunId: number;
  readonly candidateId: string;
  readonly candidateManifestSha256: string;
  readonly verdict: 'passed';
  readonly checks: readonly unknown[];
  readonly startedAt: string;
  readonly completedAt: string;
};

export type ConsumerGateLedger = {
  readonly schemaVersion: '1';
  readonly candidateId: string;
  readonly candidateManifestSha256: string;
  readonly contractClassification: string;
  readonly verdict: 'passed';
  readonly gates: readonly ConsumerGateResult[];
  readonly resultDigests: readonly ConsumerGateResultDigest[];
};

export type ConsumerGateResultDigest = {
  readonly consumerRepository: string;
  readonly workflowRunId: number;
  readonly sha256: string;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function requireTimestamp(value: unknown, label: string): string {
  if (typeof value !== 'string' || !Number.isFinite(Date.parse(value))) {
    throw new Error(`${label} must be an ISO timestamp.`);
  }
  return value;
}

export function verifyConsumerGateResult(
  value: unknown,
  expectation: ConsumerGateExpectation,
): ConsumerGateResult {
  if (!isRecord(value))
    throw new Error('Consumer gate result must be an object.');
  exactKeys(
    value,
    [
      'schemaVersion',
      'consumerRepository',
      'consumerCommit',
      'workflowPath',
      'workflowRunId',
      'candidateId',
      'candidateManifestSha256',
      'verdict',
      'checks',
      'startedAt',
      'completedAt',
    ],
    'Consumer gate result',
  );
  const result = value as Partial<ConsumerGateResult>;
  if (result.schemaVersion !== '1')
    throw new Error('Consumer gate result schema is unsupported.');
  if (result.consumerRepository !== expectation.repository) {
    throw new Error(
      'Consumer gate result repository does not match the dispatched repository.',
    );
  }
  if (result.workflowPath !== expectation.workflowPath) {
    throw new Error(
      'Consumer gate result workflow path does not match the dispatched workflow.',
    );
  }
  if (result.workflowRunId !== expectation.workflowRunId) {
    throw new Error(
      'Consumer gate result run ID does not match the dispatched run.',
    );
  }
  if (result.candidateId !== expectation.candidateId) {
    throw new Error(
      'Consumer gate result candidate ID does not match the producer candidate.',
    );
  }
  if (result.candidateManifestSha256 !== expectation.candidateManifestSha256) {
    throw new Error(
      'Consumer gate result manifest digest does not match the producer candidate.',
    );
  }
  if (result.verdict !== 'passed')
    throw new Error('Consumer gate result is not passed.');
  if (!Array.isArray(result.checks))
    throw new Error('Consumer gate checks must be an array.');
  if (!Number.isSafeInteger(result.workflowRunId) || result.workflowRunId < 1)
    throw new Error('Consumer gate workflow run ID is invalid.');
  requireFullSha(result.consumerCommit, 'Consumer commit');
  requireTimestamp(result.startedAt, 'Consumer gate start');
  requireTimestamp(result.completedAt, 'Consumer gate completion');
  if (Date.parse(result.completedAt) < Date.parse(result.startedAt)) {
    throw new Error('Consumer gate completion precedes its start.');
  }
  return result as ConsumerGateResult;
}

export async function verifyCandidateManifest(
  candidateDirectory: string,
  expected: {
    readonly candidateId: string;
    readonly candidateManifestSha256: string;
    readonly sourceCommit: string;
    readonly releaseVersion: string;
  },
): Promise<Record<string, unknown>> {
  const manifestPath = join(candidateDirectory, 'candidate-manifest.json');
  const bytes = await readFile(manifestPath);
  const digest = createHash('sha256').update(bytes).digest('hex');
  if (digest !== expected.candidateManifestSha256) {
    throw new Error(
      'Downloaded candidate manifest digest does not match the dispatch input.',
    );
  }
  const manifest = JSON.parse(bytes.toString('utf8')) as Record<
    string,
    unknown
  >;
  if (
    manifest.candidateId !== expected.candidateId ||
    manifest.sourceCommit !== expected.sourceCommit ||
    manifest.releaseVersion !== expected.releaseVersion
  ) {
    throw new Error(
      'Downloaded candidate manifest identity does not match the dispatch input.',
    );
  }
  requireSha256(manifest.candidateId, 'Candidate ID');
  return manifest;
}

function parseConsumerGateConfig(value: unknown): ConsumerGate[] {
  if (!Array.isArray(value) || value.length === 0)
    throw new Error('Consumer gate config must contain at least one gate.');
  const names = new Set<string>();
  return value.map((item) => {
    if (!item || typeof item !== 'object' || Array.isArray(item))
      throw new Error('Consumer gate config contains an invalid gate.');
    const record = item as Record<string, unknown>;
    const keys = Object.keys(record).sort();
    if (
      keys.join(',') !== 'name,ref,repository,requiredWhen,workflowPath' ||
      typeof record.name !== 'string' ||
      typeof record.repository !== 'string' ||
      typeof record.workflowPath !== 'string' ||
      typeof record.ref !== 'string'
    ) {
      throw new Error('Consumer gate config contains an invalid gate.');
    }
    if (record.requiredWhen !== 'contract') {
      throw new Error(
        `Consumer gate ${record.name} has unsupported requiredWhen value: ${String(record.requiredWhen)}.`,
      );
    }
    if (names.has(record.name))
      throw new Error(`Consumer gate name is duplicated: ${record.name}.`);
    names.add(record.name);
    if (
      !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/u.test(record.repository) ||
      !/^\.github\/workflows\/[^/]+\.ya?ml$/u.test(record.workflowPath) ||
      !/^[A-Za-z0-9_.-]+$/u.test(record.ref)
    ) {
      throw new Error('Consumer gate config contains an invalid gate.');
    }
    return {
      name: record.name,
      repository: record.repository,
      workflowPath: record.workflowPath,
      ref: record.ref,
      requiredWhen: record.requiredWhen,
    };
  });
}

/**
 * The gates a release must pass: every configured gate when the contract
 * changed, none for a `no-impact` release. The gate run and the promotion
 * check both read the answer here.
 */
export function requiredConsumerGates(
  config: unknown,
  contractClassification: string,
): readonly ConsumerGate[] {
  const gates = parseConsumerGateConfig(config);
  return contractClassification === 'no-impact' ? [] : gates;
}

export function aggregateConsumerGateResults(
  results: readonly ConsumerGateResult[],
  candidateId: string,
  candidateManifestSha256: string,
  contractClassification: string,
  resultDigests: readonly ConsumerGateResultDigest[] = [],
): ConsumerGateLedger {
  requireSha256(candidateId, 'Candidate ID');
  requireSha256(candidateManifestSha256, 'Candidate manifest digest');
  if (results.length === 0 && contractClassification !== 'no-impact')
    throw new Error('At least one consumer gate is required.');
  if (resultDigests.length !== results.length)
    throw new Error(
      'Every consumer gate must have a downloaded result digest.',
    );
  for (const digest of resultDigests) {
    if (
      typeof digest.consumerRepository !== 'string' ||
      !Number.isSafeInteger(digest.workflowRunId) ||
      digest.workflowRunId < 1
    ) {
      throw new Error('Consumer gate result digest identity is invalid.');
    }
    requireSha256(digest.sha256, 'Consumer gate result digest');
  }
  const resultKeys = new Set(
    results.map(
      (result) => `${result.consumerRepository}:${result.workflowRunId}`,
    ),
  );
  const digestKeys = new Set(
    resultDigests.map(
      (digest) => `${digest.consumerRepository}:${digest.workflowRunId}`,
    ),
  );
  if (
    resultKeys.size !== results.length ||
    digestKeys.size !== resultDigests.length ||
    resultKeys.size !== digestKeys.size ||
    [...resultKeys].some((key) => !digestKeys.has(key))
  ) {
    throw new Error(
      'Consumer gate result digests do not match the verified runs.',
    );
  }
  return {
    schemaVersion: '1',
    candidateId,
    candidateManifestSha256,
    contractClassification,
    verdict: 'passed',
    gates: [...results].sort((left, right) =>
      left.consumerRepository.localeCompare(right.consumerRepository),
    ),
    resultDigests: [...resultDigests].sort((left, right) =>
      left.consumerRepository.localeCompare(right.consumerRepository),
    ),
  };
}

export async function sha256File(path: string): Promise<string> {
  return createHash('sha256')
    .update(await readFile(path))
    .digest('hex');
}

export async function writeConsumerGateLedger(
  output: string,
  ledger: ConsumerGateLedger,
): Promise<void> {
  await mkdir(dirname(output), { recursive: true });
  await writeFile(output, `${JSON.stringify(ledger, null, 2)}\n`, 'utf8');
}
