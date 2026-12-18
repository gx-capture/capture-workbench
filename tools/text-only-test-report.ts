/**
 * Reports tests that read implementation or documentation text and assert on
 * the raw text. Advisory only: findings are printed and the process exits 0.
 * A bad argument or a git failure exits 1.
 *
 * By default the scan is test files changed since the merge base with
 * `origin/main` (`--base <ref>`), plus uncommitted files. `--all` scans every
 * tracked and untracked test file instead.
 *
 * A finding is a `readFileSync` / `readFile`, `Path(...).read_text`, or chained
 * `open(...).read()` whose expression includes a path literal ending in
 * `.yml`, `.yaml`, `.md`, `.sh`, `.ps1`, `.ts`, `.mts`, `.js`, `.mjs`, `.py`,
 * `.rs`, `.toml`, or `.json`, followed in the same block by a raw-text
 * assertion (`assert.match`, `.match(`, `.includes(`, `.indexOf(`, `toContain`,
 * `toMatch`, `re.search`, `in content`, `.count(`) before a parse (`parse(`,
 * `JSON.parse`, `json.loads`, `yaml.safe_load`, `tomllib.loads`). A
 * `text-contract:` line comment with a reason on the line before the read
 * suppresses that read. On GitHub Actions (`GITHUB_ACTIONS=true`) each finding
 * is also a `::warning` annotation.
 *
 * Detection stays inside one file and does not follow helpers, fixtures, or
 * assertions defined in another file. A path held only in a variable is
 * invisible, and Rust `#[test]` modules are out of scope. A Python read at
 * column 0 is paired with assertions later in the file.
 */
import { spawnSync } from 'node:child_process';
import { readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { nulSeparatedPaths, statusPaths } from './dead-code-gate.ts';

const TEXT_EXTENSION = /\.(?:yaml|yml|mts|mjs|toml|json|ps1|md|sh|ts|js|py|rs)$/u;
const TEST_FILE = /(?:^|\/)(?:[^/]+\.(?:test|spec)\.(?:ts|mts)|test_[^/]+\.py|[^/]+_test\.py)$/u;
const READ_CALL = /\breadFile(?:Sync)?\s*\(|\.read_text\s*\(|\bopen\s*\(/gu;
const PARSED = /yaml\.safe_load\s*\(|tomllib\.loads\s*\(|json\.loads\s*\(|\bparse\s*\(/u;
const RAW_TEXT = /assert\.match\b|\.match\s*\(|\.includes\s*\(|\.indexOf\s*\(|\btoContain\b|\btoMatch\b|\bre\.search\b|\bin content\b|\.count\s*\(/u;
const TEXT_CONTRACT = /^\s*(?:\/\/|#)\s*text-contract:\s*\S/u;

export interface TextOnlyFinding {
  readonly path: string;
  readonly line: number;
  readonly read: string;
}

export interface ReportOptions {
  readonly all: boolean;
  readonly base: string;
}

function isTestFile(path: string): boolean {
  return TEST_FILE.test(path);
}

/** Test files named in NUL-separated git output plus porcelain status. */
export function testPathsIn(listed: string, status: string): string[] {
  const paths = [...nulSeparatedPaths(listed), ...statusPaths(status)];
  return [...new Set(paths.map((path) => path.replaceAll('\\', '/')))].filter(isTestFile).sort();
}

function commented(prefix: string): boolean {
  let quote: string | undefined;
  for (let i = 0; i < prefix.length; i += 1) {
    const char = prefix[i];
    if (quote) {
      if (char === '\\') { i += 1; continue; }
      if (char === quote) quote = undefined;
      continue;
    }
    if (char === '"' || char === "'" || char === '`') { quote = char; continue; }
    if (char === '/' && prefix[i + 1] === '/') return true;
    if (char === '#' && (i === 0 || /\s/u.test(prefix[i - 1] ?? ''))) return true;
  }
  return false;
}

function callEnd(source: string, openIndex: number): number {
  let depth = 0;
  let quote: string | undefined;
  for (let i = openIndex; i < source.length; i += 1) {
    const char = source[i];
    if (quote) {
      if (char === '\\') { i += 1; continue; }
      if (char === quote) quote = undefined;
      continue;
    }
    if (char === '"' || char === "'" || char === '`') { quote = char; continue; }
    if (char === '/' && source[i + 1] === '/') {
      const newline = source.indexOf('\n', i);
      if (newline < 0) return source.length;
      i = newline;
      continue;
    }
    if (char === '(') depth += 1;
    else if (char === ')') {
      depth -= 1;
      if (depth === 0) return i + 1;
    }
  }
  return source.length;
}

/** Start of the statement that contains `index`, so `Path("a.py").read_text()` keeps its literal. */
function expressionStart(source: string, index: number): number {
  let depth = 0;
  for (let i = index - 1; i >= 0; i -= 1) {
    const char = source[i];
    if (char === ')' || char === ']' || char === '}') depth += 1;
    else if (char === '(' || char === '[' || char === '{') depth = Math.max(0, depth - 1);
    else if (depth === 0 && (char === '\n' || char === ';')) return i + 1;
  }
  return 0;
}

function textPath(span: string): string | undefined {
  const quoted = /(['"`])([^'"`\n]*)\1/gu;
  let found: string | undefined;
  for (const match of span.matchAll(quoted)) {
    const value = match[2] ?? '';
    if (TEXT_EXTENSION.test(value)) found = value;
  }
  return found;
}

function lineNumber(source: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index; i += 1) if (source[i] === '\n') line += 1;
  return line;
}

function hasAllowance(source: string, lineStart: number): boolean {
  if (lineStart === 0) return false;
  const previousStart = source.lastIndexOf('\n', lineStart - 2) + 1;
  return TEXT_CONTRACT.test(source.slice(previousStart, lineStart - 1));
}

function assertsRaw(region: string): boolean {
  const assertion = region.search(RAW_TEXT);
  if (assertion < 0) return false;
  const parsed = region.search(PARSED);
  return parsed < 0 || parsed > assertion;
}

function pythonBlockEnd(source: string, lineStart: number): number {
  const lineEnd = source.indexOf('\n', lineStart);
  const first = source.slice(lineStart, lineEnd < 0 ? source.length : lineEnd);
  const indent = /^[ \t]*/u.exec(first)?.[0].length ?? 0;
  let cursor = lineEnd < 0 ? source.length : lineEnd + 1;
  while (cursor < source.length) {
    const next = source.indexOf('\n', cursor);
    const end = next < 0 ? source.length : next;
    const row = source.slice(cursor, end);
    const rowIndent = /^[ \t]*/u.exec(row)?.[0].length ?? 0;
    if (row.trim() !== '' && rowIndent < indent) return cursor;
    if (next < 0) return source.length;
    cursor = next + 1;
  }
  return source.length;
}

function braceBlockEnd(source: string, lineStart: number): number {
  let depth = 0;
  let base = 0;
  let quote: string | undefined;
  for (let i = 0; i < source.length; i += 1) {
    if (i === lineStart) base = depth;
    const char = source[i];
    if (quote) {
      if (char === '\\') { i += 1; continue; }
      if (char === quote) quote = undefined;
      continue;
    }
    if (char === '"' || char === "'" || char === '`') { quote = char; continue; }
    if (char === '/' && source[i + 1] === '/') {
      const newline = source.indexOf('\n', i);
      if (newline < 0) return source.length;
      i = newline;
      continue;
    }
    if (char === '{') depth += 1;
    else if (char === '}') {
      depth -= 1;
      if (i >= lineStart && depth < base) return i;
    }
  }
  return source.length;
}

function considerRead(file: string, source: string, match: RegExpExecArray, close: number): TextOnlyFinding | undefined {
  const index = match.index;
  const lineStart = source.lastIndexOf('\n', index - 1) + 1;
  if (match[0].startsWith('open') && !/^\s*\.read\s*\(/u.test(source.slice(close))) return undefined;
  if (commented(source.slice(lineStart, index))) return undefined;
  if (hasAllowance(source, lineStart)) return undefined;
  const read = textPath(source.slice(expressionStart(source, index), close));
  if (!read) return undefined;
  const end = file.endsWith('.py') ? pythonBlockEnd(source, lineStart) : braceBlockEnd(source, lineStart);
  if (!assertsRaw(source.slice(lineStart, end))) return undefined;
  return { path: file, line: lineNumber(source, lineStart), read };
}

export function findingsIn(file: string, source: string): TextOnlyFinding[] {
  const findings: TextOnlyFinding[] = [];
  READ_CALL.lastIndex = 0;
  for (let match = READ_CALL.exec(source); match; match = READ_CALL.exec(source)) {
    const close = callEnd(source, match.index + match[0].length - 1);
    const found = considerRead(file, source, match, close);
    if (found) findings.push(found);
    if (READ_CALL.lastIndex < close) READ_CALL.lastIndex = close;
  }
  return findings;
}

function formatFinding(finding: TextOnlyFinding): string {
  return `${finding.path}:${finding.line}: reads ${finding.read} and matches its raw text`;
}

export function renderFindings(findings: readonly TextOnlyFinding[], githubActions: boolean): string[] {
  const lines: string[] = [];
  for (const finding of findings) {
    const message = formatFinding(finding);
    lines.push(message);
    if (githubActions) lines.push(`::warning file=${finding.path},line=${finding.line}::${message}`);
  }
  return lines;
}

export function parseReportArgs(argv: readonly string[]): ReportOptions {
  let all = false;
  let base = 'origin/main';
  let sawBase = false;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i] ?? '';
    // pnpm passes the `--` that separates script arguments through.
    if (arg === '--') continue;
    if (arg === '--all') { all = true; continue; }
    if (arg === '--base') {
      const value = argv[i + 1];
      if (!value || value.startsWith('-')) throw new Error('--base needs a git ref, such as origin/main');
      base = value;
      sawBase = true;
      i += 1;
      continue;
    }
    throw new Error(`unknown argument ${arg}`);
  }
  if (all && sawBase) throw new Error('--all scans every test file and does not take --base');
  return { all, base };
}

function git(repoRoot: string, args: readonly string[]): string {
  const result = spawnSync('git', [...args], {
    cwd: repoRoot,
    encoding: 'utf8',
    maxBuffer: 16 * 1024 * 1024,
  });
  if (result.error) throw new Error(`git ${args[0]} failed: ${result.error.message}`);
  if (result.status !== 0) {
    const detail = (result.stderr ?? '').trim();
    throw new Error(`git ${args.join(' ')} failed with status ${result.status}${detail ? `: ${detail}` : ''}`);
  }
  return result.stdout;
}

function readIfFile(repoRoot: string, path: string): string | undefined {
  const absolute = resolve(repoRoot, path);
  try {
    if (!statSync(absolute).isFile()) return undefined;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined;
    throw error;
  }
  return readFileSync(absolute, 'utf8');
}

function filesToScan(repoRoot: string, options: ReportOptions): string[] {
  if (options.all) {
    return testPathsIn(
      git(repoRoot, ['ls-files', '-z']),
      git(repoRoot, ['status', '--porcelain=v1', '-z', '--untracked-files=all']),
    );
  }
  return testPathsIn(
    git(repoRoot, ['diff', '--name-only', '-z', '--no-renames', `${options.base}...HEAD`]),
    git(repoRoot, ['status', '--porcelain=v1', '-z', '--untracked-files=all']),
  );
}

function runReport(repoRoot: string, argv: readonly string[], env: NodeJS.ProcessEnv): number {
  const options = parseReportArgs(argv);
  const findings: TextOnlyFinding[] = [];
  for (const path of filesToScan(repoRoot, options)) {
    const source = readIfFile(repoRoot, path);
    if (source !== undefined) findings.push(...findingsIn(path, source));
  }
  for (const line of renderFindings(findings, env['GITHUB_ACTIONS'] === 'true')) console.log(line);
  return 0;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = runReport(resolve(import.meta.dirname, '..'), process.argv.slice(2), process.env);
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
    process.exitCode = 1;
  }
}
