// Deadlines for the packaged real-engine journeys. Each bound is for one call,
// so a stalled WebView2, main process, child process or server fails the
// journey with a message that names the stage instead of blocking it. The
// defaults leave a wide margin over a real run: a Tauri command, a DOM read and
// a process query normally return in well under a second; the long waits (an
// engine install takes minutes) keep their own overall deadline in `waitUntil`.
//
// A deadline timer is cleared as soon as the wait settles, so it never outlives
// the wait and never keeps Node alive. It is not unref'd: the journey awaits
// it, and an unref'd timer would let Node exit silently instead of reporting.
// Bounds nest: a call made inside `withDeadline` (a `waitUntil` probe, say)
// keeps its own deadline, but when the enclosing deadline passes first, the
// inner call's timer is cleared and the child process it started is killed.
import { AsyncLocalStorage } from 'node:async_hooks';
import { spawn } from 'node:child_process';
import type net from 'node:net';
import type { Readable } from 'node:stream';

/**
 * One Tauri command. Longer than the main process's own 60 s request timeout
 * to the runtime (and its retries), so a slow runtime reports its own error
 * first and only a main process that never answers reaches this bound.
 */
export const tauriCommandTimeoutMs = 120_000;

/** One `page.evaluate`, style injection or viewport change. */
export const domEvaluationTimeoutMs = 15_000;

/** One lone `isVisible()` or `count()` probe; the same budget `waitUntil` gives each check. */
export const uiProbeTimeoutMs = 5_000;

/** All the DOM reads that explain why a wait failed, taken together. */
export const diagnosticsCollectionTimeoutMs = 15_000;

/** `tasklist` or a PowerShell process inventory, including PowerShell's start on a busy machine. */
export const processQueryTimeoutMs = 30_000;

/** The child's `spawn` event: the OS created the process (normally within a second; covers a scan of the executable). */
export const childSpawnTimeoutMs = 30_000;

/** Binding or closing a loopback server normally takes a millisecond. */
export const serverListenTimeoutMs = 10_000;
export const serverCloseTimeoutMs = 10_000;

/** Starting a screencast, or stopping it, which flushes the recording of a long journey. */
export const screencastTimeoutMs = 60_000;

/** CDP `/json/list`: the response headers and the body share this budget. */
export const cdpTargetListTimeoutMs = 3_000;

/** One checkpoint: animations off, a masked screenshot and its comparison (normally a few seconds). */
export const checkpointComparisonTimeoutMs = 60_000;

/** A wait that did not finish within its own deadline. */
export class StageDeadlineError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'StageDeadlineError';
  }
}

export function deadlineMessage(stage: string, timeoutMs: number): string {
  return `${stage} did not finish within ${timeoutMs}ms.`;
}

/** The signal of the innermost `withDeadline` the current call runs in. */
const enclosingDeadline = new AsyncLocalStorage<AbortSignal>();

/**
 * Calls `cancel` when the enclosing deadline passes (at once if it already
 * has). Returns the function that stops listening.
 */
function onEnclosingDeadline(cancel: (reason: unknown) => void): () => void {
  const signal = enclosingDeadline.getStore();
  if (signal === undefined) return () => undefined;
  if (signal.aborted) {
    cancel(signal.reason);
    return () => undefined;
  }
  const listener = (): void => cancel(signal.reason);
  signal.addEventListener('abort', listener, { once: true });
  return () => signal.removeEventListener('abort', listener);
}

/**
 * Rejects with `message` when `promise` is still pending after `timeoutMs`,
 * or with the enclosing deadline's error when that passes first; either way
 * the timer is cleared. A rejection of `promise` that arrives later is handled
 * by the race and ignored.
 */
export async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopListening = (): void => undefined;
  try {
    return await Promise.race([
      promise,
      new Promise<T>((_, reject) => {
        timer = setTimeout(() => reject(new StageDeadlineError(message)), timeoutMs);
        stopListening = onEnclosingDeadline((reason) => {
          clearTimeout(timer);
          reject(reason);
        });
      }),
    ]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    stopListening();
  }
}

/**
 * Runs `start` under a deadline that also encloses every bounded call it
 * makes: when this deadline passes, their timers are cleared and the child
 * processes they started are killed, so nothing it began outlives it.
 */
export async function withDeadline<T>(start: () => Promise<T>, timeoutMs: number, message: string): Promise<T> {
  const ownDeadline = new AbortController();
  const outer = enclosingDeadline.getStore();
  const signal = outer === undefined ? ownDeadline.signal : AbortSignal.any([outer, ownDeadline.signal]);
  try {
    return await withTimeout(enclosingDeadline.run(signal, start), timeoutMs, message);
  } catch (error) {
    if (error instanceof StageDeadlineError) ownDeadline.abort(error);
    throw error;
  }
}

/** A lone `isVisible()` or `count()` probe outside a `waitUntil` check. */
export async function uiProbe<T>(probe: Promise<T>, stage: string, timeoutMs = uiProbeTimeoutMs): Promise<T> {
  return withTimeout(probe, timeoutMs, deadlineMessage(stage, timeoutMs));
}

/** A `page.evaluate`, `evaluateAll`, style injection or viewport change. */
export async function withDomEvaluation<T>(
  evaluation: Promise<T>,
  stage: string,
  timeoutMs = domEvaluationTimeoutMs,
): Promise<T> {
  return withTimeout(evaluation, timeoutMs, deadlineMessage(stage, timeoutMs));
}

export interface CommandChild {
  readonly stdout: Readable | null;
  readonly stderr: Readable | null;
  kill(): boolean;
  on(event: 'error', listener: (error: Error) => void): unknown;
  once(event: 'close', listener: (code: number | null) => void): unknown;
  unref(): void;
}

export interface CommandSpawnOptions {
  readonly shell: false;
  readonly windowsHide: true;
  readonly stdio: ['ignore', 'pipe', 'pipe'];
}

export type CommandSpawn = (
  command: string,
  args: readonly string[],
  options: CommandSpawnOptions,
) => CommandChild;

export interface BoundedCommandResult {
  readonly status: number | null;
  readonly stdout: string;
  readonly stderr: string;
}

const spawnCommand: CommandSpawn = (command, args, options) => spawn(command, [...args], options);

function failureText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Kills a child this process started; returns why that failed, if it did. */
function stopChild(child: Pick<CommandChild, 'kill' | 'unref'>): string | undefined {
  let failure: string | undefined;
  try {
    if (!child.kill()) failure = 'the process did not accept the signal';
  } catch (error) {
    failure = failureText(error);
  }
  child.unref();
  return failure;
}

function childStoppedMessage(timedOut: string, child: Pick<CommandChild, 'kill' | 'unref'>): string {
  const failure = stopChild(child);
  return failure === undefined ? timedOut : `${timedOut} Stopping the child process failed: ${failure}.`;
}

/**
 * Runs a child to completion (its output streams closed, as `spawnSync` did)
 * without blocking the event loop. A child still running after `timeoutMs` is
 * killed and the call rejects with the stage; a kill that fails is named in
 * the message. A child that cannot start rejects with its spawn error.
 */
export async function runBoundedProcess(
  command: string,
  args: readonly string[],
  timeoutMs: number,
  stage: string,
  spawnProcess: CommandSpawn = spawnCommand,
): Promise<BoundedCommandResult> {
  // An enclosing deadline that has already passed: do not start a child only to kill it.
  const enclosing = enclosingDeadline.getStore();
  if (enclosing?.aborted) {
    throw new StageDeadlineError(`${stage} was not started: an enclosing deadline had passed: ${failureText(enclosing.reason)}`);
  }
  const child = spawnProcess(command, args, { shell: false, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  const output = { stdout: '', stderr: '' };
  for (const [stream, key] of [[child.stdout, 'stdout'], [child.stderr, 'stderr']] as const) {
    stream?.setEncoding('utf8');
    stream?.on('data', (chunk: string) => {
      output[key] += chunk;
    });
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopListening = (): void => undefined;
  try {
    const status = await new Promise<number | null>((resolveStatus, reject) => {
      let settled = false;
      const settle = (finish: () => void): void => {
        if (settled) return;
        settled = true;
        finish();
      };
      const stopChildAndReject = (message: string): void => {
        const stopped = childStoppedMessage(message, child);
        child.stdout?.destroy();
        child.stderr?.destroy();
        reject(new StageDeadlineError(stopped));
      };
      // Stays attached after the deadline, so a late error cannot crash Node.
      child.on('error', (error) => settle(() => reject(error)));
      child.once('close', (code) => settle(() => resolveStatus(code)));
      timer = setTimeout(() => settle(() => stopChildAndReject(deadlineMessage(stage, timeoutMs))), timeoutMs);
      stopListening = onEnclosingDeadline((reason) => settle(() => {
        clearTimeout(timer);
        const enclosing = reason instanceof Error ? reason.message : String(reason);
        stopChildAndReject(`${stage} was stopped by an enclosing deadline: ${enclosing}`);
      }));
    });
    return { status, ...output };
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    stopListening();
  }
}

export interface OwnedLoopbackServer {
  once(event: 'error', listener: (error: Error) => void): unknown;
  on(event: 'connection', listener: (socket: net.Socket) => void): unknown;
  listen(port: number, host: string, listeningListener: () => void): unknown;
  address(): string | net.AddressInfo | null;
  close(callback?: (error?: Error) => void): unknown;
  unref(): void;
  closeIdleConnections(): void;
  closeAllConnections(): void;
}

/** Closes and unrefs a server after a deadline; returns why that failed, if it did. */
function abandonServer(server: OwnedLoopbackServer): string | undefined {
  const failures: string[] = [];
  for (const step of [() => server.close(), () => server.unref()]) {
    try {
      step();
    } catch (error) {
      failures.push(failureText(error));
    }
  }
  return failures.length === 0 ? undefined : failures.join('; ');
}

function serverDeadlineError(timedOut: string, server: OwnedLoopbackServer): StageDeadlineError {
  const failure = abandonServer(server);
  return new StageDeadlineError(failure === undefined ? timedOut : `${timedOut} Stopping the server failed: ${failure}.`);
}

/**
 * Listens on an ephemeral loopback port. A server that is not listening after
 * `timeoutMs` is closed (and closed again if its listen completes later).
 */
export async function listenOnLoopback(
  server: OwnedLoopbackServer,
  stage: string,
  timeoutMs = serverListenTimeoutMs,
): Promise<void> {
  let timedOut = false;
  try {
    await withTimeout(new Promise<void>((resolveListen, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', () => {
        if (timedOut) server.close();
        else resolveListen();
      });
    }), timeoutMs, `${stage} did not start listening within ${timeoutMs}ms.`);
  } catch (error) {
    if (!(error instanceof StageDeadlineError)) throw error;
    timedOut = true;
    throw serverDeadlineError(error.message, server);
  }
}

/**
 * Closes a server this process opened, after destroying its sockets. A close
 * that has not completed after `timeoutMs` rejects with the stage; the server
 * is closed again and unref'd so it cannot keep Node alive.
 */
export async function closeOwnedServer(
  server: OwnedLoopbackServer,
  sockets: ReadonlySet<{ destroy(): void }>,
  stage: string,
  timeoutMs = serverCloseTimeoutMs,
): Promise<void> {
  for (const socket of sockets) socket.destroy();
  server.closeIdleConnections();
  server.closeAllConnections();
  try {
    await withTimeout(new Promise<void>((resolveClose) => {
      server.close(() => resolveClose());
    }), timeoutMs, `${stage} did not close within ${timeoutMs}ms.`);
  } catch (error) {
    if (!(error instanceof StageDeadlineError)) throw error;
    throw serverDeadlineError(error.message, server);
  }
}
