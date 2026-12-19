import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/**
 * The Runtime Candidate builds while the Package Candidate of the same source
 * commit is still being produced, and binds the package bytes only at
 * assembly. It accepts that package run only as a successful, dispatched run
 * of the package workflow on the exact source commit, the identity package
 * promotion requires later. Three modes:
 * - `check` (before the build): the run has that identity and has not already
 *   ended without success; a run still in progress passes.
 * - `wait` (before the download): waits until the run completes with
 *   success and reports the run attempt it accepted.
 * - `confirm` (after the download): the run is still that successful attempt,
 *   so no re-run replaced the bytes between the wait and the download.
 */
const packageCandidateWorkflowPath = '.github/workflows/package-candidate.yml';
const maxConsecutiveReadFailures = 3;

export interface PackageCandidateRun {
  readonly id?: unknown;
  readonly path?: unknown;
  readonly event?: unknown;
  readonly status?: unknown;
  readonly conclusion?: unknown;
  readonly head_sha?: unknown;
  readonly run_attempt?: unknown;
}

export interface PackageCandidateRunClient {
  getRun(repository: string, runId: number): PackageCandidateRun;
}

interface PackageCandidateRunTarget {
  readonly repository: string;
  readonly runId: number;
  readonly sourceCommit: string;
}

interface AwaitPackageCandidateRunOptions extends PackageCandidateRunTarget {
  readonly timeoutMs: number;
  readonly intervalMs: number;
  readonly now?: () => number;
  readonly sleep?: (ms: number) => void;
  readonly log?: (line: string) => void;
}

interface AcceptedPackageCandidateRun {
  readonly runId: number;
  readonly runAttempt: number;
  readonly sourceCommit: string;
  readonly workflowPath: string;
  readonly conclusion: 'success';
}

/** Blocks between polls: a one-shot CLI step needs no event loop, and tools stay free of Promises. */
function blockFor(ms: number): void {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

const defaultClient: PackageCandidateRunClient = {
  getRun(repository, runId) {
    const result = spawnSync(
      'gh',
      ['api', `repos/${repository}/actions/runs/${runId}`],
      {
        encoding: 'utf8',
        env: { ...process.env },
        shell: false,
        stdio: ['ignore', 'pipe', 'pipe'],
      },
    );
    if (result.error) throw result.error;
    if (result.status !== 0)
      throw new Error(`gh api failed (${result.status}): ${result.stderr}`);
    return JSON.parse(result.stdout) as PackageCandidateRun;
  },
};

function assertTarget(target: PackageCandidateRunTarget): void {
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/u.test(target.repository)) {
    throw new Error('Repository must be owner/name.');
  }
  if (!/^[a-f0-9]{40}$/u.test(target.sourceCommit)) {
    throw new Error('Source commit must be a full lowercase Git SHA.');
  }
  if (!Number.isSafeInteger(target.runId) || target.runId < 1) {
    throw new Error('Package Candidate run id must be a positive integer.');
  }
}

function assertRunIdentity(
  run: PackageCandidateRun,
  target: PackageCandidateRunTarget,
): void {
  if (
    run.id !== target.runId ||
    run.path !== packageCandidateWorkflowPath ||
    run.event !== 'workflow_dispatch' ||
    run.head_sha !== target.sourceCommit
  ) {
    throw new Error(
      `Run ${target.runId} is not a dispatched Release Package Candidate run on ${target.sourceCommit}.`,
    );
  }
}

function assertNotFailed(run: PackageCandidateRun, runId: number): void {
  if (run.status === 'completed' && run.conclusion !== 'success') {
    throw new Error(
      `Package Candidate run ${runId} concluded ${String(run.conclusion)}.`,
    );
  }
}

function runAttemptOf(run: PackageCandidateRun, runId: number): number {
  if (
    typeof run.run_attempt !== 'number' ||
    !Number.isSafeInteger(run.run_attempt) ||
    run.run_attempt < 1
  ) {
    throw new Error(`Package Candidate run ${runId} has no valid run attempt.`);
  }
  return run.run_attempt;
}

function accepted(
  target: PackageCandidateRunTarget,
  runAttempt: number,
): AcceptedPackageCandidateRun {
  return {
    runId: target.runId,
    runAttempt,
    sourceCommit: target.sourceCommit,
    workflowPath: packageCandidateWorkflowPath,
    conclusion: 'success',
  };
}

/** One read before the build: wrong identity or an already failed run stops it. */
export function checkPackageCandidateRun(
  target: PackageCandidateRunTarget,
  client: PackageCandidateRunClient = defaultClient,
): { readonly runId: number; readonly status: string } {
  assertTarget(target);
  const run = client.getRun(target.repository, target.runId);
  assertRunIdentity(run, target);
  assertNotFailed(run, target.runId);
  return { runId: target.runId, status: String(run.status) };
}

/** One read after the download: the accepted attempt is still the successful one. */
export function confirmPackageCandidateRun(
  target: PackageCandidateRunTarget & { readonly runAttempt: number },
  client: PackageCandidateRunClient = defaultClient,
): AcceptedPackageCandidateRun {
  assertTarget(target);
  const run = client.getRun(target.repository, target.runId);
  assertRunIdentity(run, target);
  assertNotFailed(run, target.runId);
  if (
    run.status !== 'completed' ||
    runAttemptOf(run, target.runId) !== target.runAttempt
  ) {
    throw new Error(
      `Package Candidate run ${target.runId} changed after attempt ${target.runAttempt} was accepted.`,
    );
  }
  return accepted(target, target.runAttempt);
}

function readRun(
  client: PackageCandidateRunClient,
  options: AwaitPackageCandidateRunOptions,
  failures: { count: number },
): PackageCandidateRun | undefined {
  try {
    const run = client.getRun(options.repository, options.runId);
    failures.count = 0;
    return run;
  } catch (error) {
    failures.count += 1;
    if (failures.count >= maxConsecutiveReadFailures) throw error;
    options.log?.(
      `Reading run ${options.runId} failed (${failures.count}); trying again.`,
    );
    return undefined;
  }
}

export function awaitPackageCandidateRun(
  options: AwaitPackageCandidateRunOptions,
  client: PackageCandidateRunClient = defaultClient,
): AcceptedPackageCandidateRun {
  assertTarget(options);
  if (!(options.timeoutMs > 0) || !(options.intervalMs > 0)) {
    throw new Error('Timeout and polling interval must be positive numbers.');
  }
  const now = options.now ?? Date.now;
  const sleep = options.sleep ?? blockFor;
  const deadline = now() + options.timeoutMs;
  const failures = { count: 0 };
  for (;;) {
    const run = readRun(client, options, failures);
    if (run) {
      assertRunIdentity(run, options);
      assertNotFailed(run, options.runId);
      if (run.status === 'completed') {
        return accepted(options, runAttemptOf(run, options.runId));
      }
      options.log?.(
        `Package Candidate run ${options.runId} is ${String(run.status)}.`,
      );
    }
    if (now() >= deadline) {
      throw new Error(
        `Package Candidate run ${options.runId} did not complete in time.`,
      );
    }
    sleep(options.intervalMs);
  }
}

const positiveInteger = /^[1-9][0-9]*$/u;
const modeFlags = {
  check: { required: [], optional: [] },
  wait: {
    required: [],
    optional: ['--timeout-seconds', '--interval-seconds'],
  },
  confirm: { required: ['--run-attempt'], optional: [] },
} as const;
const integerFlags = new Set([
  '--run-id',
  '--run-attempt',
  '--timeout-seconds',
  '--interval-seconds',
]);

export type PackageCandidateRunCommand =
  | ({ readonly mode: 'check' } & PackageCandidateRunTarget)
  | ({
      readonly mode: 'wait';
      readonly timeoutMs: number;
      readonly intervalMs: number;
    } & PackageCandidateRunTarget)
  | ({
      readonly mode: 'confirm';
      readonly runAttempt: number;
    } & PackageCandidateRunTarget);

function flagValues(
  args: readonly string[],
  allowed: ReadonlySet<string>,
): Map<string, string> {
  const values = new Map<string, string>();
  for (let index = 0; index < args.length; index += 2) {
    const name = args[index] ?? '';
    const value = args[index + 1];
    if (!allowed.has(name)) throw new Error(`Unknown argument: ${name}.`);
    if (value === undefined) throw new Error(`Missing value for ${name}.`);
    if (values.has(name)) throw new Error(`Duplicate argument: ${name}.`);
    if (integerFlags.has(name) && !positiveInteger.test(value)) {
      throw new Error(`${name} must be a positive decimal integer.`);
    }
    values.set(name, value);
  }
  return values;
}

/** Strict CLI parsing: only the flags of the mode, decimal integers. */
export function parseCommandLine(
  args: readonly string[],
): PackageCandidateRunCommand {
  const [modeFlag, mode, ...rest] = args;
  if (
    modeFlag !== '--mode' ||
    (mode !== 'check' && mode !== 'wait' && mode !== 'confirm')
  ) {
    throw new Error('Start with --mode check|wait|confirm.');
  }
  const flags = modeFlags[mode];
  const common = ['--repository', '--run-id', '--source-commit'];
  const values = flagValues(
    rest,
    new Set([...common, ...flags.required, ...flags.optional]),
  );
  for (const name of [...common, ...flags.required]) {
    if (!values.has(name))
      throw new Error(`Missing required argument: ${name}.`);
  }
  const target = {
    repository: values.get('--repository') ?? '',
    runId: Number(values.get('--run-id')),
    sourceCommit: values.get('--source-commit') ?? '',
  };
  assertTarget(target);
  if (mode === 'confirm') {
    return { mode, ...target, runAttempt: Number(values.get('--run-attempt')) };
  }
  if (mode === 'wait') {
    return {
      mode,
      ...target,
      timeoutMs: Number(values.get('--timeout-seconds') ?? '3600') * 1000,
      intervalMs: Number(values.get('--interval-seconds') ?? '20') * 1000,
    };
  }
  return { mode: 'check', ...target };
}

function main(): void {
  const command = parseCommandLine(process.argv.slice(2));
  const log = (line: string) => process.stderr.write(`${line}\n`);
  const result =
    command.mode === 'check'
      ? checkPackageCandidateRun(command)
      : command.mode === 'confirm'
        ? confirmPackageCandidateRun(command)
        : awaitPackageCandidateRun({ ...command, log });
  // stdout carries only the JSON result; the workflow parses it.
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

if (
  process.argv[1] &&
  pathToFileURL(resolve(process.argv[1])).href === import.meta.url
) {
  try {
    main();
  } catch (error) {
    process.stderr.write(
      `${error instanceof Error ? error.message : String(error)}\n`,
    );
    process.exitCode = 1;
  }
}
