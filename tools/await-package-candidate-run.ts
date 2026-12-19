import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/**
 * The Runtime Candidate builds while the Package Candidate of the same source
 * commit is still being produced, and binds the package bytes only at
 * assembly. This waits for that package run and accepts it only as a
 * successful, dispatched run of the package workflow on the exact source
 * commit, the identity package promotion requires later.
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
}

export interface PackageCandidateRunClient {
  getRun(repository: string, runId: number): PackageCandidateRun;
}

interface AwaitPackageCandidateRunOptions {
  readonly repository: string;
  readonly runId: number;
  readonly sourceCommit: string;
  readonly timeoutMs: number;
  readonly intervalMs: number;
  readonly now?: () => number;
  readonly sleep?: (ms: number) => void;
  readonly log?: (line: string) => void;
}

interface AwaitedPackageCandidateRun {
  readonly runId: number;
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

function assertRunIdentity(
  run: PackageCandidateRun,
  options: AwaitPackageCandidateRunOptions,
): void {
  if (
    run.id !== options.runId ||
    run.path !== packageCandidateWorkflowPath ||
    run.event !== 'workflow_dispatch' ||
    run.head_sha !== options.sourceCommit
  ) {
    throw new Error(
      `Run ${options.runId} is not a dispatched Release Package Candidate run on ${options.sourceCommit}.`,
    );
  }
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
): AwaitedPackageCandidateRun {
  if (!/^[a-f0-9]{40}$/u.test(options.sourceCommit)) {
    throw new Error('Source commit must be a full lowercase Git SHA.');
  }
  if (!Number.isSafeInteger(options.runId) || options.runId < 1) {
    throw new Error('Package Candidate run id must be a positive integer.');
  }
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
      if (run.status === 'completed') {
        if (run.conclusion !== 'success') {
          throw new Error(
            `Package Candidate run ${options.runId} concluded ${String(run.conclusion)}.`,
          );
        }
        return {
          runId: options.runId,
          sourceCommit: options.sourceCommit,
          workflowPath: packageCandidateWorkflowPath,
          conclusion: 'success',
        };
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

function parseArguments(args: readonly string[]): Map<string, string> {
  const values = new Map<string, string>();
  for (let index = 0; index < args.length; index += 2) {
    const name = args[index];
    const value = args[index + 1];
    if (!name?.startsWith('--') || !value)
      throw new Error('Arguments must be complete --name value pairs.');
    if (values.has(name)) throw new Error(`Duplicate argument: ${name}.`);
    values.set(name, value);
  }
  return values;
}

function required(values: Map<string, string>, name: string): string {
  const value = values.get(name);
  if (!value) throw new Error(`Missing required argument: ${name}.`);
  return value;
}

function main(): void {
  const values = parseArguments(process.argv.slice(2));
  const result = awaitPackageCandidateRun({
    repository: required(values, '--repository'),
    runId: Number(required(values, '--run-id')),
    sourceCommit: required(values, '--source-commit'),
    timeoutMs: Number(values.get('--timeout-seconds') ?? '3600') * 1000,
    intervalMs: Number(values.get('--interval-seconds') ?? '20') * 1000,
    log: (line) => process.stdout.write(`${line}\n`),
  });
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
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
