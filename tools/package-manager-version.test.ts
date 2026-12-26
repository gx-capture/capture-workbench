import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { parse, parseAllDocuments } from 'yaml';
import {
  packageManagerPolicy,
  pnpmVersionIn,
  readPackageManagerPolicy,
} from './package-manager.ts';

const root = join(import.meta.dirname, '..');
const expectedPolicy = readPackageManagerPolicy(root);
const expectedVersion = expectedPolicy.engines.pnpm;
const expectedPackageManager = expectedPolicy.packageManager;
const bootstrapWorkflows = [
  '.github/workflows/architecture-diff.yml',
  '.github/workflows/ci.yml',
  '.github/workflows/document-checks.yml',
  '.github/workflows/package-candidate.yml',
  '.github/workflows/runtime-candidate.yml',
  '.github/workflows/release-candidate.yml',
  '.github/workflows/wiki-overview.yml',
] as const;

async function readRootFile(relativePath: string): Promise<string> {
  return readFile(join(root, relativePath), 'utf8');
}

test('workspace and CI use the exact pnpm version owned by package.json', async () => {
  const manifest = JSON.parse(await readRootFile('package.json')) as {
    packageManager?: unknown;
    engines?: { pnpm?: unknown };
  };
  assert.equal(manifest.packageManager, expectedPackageManager);
  assert.equal(manifest.engines?.pnpm, expectedVersion);

  const workspace = parse(await readRootFile('pnpm-workspace.yaml')) as {
    pmOnFail?: unknown;
  };
  assert.equal(
    workspace.pmOnFail,
    undefined,
    'by default, an installed pnpm of another version hands over to the pinned one',
  );

  // pnpm records its own version in a document before the workspace's.
  const documents = parseAllDocuments(await readRootFile('pnpm-lock.yaml')).map(
    (document) => document.toJS() as { importers: Record<string, unknown> },
  );
  assert.equal(documents.length, 2);
  assert.deepEqual(documents[0].importers, {
    '.': {
      configDependencies: {},
      packageManagerDependencies: {
        pnpm: { specifier: expectedVersion, version: expectedVersion },
      },
    },
  });
  assert.ok('packages/capture-workbench-ui' in documents[1].importers);

  for (const workflowPath of bootstrapWorkflows) {
    const workflow = await readRootFile(workflowPath);
    const setupCount = workflow.match(/pnpm\/action-setup@/gu)?.length ?? 0;
    assert.ok(setupCount > 0, `${workflowPath} must install pnpm`);
    const setupSteps = workflow
      .split(/(?=^\x20{6}- )/mu)
      .filter((step) => /uses: pnpm\/action-setup@/u.test(step));
    assert.equal(setupSteps.length, setupCount);
    for (const step of setupSteps) {
      assert.doesNotMatch(
        step,
        /^\s+version:/mu,
        `${workflowPath} must read packageManager instead of duplicating its version`,
      );
    }
  }
});

test('isolated consumers inherit tooling fields and reject mismatched or floating pins', () => {
  const alternative = {
    packageManager: 'pnpm@12.99.1',
    engines: { node: '>=24.0.0', pnpm: '12.99.1' },
    dependencies: { unrelated: '12.8.2' },
  };
  assert.deepEqual(packageManagerPolicy(alternative), {
    packageManager: alternative.packageManager,
    engines: alternative.engines,
  });
  for (const broken of [
    { ...alternative, packageManager: 'pnpm@latest' },
    { ...alternative, packageManager: 'pnpm@12.99.01' },
    { ...alternative, packageManager: 'pnpm@11.0.0' },
    { ...alternative, engines: { node: '>=24.0.0', pnpm: '12.0.0' } },
  ])
    assert.throws(() => packageManagerPolicy(broken), /exact pnpm 12/u);
});

test('workspace pnpm command resolves to its exact declared version', () => {
  assert.equal(pnpmVersionIn(root), expectedVersion);
});
