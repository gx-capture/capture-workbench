import assert from 'node:assert/strict';
import test from 'node:test';

import {
  isMatchingDispatchedRun,
  runConsumerGates,
  settleConsumerGates,
} from './run-consumer-gates.ts';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test('returns results in gate order even when a later gate finishes first', async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  const gates = [{ name: 'first' }, { name: 'second' }];

  const pending = settleConsumerGates(gates, (gate) =>
    gate.name === 'first' ? first.promise : second.promise,
  );

  second.resolve('second-result');
  await new Promise((resolve) => setTimeout(resolve, 0));
  first.resolve('first-result');

  assert.deepEqual(await pending, ['first-result', 'second-result']);
});

test('starts all gates concurrently before any finishes', async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  const started: string[] = [];
  const gates = [{ name: 'alpha' }, { name: 'beta' }];

  const pending = settleConsumerGates(gates, (gate) => {
    started.push(gate.name);
    return gate.name === 'alpha' ? first.promise : second.promise;
  });

  assert.deepEqual(started, ['alpha', 'beta']);

  first.resolve('a');
  second.resolve('b');
  assert.deepEqual(await pending, ['a', 'b']);
});

test('waits for all gates to settle on single failure and names the failed gate', async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  let secondSettled = false;
  let pendingRejected = false;
  const gates = [{ name: 'consumer-a' }, { name: 'consumer-b' }];

  const pending = settleConsumerGates(gates, async (gate) => {
    if (gate.name === 'consumer-a') {
      return first.promise;
    }
    const value = await second.promise;
    secondSettled = true;
    return value;
  });
  const observed = pending.catch((error: unknown) => {
    pendingRejected = true;
    throw error;
  });

  first.reject(new Error('concluded failure'));
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(secondSettled, false);
  assert.equal(pendingRejected, false);

  second.resolve('ok');
  await assert.rejects(
    observed,
    (error: unknown) =>
      error instanceof Error &&
      error.message.includes('consumer-a') &&
      error.message.includes('concluded failure') &&
      !error.message.includes('consumer-b'),
  );
  assert.equal(pendingRejected, true);
  assert.equal(secondSettled, true);
});

test('names all failed gates in configured gate order when multiple gates fail', async () => {
  const first = deferred<string>();
  const second = deferred<string>();
  const third = deferred<string>();
  const gates = [
    { name: 'gate-1' },
    { name: 'gate-2' },
    { name: 'gate-3' },
  ];

  const pending = settleConsumerGates(gates, (gate) => {
    if (gate.name === 'gate-1') return first.promise;
    if (gate.name === 'gate-2') return second.promise;
    return third.promise;
  });

  // Fail gate-3 first, then gate-1, while gate-2 succeeds last.
  third.reject(new Error('timed out'));
  await new Promise((resolve) => setTimeout(resolve, 0));
  first.reject(new Error('invalid result'));
  await new Promise((resolve) => setTimeout(resolve, 0));
  second.resolve('passed');

  await assert.rejects(pending, (error: unknown) => {
    assert.ok(error instanceof Error);
    const firstIndex = error.message.indexOf('gate-1');
    const thirdIndex = error.message.indexOf('gate-3');
    assert.ok(firstIndex >= 0, 'expected gate-1 in error message');
    assert.ok(thirdIndex > firstIndex, 'expected gate-1 before gate-3');
    assert.equal(error.message.includes('gate-2'), false);
    return true;
  });
});

test('returns an empty array for an empty gate list', async () => {
  let called = false;
  const results = await settleConsumerGates([], async () => {
    called = true;
    return 'unused';
  });
  assert.deepEqual(results, []);
  assert.equal(called, false);
});

test('isMatchingDispatchedRun excludes runs already claimed by earlier gates', () => {
  const notBefore = Date.parse('2026-12-19T12:00:00Z');
  const sharedRun = {
    id: 501,
    workflow_id: 42,
    path: '.github/workflows/consumer.yml',
    head_branch: 'main',
    created_at: '2026-12-19T12:00:05Z',
  };
  const newRun = {
    id: 502,
    workflow_id: 42,
    path: '.github/workflows/consumer.yml',
    head_branch: 'main',
    created_at: '2026-12-19T12:00:06Z',
  };
  const options = {
    workflowId: 42,
    workflowPath: '.github/workflows/consumer.yml',
    ref: 'main',
    beforeIds: new Set<number>([400]),
    claimedIds: new Set<number>([501]),
    notBefore,
  };

  assert.equal(isMatchingDispatchedRun(sharedRun, options), false);
  assert.equal(isMatchingDispatchedRun(newRun, options), true);
});

test('runConsumerGates dispatches all gates before collecting and passes claimedIds', async () => {
  const events: string[] = [];
  const seenClaimed: Array<number[]> = [];
  const gates = [{ name: 'gate-a' }, { name: 'gate-b' }];

  await runConsumerGates({
    gates,
    dispatch: async (gate, claimedIds) => {
      events.push(`dispatch:${gate.name}`);
      seenClaimed.push([...claimedIds]);
      return { id: gate.name === 'gate-a' ? 101 : 102 };
    },
    collect: async (gate, run) => {
      events.push(`collect:${gate.name}:${String(run.id)}`);
      return { result: `res:${gate.name}`, digest: `dig:${gate.name}` };
    },
    writeLedger: async (results, digests) => {
      events.push('writeLedger');
      assert.deepEqual(results, ['res:gate-a', 'res:gate-b']);
      assert.deepEqual(digests, ['dig:gate-a', 'dig:gate-b']);
    },
  });

  assert.deepEqual(seenClaimed, [[], [101]]);
  assert.deepEqual(events, [
    'dispatch:gate-a',
    'dispatch:gate-b',
    'collect:gate-a:101',
    'collect:gate-b:102',
    'writeLedger',
  ]);
});

test('runConsumerGates does not call writeLedger when a collect rejects and names the gate', async () => {
  let ledgerCalled = false;
  const gates = [{ name: 'gate-a' }, { name: 'gate-b' }];

  await assert.rejects(
    runConsumerGates({
      gates,
      dispatch: async (gate) => ({ id: gate.name === 'gate-a' ? 1 : 2 }),
      collect: async (gate) => {
        if (gate.name === 'gate-b') {
          throw new Error('artifact missing');
        }
        return { result: 'ok', digest: 'sha' };
      },
      writeLedger: async () => {
        ledgerCalled = true;
      },
    }),
    (error: unknown) =>
      error instanceof Error &&
      error.message.includes('gate-b') &&
      error.message.includes('artifact missing'),
  );
  assert.equal(ledgerCalled, false);
});

test('runConsumerGates stops on dispatch failure before any collect runs', async () => {
  let collectCalled = false;
  let ledgerCalled = false;
  const gates = [{ name: 'gate-a' }, { name: 'gate-b' }];

  await assert.rejects(
    runConsumerGates({
      gates,
      dispatch: async (gate) => {
        if (gate.name === 'gate-b') {
          throw new Error('dispatch failed');
        }
        return { id: 1 };
      },
      collect: async () => {
        collectCalled = true;
        return { result: 'ok', digest: 'sha' };
      },
      writeLedger: async () => {
        ledgerCalled = true;
      },
    }),
    /dispatch failed/,
  );
  assert.equal(collectCalled, false);
  assert.equal(ledgerCalled, false);
});

test('runConsumerGates handles empty gates without dispatching and writes empty ledger once', async () => {
  let dispatchCalled = false;
  let collectCalled = false;
  const ledgerCalls: Array<{ results: unknown[]; digests: unknown[] }> = [];

  await runConsumerGates({
    gates: [],
    dispatch: async () => {
      dispatchCalled = true;
      return { id: 1 };
    },
    collect: async () => {
      collectCalled = true;
      return { result: 'ok', digest: 'sha' };
    },
    writeLedger: async (results, digests) => {
      ledgerCalls.push({ results: [...results], digests: [...digests] });
    },
  });

  assert.equal(dispatchCalled, false);
  assert.equal(collectCalled, false);
  assert.deepEqual(ledgerCalls, [{ results: [], digests: [] }]);
});

test('runConsumerGates passes results and digests to writeLedger in gate order when collects finish out of order', async () => {
  const first = deferred<{ result: string; digest: string }>();
  const second = deferred<{ result: string; digest: string }>();
  const gates = [{ name: 'first' }, { name: 'second' }];
  let written: { results: readonly string[]; digests: readonly string[] } | null =
    null;

  const pending = runConsumerGates({
    gates,
    dispatch: async (gate) => ({ id: gate.name === 'first' ? 1 : 2 }),
    collect: (gate) =>
      gate.name === 'first' ? first.promise : second.promise,
    writeLedger: async (results, digests) => {
      written = { results, digests };
    },
  });

  await new Promise((resolve) => setTimeout(resolve, 0));
  second.resolve({ result: 'r2', digest: 'd2' });
  await new Promise((resolve) => setTimeout(resolve, 0));
  first.resolve({ result: 'r1', digest: 'd1' });

  await pending;
  assert.deepEqual(written, {
    results: ['r1', 'r2'],
    digests: ['d1', 'd2'],
  });
});
