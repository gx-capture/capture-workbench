// The test-scripts target preloads tools/test-temp-root.ts with `node --import`
// (an import here would cross the Nx project boundary); these tests also remove
// their own directories, so a direct `node --test` run leaves nothing behind.
import assert from 'node:assert/strict';
import type { ChildProcess } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { mkdir, mkdtemp, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { PassThrough } from 'node:stream';
import test, { after } from 'node:test';

import type { Page } from '@playwright/test';

import { runBoundedProcess, withDeadline, type CommandChild } from './bounded-wait.ts';
import {
  createdParents,
  deleteCompletedDocument,
  desktopCdpArguments,
  establishOwnedDesktopLaunch,
  injectCheckpointPrivacyStyle,
  invokeTauriCommand,
  isProcessAlive,
  ownedProcessCleanupFailure,
  pinViewportToWindow,
  prepareRunDataRoot,
  readOwnedProcessInventory,
  removeRunDataRoot,
  requestDesktopTeardown,
  runDataEnvironment,
  runDataRootMaxCharacters,
  waitUntil,
} from './packaged-workbench-session.ts';

const temporaryRoots: string[] = [];

async function temporaryDirectory(prefix: string): Promise<string> {
  const directory = await mkdtemp(join(tmpdir(), prefix));
  temporaryRoots.push(directory);
  return directory;
}

after(async () => {
  await Promise.all(temporaryRoots.map((directory) => rm(directory, { recursive: true, force: true })));
});

const variable = 'CAPTURE_REAL_DESKTOP_RUN_DATA_ROOT';

async function exists(path: string): Promise<boolean> {
  return stat(path).then(() => true, () => false);
}

test('the run data root must be named and short enough for engine workers to load', async () => {
  await assert.rejects(prepareRunDataRoot(undefined, variable), /CAPTURE_REAL_DESKTOP_RUN_DATA_ROOT.*C:\\short-run-root.*Windows MAX_PATH/u);
  await assert.rejects(prepareRunDataRoot('  ', variable), /must name a short directory/u);
  const long = join(tmpdir(), 'x'.repeat(runDataRootMaxCharacters));
  await assert.rejects(prepareRunDataRoot(long, variable), /at most 40 characters/u);
  assert.equal(await exists(long), false, 'A refused root is never created.');
});

test('concurrent setups claim separate roots and leave sibling files and runs alone', async () => {
  const root = await temporaryDirectory('run-data-');
  await writeFile(join(root, 'kept.txt'), 'kept');
  const [first, second] = await Promise.all([
    prepareRunDataRoot(root, variable, 1_000),
    prepareRunDataRoot(root, variable, 1_000),
  ]);
  assert.notEqual(first.root, second.root);
  assert.equal(await removeRunDataRoot(first), true);
  assert.equal(await exists(second.appData), true);
  assert.equal(await removeRunDataRoot(second), true);
  assert.deepEqual(await readdir(root), ['kept.txt']);
});

test('only the parents mkdir created are claimed, whatever form mkdir reports them in', () => {
  const root = join(tmpdir(), 'kept-root');
  const parent = join(root, 'nested', 'parent');
  const created = [parent, join(root, 'nested')];
  assert.deepEqual(createdParents(parent, join(root, 'nested')), created);
  if (process.platform === 'win32') {
    // Node on Windows reports the first created directory with a \\?\ prefix.
    assert.deepEqual(createdParents(parent, `\\\\?\\${join(root, 'nested')}`), created);
    assert.deepEqual(createdParents(parent, join(root, 'nested').toUpperCase()), created);
  }
  assert.deepEqual(createdParents(parent, undefined), []);
  // An empty path would resolve to the working directory; it claims nothing.
  assert.deepEqual(createdParents(parent, ''), []);
  // A reported directory that is not an ancestor claims nothing, so nothing above is removed.
  assert.deepEqual(createdParents(parent, join(tmpdir(), 'elsewhere')), []);
});

test('a failure creating local app data removes the partially initialized run directory', async () => {
  const root = await temporaryDirectory('run-data-');
  for (const parent of [root, join(root, 'nested', 'parent')]) {
    await assert.rejects(prepareRunDataRoot(parent, variable, 1_000, async (path) => {
      if (path.endsWith('local-app-data')) throw new Error('Synthetic setup failure.');
      await mkdir(path);
    }), /Synthetic setup failure/u);
    assert.deepEqual(await readdir(root), []);
  }
});

test('the run data root holds the app data and local app data the app is pointed at, and goes away whole', async () => {
  const root = join(await temporaryDirectory('run-data-'), 'run');
  const run = await prepareRunDataRoot(root, variable, 1_000);
  assert.deepEqual((await readdir(run.root)).sort(), ['app-data', 'local-app-data']);
  assert.deepEqual(runDataEnvironment(run), {
    APPDATA: run.appData,
    LOCALAPPDATA: run.localAppData,
    CAPTURE_ACCEPTANCE_APP_DATA_ROOT: run.appData,
    E2E_ARTIFACT_ROOT: run.root,
  });
  await mkdir(join(run.appData, 'runtime', 'engines'), { recursive: true });
  await writeFile(join(run.appData, 'runtime', 'engines', 'active.json'), '{}');
  assert.equal(await removeRunDataRoot(run), true);
  assert.equal(await exists(run.root), false);
  assert.deepEqual(await readdir(root), []);
});

test('removing the run data root reports what the run did not create', async () => {
  const root = join(await temporaryDirectory('run-data-'), 'run');
  const run = await prepareRunDataRoot(root, variable, 1_000);
  await writeFile(join(run.root, 'someone-else.txt'), 'kept');
  assert.equal(await removeRunDataRoot(run), false);
  assert.deepEqual(await readdir(run.root), ['someone-else.txt']);
});

test('process cleanup requires a complete inventory that excludes every previously observed PID', () => {
  const observed = new Set([10, 20, 30]);
  const emptyTree = { livePids: [1], descendants: [] };
  assert.equal(ownedProcessCleanupFailure(observed, emptyTree, false), undefined);
  const incomplete = 'Owned Capture Workbench process inventory was incomplete.';
  assert.equal(ownedProcessCleanupFailure(observed, undefined, false), incomplete);
  assert.equal(ownedProcessCleanupFailure(observed, emptyTree, true), incomplete);
  const survivor = 'Owned Capture Workbench processes remained after teardown.';
  assert.equal(ownedProcessCleanupFailure(observed, { ...emptyTree, livePids: [1, 30] }, false), survivor);
  const descendant = { pid: 40, name: 'synthetic-worker', commandLine: '' };
  assert.equal(ownedProcessCleanupFailure(observed, { livePids: [1, 40], descendants: [descendant] }, false), survivor);
});

test('the WebView2 debugging endpoint listens on loopback only', () => {
  assert.equal(
    desktopCdpArguments(41_234),
    '--remote-debugging-address=127.0.0.1 --remote-debugging-port=41234 --remote-allow-origins=*',
  );
});

test('a wait fails on a probe slower than its budget and passes when the wait allows a longer one', async () => {
  const probeTimedOut = { message: 'The install did not finish. (single UI probe timed out)' };
  // A probe whose answer never arrives, like an IPC call to a wedged host.
  const unansweredProbe = () => new Promise<boolean | undefined>(() => undefined);
  await assert.rejects(waitUntil(unansweredProbe, 1_000, 'The install did not finish.', 20), probeTimedOut);

  const slowProbe = async () => {
    await new Promise((resolveProbe) => setTimeout(resolveProbe, 60));
    return true;
  };
  assert.equal(await waitUntil(slowProbe, 1_000, 'The install did not finish.', 500), true);

  // A probe never gets more than the time left in the wait.
  const started = Date.now();
  await assert.rejects(waitUntil(unansweredProbe, 50, 'The install did not finish.'), probeTimedOut);
  assert.ok(Date.now() - started < 2_000, 'the probe budget exceeded the wait');
});

test('a Tauri command, viewport read, or privacy style that never returns fails within its deadline', async () => {
  const page = {
    evaluate: () => new Promise(() => undefined),
    addStyleTag: () => new Promise(() => undefined),
    setViewportSize: async () => undefined,
  } as unknown as Page;
  const started = Date.now();
  await assert.rejects(
    invokeTauriCommand(page, 'library_get', {}, 40),
    { message: 'Tauri command library_get did not return within 40ms.' },
  );
  await assert.rejects(
    pinViewportToWindow(page, 40),
    { message: 'Pinning the viewport to the native window did not finish within 40ms.' },
  );
  await assert.rejects(
    injectCheckpointPrivacyStyle(page, true, 40),
    { message: 'Checkpoint privacy style injection did not finish within 40ms.' },
  );
  assert.ok(Date.now() - started < 2_000, 'a DOM call outlived its deadline');
});

test('history cleanup fails within its probe deadline when the page or the row count never answers', async () => {
  const historyPage = (pageVisible: () => Promise<boolean>, rowCount: () => Promise<number>): Page => ({
    getByTestId: (id: string) => ({
      isVisible: id === 'page-history' ? pageVisible : async () => id === 'history-table',
      waitFor: async () => undefined,
      click: async () => undefined,
    }),
    locator: () => ({
      getByText: () => ({}),
      count: rowCount,
    }),
  }) as unknown as Page;
  const never = <T>(): Promise<T> => new Promise<T>(() => undefined);
  const started = Date.now();
  await assert.rejects(
    deleteCompletedDocument(historyPage(never, async () => 0), 'sample.pdf', 'document-1', ['done'], 40),
    { message: 'History page visibility did not finish within 40ms.' },
  );
  await assert.rejects(
    deleteCompletedDocument(historyPage(async () => true, never), 'sample.pdf', 'document-1', ['done'], 40),
    { message: 'History cleanup document count did not finish within 40ms.' },
  );
  assert.equal(
    await deleteCompletedDocument(historyPage(async () => true, async () => 0), 'sample.pdf', 'document-1', ['done'], 40),
    false,
  );
  assert.ok(Date.now() - started < 2_000, 'a probe outlived its deadline');
});

/** A child process that never exits, recording how it was stopped. */
function neverExitingChild(kill: () => boolean): CommandChild & EventEmitter & {
  readonly stdout: PassThrough;
  readonly stderr: PassThrough;
  readonly stops: { killed: boolean; unrefd: boolean };
} {
  const stops = { killed: false, unrefd: false };
  return Object.assign(new EventEmitter(), {
    stdout: new PassThrough(),
    stderr: new PassThrough(),
    stops,
    kill: () => {
      stops.killed = true;
      return kill();
    },
    unref: () => {
      stops.unrefd = true;
    },
  });
}

/** A child that prints `stdout` and exits with `status` on the next turn of the event loop. */
function exitingChild(status: number, stdout: string): CommandChild {
  const child = neverExitingChild(() => true);
  setImmediate(() => {
    child.stdout.once('end', () => child.emit('close', status));
    child.stdout.end(stdout);
    child.stderr.end();
  });
  return child;
}

test('a process query that never exits is killed within its deadline, and a failed kill is named', async () => {
  const started = Date.now();
  const stalled = neverExitingChild(() => true);
  await assert.rejects(
    isProcessAlive(7, () => stalled, 40),
    { message: 'Process liveness query for pid 7 did not finish within 40ms.' },
  );
  assert.deepEqual(stalled.stops, { killed: true, unrefd: true });
  assert.equal(stalled.stdout.destroyed, true);

  const refused = neverExitingChild(() => false);
  await assert.rejects(
    runBoundedProcess('tasklist.exe', [], 40, 'Process liveness query', () => refused),
    { message: 'Process liveness query did not finish within 40ms. Stopping the child process failed: the process did not accept the signal.' },
  );
  const denied = neverExitingChild(() => {
    throw new Error('access denied');
  });
  await assert.rejects(
    runBoundedProcess('powershell.exe', [], 40, 'Owned process inventory', () => denied),
    { message: 'Owned process inventory did not finish within 40ms. Stopping the child process failed: access denied.' },
  );
  assert.deepEqual(denied.stops, { killed: true, unrefd: true });
  if (process.platform === 'win32') {
    const inventory = neverExitingChild(() => true);
    await assert.rejects(
      readOwnedProcessInventory([7], () => inventory, 40),
      { message: 'Owned process inventory did not finish within 40ms.' },
    );
    assert.equal(inventory.stops.killed, true);
  }
  assert.ok(Date.now() - started < 2_000, 'a process query outlived its deadline');
});

test('a process query keeps its answers: the whole output, and no process when tasklist cannot start', async () => {
  const row = '"capture-workbench-desktop.exe","7","Console","1","10,000 K"';
  assert.equal(await isProcessAlive(7, () => exitingChild(0, `${row}\r\n`), 1_000), true);
  assert.equal(await isProcessAlive(8, () => exitingChild(0, `${row}\r\n`), 1_000), false);
  const cannotStart = neverExitingChild(() => true);
  setImmediate(() => cannotStart.emit('error', new Error('spawn tasklist.exe ENOENT')));
  assert.equal(await isProcessAlive(7, () => cannotStart, 1_000), false);
});

test('a packaged app that never emits spawn fails within the spawn deadline and is closed', async () => {
  let closeRequests = 0;
  const fakeChild = Object.assign(new EventEmitter(), {
    pid: undefined,
    exitCode: null,
    signalCode: null,
    killed: false,
    kill: () => {
      closeRequests += 1;
      setImmediate(() => fakeChild.emit('close', null, 'SIGTERM'));
      return true;
    },
  });
  const started = Date.now();
  await assert.rejects(
    establishOwnedDesktopLaunch({
      spawnTimeoutMs: 40,
      spawnChild: () => fakeChild as unknown as ChildProcess,
    }),
    { message: 'Packaged app spawn did not finish within 40ms.' },
  );
  assert.ok(Date.now() - started < 2_000, 'the launch outlived its spawn deadline');
  assert.equal(closeRequests, 1);
  // A spawn error after the deadline is absorbed instead of crashing the journey.
  fakeChild.emit('error', new Error('spawn failed late'));
});

/** Timers Node still holds; a bound that outlives its wait shows up here. */
function pendingTimers(): number {
  return process.getActiveResourcesInfo().filter((resource) => resource === 'Timeout').length;
}

test('a process query started by a wait probe is killed and its timer cleared when the probe deadline passes', async () => {
  const before = pendingTimers();
  const started: ReturnType<typeof neverExitingChild>[] = [];
  const startedAt = Date.now();
  await assert.rejects(
    // The query's own deadline (30 s) is far longer than the probe's (40 ms).
    waitUntil(() => isProcessAlive(7, () => {
      const child = neverExitingChild(() => true);
      started.push(child);
      return child;
    }, 30_000).then((alive) => alive || undefined), 1_000, 'The owned process tree did not settle.', 40),
    { message: 'The owned process tree did not settle. (single UI probe timed out)' },
  );
  assert.ok(Date.now() - startedAt < 2_000, 'the wait outlived its probe deadline');
  assert.equal(started.length, 1);
  assert.deepEqual(started[0]?.stops, { killed: true, unrefd: true });
  assert.equal(pendingTimers(), before, 'the process query left its timer running');
});

test('a process query asked for after its enclosing deadline has passed is not started', async () => {
  let spawned = 0;
  let late: Promise<unknown> | undefined;
  await assert.rejects(
    withDeadline(async () => {
      // Still running when the 20 ms deadline passes; asks for a process afterwards.
      await new Promise((resolveDelay) => setTimeout(resolveDelay, 80));
      late = runBoundedProcess('tasklist.exe', [], 30_000, 'Process liveness query', () => {
        spawned += 1;
        return neverExitingChild(() => true);
      });
      return late;
    }, 20, 'The enclosing stage did not finish.'),
    { message: 'The enclosing stage did not finish.' },
  );
  await new Promise((resolveDelay) => setTimeout(resolveDelay, 120));
  assert.ok(late, 'the late process query was asked for');
  await assert.rejects(late, /Process liveness query was not started: an enclosing deadline had passed: The enclosing stage did not finish\./);
  assert.equal(spawned, 0);
});

test('a teardown command whose Tauri call never returns ends with the teardown deadline and leaves no timer', async () => {
  const page = { evaluate: () => new Promise(() => undefined) } as unknown as Page;
  const before = pendingTimers();
  const startedAt = Date.now();
  await assert.rejects(
    requestDesktopTeardown('window-close', (command, args) => invokeTauriCommand(page, command, args), 40),
    { message: 'Native desktop teardown timed out; cleanup is unproven.' },
  );
  assert.ok(Date.now() - startedAt < 2_000, 'the teardown request outlived its deadline');
  assert.equal(pendingTimers(), before, 'the Tauri command left its timer running');
});
