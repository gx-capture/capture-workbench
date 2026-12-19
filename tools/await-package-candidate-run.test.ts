import assert from 'node:assert/strict';
import test from 'node:test';

import {
  awaitPackageCandidateRun,
  checkPackageCandidateRun,
  confirmPackageCandidateRun,
  parseCommandLine,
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
    run_attempt: 1,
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
    runAttempt: 1,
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

test('reports the attempt it accepted', () => {
  const result = awaitPackageCandidateRun(
    options(),
    scripted([run({ run_attempt: 2 })]),
  );
  assert.equal(result.runAttempt, 2);
  assert.throws(
    () =>
      awaitPackageCandidateRun(
        options(),
        scripted([run({ run_attempt: undefined })]),
      ),
    /no valid run attempt/u,
  );
});

test('the check before the build passes a running or successful run and stops a failed one', () => {
  const target = { repository, runId, sourceCommit };
  for (const status of ['queued', 'in_progress']) {
    const client = scripted([run({ status, conclusion: null })]);
    assert.deepEqual(checkPackageCandidateRun(target, client), {
      runId,
      status,
    });
    assert.equal(client.reads(), 1);
  }
  assert.equal(
    checkPackageCandidateRun(target, scripted([run()])).status,
    'completed',
  );
  assert.throws(
    () =>
      checkPackageCandidateRun(
        target,
        scripted([run({ conclusion: 'failure' })]),
      ),
    /concluded failure/u,
  );
  assert.throws(
    () =>
      checkPackageCandidateRun(
        target,
        scripted([
          run({
            status: 'in_progress',
            conclusion: null,
            head_sha: 'c'.repeat(40),
          }),
        ]),
      ),
    /not a dispatched Release Package Candidate run/u,
  );
});

test('the confirmation after the download refuses a re-run or a changed conclusion', () => {
  const target = { repository, runId, sourceCommit, runAttempt: 1 };
  assert.equal(
    confirmPackageCandidateRun(target, scripted([run()])).runAttempt,
    1,
  );
  for (const changed of [
    run({ run_attempt: 2 }),
    run({ run_attempt: 2, status: 'in_progress', conclusion: null }),
  ]) {
    assert.throws(
      () => confirmPackageCandidateRun(target, scripted([changed])),
      /changed after attempt 1 was accepted/u,
    );
  }
  assert.throws(
    () =>
      confirmPackageCandidateRun(
        target,
        scripted([run({ run_attempt: 2, conclusion: 'failure' })]),
      ),
    /concluded failure/u,
  );
});

test('the command line accepts only the flags of its mode', () => {
  const common = [
    '--repository',
    repository,
    '--run-id',
    String(runId),
    '--source-commit',
    sourceCommit,
  ];
  assert.deepEqual(parseCommandLine(['--mode', 'check', ...common]), {
    mode: 'check',
    repository,
    runId,
    sourceCommit,
  });
  assert.deepEqual(
    parseCommandLine(['--mode', 'wait', ...common, '--timeout-seconds', '60']),
    {
      mode: 'wait',
      repository,
      runId,
      sourceCommit,
      timeoutMs: 60_000,
      intervalMs: 20_000,
    },
  );
  assert.equal(
    parseCommandLine(['--mode', 'confirm', ...common, '--run-attempt', '3'])
      .mode,
    'confirm',
  );
  const refused: readonly (readonly string[])[] = [
    common,
    ['--mode', 'poll', ...common],
    ['--mode', 'check', ...common, '--run-attempt', '1'],
    ['--mode', 'check', ...common, '--verbose', 'yes'],
    ['--mode', 'confirm', ...common],
    ['--mode', 'check', ...common.slice(0, 4)],
    ['--mode', 'check', ...common, '--run-id', '7'],
    ['--mode', 'check', ...common.slice(0, 3), '0x10', ...common.slice(4)],
    ['--mode', 'check', ...common.slice(0, 3), ' 42 ', ...common.slice(4)],
    ['--mode', 'check', ...common.slice(0, 3), '0', ...common.slice(4)],
    ['--mode', 'check', '--repository', 'repos/x/y', ...common.slice(2)],
    ['--mode', 'wait', ...common, '--interval-seconds', '1.5'],
  ];
  for (const args of refused) {
    assert.throws(() => parseCommandLine(args), Error, args.join(' '));
  }
});
