/**
 * Dead-code ratchet: knip (TypeScript), vulture (Python) and a Rust
 * `allow(dead_code)` freeze. The same script runs in tag-check, LAW,
 * capture-workbench and cert-prep; only the CONFIG block differs.
 *
 * Why a ratchet: removing every finding at once would block all work, so
 * the known findings live in `tools/quality/dead-code-baseline.json`. This
 * gate fails only on findings NOT in the baseline (new dead code). With
 * `--ci` it also fails on baseline entries that no longer occur, so the
 * baseline can only shrink.
 *
 * Passes:
 * - `default`: knip, everything reachable from any entry, tests included.
 * - `production`: knip with only production entries (`!` in knip.json).
 *   Code that only tests still reference shows up here. Keep production
 *   (`!`) and non-production project globs in knip.json disjoint, or knip
 *   silently drops the overlap from the production pass.
 * - `python`: vulture over each target's `src` without tests, so a method
 *   only tests call is reported too. Library targets (published APIs) only
 *   count high-confidence findings.
 * - `rust`: rustc already warns on dead code; the escape hatch is
 *   `#[allow(dead_code)]`, so every such attribute is frozen and a new one
 *   fails. Code only tests use belongs under `#[cfg(test)]`, not behind
 *   `cfg_attr(not(test), allow(dead_code))`.
 *
 * Usage (from the repo root):
 *   node <this file>            # check
 *   node <this file> --ci       # check; a stale baseline fails too
 *   node <this file> --update   # rewrite the baseline
 *   node <this file> --hook     # Claude Code Stop hook (.claude/settings.json)
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

interface PythonTarget {
  /** Directory whose uv environment has vulture (a dev dependency there). */
  cwd: string;
  /** Source paths relative to `cwd`; tests are deliberately not included. */
  paths: string[];
  /** Published library: its public API is used by consumers, so only 80%+ findings count. */
  library: boolean;
}

interface GateConfig {
  /** Repo root relative to this file's directory. */
  repoRoot: string;
  pythonTargets: PythonTarget[];
  rust: boolean;
}

// ---- CONFIG (per repository) -------------------------------------------
const CONFIG: GateConfig = {
  repoRoot: '..',
  pythonTargets: [
    { cwd: 'packages/capture-runtime', paths: ['src'], library: false },
    {
      cwd: 'packages/capture-runtime-client-python',
      paths: ['src'],
      library: true,
    },
  ],
  rust: true,
};
// -------------------------------------------------------------------------

export type GateMode = 'default' | 'production' | 'python' | 'rust';

/** Issue types the production pass reports; its binaries are false positives from project.json test targets. */
const PRODUCTION_ISSUE_TYPES = [
  'files',
  'dependencies',
  'exports',
  'types',
  'nsExports',
  'nsTypes',
  'enumMembers',
  'duplicates',
];

/**
 * FastAPI routes, pydantic validators, pytest fixtures and methods marked
 * `@typing.override` (a base class such as logging.Handler calls them) are
 * called by the framework, never by our code.
 */
const VULTURE_IGNORE_DECORATORS = [
  '@router.*',
  '@app.*',
  '@*.get',
  '@*.post',
  '@*.put',
  '@*.patch',
  '@*.delete',
  '@field_validator',
  '@model_validator',
  '@pytest.fixture',
  '@override',
];

/**
 * Symbols vulture cannot see a caller for: contract models walked dynamically,
 * package lazy exports, CLI entrypoints under `scripts/`, and `io.RawIOBase`
 * protocol methods called by `zipfile`.
 */
export const VULTURE_IGNORE_NAMES = [
  // Walked dynamically by `scripts/generate_contracts.py` and published in client SDKs.
  'OcrProvenanceStatus',
  'StructuringModelInstallations',
  // Python protocol hook: the package's lazy exports in `capture_runtime/__init__.py` and attribute proxies.
  '__getattr__',
  // Called by CLI `scripts/worker_archive.py`.
  'split_archive',
  // Called by CLI `scripts/derive_vertical_reader_models.py`.
  'verify_vertical_reader_files',
  // Called by CLIs `scripts/build_release_artifacts.py` and `scripts/build_core_release_artifacts.py`.
  'build_release_artifacts',
  // Called by CLI `scripts/generate_schema.py`.
  'write_capture_document_schema',
  // `io.RawIOBase` protocol methods of `JoinedParts`, called by `zipfile`.
  'readable',
  'seekable',
  'tell',
];

/** Generated contracts and vendored third-party code are not ours to trim. */
const VULTURE_EXCLUDE = [
  '*/generated/*',
  '*/_vendor/*',
  '*generated_models.py',
];

/**
 * vulture flags every pydantic/dataclass field as an "unused variable" at
 * 60%, so variables and attributes count only at the 80%+ level it reserves
 * for genuinely unused locals. Functions, methods, classes, properties and
 * imports count from 60%, where "only tests call it" lands.
 */
const VULTURE_LOW_CONFIDENCE_KINDS = new Set([
  'function',
  'method',
  'class',
  'property',
  'import',
]);

interface KnipIssueRow {
  file: string;
  [issueType: string]: unknown;
}

interface KnipJsonReport {
  issues: KnipIssueRow[];
}

/**
 * Flattens a knip JSON report into stable, line-number-free keys
 * (`mode|type|file|symbol`) so edits that only shift lines are not new.
 */
export function flattenKnipReport(
  report: KnipJsonReport,
  mode: GateMode,
): string[] {
  const keys = new Set<string>();
  for (const row of report.issues) {
    for (const [issueType, value] of Object.entries(row)) {
      if (issueType === 'file') continue;
      for (const name of issueNames(value)) {
        keys.add(`${mode}|${issueType}|${row.file}|${name}`);
      }
    }
  }
  return [...keys].sort();
}

function issueNames(value: unknown): string[] {
  const entries = Array.isArray(value)
    ? value
    : value && typeof value === 'object'
      ? Object.values(value)
      : [];
  return entries.flatMap((entry): string[] => {
    // `duplicates` rows are arrays of {name} describing one duplicate group.
    if (Array.isArray(entry)) {
      return [
        entry
          .map((item) => String((item as { name?: unknown }).name))
          .sort()
          .join('+'),
      ];
    }
    if (entry && typeof entry === 'object' && 'name' in entry) {
      return [String((entry as { name: unknown }).name)];
    }
    return [];
  });
}

/** Gives the n-th repeat of a key an ordinal (`x#2`) so a second identical finding still counts as new. */
export function numbered(keys: string[]): string[] {
  const seen = new Map<string, number>();
  return keys.map((key) => {
    const count = (seen.get(key) ?? 0) + 1;
    seen.set(key, count);
    return count === 1 ? key : `${key}#${count}`;
  });
}

const VULTURE_LINE =
  /^(?<file>.+?):\d+: (?:unused (?<kind>\w+) '(?<name>[^']+)'|(?<other>unreachable code|redundant if-condition)[^(]*)\s*\((?<confidence>\d+)% confidence/;

/**
 * Parses vulture's text output into line-free keys. `cwd` is the directory
 * vulture ran in, relative to the repo root; reported paths are resolved
 * against it.
 */
export function parseVultureOutput(
  output: string,
  cwd: string,
  library = false,
): string[] {
  const keys: string[] = [];
  for (const line of output.split(/\r?\n/)) {
    const match = VULTURE_LINE.exec(line.trim());
    if (!match?.groups) continue;
    const { kind, name, other } = match.groups;
    const confidence = Number(match.groups.confidence);
    const issueKind = kind ?? other.replace(/ /g, '-');
    if (
      confidence < 80 &&
      (library || !VULTURE_LOW_CONFIDENCE_KINDS.has(issueKind))
    ) {
      continue;
    }
    const file = posix.normalize(
      `${cwd}/${match.groups.file.replace(/\\/g, '/')}`,
    );
    keys.push(`python|${issueKind}|${file}|${name ?? issueKind}`);
  }
  return numbered(keys).sort();
}

/** Parses `git grep -n 'allow(dead_code)'` output into one key per attribute. */
export function parseRustAllows(gitGrepOutput: string): string[] {
  const keys = gitGrepOutput
    .split(/\r?\n/)
    .map((line) => /^(?<file>[^:]+):\d+:/.exec(line)?.groups?.file)
    .filter((file): file is string => Boolean(file))
    .map((file) => `rust|allow-dead-code|${file}|allow(dead_code)`);
  return numbered(keys).sort();
}

export interface RatchetResult<Entry = string> {
  added: Entry[];
  stale: Entry[];
  worsened?: { current: Entry; previous: Entry }[];
}

export function compareWithBaseline<Entry>(
  current: Entry[],
  baseline: Entry[],
): RatchetResult<Entry> {
  const baselineSet = new Set(baseline);
  const currentSet = new Set(current);
  return {
    added: current.filter((key) => !baselineSet.has(key)),
    stale: baseline.filter((key) => !currentSet.has(key)),
  };
}

/**
 * Something unused everywhere shows up in both knip passes; keep only the
 * default key, so a `production` key always means "only tests still use it".
 */
export function mergeModes(
  defaultKeys: string[],
  productionKeys: string[],
): string[] {
  const unusedEverywhere = new Set(
    defaultKeys.map((key) => key.slice('default|'.length)),
  );
  const testOnly = productionKeys.filter(
    (key) => !unusedEverywhere.has(key.slice('production|'.length)),
  );
  return [...defaultKeys, ...testOnly].sort();
}

const SCOPE_LABEL: Record<string, string> = {
  production: ' (only tests use it)',
  python: ' (python; unused outside tests)',
  rust: ' (rust; remove the attribute and the dead code it hides)',
};

export function formatKey(key: string): string {
  const [mode, issueType, file, name] = key.split('|');
  const where = name === file ? file : `${file} :: ${name}`;
  return `  - [${issueType}]${SCOPE_LABEL[mode] ?? ''} ${where}`;
}

/** Code paths whose changes can create or remove dead code. */
const CODE_CHANGE =
  /\.(ts|mts|cts|js|mjs|cjs|html|py|rs)$|(^|\/)(package|knip)\.json$|(^|\/)(pyproject|Cargo)\.toml$/;

export function touchesCode(gitPaths: string[]): boolean {
  return gitPaths.some((path) => CODE_CHANGE.test(path.trim()));
}

function runKnip(repoRoot: string, mode: 'default' | 'production'): string[] {
  const knipBin = join(repoRoot, 'node_modules', 'knip', 'bin', 'knip.js');
  if (!existsSync(knipBin)) {
    throw new Error(
      `knip is not installed (${knipBin} is missing). Run \`pnpm install\` first.`,
    );
  }
  const args = [knipBin, '--reporter', 'json', '--no-progress'];
  if (mode === 'production') {
    args.push('--production', '--include', PRODUCTION_ISSUE_TYPES.join(','));
  }
  const result = spawnSync(process.execPath, args, {
    cwd: repoRoot,
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
  });
  // knip exits 1 when it finds issues; anything else is a crash.
  if (result.status !== 0 && result.status !== 1) {
    throw new Error(
      `knip (${mode}) failed with status ${result.status}:\n${result.stderr}`,
    );
  }
  if (!result.stdout.trim()) {
    throw new Error(
      `knip (${mode}) printed no report (status ${result.status}). Is the workspace installed (\`pnpm install\`)?\n${result.stderr}`,
    );
  }
  return flattenKnipReport(JSON.parse(result.stdout) as KnipJsonReport, mode);
}

export function vultureArgs(target: PythonTarget): string[] {
  return [
    'run',
    '--locked',
    'vulture',
    ...target.paths,
    '--min-confidence',
    '60',
    '--exclude',
    VULTURE_EXCLUDE.join(','),
    '--ignore-decorators',
    VULTURE_IGNORE_DECORATORS.join(','),
    '--ignore-names',
    VULTURE_IGNORE_NAMES.join(','),
  ];
}

function runVulture(repoRoot: string, target: PythonTarget): string[] {
  const result = spawnSync('uv', vultureArgs(target), {
    cwd: join(repoRoot, target.cwd),
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
  });
  // vulture exits 3 when it finds dead code; anything else is a crash.
  if (result.status !== 0 && result.status !== 3) {
    throw new Error(
      `vulture (${target.cwd}) did not run (status ${result.status}). Is uv installed, and is vulture a dev dependency there (\`uv sync\`)?\n${result.stderr}${result.error ?? ''}`,
    );
  }
  return parseVultureOutput(result.stdout, target.cwd, target.library);
}

function runRustAllows(repoRoot: string): string[] {
  const result = spawnSync(
    'git',
    ['grep', '-n', '-F', 'allow(dead_code)', '--', '*.rs'],
    { cwd: repoRoot, encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 },
  );
  // git grep exits 1 when nothing matches.
  if (result.status !== 0 && result.status !== 1) {
    throw new Error(
      `git grep failed with status ${result.status}:\n${result.stderr}`,
    );
  }
  return parseRustAllows(result.stdout);
}

function collect(repoRoot: string): string[] {
  return [
    ...mergeModes(
      runKnip(repoRoot, 'default'),
      runKnip(repoRoot, 'production'),
    ),
    ...CONFIG.pythonTargets.flatMap((target) => runVulture(repoRoot, target)),
    ...(CONFIG.rust ? runRustAllows(repoRoot) : []),
  ].sort();
}

// The listing names every untracked file, so it can pass Node's default 1 MiB
// buffer; an overflow would make the hooks see a clean tree.
function gitOutput(repoRoot: string, args: string[]): string {
  const result = spawnSync('git', args, {
    cwd: repoRoot,
    encoding: 'utf8',
    maxBuffer: 16 * 1024 * 1024,
  });
  return result.status === 0 ? result.stdout : '';
}

/**
 * Parses `git status --porcelain=v1 -z --untracked-files=all` output into
 * repo-relative paths, including both sides of renames and copies.
 */
export function statusPaths(output: string): string[] {
  const entries = output.split('\0');
  const paths: string[] = [];
  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i];
    if (entry.length < 4) continue;
    paths.push(entry.slice(3));
    // A rename or copy is followed by its source path.
    if (/[RC]/u.test(entry.slice(0, 2))) {
      const source = entries[(i += 1)];
      if (source) paths.push(source);
    }
  }
  return paths;
}

/**
 * Parses NUL-separated `git diff --name-only -z` output into repo-relative
 * paths, as git stores them (never quoted).
 */
export function nulSeparatedPaths(output: string): string[] {
  return output.split('\0').filter(Boolean);
}

/** One ratchet: a collector of stable keys and the baseline that freezes them. */
export interface Ratchet<Entry = string> {
  /** Message prefix: `<label> gate:` and `<label> baseline written`. */
  label: string;
  /** Singular noun for one key, such as `finding`. */
  noun: string;
  /** Baseline path relative to the repo root. */
  baseline: string;
  /** Script that owns the baseline, relative to the repo root (for the `--update` hint). */
  script: string;
  collect: (repoRoot: string) => Entry[];
  formatKey: (key: Entry) => string;
  compare?: (current: Entry[], baseline: Entry[]) => RatchetResult<Entry>;
  formatWorsened?: (current: Entry, previous: Entry) => string;
  /** Printed after the list of new keys: how to fix them. */
  fixHint: string[];
}

export function writeRatchetBaseline<Entry>(
  repoRoot: string,
  ratchet: Ratchet<Entry>,
): number {
  const current = ratchet.collect(repoRoot);
  writeFileSync(
    join(repoRoot, ratchet.baseline),
    `${JSON.stringify(current, null, 2)}\n`,
  );
  console.log(
    `${ratchet.label} baseline written: ${current.length} known ${ratchet.noun}s`,
  );
  return 0;
}

export function checkRatchet<Entry>(
  repoRoot: string,
  ratchet: Ratchet<Entry>,
  ci: boolean,
): number {
  const { label, noun } = ratchet;
  const baselinePath = join(repoRoot, ratchet.baseline);
  const current = ratchet.collect(repoRoot);
  const baseline = existsSync(baselinePath)
    ? (JSON.parse(readFileSync(baselinePath, 'utf8')) as Entry[])
    : [];
  const { added, stale, worsened = [] } = (ratchet.compare ?? compareWithBaseline)(
    current,
    baseline,
  );

  if (added.length > 0) {
    console.error(
      [
        `${label} gate: ${added.length} new ${noun}(s) not in the baseline:`,
        ...added.map(ratchet.formatKey),
        '',
        ...ratchet.fixHint,
      ].join('\n'),
    );
  }
  if (stale.length > 0) {
    console.error(
      [
        `${label} gate: ${stale.length} baseline ${noun}(s) are gone. Shrink the baseline:`,
        `  node ${ratchet.script} --update`,
        ...stale.map(ratchet.formatKey),
      ].join('\n'),
    );
  }
  if (worsened.length > 0) {
    console.error(
      [
        `${label} gate: ${worsened.length} baseline ${noun}(s) worsened:`,
        ...worsened.map(({ current, previous }) =>
          ratchet.formatWorsened?.(current, previous) ?? ratchet.formatKey(current),
        ),
        '',
        ...ratchet.fixHint,
      ].join('\n'),
    );
  }
  if (added.length > 0 || worsened.length > 0) return 1;
  if (stale.length > 0 && ci) return 1;
  console.log(`${label} gate: OK (${current.length} known ${noun}s, none new)`);
  return 0;
}

const DEAD_CODE: Ratchet = {
  label: 'dead-code',
  noun: 'finding',
  baseline: 'tools/quality/dead-code-baseline.json',
  script: 'tools/dead-code-gate.ts',
  collect,
  formatKey,
  fixHint: [
    'Fix: delete the unused code (or its leftover export/dependency).',
    'If it is used in a way the tool cannot see (a CLI entry, DI by string,',
    'a framework callback), add a knip.json entry or a vulture decorator',
    'ignore in this script; never add new dead code to the baseline.',
  ],
};

/**
 * Parses the Stop hook payload. Empty or malformed input counts as a normal
 * stop (`stop_hook_active` false).
 */
export function parseHookPayload(raw: string): { stop_hook_active?: boolean } {
  try {
    const parsed: unknown = JSON.parse(raw || '{}');
    return parsed && typeof parsed === 'object'
      ? (parsed as { stop_hook_active?: boolean })
      : {};
  } catch {
    return {};
  }
}

/**
 * Reads the Stop hook payload from stdin as a stream. `readFileSync(0)` can
 * throw EAGAIN on a non-blocking pipe (Linux/WSL) before Claude Code has
 * written the payload, which would lose `stop_hook_active` and loop the hook.
 */
export async function readHookPayload(): Promise<{
  stop_hook_active?: boolean;
}> {
  if (process.stdin.isTTY) return {};
  let raw = '';
  for await (const chunk of process.stdin) raw += String(chunk);
  return parseHookPayload(raw);
}

/** Paths this checkout changed: uncommitted, or in commits not on the upstream. */
export function changedPaths(repoRoot: string): string[] {
  return [
    ...statusPaths(
      gitOutput(repoRoot, [
        'status',
        '--porcelain=v1',
        '-z',
        '--untracked-files=all',
      ]),
    ),
    ...nulSeparatedPaths(
      gitOutput(repoRoot, [
        'diff',
        '--name-only',
        '-z',
        '--no-renames',
        '@{upstream}...HEAD',
      ]),
    ),
  ];
}

/**
 * Claude Code Stop hook. Runs only when this checkout has code changes
 * (uncommitted, or commits not on the upstream), so chat-only turns and
 * other people's debt never block a stop. Exit 2 shows stderr to the model
 * and keeps it working; `stop_hook_active` means it already had one round of
 * feedback, so it may stop (no loops).
 */
async function runAsStopHook(repoRoot: string): Promise<number> {
  const payload = await readHookPayload();
  if (payload.stop_hook_active) return 0;
  if (!touchesCode(changedPaths(repoRoot))) return 0;
  return checkRatchet(repoRoot, DEAD_CODE, false) === 0 ? 0 : 2;
}

export async function main(argv: string[]): Promise<number> {
  const repoRoot = resolve(
    dirname(fileURLToPath(import.meta.url)),
    CONFIG.repoRoot,
  );
  if (argv.includes('--hook')) return runAsStopHook(repoRoot);
  if (argv.includes('--update'))
    return writeRatchetBaseline(repoRoot, DEAD_CODE);
  return checkRatchet(repoRoot, DEAD_CODE, argv.includes('--ci'));
}

if (
  process.argv[1] &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  process.exitCode = await main(process.argv.slice(2));
}
