import assert from 'node:assert/strict';
import test from 'node:test';

import {
  awaitPackageCandidateRun,
  type PackageCandidateRun,
  type PackageCandidateRunClient,
} from './await-package-candidate-run.ts';

const repository = 'example/capture-workbench';
const sourceCommit = 'b'.repeat(40);
const runId = 4242;

function run(
  overrides: Partial<PackageCandidateRun> = {},
): PackageCandidateRun {
  return {
    id: runId,
    path: '.github/workflows/package-candidate.yml',
    event: 'workflow_dispatch',
    status: 'completed',
    conclusion: 'success',
    head_sha: sourceCommit,
    ...overrides,
  };
}

/** Answers each read with the next entry; an Error entry is thrown. */
function scripted(
  answers: readonly (PackageCandidateRun | Error)[],
): PackageCandidateRunClient & {
  readonly reads: () => number;
} {
  let index = 0;
  return {
    getRun(requestedRepository, requestedRunId) {
      assert.equal(requestedRepository, repository);
      assert.equal(requestedRunId, runId);
      const answer = answers[Math.min(index, answers.length - 1)];
      index += 1;
      if (answer instanceof Error) throw answer;
      return answer as PackageCandidateRun;
    },
    reads: () => index,
  };
}

function clock() {
  let current = 0;
  return {
    now: () => current,
    sleep: (ms: number) => {
      current += ms;
    },
  };
}

const options = (timeoutMs = 60_000) => ({
  repository,
  runId,
  sourceCommit,
  timeoutMs,
  intervalMs: 10_000,
  ...clock(),
});

test('waits for a running package candidate and accepts its success', () => {
  const client = scripted([
    run({ status: 'queued', conclusion: null }),
    run({ status: 'in_progress', conclusion: null }),
    run(),
  ]);
  const result = awaitPackageCandidateRun(options(), client);
  assert.deepEqual(result, {
    runId,
    sourceCommit,
    workflowPath: '.github/workflows/package-candidate.yml',
    conclusion: 'success',
  });
  assert.equal(client.reads(), 3);
});

test('a failed or cancelled package candidate fails the bind', () => {
  for (const conclusion of ['failure', 'cancelled', 'timed_out']) {
    assert.throws(
      () =>
        awaitPackageCandidateRun(
          options(),
          scripted([
            run({ status: 'in_progress', conclusion: null }),
            run({ conclusion }),
          ]),
        ),
      new RegExp(`concluded ${conclusion}`, 'u'),
    );
  }
});

test('rejects a run of another workflow, event or source commit before it completes', () => {
  for (const overrides of [
    { path: '.github/workflows/runtime-candidate.yml' },
    { event: 'push' },
    { head_sha: 'c'.repeat(40) },
    { id: runId + 1 },
  ]) {
    const client = scripted([
      run({ status: 'in_progress', conclusion: null, ...overrides }),
    ]);
    assert.throws(
      () => awaitPackageCandidateRun(options(), client),
      /not a dispatched Release Package Candidate run/u,
    );
    assert.equal(client.reads(), 1);
  }
});

test('stops waiting at the deadline', () => {
  const client = scripted([run({ status: 'in_progress', conclusion: null })]);
  assert.throws(
    () => awaitPackageCandidateRun(options(30_000), client),
    /did not complete in time/u,
  );
  assert.equal(client.reads(), 4);
});

test('tolerates a transient read failure but not repeated ones', () => {
  const transient = scripted([new Error('HTTP 502'), run()]);
  assert.equal(
    awaitPackageCandidateRun(options(), transient).conclusion,
    'success',
  );
  assert.throws(
    () =>
      awaitPackageCandidateRun(
        options(),
        scripted([
          new Error('HTTP 502'),
          new Error('HTTP 502'),
          new Error('HTTP 404'),
        ]),
      ),
    /HTTP 404/u,
  );
});

test('rejects malformed arguments before reading the run', () => {
  const client = scripted([run()]);
  assert.throws(
    () =>
      awaitPackageCandidateRun({ ...options(), sourceCommit: 'main' }, client),
    /full lowercase Git SHA/u,
  );
  assert.throws(
    () => awaitPackageCandidateRun({ ...options(), runId: 0 }, client),
    /positive integer/u,
  );
  assert.throws(
    () =>
      awaitPackageCandidateRun({ ...options(), timeoutMs: Number.NaN }, client),
    /positive numbers/u,
  );
  assert.equal(client.reads(), 0);
});
