import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { parse } from 'yaml';

import { commandsIn, parseWorkflow, type WorkflowStep } from './workflow-structure.ts';

const root = join(import.meta.dirname, '..');
const nodeVersion = readFileSync(join(root, '.node-version'), 'utf8').trim();
const workflowDirectory = join(root, '.github', 'workflows');
const actionDirectory = join(root, '.github', 'actions');

const workflowJobs = readdirSync(workflowDirectory)
  .filter((file) => /\.ya?ml$/u.test(file))
  .flatMap((file) =>
    parseWorkflow(readFileSync(join(workflowDirectory, file), 'utf8')).jobs.map((job) => ({ file, job })),
  );

function isNodeSetup(step: WorkflowStep): boolean {
  return step.uses?.startsWith('actions/setup-node@') === true;
}

/** A command that runs Node.js, also inside a substitution such as `"$(node ...)"` or `(node ...)`. */
function runsNode(step: WorkflowStep): boolean {
  return commandsIn(step.run ?? '').some((command) =>
    command.tokens.some((token) => /(?:^|\()(?:node|npm|npx|pnpm)(?=\s|$)/u.test(token)),
  );
}

for (const run of ['node a.ts', 'a=$(node a.ts)', 'a="$(node a.ts)"', '$a = (node a.ts)', 'x && pnpm install']) {
  test(`the workflow check sees Node.js in: ${run}`, () => {
    assert.ok(runsNode({ run, with: {} } as WorkflowStep));
  });
}

test('.node-version names one exact version and package.json requires at least it', () => {
  assert.match(nodeVersion, /^\d+\.\d+\.\d+$/u);
  const manifest = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as {
    engines: { node: string };
  };
  assert.equal(manifest.engines.node, `>=${nodeVersion}`);
});

test('every Node.js setup of a workflow follows .node-version', () => {
  let setups = 0;
  for (const { file, job } of workflowJobs) {
    for (const [index, step] of job.steps.entries()) {
      if (!isNodeSetup(step)) continue;
      setups += 1;
      // The file exists only in a job that checked the repository out before.
      const checkedOut = job.steps
        .slice(0, index)
        .some((earlier) => earlier.uses?.startsWith('actions/checkout@'));
      assert.deepEqual(
        [step.with['node-version-file'], step.with['node-version']],
        checkedOut ? ['.node-version', undefined] : [undefined, nodeVersion],
        `${file}: ${job.id}`,
      );
    }
  }
  assert.ok(setups > 0);
});

test('a workflow job sets Node.js up before its first command that needs it', () => {
  let jobs = 0;
  for (const { file, job } of workflowJobs) {
    const firstUse = job.steps.findIndex(runsNode);
    if (firstUse < 0) continue;
    jobs += 1;
    const setup = job.steps.findIndex(isNodeSetup);
    assert.ok(setup >= 0 && setup < firstUse, `${file}: ${job.id}`);
  }
  assert.ok(jobs > 0);
});

// A shared action also runs in other repositories, whose own .node-version
// `node-version-file` would read, so it names the version itself.
test('every Node.js setup of a shared action names the version of .node-version', () => {
  let setups = 0;
  for (const action of readdirSync(actionDirectory)) {
    const document = parse(readFileSync(join(actionDirectory, action, 'action.yml'), 'utf8')) as {
      runs: { steps?: { uses?: string; with?: Record<string, unknown> }[] };
    };
    for (const step of document.runs.steps ?? []) {
      if (!step.uses?.startsWith('actions/setup-node@')) continue;
      setups += 1;
      assert.deepEqual(step.with, { 'node-version': nodeVersion }, action);
    }
  }
  assert.ok(setups > 0);
});
