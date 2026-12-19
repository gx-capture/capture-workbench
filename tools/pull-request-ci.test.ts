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
  return command.tokens.includes(flag);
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

function rawSteps(jobId: string): readonly Record<string, unknown>[] {
  const jobs = (workflow.document as { jobs: Record<string, { steps?: unknown }> }).jobs;
  const steps = jobs[jobId]?.steps;
  return Array.isArray(steps) ? (steps as Record<string, unknown>[]) : [];
}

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
  for (const step of gatesJob.steps) assert.equal(step.if, undefined, step.name);
  for (const step of rawSteps('workspace-gates')) {
    if (step['continue-on-error'] === undefined) continue;
    assert.deepEqual(
      commandsIn(String(step.run ?? '')).map((command) => command.text),
      ['pnpm run text-only-tests:report'],
      String(step.name),
    );
  }
});

test('the workspace-gates job sees origin/main and the toolchains its gates use', () => {
  const gatesJob = requireJob(workflow, 'workspace-gates');
  const checkout = gatesJob.steps.find((step) => step.uses?.startsWith('actions/checkout@'));
  assert.equal(checkout?.with['fetch-depth'], '0');
  assert.ok(gatesJob.steps.some((step) => step.uses?.startsWith('astral-sh/setup-uv@')));
  assert.ok(
    commandsOf(gatesJob).some((command) => runs(command, 'rustup', 'component', 'add', 'clippy')),
  );
  const installAt = gatesJob.steps.findIndex((step) =>
    commandsIn(step.run ?? '').some((command) => runs(command, 'pnpm', 'install', '--frozen-lockfile')),
  );
  const firstGateAt = gatesJob.steps.findIndex((step) =>
    commandsIn(step.run ?? '').some((command) => gates.some((gate) => gate.matches(command))),
  );
  assert.ok(installAt >= 0 && installAt < firstGateAt);
});

test('the affected-project checks do not run the workspace gates a second time', () => {
  const commands = commandsOf(requireJob(workflow, 'checks'));
  for (const gate of gates) assert.equal(commands.some(gate.matches), false, gate.name);
});
