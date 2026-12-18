import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { parse as parseYaml } from 'yaml';

import { assertRedactedEvidence } from './hash-qa-installer.ts';
import { appRoot } from './stage-runtime.ts';

const workflowBlockScalarHeader =
  /^[|>](?:(?:[+-][1-9]?)|(?:[1-9][+-]?))?(?:\s+#.*)?$/u;

function isWorkflowBlockScalarHeader(value: string): boolean {
  return workflowBlockScalarHeader.test(value.trim());
}

function workflowRunScripts(source: string): string[] {
  const lines = source.split(/\r?\n/u);
  const scripts: string[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    const run = /^(?<indent>\s*)(?<listMarker>-\s+)?run:\s*(?<value>.*)$/u.exec(
      lines[index],
    );
    if (!run?.groups) continue;
    const indentation =
      run.groups['indent'].length + (run.groups['listMarker']?.length ?? 0);
    const value = run.groups['value'].trim();
    if (!isWorkflowBlockScalarHeader(value)) {
      scripts.push(value);
      continue;
    }
    const block: string[] = [];
    while (index + 1 < lines.length) {
      const next = lines[index + 1];
      const nextIndentation = /^\s*/u.exec(next)?.[0].length ?? 0;
      if (next.trim().length > 0 && nextIndentation <= indentation) break;
      block.push(next);
      index += 1;
    }
    scripts.push(block.join('\n'));
  }
  return scripts;
}

interface WorkflowStep {
  readonly blockRun: boolean;
  readonly condition?: string;
  readonly name: string;
  readonly script?: string;
  readonly shell?: string;
  readonly source: string;
}

function workflowNamedSteps(source: string): WorkflowStep[] {
  const lines = source.split(/\r?\n/u);
  const steps: WorkflowStep[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    const start = /^(?<indent>\s*)- name:\s*(?<name>.+)$/u.exec(lines[index]);
    if (!start?.groups) continue;
    const indentation = start.groups['indent'].length;
    const block = [lines[index]];
    while (index + 1 < lines.length) {
      const next = lines[index + 1];
      const nextIndentation = /^\s*/u.exec(next)?.[0].length ?? 0;
      if (next.trim().length > 0 && nextIndentation <= indentation) break;
      block.push(next);
      index += 1;
    }
    const stepSource = block.join('\n');
    const script = workflowRunScripts(stepSource)[0];
    const shell = /^\s*shell:\s*(?<shell>\S+)\s*$/mu.exec(stepSource)?.groups?.[
      'shell'
    ];
    const condition = /^\s*if:\s*(?<condition>.+?)\s*$/mu.exec(stepSource)
      ?.groups?.['condition'];
    const runValue = /^\s*run:\s*(?<value>.*)$/mu.exec(stepSource)?.groups?.[
      'value'
    ];
    steps.push({
      blockRun: isWorkflowBlockScalarHeader(runValue ?? ''),
      condition,
      name: start.groups['name'].trim(),
      script,
      shell,
      source: stepSource,
    });
  }
  return steps;
}

function requiredWorkflowStep(
  steps: readonly WorkflowStep[],
  name: string,
): WorkflowStep {
  const matches = steps.filter((step) => step.name === name);
  assert.equal(matches.length, 1, `Expected one workflow step named ${name}.`);
  return matches[0];
}

function invokesFullWorkspaceVerify(line: string): boolean {
  return /^(?:corepack\s+)?pnpm(?:\s+(?!verify(?=\s|$))\S+)*\s+verify(?=\s|$)/u.test(
    line.trim(),
  );
}

const repositoryRoot = join(appRoot, '..', '..');

interface ParsedWorkflowStep {
  readonly name?: string;
  readonly if?: string;
  readonly uses?: string;
  readonly run?: string;
  readonly with: Readonly<Record<string, string>>;
}

interface WorkflowJob {
  readonly id: string;
  readonly needs: readonly string[];
  readonly if?: string;
  readonly uses?: string;
  readonly steps: readonly ParsedWorkflowStep[];
}

/** A parsed workflow or composite action. YAML comments are discarded. */
interface WorkflowFile {
  readonly name?: string;
  readonly jobs: readonly WorkflowJob[];
  readonly document: unknown;
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  return value as Record<string, unknown>;
}

function asText(value: unknown): string | undefined {
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return undefined;
}

function textMap(value: unknown): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [key, entry] of Object.entries(asRecord(value) ?? {})) {
    const text = asText(entry);
    if (text !== undefined) result[key] = text;
  }
  return result;
}

function parsedSteps(value: unknown): ParsedWorkflowStep[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) => {
    const step = asRecord(entry) ?? {};
    return {
      name: asText(step['name']),
      if: asText(step['if']),
      uses: asText(step['uses']),
      run: typeof step['run'] === 'string' ? step['run'] : undefined,
      with: textMap(step['with']),
    };
  });
}

function parseWorkflowText(source: string): WorkflowFile {
  const document: unknown = parseYaml(source);
  const root = asRecord(document);
  if (!root) throw new Error('workflow document must be a mapping');
  const jobs = Object.entries(asRecord(root['jobs']) ?? {}).map(([id, entry]) => {
    const job = asRecord(entry) ?? {};
    const needs = job['needs'];
    return {
      id,
      needs: typeof needs === 'string' ? [needs] : Array.isArray(needs) ? needs.map(String) : [],
      if: asText(job['if']),
      uses: asText(job['uses']),
      steps: parsedSteps(job['steps']),
    };
  });
  return { name: asText(root['name']), jobs, document };
}

async function readWorkflow(relativePath: string): Promise<WorkflowFile> {
  return parseWorkflowText(await readFile(join(repositoryRoot, relativePath), 'utf8'));
}

function requireJob(workflow: WorkflowFile, id: string): WorkflowJob {
  const job = workflow.jobs.find((candidate) => candidate.id === id);
  if (!job) throw new Error(`workflow is missing job ${id}`);
  return job;
}

/** Every key and scalar of a parsed document. */
function workflowScalars(value: unknown): string[] {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return [String(value)];
  }
  if (Array.isArray(value)) return value.flatMap(workflowScalars);
  return Object.entries(asRecord(value) ?? {}).flatMap(([key, entry]) => [
    key,
    ...workflowScalars(entry),
  ]);
}

function dispatchInputNames(workflow: WorkflowFile): string[] {
  const dispatch = asRecord(workflowTriggers(workflow)['workflow_dispatch']);
  return Object.keys(asRecord(dispatch?.['inputs']) ?? {});
}

function workflowTriggers(workflow: WorkflowFile): Record<string, unknown> {
  const trigger = asRecord(workflow.document)?.['on'];
  if (typeof trigger === 'string') return { [trigger]: null };
  return asRecord(trigger) ?? {};
}

function stepsOf(jobs: readonly WorkflowJob[]): readonly ParsedWorkflowStep[] {
  return jobs.flatMap((job) => job.steps);
}

function findStep(workflow: WorkflowFile, name: string): ParsedWorkflowStep {
  const matches = stepsOf(workflow.jobs).filter((step) => step.name === name);
  assert.equal(matches.length, 1, name);
  return matches[0];
}

function anyRun(jobs: readonly WorkflowJob[], pattern: RegExp): boolean {
  return stepsOf(jobs).some((step) => pattern.test(step.run ?? ''));
}

function anyWith(jobs: readonly WorkflowJob[], key: string, expected: string): boolean {
  return stepsOf(jobs).some((step) => step.with[key] === expected);
}

/** The job and every job declared after it. */
function jobsFrom(workflow: WorkflowFile, id: string): readonly WorkflowJob[] {
  const index = workflow.jobs.findIndex((job) => job.id === id);
  if (index < 0) throw new Error(`workflow is missing job ${id}`);
  return workflow.jobs.slice(index);
}

function stepOffset(
  jobs: readonly WorkflowJob[],
  predicate: (step: ParsedWorkflowStep) => boolean,
): number {
  return stepsOf(jobs).findIndex(predicate);
}

function containsText(workflow: WorkflowFile, pattern: RegExp): boolean {
  return workflowScalars(workflow.document).some((text) => pattern.test(text));
}

function assertAbsent(workflow: WorkflowFile, pattern: RegExp, label: string): void {
  assert.deepEqual(
    workflowScalars(workflow.document).filter((text) => pattern.test(text)),
    [],
    label,
  );
}

function usesRefs(workflow: WorkflowFile): readonly string[] {
  return workflow.jobs
    .flatMap((job) => [job.uses, ...job.steps.map((step) => step.uses)])
    .filter((reference): reference is string => reference !== undefined);
}

function assertShaPinned(workflow: WorkflowFile): void {
  const pins = usesRefs(workflow)
    .filter((reference) => reference.includes('@'))
    .map((reference) => reference.slice(reference.lastIndexOf('@') + 1));
  assert.ok(pins.length > 0);
  for (const pin of pins) assert.match(pin, /^[0-9a-f]{40}$/u);
}

function assertOrder(keys: readonly string[], names: readonly string[], label: string): void {
  let previous = -1;
  for (const name of names) {
    const index = keys.indexOf(name);
    assert.ok(index > previous, `${label} ${name}`);
    previous = index;
  }
}

function transitiveNeeds(workflow: WorkflowFile, id: string): ReadonlySet<string> {
  const found = new Set<string>();
  const pending = [...requireJob(workflow, id).needs];
  while (pending.length > 0) {
    const next = pending.pop() as string;
    if (found.has(next)) continue;
    found.add(next);
    pending.push(...requireJob(workflow, next).needs);
  }
  return found;
}

/** `run` scripts of a composite action's `runs.steps`. */
function actionRunScripts(action: WorkflowFile): string {
  const steps = asRecord(asRecord(action.document)?.['runs'])?.['steps'];
  if (!Array.isArray(steps)) return '';
  return steps
    .map((step) => asRecord(step)?.['run'])
    .filter((run): run is string => typeof run === 'string')
    .join('\n');
}

test('workflow run extraction covers compact steps and every valid block scalar header', () => {
  const expression = '${{ github.ref_name }}';
  assert.deepEqual(
    workflowRunScripts(
      ['steps:', `  - run: echo "${expression}"`, '  - name: next'].join('\n'),
    ),
    [`echo "${expression}"`],
  );

  for (const blockIndicator of [
    '|',
    '|-',
    '|+',
    '|2',
    '|-2',
    '|2-',
    '|+2',
    '|2+',
    '| # literal comment',
    '>',
    '>-',
    '>+',
    '>2',
    '>-2',
    '>2-',
    '>+2',
    '>2+',
    '> # folded comment',
  ]) {
    const workflow = [
      'steps:',
      '  - name: scalar step',
      '    shell: pwsh',
      `    run: ${blockIndicator}`,
      `      echo "${expression}"`,
      '      node tools/check.mjs',
      '    env:',
      `      SAFE_CONTEXT: ${expression}`,
      '  - name: next',
      '    run: echo next-step',
    ].join('\n');
    assert.deepEqual(
      workflowRunScripts(workflow),
      [
        `      echo "${expression}"\n      node tools/check.mjs`,
        'echo next-step',
      ],
      blockIndicator,
    );
    const scalarStep = requiredWorkflowStep(
      workflowNamedSteps(workflow),
      'scalar step',
    );
    assert.equal(scalarStep.blockRun, true, blockIndicator);
    assert.equal(
      scalarStep.script,
      `      echo "${expression}"\n      node tools/check.mjs`,
      blockIndicator,
    );
  }
});

test('release command detection rejects full verify variants but permits the version script', () => {
  for (const command of [
    'pnpm verify',
    'pnpm verify --filter capture-runtime',
    'pnpm --silent verify -- --changed',
    'pnpm run verify --reporter append-only',
    'corepack pnpm verify',
    'corepack pnpm --silent run verify --filter capture-workbench-ui',
  ]) {
    assert.equal(invokesFullWorkspaceVerify(command), true, command);
  }
  assert.equal(
    invokesFullWorkspaceVerify(
      'pnpm verify:release-version -- "$env:RELEASE_TAG"',
    ),
    false,
  );
});

test('Nx separates root verification build from release and deterministic NSIS lanes', async () => {
  const project = JSON.parse(
    // text-contract: Nx target commands and dependsOn are parsed JSON fields
    await readFile(join(appRoot, 'project.json'), 'utf8'),
  );
  assert.match(project.targets.build.options.command, /--no-bundle/u);
  assert.doesNotMatch(project.targets.build.options.command, /deterministic/u);
  assert.deepEqual(project.targets['build-nsis-deterministic'].dependsOn, [
    'stage-deterministic-runtime',
  ]);
  assert.deepEqual(project.targets['dev-deterministic'].dependsOn, [
    'stage-deterministic-runtime',
  ]);
  assert.deepEqual(project.targets['dev-product'].dependsOn, [
    'stage-product-runtime',
  ]);
  assert.equal(project.targets.dev, undefined);
  assert.match(
    project.targets['build-nsis'].options.commands[0],
    /assert-staged-runtime\.ts --release/u,
  );
  assert.equal(project.targets['build-nsis-release'], undefined);
  assert.ok(
    project.targets['stage-deterministic-runtime'].outputs.some((output) =>
      output.endsWith('capture-document-v2.schema.json'),
    ),
  );
  assert.deepEqual(project.targets['hash-qa-installer'].dependsOn, [
    'build-nsis-deterministic',
  ]);
  assert.deepEqual(project.targets['smoke-real-ollama'].dependsOn, [
    'stage-product-runtime',
  ]);
  const directmlSmoke = project.targets['smoke-real-desktop-ocr-directml'];
  assert.match(
    directmlSmoke.options.commands.at(-1),
    /--expected-ocr-device directml$/u,
  );
});

test('desktop CI binds its staged contract resources to generated contracts', async () => {
  const project = JSON.parse(
    // text-contract: Nx contract-consistency command is a parsed JSON field
    await readFile(join(appRoot, 'project.json'), 'utf8'),
  );
  assert.match(
    project.targets['contract-consistency'].options.command,
    /check-desktop-contract-consistency\.ts/u,
  );
  const ci = await readWorkflow('.github/workflows/ci.yml');
  assert.equal(Object.hasOwn(workflowTriggers(ci), 'workflow_dispatch'), true);
  assert.equal(anyRun(ci.jobs, /capture-workbench-desktop:contract-consistency/u), true);
  assert.equal(requireJob(ci, 'checks').if, "github.event_name == 'pull_request'");
  assert.equal(requireJob(ci, 'packages').if, "github.event_name == 'push'");
  assert.equal(requireJob(ci, 'runtime').if, "github.event_name == 'push'");
  const installer = requireJob(ci, 'installer');
  assert.equal(
    installer.if,
    "github.event_name == 'push' || github.event_name == 'workflow_dispatch'",
  );
  const buildAt = installer.steps.findIndex((step) =>
    (step.run ?? '').includes('capture-workbench-desktop:build-nsis'),
  );
  const webviewAt = installer.steps.findIndex(
    (step) => step.uses === './.github/actions/ensure-webview2',
  );
  const smokeAt = installer.steps.findIndex((step) =>
    (step.run ?? '').includes(
      'node apps/capture-workbench-desktop/scripts/installed-nsis-smoke.ts --release',
    ),
  );
  assert.ok(buildAt >= 0 && buildAt < webviewAt && webviewAt < smokeAt);
  assert.equal(requireJob(ci, 'desktop').if, "github.event_name == 'push'");
});

test('ordinary CI keeps real OCR local while release promotion stays deterministic', async () => {
  const ci = await readWorkflow('.github/workflows/ci.yml');
  const candidate = await readWorkflow('.github/workflows/release-candidate.yml');
  const promotion = await readWorkflow('.github/workflows/release-promote.yml');
  const stable = await readWorkflow('.github/workflows/_publish-stable-pointer.yml');
  for (const name of [
    'Verify real acceptance inputs',
    'Run real acceptance visual gate',
    'Upload real acceptance artifacts',
  ]) {
    assert.equal(
      ci.jobs.some((job) => job.steps.some((step) => step.name === name)),
      false,
      `Ordinary CI must not run ${name}.`,
    );
  }
  assertAbsent(
    ci,
    /capture-workbench-desktop:diagnostic-desktop-ocr|E2E_ACCEPTANCE_RUN_ID|CAPTURE_REAL_DESKTOP_OCR_(?:INPUT|EXPECTATIONS)|output\/playwright\/capture-workbench/u,
    'ordinary CI',
  );
  const referenceFlow = findStep(ci, 'Verify reference flow');
  assert.equal(/capture-workbench-e2e:e2e/u.test(referenceFlow.run ?? ''), true);
  const referenceArtifacts = findStep(ci, 'Upload reference flow Playwright artifacts');
  assert.equal(referenceArtifacts.if, 'always()');
  assert.equal(
    referenceArtifacts.with['path'],
    'dist/.playwright/apps/capture-workbench-e2e/**',
  );
  assert.equal(referenceArtifacts.with['if-no-files-found'], 'error');

  const project = JSON.parse(
    // text-contract: Nx diagnostic-desktop-ocr and test-scripts targets are parsed JSON
    await readFile(join(appRoot, 'project.json'), 'utf8'),
  ) as {
    readonly targets: Record<
      string,
      {
        readonly cache?: boolean;
        readonly dependsOn?: readonly string[];
        readonly options?: {
          readonly command?: string;
          readonly commands?: readonly string[];
        };
      }
    >;
  };
  const acceptance = project.targets['diagnostic-desktop-ocr'];
  assert.ok(acceptance);
  assert.equal(acceptance.cache, false);
  assert.deepEqual(acceptance.dependsOn, ['typecheck-scripts']);
  assert.ok(
    acceptance.options?.commands?.some((command) =>
      /diagnostic-desktop-ocr\.ts$/u.test(command),
    ),
  );
  const packageQaCommand = project.targets['test-scripts']?.options?.command;
  assert.equal(typeof packageQaCommand, 'string');
  // The three-project acceptance suite runs once, in the tools project's tests.
  assert.doesNotMatch(
    packageQaCommand ?? '',
    /tools\/three-project-acceptance\.test\.ts/u,
  );
  const toolsProject = JSON.parse(
    // text-contract: tools test target command is parsed JSON
    await readFile(join(repositoryRoot, 'tools', 'project.json'), 'utf8'),
  ) as { targets: Record<string, { options?: { command?: string } }> };
  assert.match(
    toolsProject.targets['test']?.options?.command ?? '',
    /tools\/three-project-acceptance\.test\.ts/u,
  );
  assert.match(
    packageQaCommand ?? '',
    /apps\/capture-workbench-desktop\/scripts\/\*\.test\.ts/u,
  );

  const realOcr = /diagnostic-desktop-ocr|smoke-real-desktop-ocr-directml/u;
  for (const workflow of [candidate, promotion, stable]) {
    assertAbsent(workflow, realOcr, workflow.name ?? 'workflow');
  }
  assert.equal(containsText(candidate, /verify-main-ci\.ts/u), true);
});

test('production CSP is strict while allowing only dynamic loopback API ports', async () => {
  const config = JSON.parse(
    // text-contract: Tauri CSP directives and bundle fields are parsed JSON
    await readFile(join(appRoot, 'src-tauri', 'tauri.conf.json'), 'utf8'),
  );
  const csp = config.app.security.csp;
  assert.match(csp, /default-src 'self'/u);
  assert.match(csp, /frame-ancestors 'none'/u);
  assert.match(csp, /connect-src[^;]*http:\/\/127\.0\.0\.1:\*/u);
  assert.doesNotMatch(csp, /unsafe-eval|https:\/\/|wss:\/\//u);
  assert.doesNotMatch(csp, /(?:^|[ ;])\*(?:[ ;]|$)/u);
  assert.deepEqual(config.bundle.targets, ['nsis']);
  assert.deepEqual(config.bundle.resources, [
    'binaries/capture-runtime-x86_64-pc-windows-msvc.exe',
    'resources/capture-runtime-manifest.json',
    'resources/capture-document-v2.schema.json',
  ]);
  assert.match(
    config.build.beforeBuildCommand,
    /capture-workbench:production-bundle-check/u,
  );
});

test('QA evidence rejects authorization material', () => {
  assert.doesNotThrow(() =>
    assertRedactedEvidence({
      runtime: { sha256: '0'.repeat(64) },
      releaseGateSatisfied: false,
    }),
  );
  assert.throws(
    () => assertRedactedEvidence({ authorization: 'Bearer should-not-appear' }),
    /authorization material/u,
  );
});

test('native selection capability enforces the renderer boundary', async () => {
  const capability = JSON.parse(await readFile(join(appRoot, 'src-tauri', 'capabilities', 'default.json'), 'utf8'));
  assert.deepEqual(capability.windows, ['main']);
  // The window is granted nothing: every entry is a deny, so a default set
  // added later cannot silently restore event listening or renderer dialogs.
  const permissions: string[] = capability.permissions;
  assert.deepEqual(permissions.filter((permission) => !/:deny-[a-z-]+$/u.test(permission)), []);
  for (const denied of [
    'core:event:deny-listen', 'core:event:deny-unlisten', 'core:event:deny-emit', 'core:event:deny-emit-to',
    'dialog:deny-open', 'dialog:deny-save', 'dialog:deny-message', 'dialog:deny-ask', 'dialog:deny-confirm',
  ]) {
    assert.ok(permissions.includes(denied), `${denied} is missing from the capability.`);
  }
});

test('desktop launcher crate metadata uses a crates.io-supported category', async () => {
  // text-contract: no TOML parser dependency; package.categories line is the crates.io contract
  const cargoManifest = await readFile(
    join(
      appRoot,
      '..',
      '..',
      'packages',
      'capture-sidecar-launcher',
      'Cargo.toml',
    ),
    'utf8',
  );
  assert.match(cargoManifest, /categories = \["os"\]/u);
  assert.doesNotMatch(cargoManifest, /process-management/u);
});

test('release candidate workflow is dispatch-only, exact-commit, and immutable', async () => {
  const workflow = await readWorkflow('.github/workflows/release-candidate.yml');
  const action = await readWorkflow('.github/actions/ensure-webview2/action.yml');
  assert.equal(workflow.name?.startsWith('Release Candidate'), true);
  assertOrder(
    dispatchInputNames(workflow),
    ['version', 'commit_sha', 'release_mode'],
    'release candidate input',
  );
  assert.equal(
    anyWith(workflow.jobs, 'ref', '${{ inputs.commit_sha }}'),
    true,
  );
  assert.equal(anyRun(workflow.jobs, /verify-main-ci\.ts[\s\S]*--commit "\$head"/u), true);
  assert.equal(
    anyRun(workflow.jobs, /pnpm verify:release-version -- "v\$env:RELEASE_VERSION"/u),
    true,
  );
  assert.equal(containsText(workflow, /candidate-manifest\.json/u), true);
  assert.equal(anyWith(workflow.jobs, 'retention-days', '14'), true);
  for (const id of [
    'verify-windows-install',
    'verify-runtime-product',
    'verify-cross-framework-consumers',
    'verify-model-enabled-runtime',
  ]) {
    assert.equal(requireJob(workflow, id).needs.includes('build-candidate'), true, id);
  }
  assert.equal(
    stepsOf(workflow.jobs).filter(
      (step) => step.with['name'] === 'capture-candidate-${{ inputs.version }}-${{ github.run_id }}',
    ).length,
    5,
  );
  const windowsTail = jobsFrom(workflow, 'verify-windows-install');
  const webviewAt = stepOffset(
    windowsTail,
    (step) => step.name === 'Ensure WebView2 Evergreen Runtime',
  );
  const downloadAt = stepOffset(
    windowsTail,
    (step) => step.name === 'Download and verify the exact candidate',
  );
  assert.ok(webviewAt >= 0 && webviewAt < downloadAt);
  assert.equal(
    windowsTail.some((job) =>
      job.steps.some((step) => step.uses === './.github/actions/ensure-webview2'),
    ),
    true,
  );
  const actionRun = actionRunScripts(action);
  assert.equal(actionRun.includes('F3017226-FE2A-4295-8BDF-00C3A9A7E4C5'), true);
  assert.equal(actionRun.includes('https://go.microsoft.com/fwlink/p/?LinkId=2124703'), true);
  assert.equal(actionRun.includes('MicrosoftEdgeWebview2Setup.exe'), true);
  assert.equal(/ArgumentList '\/silent', '\/install'/u.test(actionRun), true);
  assert.equal(anyRun(windowsTail, /installed-nsis-smoke\.ts(?: --release)?\s*$/mu), true);
  assert.equal(
    anyRun(windowsTail, /tauriInstallerName = "Capture Workbench_\$env:RELEASE_VERSION/u),
    true,
  );
  assert.equal(
    anyRun(
      windowsTail,
      /Copy-Item -LiteralPath \$installer\[0\]\.FullName -Destination \(Join-Path \$nsis \$tauriInstallerName\)/u,
    ),
    true,
  );
  assert.equal(anyRun(windowsTail, /installed-nsis-smoke\.ts --measure-release-size/u), false);
  assert.equal(anyRun(workflow.jobs, /local-release-consumer-smoke\.ts --runtime-dir/u), true);
  assert.equal(anyRun(workflow.jobs, /verify-candidate-packages\.ts/u), true);
  assert.equal(
    anyRun(
      workflow.jobs,
      /pnpm exec playwright install chromium[\s\S]*node tools\/web-component-consumer-smoke\.ts/u,
    ),
    true,
  );
  assert.equal(anyRun(workflow.jobs, /web-component-consumer-smoke\.ts/u), true);
  assert.equal(anyRun(workflow.jobs, /record-candidate-verification\.ts/u), true);
  const uploadArtifact = 'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02';
  assert.equal(usesRefs(workflow).filter((reference) => reference === uploadArtifact).length, 6);
  assert.equal(
    usesRefs(workflow).some((reference) =>
      /^actions\/upload-artifact@[0-9a-f]{40}$/u.test(reference),
    ),
    true,
  );
  assertAbsent(
    workflow,
    /npm publish|cargo publish|pypa\/gh-action-pypi-publish|gh release (?:create|upload|edit|delete|publish)/u,
    'release candidate',
  );
  assertAbsent(workflow, /git tag|git push/u, 'release candidate');
});

test('consumer gate workflow dispatches exact candidates and records independent results', async () => {
  const workspaceRoot = join(appRoot, '..', '..');
  const [configSource, workflow] = await Promise.all([
    readFile(join(workspaceRoot, '.github', 'consumer-gates.json'), 'utf8'),
    readFile(
      join(workspaceRoot, '.github', 'workflows', 'consumer-gates.yml'),
      'utf8',
    ),
  ]);
  assert.deepEqual(JSON.parse(configSource), [
    {
      name: 'cert-prep',
      repository: 'WodenWang820118/cert-prep',
      workflowPath: '.github/workflows/capture-candidate-gate.yml',
      ref: 'main',
      requiredWhen: 'contract',
    },
    {
      name: 'gx-law-prep',
      repository: 'WodenWang820118/gx.law-prep',
      workflowPath: '.github/workflows/capture-contract-gate.yml',
      ref: 'main',
      requiredWhen: 'contract',
    },
  ]);
  assert.match(workflow, /workflow_dispatch:[\s\S]*candidate_run_id:/u);
  assert.match(workflow, /candidate_run_id:[\s\S]*required: true/u);
  assert.match(
    workflow,
    /actions\/download-artifact@[0-9a-f]{40}[\s\S]*run-id: \$\{\{ inputs\.candidate_run_id \}\}/u,
  );
  assert.match(workflow, /node tools\/run-consumer-gates\.ts/u);
  assert.match(workflow, /CAPTURE_CONSUMER_GATE_TOKEN/u);
  assert.match(workflow, /retention-days: 14/u);
  assert.doesNotMatch(workflow, /git tag|git push/u);
});

test('promotion is candidate-only and creates the tag after registry verification', async () => {
  const promotion = await readWorkflow('.github/workflows/release-promote.yml');
  const audit = await readWorkflow('.github/workflows/release-tag-audit.yml');
  const npmWorkflow = await readWorkflow('.github/workflows/_publish-npm.yml');
  // PyPI uploads run inline here; _verify-pypi-publication.yml only verifies.
  const pypiWorkflow = await readWorkflow('.github/workflows/package-promote.yml');
  const cratesWorkflow = await readWorkflow('.github/workflows/_publish-crates.yml');
  const releaseWorkflow = await readWorkflow('.github/workflows/_publish-github-release.yml');
  const promotionLedger = await readWorkflow('.github/workflows/_publish-promotion-ledger.yml');
  const supersedeWorkflow = await readWorkflow('.github/workflows/release-supersede.yml');
  assertOrder(
    dispatchInputNames(promotion),
    ['candidate_run_id', 'candidate_id', 'consumer_gate_run_id', 'publication_scope'],
    'promotion input',
  );
  assert.equal(anyRun(promotion.jobs, /verify-promotion-evidence\.ts/u), true);
  assert.equal(anyWith(promotion.jobs, 'run-id', '${{ inputs.candidate_run_id }}'), true);
  assert.equal(
    anyWith(promotion.jobs, 'name', 'promotion-input-${{ inputs.candidate_id }}'),
    true,
  );
  assertAbsent(promotion, /pnpm nx|cargo build|cargo publish|npm publish/u, 'promotion');
  assert.equal(anyRun(jobsFrom(promotion, 'verify-registries'), /git tag -a/u), true);
  assert.deepEqual(requireJob(promotion, 'tag-release').needs, [
    'prepare-candidate',
    'verify-registries',
  ]);
  assert.deepEqual(requireJob(promotion, 'publish-github-release').needs, [
    'prepare-candidate',
    'tag-release',
  ]);
  for (const workflow of [
    npmWorkflow,
    pypiWorkflow,
    cratesWorkflow,
    releaseWorkflow,
    promotionLedger,
    supersedeWorkflow,
  ]) {
    assertShaPinned(workflow);
  }
  assert.equal(containsText(npmWorkflow, /publish-npm-candidate\.ts/u), true);
  assert.equal(
    usesRefs(pypiWorkflow).some((reference) =>
      reference.startsWith('pypa/gh-action-pypi-publish@'),
    ),
    true,
  );
  assert.equal(containsText(cratesWorkflow, /publish-crate-candidate\.ts/u), true);
  assert.equal(containsText(releaseWorkflow, /create-github-release\.ts/u), true);
  assert.equal(containsText(releaseWorkflow, /create-release-manifest\.ts/u), true);
  assert.equal(containsText(releaseWorkflow, /capture-release-manifest-v2\.json/u), true);
  assert.equal(containsText(releaseWorkflow, /capture-contract-snapshot\.json/u), true);
  assert.equal(
    usesRefs(releaseWorkflow).some((reference) =>
      /^actions\/attest@[0-9a-f]{40}$/u.test(reference),
    ),
    true,
  );
  assert.equal(containsText(releaseWorkflow, /gh attestation verify/u), true);
  assert.equal(containsText(supersedeWorkflow, /update-release-index\.ts/u), true);
  assert.equal(containsText(supersedeWorkflow, /gh attestation verify/u), true);
  assert.equal(containsText(supersedeWorkflow, /supersededBy|supersede/u), true);
  assert.ok(transitiveNeeds(promotion, 'promotion-ledger').has('publish-github-release'));
  assert.equal(containsText(promotionLedger, /create-promotion-ledger\.ts/u), true);
  assertAbsent(
    audit,
    /workflow_dispatch|build-candidate|npm publish|cargo publish|git tag|git push/u,
    'tag audit',
  );
});

test('stable discovery points only to the immutable release manifest on the protected index branch', async () => {
  const workflow = await readWorkflow('.github/workflows/_publish-stable-pointer.yml');
  const update = requireJob(workflow, 'update');
  const checkout = update.steps.findIndex((step) =>
    (step.run ?? '').includes('refs/heads/release-index'),
  );
  const updater = update.steps.findIndex(
    (step, index) => index > checkout && (step.run ?? '').includes('update-release-index.ts'),
  );
  assert.ok(checkout >= 0 && updater > checkout);
  // The pointer accepts exactly one full release manifest, v1 or v2.
  assert.equal(anyRun([update], /capture-release-manifest-v\[12\]/u), true);
  assert.equal(anyRun([update], /refs\/heads\/release-index/u), true);
  assert.equal(containsText(workflow, /manifestSha256|MANIFEST_SHA256/u), true);
  assert.equal(anyRun([update], /gh attestation verify/u), true);
  assertAbsent(workflow, /candidate-manifest\.json/u, 'stable pointer');
  const stable = JSON.parse(
    // text-contract: release-index stable.json schema is parsed JSON
    await readFile(join(repositoryRoot, 'release-index', 'stable.json'), 'utf8'),
  );
  assert.deepEqual(stable, {
    schemaVersion: '1',
    channel: 'stable',
    releaseTag: null,
    manifestSha256: null,
    manifestAssetName: 'capture-release-manifest-v1.json',
    updatedAt: null,
  });
  const releases = JSON.parse(
    // text-contract: release-index releases.json schema is parsed JSON
    await readFile(join(repositoryRoot, 'release-index', 'releases.json'), 'utf8'),
  );
  assert.deepEqual(releases, { schemaVersion: '1', releases: {} });
});

test('release workflow is SHA-pinned and tag-audit-only', async () => {
  const workflow = await readWorkflow('.github/workflows/release-tag-audit.yml');
  const ciWorkflow = await readWorkflow('.github/workflows/ci.yml');
  assertShaPinned(workflow);
  assertShaPinned(ciWorkflow);
  const push = asRecord(workflowTriggers(workflow)['push']);
  assert.ok(push && Object.hasOwn(push, 'tags'));
  assert.equal(anyRun(workflow.jobs, /audit-release-tag\.ts/u), true);
  assertAbsent(
    workflow,
    /workflow_dispatch|build-candidate|npm publish|cargo publish|git tag|git push/u,
    'tag audit',
  );
});
