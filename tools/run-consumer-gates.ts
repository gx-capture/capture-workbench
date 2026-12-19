import { spawnSync } from 'node:child_process';
import { mkdir, readdir, readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

import {
  aggregateConsumerGateResults,
  requiredConsumerGates,
  sha256File,
  verifyCandidateManifest,
  verifyConsumerGateResult,
  writeConsumerGateLedger,
  type ConsumerGate,
  type ConsumerGateResult,
} from './consumer-gate.ts';
import { verifyContractImpact } from './classify-release-contract.ts';
import { verifyCandidateVerificationSummary } from './release/candidate-verification-summary.ts';

type WorkflowRun = {
  readonly id?: unknown;
  readonly workflow_id?: unknown;
  readonly path?: unknown;
  readonly status?: unknown;
  readonly conclusion?: unknown;
  readonly head_branch?: unknown;
  readonly created_at?: unknown;
};

function parseArguments(args: readonly string[]): Map<string, string> {
  const values = new Map<string, string>();
  for (let index = 0; index < args.length; index += 2) {
    const name = args[index];
    const value = args[index + 1];
    if (!name?.startsWith('--') || !value || values.has(name)) {
      throw new Error('Arguments must be unique --name value pairs.');
    }
    values.set(name, value);
  }
  return values;
}

function required(values: Map<string, string>, name: string): string {
  const value = values.get(name);
  if (!value) throw new Error(`Missing required argument: ${name}.`);
  return value;
}

function ghJson(endpoint: string): unknown {
  const result = spawnSync('gh', ['api', endpoint], {
    encoding: 'utf8',
    env: { ...process.env },
    shell: false,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(
      `gh api failed (${result.status}): ${result.stderr.replace(/(?:gh[pousr]_[A-Za-z0-9_-]+|github_pat_[A-Za-z0-9_-]+) /gu, '[REDACTED] ')}`,
    );
  }
  return JSON.parse(result.stdout);
}

function ghRequest(args: readonly string[]): void {
  const result = spawnSync('gh', ['api', ...args], {
    encoding: 'utf8',
    env: { ...process.env },
    shell: false,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`gh api request failed (${result.status}).`);
}

function sleep(milliseconds: number): Promise<void> {
  return new Promise((resolvePromise) =>
    setTimeout(resolvePromise, milliseconds),
  );
}

export function isMatchingDispatchedRun(
  run: WorkflowRun,
  options: {
    readonly workflowId: number;
    readonly workflowPath: string;
    readonly ref: string;
    readonly beforeIds: ReadonlySet<number>;
    readonly claimedIds: ReadonlySet<number>;
    readonly notBefore: number;
  },
): boolean {
  const createdAt =
    typeof run.created_at === 'string'
      ? Date.parse(run.created_at)
      : Number.NaN;
  return (
    Number.isSafeInteger(run.id) &&
    !options.beforeIds.has(run.id as number) &&
    !options.claimedIds.has(run.id as number) &&
    run.workflow_id === options.workflowId &&
    run.path === options.workflowPath &&
    run.head_branch === options.ref &&
    Number.isFinite(createdAt) &&
    createdAt >= options.notBefore - 10_000
  );
}

async function findRun(
  gate: ConsumerGate,
  workflowId: number,
  ref: string,
  beforeIds: Set<number>,
  notBefore: number,
  claimedIds: ReadonlySet<number>,
): Promise<WorkflowRun> {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    const response = ghJson(
      `repos/${gate.repository}/actions/workflows/${workflowId}/runs?branch=${encodeURIComponent(ref)}&event=workflow_dispatch&per_page=100`,
    ) as { workflow_runs?: readonly WorkflowRun[] };
    const candidates = (response.workflow_runs ?? []).filter((run) =>
      isMatchingDispatchedRun(run, {
        workflowId,
        workflowPath: gate.workflowPath,
        ref,
        beforeIds,
        claimedIds,
        notBefore,
      }),
    );
    const [match] = candidates;
    if (candidates.length === 1 && match) return match;
    if (candidates.length > 1)
      throw new Error(
        `Multiple new runs matched ${gate.name}; refusing ambiguous gate tracking.`,
      );
    await sleep(5_000);
  }
  throw new Error(
    `Consumer workflow run for ${gate.name} was not discoverable after dispatch.`,
  );
}

async function waitForRun(
  gate: ConsumerGate,
  run: WorkflowRun,
): Promise<WorkflowRun> {
  const runId = run.id;
  if (!Number.isSafeInteger(runId))
    throw new Error(`Consumer workflow run ID for ${gate.name} is invalid.`);
  const deadline = Date.now() + 90 * 60_000;
  while (Date.now() < deadline) {
    const current = ghJson(
      `repos/${gate.repository}/actions/runs/${runId}`,
    ) as WorkflowRun;
    if (current.status === 'completed') {
      if (current.conclusion !== 'success') {
        throw new Error(
          `Consumer workflow ${gate.name} concluded ${String(current.conclusion)}.`,
        );
      }
      return current;
    }
    await sleep(10_000);
  }
  throw new Error(
    `Consumer workflow ${gate.name} did not complete before the timeout.`,
  );
}

async function downloadResult(
  gate: ConsumerGate,
  runId: number,
  directory: string,
): Promise<string> {
  await mkdir(directory, { recursive: true });
  const result = spawnSync(
    'gh',
    [
      'run',
      'download',
      String(runId),
      '--repo',
      gate.repository,
      '--name',
      'consumer-gate-result-v1',
      '--dir',
      directory,
    ],
    {
      encoding: 'utf8',
      env: { ...process.env },
      shell: false,
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  );
  if (result.error) throw result.error;
  if (result.status !== 0)
    throw new Error(`Consumer gate result download failed for ${gate.name}.`);
  const names = await readdir(directory, { recursive: true });
  const matches = names.filter(
    (name) => name === 'consumer-gate-result-v1.json',
  );
  const [match] = matches;
  if (matches.length !== 1 || !match)
    throw new Error(`Expected exactly one result file for ${gate.name}.`);
  return join(directory, match);
}

type DispatchContext = {
  readonly producerRepository: string;
  readonly producerRunId: number;
  readonly candidateId: string;
  readonly candidateManifestSha256: string;
  readonly sourceCommit: string;
  readonly releaseVersion: string;
  readonly contractClassification: string;
};

type CollectContext = {
  readonly outputDirectory: string;
  readonly candidateId: string;
  readonly candidateManifestSha256: string;
};

type CollectedGateResult = {
  readonly result: ConsumerGateResult;
  readonly digest: {
    readonly consumerRepository: string;
    readonly workflowRunId: number;
    readonly sha256: string;
  };
};

async function dispatchGate(
  gate: ConsumerGate,
  context: DispatchContext,
  claimedIds: ReadonlySet<number>,
): Promise<WorkflowRun> {
  const workflow = ghJson(
    `repos/${gate.repository}/actions/workflows/${encodeURIComponent(gate.workflowPath)}`,
  ) as { id?: unknown; path?: unknown; state?: unknown };
  if (
    !Number.isSafeInteger(workflow.id) ||
    workflow.path !== gate.workflowPath ||
    workflow.state !== 'active'
  ) {
    throw new Error(
      `Consumer workflow is missing or inactive: ${gate.repository}/${gate.workflowPath}.`,
    );
  }
  const workflowId = workflow.id as number;
  const beforeRuns = ghJson(
    `repos/${gate.repository}/actions/workflows/${workflowId}/runs?branch=${encodeURIComponent(gate.ref)}&event=workflow_dispatch&per_page=100`,
  ) as { workflow_runs?: readonly WorkflowRun[] };
  const beforeIds = new Set(
    (beforeRuns.workflow_runs ?? []).flatMap((run) =>
      Number.isSafeInteger(run.id) ? [run.id as number] : [],
    ),
  );
  const dispatchedAt = Date.now();
  ghRequest([
    '--method',
    'POST',
    `repos/${gate.repository}/actions/workflows/${workflowId}/dispatches`,
    '-f',
    `ref=${gate.ref}`,
    '-f',
    `inputs[producer_repository]=${context.producerRepository}`,
    '-f',
    `inputs[producer_run_id]=${context.producerRunId}`,
    '-f',
    `inputs[candidate_id]=${context.candidateId}`,
    '-f',
    `inputs[candidate_manifest_sha256]=${context.candidateManifestSha256}`,
    '-f',
    `inputs[source_commit]=${context.sourceCommit}`,
    '-f',
    `inputs[release_version]=${context.releaseVersion}`,
    '-f',
    `inputs[contract_classification]=${context.contractClassification}`,
  ]);
  return findRun(
    gate,
    workflowId,
    gate.ref,
    beforeIds,
    dispatchedAt,
    claimedIds,
  );
}

async function collectGateResult(
  gate: ConsumerGate,
  run: WorkflowRun,
  context: CollectContext,
): Promise<CollectedGateResult> {
  const completed = await waitForRun(gate, run);
  const workflowRunId = completed.id as number;
  const resultDirectory = join(
    context.outputDirectory,
    `consumer-gate-${gate.name}`,
  );
  const resultPath = await downloadResult(gate, workflowRunId, resultDirectory);
  const result = verifyConsumerGateResult(
    JSON.parse(await readFile(resultPath, 'utf8')) as unknown,
    {
      repository: gate.repository,
      workflowPath: gate.workflowPath,
      workflowRunId,
      candidateId: context.candidateId,
      candidateManifestSha256: context.candidateManifestSha256,
    },
  );
  return {
    result,
    digest: {
      consumerRepository: gate.repository,
      workflowRunId,
      sha256: await sha256File(resultPath),
    },
  };
}

export async function settleConsumerGates<
  G extends { readonly name: string },
  T,
>(
  gates: readonly G[],
  waitAndCollect: (gate: G) => Promise<T>,
): Promise<T[]> {
  const settled = await Promise.allSettled(
    gates.map((gate) => waitAndCollect(gate)),
  );
  if (settled.length !== gates.length) {
    throw new Error(
      `Expected ${gates.length} settled consumer gate results, got ${settled.length}.`,
    );
  }
  const failures: Array<{ name: string; message: string }> = [];
  const results: T[] = [];
  for (let index = 0; index < settled.length; index += 1) {
    const outcome = settled[index];
    const gate = gates[index];
    if (!outcome || !gate) {
      throw new Error(
        `Missing consumer gate or settled outcome at index ${index}.`,
      );
    }
    if (outcome.status === 'fulfilled') {
      results.push(outcome.value);
    } else {
      const message =
        outcome.reason instanceof Error
          ? outcome.reason.message
          : String(outcome.reason);
      failures.push({ name: gate.name, message });
    }
  }
  if (failures.length > 0) {
    const names = failures.map((failure) => failure.name).join(', ');
    const details = failures
      .map((failure) => `${failure.name}: ${failure.message}`)
      .join('; ');
    throw new Error(`Consumer gate(s) failed (${names}): ${details}`);
  }
  return results;
}

export async function runConsumerGates<
  G extends { readonly name: string },
  R extends { readonly id?: unknown },
  Res,
  Dig,
>({
  gates,
  dispatch,
  collect,
  writeLedger,
}: {
  readonly gates: readonly G[];
  readonly dispatch: (
    gate: G,
    claimedIds: ReadonlySet<number>,
  ) => Promise<R>;
  readonly collect: (
    gate: G,
    run: R,
  ) => Promise<{ readonly result: Res; readonly digest: Dig }>;
  readonly writeLedger: (
    results: readonly Res[],
    digests: readonly Dig[],
  ) => Promise<void>;
}): Promise<void> {
  const dispatched: Array<{
    readonly name: string;
    readonly gate: G;
    readonly run: R;
  }> = [];
  const claimedIds = new Set<number>();
  for (const gate of gates) {
    const run = await dispatch(gate, new Set(claimedIds));
    if (Number.isSafeInteger(run.id)) {
      claimedIds.add(run.id as number);
    }
    dispatched.push({ name: gate.name, gate, run });
  }
  const collected = await settleConsumerGates(dispatched, ({ gate, run }) =>
    collect(gate, run),
  );
  const results = collected.map((entry) => entry.result);
  const digests = collected.map((entry) => entry.digest);
  await writeLedger(results, digests);
}

async function main(): Promise<void> {
  const values = parseArguments(process.argv.slice(2));
  const configPath = resolve(required(values, '--config'));
  const candidate = resolve(required(values, '--candidate'));
  const candidateId = required(values, '--candidate-id');
  const candidateManifestSha256 = required(
    values,
    '--candidate-manifest-sha256',
  );
  const sourceCommit = required(values, '--source-commit');
  const releaseVersion = required(values, '--release-version');
  const producerRepository = required(values, '--producer-repository');
  const producerRunId = Number(required(values, '--producer-run-id'));
  const output = resolve(required(values, '--output'));
  if (!Number.isSafeInteger(producerRunId) || producerRunId < 1)
    throw new Error('Producer run ID is invalid.');
  const manifest = await verifyCandidateManifest(candidate, {
    candidateId,
    candidateManifestSha256,
    sourceCommit,
    releaseVersion,
  });
  verifyCandidateVerificationSummary(
    candidate,
    manifest,
    candidateManifestSha256,
  );
  const contractSnapshotPath = join(
    candidate,
    'contracts',
    'contract-snapshot.json',
  );
  const contractImpact = verifyContractImpact(
    JSON.parse(
      await readFile(join(candidate, 'contract-impact.json'), 'utf8'),
    ) as unknown,
    {
      candidateId,
      candidateSnapshotSha256: await sha256File(contractSnapshotPath),
    },
  );
  const contractClassification = contractImpact.classification;
  const gates = requiredConsumerGates(
    JSON.parse(await readFile(configPath, 'utf8')) as unknown,
    contractClassification,
  );
  const producerRun = ghJson(
    `repos/${producerRepository}/actions/runs/${producerRunId}`,
  ) as WorkflowRun;
  if (
    producerRun.status !== 'completed' ||
    producerRun.conclusion !== 'success' ||
    producerRun.path !== '.github/workflows/release-candidate.yml'
  ) {
    throw new Error(
      'Producer candidate workflow has not completed successfully.',
    );
  }
  const outputDirectory = resolve(output, '..');
  await runConsumerGates({
    gates,
    dispatch: (gate, claimedIds) =>
      dispatchGate(
        gate,
        {
          producerRepository,
          producerRunId,
          candidateId,
          candidateManifestSha256,
          sourceCommit,
          releaseVersion,
          contractClassification,
        },
        claimedIds,
      ),
    collect: (gate, run) =>
      collectGateResult(gate, run, {
        outputDirectory,
        candidateId,
        candidateManifestSha256,
      }),
    writeLedger: (results, resultDigests) =>
      writeConsumerGateLedger(
        output,
        aggregateConsumerGateResults(
          results,
          candidateId,
          candidateManifestSha256,
          contractClassification,
          resultDigests,
        ),
      ),
  });
  process.stdout.write(`Consumer gate ledger written to ${output}.\n`);
}

if (
  process.argv[1] &&
  pathToFileURL(resolve(process.argv[1])).href === import.meta.url
) {
  main().catch((error: unknown) => {
    process.stderr.write(
      `${error instanceof Error ? error.message : String(error)}\n`,
    );
    process.exitCode = 1;
  });
}
