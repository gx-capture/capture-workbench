import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';

import {
  commandsIn,
  commandsInvoking,
  flagValue,
  idTokenPermission,
  parseWorkflow,
  requireJob,
  workflowScalars,
  type ShellCommand,
  type WorkflowFile,
  type WorkflowJob,
  type WorkflowStep,
} from './workflow-structure.ts';

const root = join(import.meta.dirname, '..');
const workflows = join(root, '.github/workflows');

/** Desktop product lane, plus the retired speech engine. Kept as one pattern so the retired-name ratchet stays put. */
const packageLaneTerms = /capture-workbench-desktop|tauri|nsis|windows-install|ollama|whisper|model/iu;
const desktopProductTerms = /capture-workbench-desktop|tauri|nsis|windows-install/iu;
const releaseOnlyJobs = /tag-release|publish-github-release|stable-pointer/u;

const SETUP_UV = 'astral-sh/setup-uv@08807647e7069bb48b6ef5acd8ec9567f424441b';
const PYPI_PUBLISH = 'pypa/gh-action-pypi-publish@dc37677b2e1c63e2034f94d8a5b11f265b73ba33';
const PYPI_ACTION_PREFIX = 'pypa/gh-action-pypi-publish@';
const RECORD_TOOL = 'record-pypi-candidate.ts';
const PACKAGE_EVIDENCE_IF = "${{ always() && env.PACKAGE_CANDIDATE_ID != '' }}";
const PACKAGE_KIND_IF = "${{ inputs.candidate_kind == 'package' }}";

const RECORD_FLAGS = [
  '--candidate-kind',
  '--candidate-id',
  '--release-candidate-id',
  '--package-candidate-id',
  '--source-commit',
  '--version',
  '--contract-set-sha256',
  '--candidate-manifest-sha256',
  '--source-candidate-manifest-sha256',
  '--python-directory',
  '--binding',
] as const;

interface PypiIdentity {
  readonly kind: string;
  readonly candidateId: string;
  readonly packageId: string;
  readonly manifest: 'input' | 'preflight-output';
  readonly manifestValue?: string;
}

const packagePypiIdentity: PypiIdentity = {
  kind: 'package',
  candidateId: '${{ inputs.candidate_id }}',
  packageId: '${{ inputs.candidate_id }}',
  manifest: 'input',
  manifestValue: '${{ inputs.candidate_manifest_sha256 }}',
};

const releasePypiIdentity: PypiIdentity = {
  kind: 'full-release',
  candidateId: '${{ inputs.runtime_candidate_id }}',
  packageId: '${{ inputs.package_candidate_id }}',
  manifest: 'preflight-output',
};

async function load(name: string): Promise<WorkflowFile> {
  return parseWorkflow(await readFile(join(workflows, name), 'utf8'));
}

function allCommands(workflow: WorkflowFile): readonly ShellCommand[] {
  return workflow.jobs.flatMap((job) => job.steps.flatMap((step) => commandsIn(step.run ?? '')));
}

function invocations(workflow: WorkflowFile, script: string): readonly ShellCommand[] {
  return commandsInvoking(allCommands(workflow), script);
}

function stepCommands(step: WorkflowStep): readonly ShellCommand[] {
  return commandsIn(step.run ?? '');
}

function hasToken(workflow: WorkflowFile, token: string): boolean {
  return allCommands(workflow).some((command) => command.tokens.includes(token));
}

function excludes(workflow: WorkflowFile, pattern: RegExp): void {
  for (const value of workflowScalars(workflow.document)) {
    assert.equal(pattern.test(value), false, value);
  }
}

function assertCommand(step: WorkflowStep, pattern: RegExp, label: string): void {
  const commands = stepCommands(step);
  assert.equal(
    commands.some((command) => pattern.test(command.text)),
    true,
    `${label}\n${commands.map((command) => command.text).join('\n')}`,
  );
}

function requireStep(job: WorkflowJob, name: string): WorkflowStep {
  const step = job.steps.find((candidate) => candidate.name === name);
  if (!step) throw new Error(`${job.id} is missing step ${name}`);
  return step;
}

function sameMembers(actual: readonly string[], expected: readonly string[]): void {
  assert.deepEqual([...actual].sort(), [...expected].sort());
}

function recordCommands(job: WorkflowJob): readonly Array<{ step: WorkflowStep; command: ShellCommand }> {
  return job.steps.flatMap((step) =>
    commandsInvoking(stepCommands(step), RECORD_TOOL).map((command) => ({ step, command })),
  );
}

function isNode24(step: WorkflowStep): boolean {
  return step.uses?.startsWith('actions/setup-node@') === true && step.with['node-version'] === '24';
}

function isStageCopy(step: WorkflowStep): boolean {
  return stepCommands(step).some((command) => {
    const source = command.tokens.indexOf('$RUNNER_TEMP/pypi-python');
    const destination = command.tokens.indexOf('$RUNNER_TEMP/pypi-upload');
    return (
      command.tokens[0] === 'cp' &&
      command.tokens.includes('-R') &&
      source >= 0 &&
      source < destination
    );
  });
}

function stepMode(step: WorkflowStep): string | undefined {
  const command = commandsInvoking(stepCommands(step), RECORD_TOOL)[0];
  return command ? flagValue(command, '--mode') : undefined;
}

function increases(indexes: readonly number[]): boolean {
  if (indexes.some((index) => index < 0)) return false;
  for (let index = 1; index < indexes.length; index += 1) {
    if ((indexes[index] ?? -1) <= (indexes[index - 1] ?? -1)) return false;
  }
  return true;
}

/**
 * Ordered preflight, staging copy, Trusted Publishing upload, and record
 * for one inline publish-pypi job. Returns violation codes; an empty list passes.
 */
function pypiTrustedPublishViolations(job: WorkflowJob, expected: PypiIdentity): readonly string[] {
  const violations: string[] = [];
  if (job.environment !== 'capture-registry-pypi') violations.push('identity: environment');
  if (idTokenPermission(job.permissions) !== 'write') violations.push('identity: id-token write');
  if (job.env.PYPI_KIND !== expected.kind) violations.push(`identity: PYPI_KIND ${job.env.PYPI_KIND ?? ''}`);
  if (job.env.PYPI_CANDIDATE_ID !== expected.candidateId) violations.push('identity: candidate id');
  if (job.env.PYPI_PACKAGE_ID !== expected.packageId) violations.push('identity: package id');
  if (expected.manifest === 'input' && job.env.PYPI_MANIFEST_SHA256 !== expected.manifestValue) {
    violations.push('identity: manifest input');
  }

  const uploads = job.steps.filter((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX));
  if (uploads.length !== 1) violations.push('order: expected one Trusted Publishing action');
  else if (uploads[0]?.with['packages-dir'] !== '${{ runner.temp }}/pypi-upload') {
    violations.push('binding: packages-dir');
  }

  const records = recordCommands(job);
  if (
    records.length !== 2 ||
    flagValue(records[0]?.command ?? { text: '', tokens: [] }, '--mode') !== 'preflight' ||
    flagValue(records[1]?.command ?? { text: '', tokens: [] }, '--mode') !== 'record'
  ) {
    violations.push('order: preflight command must precede the record command');
  }
  for (const entry of records) {
    for (const flag of RECORD_FLAGS) {
      const value = flagValue(entry.command, flag);
      if (value === undefined) violations.push(flag === '--binding' ? 'binding: missing --binding' : `binding: missing ${flag}`);
    }
    if (flagValue(entry.command, '--python-directory') !== '$RUNNER_TEMP/pypi-python') {
      violations.push('binding: python directory');
    }
    if (flagValue(entry.command, '--binding') !== '$RUNNER_TEMP/pypi-preflight.json') {
      violations.push('binding: missing --binding');
    }
    if (flagValue(entry.command, '--candidate-kind') !== '$PYPI_KIND') violations.push('identity: candidate-kind argument');
    if (flagValue(entry.command, '--candidate-id') !== '$PYPI_CANDIDATE_ID') {
      violations.push('identity: candidate-id argument');
    }
    if (flagValue(entry.command, '--package-candidate-id') !== '$PYPI_PACKAGE_ID') {
      violations.push('identity: package-candidate-id argument');
    }
  }

  const order = [
    job.steps.findIndex(isNode24),
    job.steps.findIndex((step) => stepMode(step) === 'preflight'),
    job.steps.findIndex(isStageCopy),
    job.steps.findIndex((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX) === true),
    job.steps.findIndex((step) => stepMode(step) === 'record'),
  ];
  if (!increases(order)) {
    violations.push('order: Node 24, preflight, staging copy, Trusted Publishing, then record');
  }

  for (const step of job.steps) {
    if (step.run && /ledger\.releaseCandidateId\s*=|ledger\.sourceCandidateManifestSha256\s*=/u.test(step.run)) {
      violations.push('binding: ledger field assigned in the upload job');
    }
  }

  if (expected.manifest === 'preflight-output') {
    const preflight = records.find((entry) => flagValue(entry.command, '--mode') === 'preflight');
    const record = records.find((entry) => flagValue(entry.command, '--mode') === 'record');
    if (preflight?.step.id !== 'pypi-preflight') violations.push('identity: preflight step id');
    if (
      record?.step.env.PYPI_MANIFEST_SHA256 !==
      '${{ steps.pypi-preflight.outputs.candidate_manifest_sha256 }}'
    ) {
      violations.push('identity: manifest must come from the preflight output');
    }
    const readsEvidence =
      preflight !== undefined &&
      stepCommands(preflight.step).some((command) =>
        command.text.includes('promotion-input/promotion-evidence.json'),
      );
    if (!readsEvidence) violations.push('identity: promotion evidence digest');
  }
  return violations;
}

function cloneJob(job: WorkflowJob): WorkflowJob {
  return structuredClone(job);
}

function swapSteps(job: WorkflowJob, left: number, right: number): void {
  const steps = job.steps as WorkflowStep[];
  const held = steps[left];
  steps[left] = steps[right] as WorkflowStep;
  steps[right] = held as WorkflowStep;
}

function replaceRun(step: WorkflowStep, run: string): void {
  (step as { run?: string }).run = run;
}

function replaceEnv(job: WorkflowJob, key: string, value: string): void {
  (job.env as Record<string, string>)[key] = value;
}

test('publication workflows expose only the active package registry lanes', async () => {
  const packages = await load('package-promote.yml');
  const release = await load('release-promote.yml');
  assert.deepEqual(
    packages.jobs.map((job) => job.id),
    ['publish-npm', 'publish-pypi'],
  );
  assert.deepEqual(
    release.jobs.map((job) => job.id),
    [
      'prepare-candidate',
      'publish-npm',
      'publish-pypi',
      'publish-crates',
      'verify-registries',
      'tag-release',
      'publish-github-release',
      'promotion-ledger',
      'publish-stable-pointer',
    ],
  );
  assert.deepEqual(release.dispatchInputs.publication_scope?.options, ['all', 'npm', 'pypi', 'crates']);
});

test('package candidate workflow is independent from the desktop product lane', async () => {
  const candidate = await load('package-candidate.yml');
  const promote = await load('package-promote.yml');
  const pypi = await load('_verify-pypi-publication.yml');
  const release = await load('release-promote.yml');
  excludes(candidate, packageLaneTerms);
  excludes(promote, packageLaneTerms);

  const build = requireJob(candidate, 'package-candidate');
  assert.deepEqual(candidate.jobs.map((job) => job.id), ['package-candidate']);
  assert.deepEqual(build.needs, []);
  const uv = build.steps.findIndex((step) => step.uses === SETUP_UV);
  const pythonBuild = build.steps.findIndex((step) =>
    stepCommands(step).some((command) => command.tokens.includes('capture-runtime-client-python:build')),
  );
  assert.ok(uv >= 0 && pythonBuild > uv, 'uv and Python must be installed before the Python package builds run.');
  assert.equal(build.steps[uv]?.with['python-version'], '3.13');
  assert.equal(
    workflowScalars(candidate.document).some((value) => value.includes('capture-structuring')),
    false,
  );
  assert.equal(hasToken(candidate, 'capture-workbench-ui:clean-consumer-smoke'), true);
  assert.ok(
    allCommands(candidate).some(
      (command) =>
        command.tokens[0] === 'pnpm' &&
        command.tokens[1] === 'exec' &&
        command.tokens[2] === 'playwright' &&
        command.tokens[3] === 'install' &&
        command.tokens[4] === 'chromium',
    ),
  );
  assert.equal(build.steps.filter((step) => step.if === PACKAGE_EVIDENCE_IF).length, 3);

  const publishNpm = requireJob(promote, 'publish-npm');
  assert.equal(publishNpm.uses, './.github/workflows/_publish-npm.yml');
  assert.equal(publishNpm.with.candidate_kind, 'package');
  assert.equal(promote.dispatchInputs.contract_set_sha256?.required, true);
  assert.equal(publishNpm.with.contract_set_sha256, '${{ inputs.contract_set_sha256 }}');
  assert.ok(requireJob(promote, 'publish-pypi'));
  excludes(promote, releaseOnlyJobs);
  const packageDownload = requireJob(promote, 'publish-pypi').steps.find((step) =>
    step.with.name?.includes('capture-package-candidate-'),
  );
  assert.equal(
    packageDownload?.with.name,
    'capture-package-candidate-${{ inputs.release_version }}-${{ inputs.candidate_run_id }}',
  );
  assert.ok(invocations(promote, 'verify-package-candidate.ts').length >= 1);
  const packageUpload = requireJob(promote, 'publish-pypi').steps.find((step) =>
    step.uses?.startsWith(PYPI_ACTION_PREFIX),
  );
  assert.equal(packageUpload?.with['packages-dir'], '${{ runner.temp }}/pypi-upload');

  assert.ok(release.dispatchInputs.pypi_project);
  assert.deepEqual(release.dispatchInputs.pypi_project?.options, ['client']);
  const publishPypi = requireJob(release, 'publish-pypi');
  assert.equal(
    publishPypi.if,
    "${{ inputs.publication_scope == 'all' || inputs.publication_scope == 'pypi' }}",
  );
  assert.deepEqual(publishPypi.needs, ['prepare-candidate']);
  assert.equal(publishPypi.runsOn, 'ubuntu-latest');
  assert.equal(publishPypi.environment, 'capture-registry-pypi');
  assert.equal(
    publishPypi.steps.find((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX))?.uses,
    PYPI_PUBLISH,
  );
  assert.ok(
    invocations(release, 'verify-runtime-candidate.ts').some(
      (command) => flagValue(command, '--candidate-id') === '${{ inputs.runtime_candidate_id }}',
    ),
  );

  assert.ok(pypi.jobs.some((job) => job.steps.some((step) => step.if === PACKAGE_KIND_IF)));
  assert.ok(pypi.callInputs.python_project);
  assert.ok(pypi.callInputs.ledger_candidate_id);
  assert.ok(
    allCommands(pypi).some((command) => command.tokens.some((token) => token.includes('capture_runtime_client'))),
  );
  assert.ok(
    pypi.jobs.some((job) => job.steps.some((step) => step.name?.includes('client bootstrap ledger'))),
  );
});

test('npm publication accepts a package candidate without making it a desktop candidate', async () => {
  const npm = await load('_publish-npm.yml');
  assert.equal(npm.callInputs.candidate_kind?.type, 'string');
  assert.equal(npm.callInputs.candidate_kind?.default, 'desktop');
  const packageSteps = npm.jobs.flatMap((job) => job.steps).filter((step) => step.if === PACKAGE_KIND_IF);
  assert.ok(packageSteps.length >= 2);
  const download = packageSteps.find((step) => step.uses?.startsWith('actions/download-artifact@'));
  assert.equal(
    download?.with.name,
    'capture-package-candidate-${{ inputs.release_version }}-${{ inputs.candidate_run_id }}',
  );
  const verify = packageSteps.find((step) =>
    commandsInvoking(stepCommands(step), 'verify-package-candidate.ts').length > 0,
  );
  assert.ok(verify);
  assertCommand(verify, /workflowName!=='Release Package Candidate'/u, 'package producer workflow');
  const install = npm.jobs.flatMap((job) => job.steps).find((step) =>
    stepCommands(step).some((command) => command.tokens[0] === 'printf'),
  );
  assert.ok(install);
  assertCommand(install, /registry=https:\/\/registry\.npmjs\.org\//u, 'public npm registry');
  assertCommand(install, /@gx-capture:registry=https:\/\/npm\.pkg\.github\.com/u, 'scope registry');
  const forbidden = 'npm install --ignore-scripts --registry https://npm.pkg.github.com';
  assert.equal(
    allCommands(npm).some((command) => command.text.includes(forbidden)),
    false,
  );

  for (const name of ['package-promote.yml', 'release-promote.yml']) {
    const caller = await load(name);
    const bindings = caller.jobs.filter((job) => job.uses === './.github/workflows/_publish-npm.yml');
    assert.equal(bindings.length, 1, name);
    assert.equal(bindings[0]?.with.candidate_kind, 'package', name);
  }
});

test('runtime candidate workflow excludes the desktop product lane', async () => {
  const runtime = await load('runtime-candidate.yml');
  excludes(runtime, desktopProductTerms);
  assert.deepEqual(runtime.jobs.map((job) => job.id), ['build-candidate']);
  const build = requireJob(runtime, 'build-candidate');
  assert.deepEqual(build.needs, []);
  assert.equal(build.uses, undefined);
  assert.equal(hasToken(runtime, 'capture-runtime:build-release-artifacts'), true);
  assert.equal(
    workflowScalars(runtime.document).some((value) => value.includes('capture-runtime-client-python:build')),
    false,
  );
  const assembly = invocations(runtime, 'assemble-runtime-candidate.ts');
  assert.equal(assembly.length, 1);
  const assemble = assembly[0];
  assert.ok(assemble);
  assert.equal(flagValue(assemble, '--package-candidate'), '$env:RUNNER_TEMP/package-candidate');
  assert.equal(flagValue(assemble, '--package-producer-run-id'), '${{ inputs.package_candidate_run_id }}');
  assert.equal(flagValue(assemble, '--package-candidate-id'), '$env:PACKAGE_CANDIDATE_ID');
  assert.equal(
    flagValue(assemble, '--package-candidate-manifest-sha256'),
    '$env:PACKAGE_CANDIDATE_MANIFEST_SHA256',
  );
  assert.equal(flagValue(assemble, '--contract-set-sha256'), '${{ inputs.contract_set_sha256 }}');
  assert.equal(hasToken(runtime, 'capture-sidecar-launcher:cargo-package-dry-run'), true);
  const verification = invocations(runtime, 'verify-runtime-candidate.ts');
  assert.equal(verification.length, 1);
  assert.equal(flagValue(verification[0] ?? { text: '', tokens: [] }, '--contract-set-sha256'), '${{ inputs.contract_set_sha256 }}');
  const upload = build.steps.find((step) => step.with.name?.includes('capture-runtime-candidate-'));
  assert.equal(
    upload?.with.name,
    'capture-runtime-candidate-${{ inputs.version }}-${{ github.run_id }}',
  );
});

test('runtime candidate builds beside the package candidate and binds it only after its successful run', async () => {
  const runtime = await load('runtime-candidate.yml');
  // Only the run id is known when both candidates are dispatched together.
  sameMembers(Object.keys(runtime.dispatchInputs), [
    'version',
    'commit_sha',
    'package_candidate_run_id',
    'contract_set_sha256',
    'release_mode',
  ]);
  const build = requireJob(runtime, 'build-candidate');
  const stepIndex = (predicate: (step: WorkflowStep) => boolean) => build.steps.findIndex(predicate);
  const invoking = (tool: string) => (step: WorkflowStep) => commandsInvoking(stepCommands(step), tool).length > 0;
  const commandOf = (index: number, tool: string): ShellCommand => {
    const command = commandsInvoking(stepCommands(build.steps[index] as WorkflowStep), tool)[0];
    assert.ok(command, `${tool} in step ${index}`);
    return command;
  };
  const runMode = (mode: string) => (step: WorkflowStep) =>
    commandsInvoking(stepCommands(step), 'await-package-candidate-run.ts').some(
      (command) => flagValue(command, '--mode') === mode,
    );
  const runtimeBuild = stepIndex((step) =>
    stepCommands(step).some((command) => command.tokens.includes('capture-runtime:build-release-artifacts')),
  );
  const check = stepIndex(runMode('check'));
  const wait = stepIndex(runMode('wait'));
  const download = stepIndex((step) => step.with.name?.startsWith('capture-package-candidate-') === true);
  const confirm = stepIndex(runMode('confirm'));
  const verify = stepIndex(invoking('verify-package-candidate.ts'));
  const assemble = stepIndex(invoking('assemble-runtime-candidate.ts'));
  const upload = stepIndex((step) => step.with.name?.startsWith('capture-runtime-candidate-') === true);
  assert.ok(
    increases([check, runtimeBuild, wait, download, confirm, verify, assemble, upload]),
    'Check the package run, build without waiting for it, wait for its success, download, confirm the attempt, verify, assemble, upload.',
  );
  assert.equal(build.steps.filter(invoking('await-package-candidate-run.ts')).length, 3);
  assert.equal(build.steps.filter(invoking('verify-package-candidate.ts')).length, 1);
  // Every step through the upload runs only when all before it succeeded.
  assert.ok(build.steps.slice(0, upload + 1).every((step) => step.if === undefined));

  for (const [index, mode] of [
    [check, 'check'],
    [wait, 'wait'],
    [confirm, 'confirm'],
  ] as const) {
    const command = commandOf(index, 'await-package-candidate-run.ts');
    assert.equal(flagValue(command, '--repository'), '$env:GITHUB_REPOSITORY', mode);
    assert.equal(flagValue(command, '--run-id'), '${{ inputs.package_candidate_run_id }}', mode);
    assert.equal(flagValue(command, '--source-commit'), '${{ inputs.commit_sha }}', mode);
    assert.equal(build.steps[index]?.env.GH_TOKEN, '${{ github.token }}', mode);
  }
  // The attempt the wait accepted is the one confirmed after the download.
  assertCommand(
    build.steps[wait] as WorkflowStep,
    /^"PACKAGE_CANDIDATE_RUN_ATTEMPT=\$\(\$accepted\.runAttempt\)" >> \$env:GITHUB_ENV$/u,
    'accepted run attempt export',
  );
  assert.equal(
    flagValue(commandOf(confirm, 'await-package-candidate-run.ts'), '--run-attempt'),
    '$env:PACKAGE_CANDIDATE_RUN_ATTEMPT',
  );

  const packageDownload = build.steps[download] as WorkflowStep;
  assert.equal(
    packageDownload.with.name,
    'capture-package-candidate-${{ inputs.version }}-${{ inputs.package_candidate_run_id }}',
  );
  assert.equal(packageDownload.with['run-id'], '${{ inputs.package_candidate_run_id }}');
  assert.equal(packageDownload.with.path, '${{ runner.temp }}/package-candidate');

  const verifyCommand = commandOf(verify, 'verify-package-candidate.ts');
  assert.equal(flagValue(verifyCommand, '--version'), '${{ inputs.version }}');
  assert.equal(flagValue(verifyCommand, '--producer-run-id'), '${{ inputs.package_candidate_run_id }}');
  assert.equal(flagValue(verifyCommand, '--source-commit'), '${{ inputs.commit_sha }}');
  assert.equal(flagValue(verifyCommand, '--candidate-id'), '$candidateId');
  assert.equal(flagValue(verifyCommand, '--candidate-manifest-sha256'), '$manifestSha256');
  assert.equal(flagValue(verifyCommand, '--contract-set-sha256'), '${{ inputs.contract_set_sha256 }}');
  assert.ok(verifyCommand.tokens.includes('--require-evidence'));
  assertCommand(
    build.steps[verify] as WorkflowStep,
    /^"PACKAGE_CANDIDATE_ID=\$candidateId" >> \$env:GITHUB_ENV$/u,
    'verified package candidate id export',
  );
  assertCommand(
    build.steps[verify] as WorkflowStep,
    /^"PACKAGE_CANDIDATE_MANIFEST_SHA256=\$manifestSha256" >> \$env:GITHUB_ENV$/u,
    'verified package manifest digest export',
  );

  const runtimeVerification = commandOf(assemble, 'verify-runtime-candidate.ts');
  assert.equal(flagValue(runtimeVerification, '--package-candidate-id'), '$env:PACKAGE_CANDIDATE_ID');
});

test('PyPI uploads run only inline in the top-level workflows registered as Trusted Publishers', async () => {
  const registeredPublishers = ['package-promote.yml', 'release-promote.yml'];
  const names = (await readdir(workflows)).filter((name) => name.endsWith('.yml'));
  const uploaders: string[] = [];
  for (const filename of names) {
    const workflow = await load(filename);
    const publishes = workflow.jobs.filter((job) =>
      job.steps.some((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX)),
    );
    if (publishes.length === 0) continue;
    uploaders.push(filename);
    for (const job of publishes) {
      assert.equal(job.uses, undefined, `${filename} ${job.id} must publish inline`);
      const publishSteps = job.steps.filter((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX));
      assert.equal(publishSteps.length, 1, filename);
      assert.equal(publishSteps[0]?.uses, PYPI_PUBLISH, filename);
    }
  }
  assert.deepEqual(uploaders.sort(), [...registeredPublishers].sort());
  assert.equal(uploaders.every((filename) => !filename.startsWith('_')), true);

  const verification = await load('_verify-pypi-publication.yml');
  assert.equal(idTokenPermission(verification.permissions), undefined);
  for (const job of verification.jobs) assert.notEqual(idTokenPermission(job.permissions), 'write');
  assert.equal(
    verification.jobs.some((job) => job.steps.some((step) => step.uses?.startsWith(PYPI_ACTION_PREFIX))),
    false,
  );
  const records = invocations(verification, RECORD_TOOL);
  assert.equal(records.length, 2);
  assert.equal(flagValue(records[0] ?? { text: '', tokens: [] }, '--mode'), 'preflight');
  assert.equal(flagValue(records[1] ?? { text: '', tokens: [] }, '--mode'), 'record');

  const runtimePypi = requireJob(await load('runtime-promote.yml'), 'verify-pypi-publication');
  assert.equal(runtimePypi.uses, './.github/workflows/_verify-pypi-publication.yml');
  assert.notEqual(idTokenPermission(runtimePypi.permissions), 'write');
  assert.equal(runtimePypi.steps.length, 0);
});

test('all PyPI uploaders preflight before Trusted Publishing and consume the binding after upload on Node24', async () => {
  const packageJob = requireJob(await load('package-promote.yml'), 'publish-pypi');
  const releaseJob = requireJob(await load('release-promote.yml'), 'publish-pypi');
  assert.deepEqual(pypiTrustedPublishViolations(packageJob, packagePypiIdentity), []);
  assert.deepEqual(pypiTrustedPublishViolations(releaseJob, releasePypiIdentity), []);

  const wrongOrder = cloneJob(packageJob);
  const preflight = wrongOrder.steps.findIndex((step) => stepMode(step) === 'preflight');
  const record = wrongOrder.steps.findIndex((step) => stepMode(step) === 'record');
  assert.ok(preflight >= 0 && record > preflight);
  swapSteps(wrongOrder, preflight, record);
  assert.ok(
    pypiTrustedPublishViolations(wrongOrder, packagePypiIdentity).some((violation) => violation.startsWith('order:')),
  );

  const reversedCopy = cloneJob(packageJob);
  const copyStep = reversedCopy.steps[reversedCopy.steps.findIndex(isStageCopy)];
  assert.ok(copyStep?.run);
  replaceRun(
    copyStep,
    copyStep.run.replace(
      'cp -R "$RUNNER_TEMP/pypi-python" "$RUNNER_TEMP/pypi-upload"',
      'cp -R "$RUNNER_TEMP/pypi-upload" "$RUNNER_TEMP/pypi-python"',
    ),
  );
  assert.equal(isStageCopy(copyStep), false);
  assert.ok(
    pypiTrustedPublishViolations(reversedCopy, packagePypiIdentity).some((violation) =>
      violation.startsWith('order:'),
    ),
  );

  const missingBinding = cloneJob(packageJob);
  for (const step of missingBinding.steps) {
    if (step.run?.includes('--binding')) {
      replaceRun(step, step.run.replaceAll('--binding "$RUNNER_TEMP/pypi-preflight.json"', ''));
    }
  }
  assert.ok(
    pypiTrustedPublishViolations(missingBinding, packagePypiIdentity).some((violation) =>
      violation.startsWith('binding:'),
    ),
  );

  const wrongIdentity = cloneJob(releaseJob);
  replaceEnv(wrongIdentity, 'PYPI_CANDIDATE_ID', '${{ inputs.package_candidate_id }}');
  assert.ok(
    pypiTrustedPublishViolations(wrongIdentity, releasePypiIdentity).some((violation) =>
      violation.startsWith('identity:'),
    ),
  );

  const runtimePypi = requireJob(await load('runtime-promote.yml'), 'verify-pypi-publication');
  assert.equal(runtimePypi.with.candidate_kind, 'runtime');
  assert.equal(
    runtimePypi.with.candidate_manifest_sha256,
    '${{ inputs.runtime_candidate_manifest_sha256 }}',
  );
  assert.equal(runtimePypi.with.package_candidate_id, '${{ inputs.package_candidate_id }}');
  assert.equal(runtimePypi.with.release_candidate_id, '${{ inputs.runtime_candidate_id }}');
});

test('runtime promotion requires npm evidence before publishing runtime registries', async () => {
  const promote = await load('runtime-promote.yml');
  const release = await load('_publish-runtime-github-release.yml');
  excludes(promote, desktopProductTerms);
  excludes(release, desktopProductTerms);
  assert.equal(promote.env.FORCE_JAVASCRIPT_ACTIONS_TO_NODE24, 'true');
  assert.equal(release.env.FORCE_JAVASCRIPT_ACTIONS_TO_NODE24, 'true');

  const prepare = requireJob(promote, 'prepare-candidate');
  assert.deepEqual(prepare.needs, []);
  assert.equal(promote.dispatchInputs.package_promote_run_id?.required, true);
  assert.equal(promote.dispatchInputs.contract_set_sha256?.required, true);
  assert.deepEqual(promote.dispatchInputs.publication_scope?.options, ['github-release', 'registries']);
  const ledger = requireStep(prepare, 'Download and verify the published npm ledger');
  assert.equal(ledger.with.name, 'registry-ledger-npm-${{ inputs.package_candidate_id }}');
  assert.equal(ledger.with['run-id'], '${{ inputs.package_promote_run_id }}');

  const producers = requireStep(prepare, 'Verify exact producer workflow runs');
  assertCommand(
    producers,
    /workflowName!=='Release Runtime Candidate'\|\|r\.headSha!=='\$\{\{ inputs\.source_commit \}\}'/u,
    'runtime producer',
  );
  assertCommand(
    producers,
    /workflowName!=='Package Promotion'\|\|r\.event!=='workflow_dispatch'\|\|r\.headBranch!=='main'/u,
    'package promotion',
  );
  assertCommand(producers, /compare\/\$\{\{ inputs\.source_commit \}\}\.\.\.'"\$package_sha"/u, 'source compare');
  assertCommand(producers, /compare\/'"\$package_sha"'\.\.\.main'/u, 'main compare');
  assertCommand(
    producers,
    /identical:identical\|identical:ahead\|ahead:identical\|ahead:ahead\) ;;/u,
    'ancestor case',
  );

  const identity = requireStep(prepare, 'Verify cross-candidate publication identity');
  assertCommand(
    identity,
    /l\.contractSetSha256!==['"]\$\{\{ inputs\.contract_set_sha256 \}\}['"]/u,
    'ledger contract set',
  );
  assertCommand(
    identity,
    /l\.releaseCandidateId!==['"]\$\{\{ inputs\.package_candidate_id \}\}['"]/u,
    'ledger package candidate',
  );
  const promotionVerifications = commandsInvoking(stepCommands(identity), 'verify-runtime-candidate.ts');
  assert.equal(promotionVerifications.length, 1);
  assert.equal(
    flagValue(promotionVerifications[0] ?? { text: '', tokens: [] }, '--contract-set-sha256'),
    '${{ inputs.contract_set_sha256 }}',
  );
  assert.equal(invocations(promote, 'verify-runtime-candidate.ts').length, 1);

  const registriesIf = "${{ inputs.publication_scope == 'registries' }}";
  for (const id of ['verify-pypi-publication', 'publish-crates']) {
    const job = requireJob(promote, id);
    assert.equal(job.if, registriesIf, id);
    assert.deepEqual(job.needs, ['prepare-candidate'], id);
    assert.equal(job.with.contract_set_sha256, '${{ inputs.contract_set_sha256 }}', id);
  }
  const bound = promote.jobs.filter(
    (job) => job.with.contract_set_sha256 === '${{ inputs.contract_set_sha256 }}',
  );
  assert.deepEqual(
    bound.map((job) => job.id),
    ['verify-pypi-publication', 'publish-crates'],
  );

  const tag = requireJob(promote, 'tag-runtime-release');
  sameMembers(tag.needs, ['prepare-candidate', 'verify-pypi-publication', 'publish-crates']);
  assert.equal(
    tag.if,
    "${{ always() && needs.prepare-candidate.result == 'success' && (inputs.publication_scope == 'github-release' || (needs.verify-pypi-publication.result == 'success' && needs.publish-crates.result == 'success')) }}",
  );
  const publish = requireJob(promote, 'publish-runtime-release');
  sameMembers(publish.needs, ['prepare-candidate', 'tag-runtime-release']);
  assert.equal(
    publish.if,
    "${{ always() && needs.prepare-candidate.result == 'success' && needs.tag-runtime-release.result == 'success' }}",
  );
  assert.equal(publish.uses, './.github/workflows/_publish-runtime-github-release.yml');
  assert.equal(publish.with.tooling_commit, '${{ github.sha }}');

  assert.equal(release.callInputs.tooling_commit?.required, true);
  const releaseDownload = release.jobs
    .flatMap((job) => job.steps)
    .find((step) => step.with.name?.includes('promotion-input-'));
  assert.equal(releaseDownload?.with.name, 'promotion-input-${{ inputs.candidate_id }}');
  assert.equal(invocations(release, 'create-runtime-github-release.ts').length, 1);
});

test('Release Candidate consumes an exact Runtime Candidate', async () => {
  const candidate = await load('release-candidate.yml');
  const promote = await load('release-promote.yml');
  assert.equal(candidate.dispatchInputs.runtime_candidate_run_id?.required, true);
  assert.equal(
    workflowScalars(candidate.document).some((value) => value.includes('capture-runtime:build-release-artifacts')),
    false,
  );

  const build = requireJob(candidate, 'build-candidate');
  const download = requireStep(build, 'Download and verify the exact Runtime Candidate');
  assert.equal(download.uses?.startsWith('actions/download-artifact@'), true);
  assert.equal(
    download.with.name,
    'capture-runtime-candidate-${{ inputs.version }}-${{ inputs.runtime_candidate_run_id }}',
  );
  assert.equal(download.with['run-id'], '${{ inputs.runtime_candidate_run_id }}');
  assert.equal(download.with.path, '${{ runner.temp }}/runtime-candidate');

  const verifyRuntime = requireStep(build, 'Verify Runtime Candidate identity before desktop assembly');
  const runtimeChecks = commandsInvoking(stepCommands(verifyRuntime), 'verify-runtime-candidate.ts');
  assert.equal(runtimeChecks.length, 1);
  const runtimeCheck = runtimeChecks[0];
  assert.ok(runtimeCheck);
  assert.equal(flagValue(runtimeCheck, '--candidate-id'), '${{ inputs.runtime_candidate_id }}');
  assert.equal(
    flagValue(runtimeCheck, '--candidate-manifest-sha256'),
    '${{ inputs.runtime_candidate_manifest_sha256 }}',
  );
  assert.equal(flagValue(runtimeCheck, '--contract-set-sha256'), '${{ inputs.contract_set_sha256 }}');
  assert.ok(stepCommands(verifyRuntime).some((command) => command.text.includes('RUNTIME_CANDIDATE_PATH=')));

  const assemble = invocations(candidate, 'assemble-release-candidate.ts');
  assert.equal(assemble.length, 1);
  assert.equal(flagValue(assemble[0] ?? { text: '', tokens: [] }, '--runtime-candidate'), '$env:RUNTIME_CANDIDATE_PATH');
  assert.ok(
    invocations(candidate, 'verify-release-candidate.ts').some(
      (command) => flagValue(command, '--runtime-candidate-id') === '${{ inputs.runtime_candidate_id }}',
    ),
  );

  const releaseVerifications = invocations(candidate, 'verify-release-candidate.ts');
  assert.equal(releaseVerifications.length, 5);
  for (const command of releaseVerifications) {
    assert.equal(flagValue(command, '--contract-set-sha256'), '${{ inputs.contract_set_sha256 }}');
  }
  for (const job of candidate.jobs) {
    const ownsVerification = job.steps.some(
      (step) => commandsInvoking(stepCommands(step), 'verify-release-candidate.ts').length > 0,
    );
    if (!ownsVerification || job.id === 'build-candidate') continue;
    assert.ok(job.needs.includes('build-candidate'), job.id);
  }

  assert.equal(promote.dispatchInputs.runtime_candidate_manifest_sha256?.required, true);
  for (const kind of ['package', 'runtime']) {
    const bindings = invocations(promote, `verify-${kind}-candidate-binding.ts`);
    assert.equal(bindings.length, 1, kind);
    assert.equal(flagValue(bindings[0] ?? { text: '', tokens: [] }, '--release-candidate'), '$candidate_root');
  }
  const promotedRuntime = invocations(promote, 'verify-runtime-candidate.ts');
  assert.equal(promotedRuntime.length, 1);
  assert.equal(
    flagValue(promotedRuntime[0] ?? { text: '', tokens: [] }, '--contract-set-sha256'),
    '${{ inputs.contract_set_sha256 }}',
  );
});
