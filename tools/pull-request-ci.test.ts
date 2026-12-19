import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';

import {
  commandsIn,
  flagValue,
  parseWorkflow,
  requireJob,
  type ShellCommand,
  type WorkflowJob,
} from './workflow-structure.ts';

const root = join(import.meta.dirname, '..');
function readCiWorkflow() {
  return parseWorkflow(readFileSync(join(root, '.github/workflows/ci.yml'), 'utf8'));
}

const workflow = readCiWorkflow();
const pullRequestOnly = "github.event_name == 'pull_request'";

/** A whole-workspace gate and how to recognize its command. */
interface Gate {
  readonly name: string;
  readonly matches: (command: ShellCommand) => boolean;
}

function runs(command: ShellCommand, ...prefix: string[]): boolean {
  return prefix.every((token, index) => command.tokens[index] === token);
}

function hasFlag(command: ShellCommand, flag: string): boolean {
  return command.tokens.some((token) => token === flag || token.startsWith(`${flag}=`));
}

const gates: readonly Gate[] = [
  {
    name: 'contracts',
    matches: (command) => runs(command, 'pnpm', 'nx', 'run', 'capture-runtime:check-contracts'),
  },
  {
    name: 'async boundary',
    matches: (command) => runs(command, 'pnpm', 'nx', 'run', 'capture-workbench-ui:async-boundary-check'),
  },
  {
    name: 'dead code',
    matches: (command) => runs(command, 'node', 'tools/dead-code-gate.ts') && hasFlag(command, '--ci'),
  },
  {
    name: 'code size and complexity',
    matches: (command) =>
      runs(command, 'node', 'tools/code-complexity-gate.ts') &&
      hasFlag(command, '--ci') &&
      // A run that leaves out a tool (ESLint, Ruff or Clippy) is not the gate.
      !hasFlag(command, '--without') &&
      flagValue(command, '--clippy-when-changed-since') === 'origin/main',
  },
  {
    name: 'pinned values',
    matches: (command) => runs(command, 'pnpm', 'run', 'pinned-values:check', '--', '--ci'),
  },
  {
    name: 'architecture diagrams',
    matches: (command) => runs(command, 'pnpm', 'run', 'architecture:check'),
  },
  {
    name: 'architecture exceptions',
    matches: (command) =>
      runs(command, 'node', 'tools/architecture-exceptions-gate.ts') && hasFlag(command, '--ci'),
  },
  {
    name: 'retired names',
    matches: (command) => runs(command, 'node', 'tools/retired-names-gate.ts') && hasFlag(command, '--ci'),
  },
];

function commandsOf(job: WorkflowJob): readonly ShellCommand[] {
  return job.steps.flatMap((step) => commandsIn(step.run ?? ''));
}

function rawJob(jobId: string): Record<string, unknown> {
  const jobs = (workflow.document as { jobs: Record<string, Record<string, unknown>> }).jobs;
  return jobs[jobId] ?? {};
}

function rawSteps(jobId: string): readonly Record<string, unknown>[] {
  const steps = rawJob(jobId).steps;
  return Array.isArray(steps) ? (steps as Record<string, unknown>[]) : [];
}

/** PowerShell variable assignments are settings, not commands. */
function isAssignment(command: ShellCommand): boolean {
  return command.tokens[0]?.startsWith('$') === true && command.tokens[1] === '=';
}

const textOnlyReport = 'pnpm run text-only-tests:report';

test('pull requests run the workspace gates in their own job beside the affected-project checks', () => {
  const checks = requireJob(workflow, 'checks');
  const gatesJob = requireJob(workflow, 'workspace-gates');
  assert.equal(checks.if, pullRequestOnly);
  assert.equal(gatesJob.if, pullRequestOnly);
  // No `needs`: a failure or skip of one job never skips the other.
  assert.deepEqual(gatesJob.needs, []);
  assert.deepEqual(checks.needs, []);
  assert.equal(
    workflow.jobs.some((job) => job.needs.includes('workspace-gates') || job.needs.includes('checks')),
    false,
  );
});

test('the workspace-gates job runs every gate with its CI flags, unconditionally', () => {
  const gatesJob = requireJob(workflow, 'workspace-gates');
  const commands = commandsOf(gatesJob);
  for (const gate of gates) {
    assert.equal(commands.filter(gate.matches).length, 1, gate.name);
  }
  // Only the advisory text-only report may continue on error; no gate step is conditional.
  assert.equal(rawJob('workspace-gates')['continue-on-error'], undefined);
  for (const step of gatesJob.steps) assert.equal(step.if, undefined, step.name);
  assert.equal(commands.filter((command) => command.text === textOnlyReport).length, 1);
  for (const step of rawSteps('workspace-gates')) {
    if (step['continue-on-error'] === undefined) continue;
    assert.deepEqual(
      commandsIn(String(step.run ?? '')).map((command) => command.text),
      [textOnlyReport],
      String(step.name),
    );
  }
});

test('a workspace-gates step with several gates stops on the first failing one', () => {
  const gatesJob = requireJob(workflow, 'workspace-gates');
  for (const step of gatesJob.steps) {
    const commands = commandsIn(step.run ?? '');
    const gateCommands = commands.filter((command) => gates.some((gate) => gate.matches(command)));
    if (gateCommands.length < 2) continue;
    assert.equal(step.shell, 'pwsh', step.name);
    assert.ok(
      commands.some((command) => command.text === '$PSNativeCommandUseErrorActionPreference = $true'),
      step.name,
    );
    assert.equal(commands.filter((command) => !isAssignment(command)).length, gateCommands.length, step.name);
  }
});

test('the workspace-gates job sees origin/main and the toolchains its gates use', () => {
  const gatesJob = requireJob(workflow, 'workspace-gates');
  const checkout = gatesJob.steps.find((step) => step.uses?.startsWith('actions/checkout@'));
  assert.equal(checkout?.with['fetch-depth'], '0');
  const firstGateAt = gatesJob.steps.findIndex((step) =>
    commandsIn(step.run ?? '').some((command) => gates.some((gate) => gate.matches(command))),
  );
  assert.ok(firstGateAt >= 0);
  const usesAt = (action: string): number =>
    gatesJob.steps.findIndex((step) => step.uses?.startsWith(`${action}@`));
  const runsAt = (...prefix: string[]): number =>
    gatesJob.steps.findIndex((step) => commandsIn(step.run ?? '').some((command) => runs(command, ...prefix)));
  const setup: Record<string, number> = {
    checkout: usesAt('actions/checkout'),
    pnpm: usesAt('pnpm/action-setup'),
    node: usesAt('actions/setup-node'),
    uv: usesAt('astral-sh/setup-uv'),
    'MSVC target': runsAt('rustup', 'target', 'add', 'x86_64-pc-windows-msvc'),
    clippy: runsAt('rustup', 'component', 'add', 'clippy'),
    install: runsAt('pnpm', 'install', '--frozen-lockfile'),
  };
  for (const [name, at] of Object.entries(setup)) assert.ok(at >= 0 && at < firstGateAt, name);
});

test('the affected-project checks do not run the workspace gates a second time', () => {
  const commands = commandsOf(requireJob(workflow, 'checks'));
  for (const gate of gates) assert.equal(commands.some(gate.matches), false, gate.name);
});
