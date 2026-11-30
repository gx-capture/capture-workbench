import { RELEASE_VERSION } from './release/release-intent.ts';
import assert from 'node:assert/strict';
import test from 'node:test';

import { verifyPromotionEvidence } from './verify-promotion-evidence.ts';

const candidateId = 'a'.repeat(64);
const manifestSha256 = 'b'.repeat(64);
const candidateSnapshotSha256 = 'f'.repeat(64);
const sourceCommit = 'c'.repeat(40);
const repository = 'WodenWang820118/cert-prep';
const workflowPath = '.github/workflows/capture-candidate-gate.yml';
const lawRepository = 'WodenWang820118/gx.law-prep';
const lawWorkflowPath = '.github/workflows/capture-contract-gate.yml';

function passingReport(verification: string) {
  return {
    schemaVersion: '1',
    candidateId,
    verification,
    status: 'success',
  };
}

function passingGate(
  consumerRepository = repository,
  gateWorkflowPath = workflowPath,
) {
  return {
    schemaVersion: '1',
    consumerRepository,
    consumerCommit: 'd'.repeat(40),
    workflowPath: gateWorkflowPath,
    workflowRunId: 123,
    candidateId,
    candidateManifestSha256: manifestSha256,
    verdict: 'passed',
    checks: [],
    startedAt: '2026-08-06T00:00:00.000Z',
    completedAt: '2026-08-06T00:01:00.000Z',
  };
}

function resultDigest(consumerRepository = repository) {
  return {
    consumerRepository,
    workflowRunId: 123,
    sha256: 'e'.repeat(64),
  };
}

function evidence(overrides: Record<string, unknown> = {}) {
  return {
    candidateManifest: {
      schemaVersion: '1',
      candidateId,
      sourceCommit,
      releaseVersion: RELEASE_VERSION,
      releaseMode: 'core-only',
      artifacts: [
        {
          path: 'contracts/contract-snapshot.json',
          sha256: candidateSnapshotSha256,
        },
      ],
    },
    candidateManifestSha256: manifestSha256,
    candidateId,
    producerRun: {
      path: '.github/workflows/release-candidate.yml',
      status: 'completed',
      conclusion: 'success',
    },
    producerJobs: [
      'build-candidate',
      'verify-windows-install',
      'verify-runtime-product',
      'verify-cross-framework-consumers',
    ].map((name) => ({ name, status: 'completed', conclusion: 'success' })),
    verificationReports: [
      passingReport('windows-install'),
      passingReport('runtime-product'),
      passingReport('cross-framework-consumers'),
    ],
    contractImpact: {
      schemaVersion: '1',
      candidateId,
      candidateSnapshotSha256,
      classification: 'no-impact',
      baselineRelease: '0.3.9',
      changes: [],
    },
    candidateSnapshotSha256,
    consumerGateRun: {
      path: '.github/workflows/consumer-gates.yml',
      status: 'completed',
      conclusion: 'success',
    },
    consumerGateLedger: {
      schemaVersion: '1',
      candidateId,
      candidateManifestSha256: manifestSha256,
      contractClassification: 'no-impact',
      verdict: 'passed',
      gates: [],
      resultDigests: [],
    },
    consumerGateConfig: [
      {
        name: 'cert-prep',
        repository,
        workflowPath,
        ref: 'main',
        requiredWhen: 'contract',
      },
      {
        name: 'gx-law-prep',
        repository: lawRepository,
        workflowPath: lawWorkflowPath,
        ref: 'main',
        requiredWhen: 'contract',
      },
    ],
    ...overrides,
  };
}

test('promotion evidence requires passing exact candidate, producer, and consumer records', () => {
  const metadata = verifyPromotionEvidence(evidence());
  assert.deepEqual(metadata, {
    candidateId,
    candidateManifestSha256: manifestSha256,
    sourceCommit,
    releaseVersion: RELEASE_VERSION,
    releaseMode: 'core-only',
    contractClassification: 'no-impact',
  });
  assert.throws(
    () =>
      verifyPromotionEvidence(
        evidence({
          consumerGateLedger: {
            ...evidence().consumerGateLedger,
            gates: [passingGate()],
            resultDigests: [resultDigest()],
          },
        }),
      ),
    /exactly the required gates/u,
  );
});

test('promotion evidence rejects a missing required producer job', () => {
  assert.throws(
    () =>
      verifyPromotionEvidence(
        evidence({
          producerJobs: [
            {
              name: 'build-candidate',
              status: 'completed',
              conclusion: 'success',
            },
          ],
        }),
      ),
    /Required producer job did not pass/u,
  );
});

test('contract-affecting classifications require both configured gates', () => {
  for (const classification of ['additive', 'breaking', 'manual-review'] as const) {
    const passing = evidence({
      contractImpact: {
        ...evidence().contractImpact,
        classification,
      },
      consumerGateLedger: {
        ...evidence().consumerGateLedger,
        contractClassification: classification,
        gates: [
          passingGate(),
          passingGate(lawRepository, lawWorkflowPath),
        ],
        resultDigests: [resultDigest(), resultDigest(lawRepository)],
      },
    });
    assert.equal(
      verifyPromotionEvidence(passing).contractClassification,
      classification,
    );

    const missingOneGate = evidence({
      contractImpact: {
        ...evidence().contractImpact,
        classification,
      },
      consumerGateLedger: {
        ...evidence().consumerGateLedger,
        contractClassification: classification,
        gates: [passingGate()],
        resultDigests: [resultDigest()],
      },
    });
    assert.throws(
      () => verifyPromotionEvidence(missingOneGate),
      /exactly the required gates/u,
    );
  }
});

test('promotion evidence rejects unsupported requiredWhen values including always', () => {
  for (const requiredWhen of ['always', 'never']) {
    assert.throws(
      () =>
        verifyPromotionEvidence(
          evidence({
            consumerGateConfig: [
              {
                name: 'cert-prep',
                repository,
                workflowPath,
                ref: 'main',
                requiredWhen,
              },
            ],
          }),
        ),
      new RegExp(`unsupported requiredWhen value: ${requiredWhen}`, 'u'),
    );
  }
});
