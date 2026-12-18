import './test-temp-root.ts';
import { RELEASE_VERSION } from './release/release-intent.ts';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, rm, mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import test from 'node:test';

const candidateId = 'a'.repeat(64);
const sourceCommit = 'b'.repeat(40);
const packageCandidateId = 'c'.repeat(64);
const runtimeCandidateId = 'd'.repeat(64);
const contractSetSha256 = 'e'.repeat(64);

function digest(bytes: Buffer): string {
  return createHash('sha256').update(bytes).digest('hex');
}

test('release manifest is immutable, candidate-bound, and records registry and gate evidence', async () => {
  const root = await mkdtemp(join(tmpdir(), 'capture-release-manifest-'));
  try {
    const candidate = join(root, 'candidate');
    const runtime = join(candidate, 'runtime');
    const desktop = join(candidate, 'desktop');
    const registries = join(root, 'registries');
    await mkdir(runtime, { recursive: true });
    await mkdir(desktop, { recursive: true });
    await mkdir(registries, { recursive: true });
    await writeFile(join(runtime, 'runtime.bin'), 'runtime');
    await writeFile(join(desktop, 'installer.exe'), 'installer');
    await mkdir(join(candidate, 'contracts'), { recursive: true });
    const candidateManifest = Buffer.from(
      `${JSON.stringify({
        schemaVersion: '1',
        candidateId,
        sourceCommit,
        releaseVersion: RELEASE_VERSION,
        runtimeApiVersion: '2.0',
        documentSchemaVersion: '2',
        packageCandidateId,
        runtimeCandidateId,
        contractSetSha256,
      })}\n`,
    );
    await writeFile(
      join(candidate, 'candidate-manifest.json'),
      candidateManifest,
    );
    const snapshot = Buffer.from(
      `${JSON.stringify({ schemaVersion: '1', releaseVersion: RELEASE_VERSION })}\n`,
    );
    await writeFile(
      join(candidate, 'contracts', 'contract-snapshot.json'),
      snapshot,
    );
    await writeFile(
      join(candidate, 'contract-impact.json'),
      JSON.stringify({
        schemaVersion: '1',
        candidateId,
        candidateSnapshotSha256: digest(snapshot),
        classification: 'additive',
        baselineRelease: '0.3.9',
        changes: [],
      }),
    );
    const gate = {
      consumerRepository: 'WodenWang820118/cert-prep',
      consumerCommit: 'c'.repeat(40),
      workflowPath: '.github/workflows/capture-candidate-gate.yml',
      workflowRunId: 123,
      candidateId,
      candidateManifestSha256: digest(candidateManifest),
      verdict: 'passed',
      startedAt: '2026-08-06T00:00:00.000Z',
      completedAt: '2026-08-06T00:01:00.000Z',
    };
    const gateLedger = {
      schemaVersion: '1',
      candidateId,
      candidateManifestSha256: digest(candidateManifest),
      contractClassification: 'additive',
      verdict: 'passed',
      gates: [gate],
      resultDigests: [
        {
          consumerRepository: gate.consumerRepository,
          workflowRunId: gate.workflowRunId,
          sha256: 'd'.repeat(64),
        },
      ],
    };
    const evidencePath = join(root, 'promotion-evidence.json');
    const gatePath = join(root, 'consumer-gate-ledger.json');
    await writeFile(
      evidencePath,
      JSON.stringify({
        candidateId,
        candidateManifestSha256: digest(candidateManifest),
        sourceCommit,
        releaseVersion: RELEASE_VERSION,
        contractClassification: 'additive',
      }),
    );
    await writeFile(gatePath, JSON.stringify(gateLedger));
    await writeFile(
      join(registries, 'registry-ledger-npm.json'),
      JSON.stringify({
        schemaVersion: '1',
        registry: 'npm',
        candidateId: packageCandidateId,
        sourceCandidateManifestSha256: 'f'.repeat(64),
        releaseCandidateId: candidateId,
        contractSetSha256,
        releaseVersion: RELEASE_VERSION,
        status: 'published',
        packages: [
          { name: '@gx-capture/capture-runtime-client', integrity: 'sha512-a' },
        ],
      }),
    );
    await writeFile(
      join(registries, 'registry-ledger-pypi.json'),
      JSON.stringify({
        schemaVersion: '1',
        registry: 'pypi',
        candidateId: runtimeCandidateId,
        sourceCandidateManifestSha256: '1'.repeat(64),
        releaseCandidateId: candidateId,
        contractSetSha256,
        releaseVersion: RELEASE_VERSION,
        status: 'published',
        artifacts: [
          {
            name: ("capture_runtime_client-" + RELEASE_VERSION + "-py3-none-any.whl"),
            sha256: 'e'.repeat(64),
          },
        ],
      }),
    );
    await writeFile(
      join(registries, 'registry-ledger-crates.io.json'),
      JSON.stringify({
        schemaVersion: '1',
        registry: 'crates.io',
        candidateId: runtimeCandidateId,
        sourceCandidateManifestSha256: '2'.repeat(64),
        releaseCandidateId: candidateId,
        contractSetSha256,
        releaseVersion: RELEASE_VERSION,
        status: 'published',
        artifacts: [
          {
            name: ("capture-sidecar-launcher-" + RELEASE_VERSION + ".crate"),
            candidateSha256: 'f'.repeat(64),
            registrySha256: 'f'.repeat(64),
          },
        ],
      }),
    );
    const output = join(root, 'capture-release-manifest-v2.json');
    const manifestArguments = [
      resolve(import.meta.dirname, 'create-release-manifest.ts'),
      '--candidate',
      candidate,
      '--tag',
      ("v" + RELEASE_VERSION),
      '--promotion-evidence',
      evidencePath,
      '--consumer-gate-ledger',
      gatePath,
      '--registry-directory',
      registries,
      '--output',
      output,
    ];
    const result = spawnSync(process.execPath, manifestArguments, {
      encoding: 'utf8',
    });
    assert.equal(result.status, 0, result.stderr);
    const manifest = JSON.parse(await readFile(output, 'utf8'));
    assert.equal(manifest.schemaVersion, '2');
    assert.equal(manifest.status, 'released');
    assert.equal(manifest.candidateId, candidateId);
    assert.equal(manifest.releaseTag, ("v" + RELEASE_VERSION));
    assert.equal(manifest.registryArtifacts.length, 3);
    assert.deepEqual(
      [
        ...new Set(
          manifest.registryArtifacts.map(
            (item: { registry: string }) => item.registry,
          ),
        ),
      ].sort(),
      ['crates.io', 'npm', 'pypi'],
    );
    assert.equal(manifest.consumerGates.gates[0].verdict, 'passed');
    assert.deepEqual(
      manifest.releaseAssets.map((item: { path: string }) => item.path),
      ['desktop/installer.exe', 'runtime/runtime.bin'],
    );
    assert.match(
      await readFile(`${output}.sha256`, 'utf8'),
      /^[0-9a-f]{64} {2}capture-release-manifest-v2\.json\n$/u,
    );
    assert.deepEqual(
      // text-contract: byte-for-byte immutability of the temp candidate manifest
      await readFile(join(candidate, 'candidate-manifest.json')),
      candidateManifest,
    );
    assert.deepEqual(
      // text-contract: byte-for-byte immutability of the temp contract snapshot
      await readFile(join(candidate, 'contracts', 'contract-snapshot.json')),
      snapshot,
    );
    assert.deepEqual(await readFile(join(runtime, 'runtime.bin')), Buffer.from('runtime'));
    assert.deepEqual(await readFile(join(desktop, 'installer.exe')), Buffer.from('installer'));
    for (const name of ['runtime-size-report.json', 'runtime.bin.sha256']) {
      const extra = join(runtime, name);
      await writeFile(extra, '{}\n');
      const rejected = spawnSync(process.execPath, manifestArguments, {
        encoding: 'utf8',
      });
      assert.equal(rejected.status, 1, name);
      assert.match(rejected.stderr, /not a GitHub Release asset/u, name);
      await rm(extra);
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
