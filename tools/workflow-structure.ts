/** Parsed GitHub Actions workflow jobs, steps, and shell commands. */
import { parse } from 'yaml';

export interface WorkflowInput {
  readonly description?: string;
  readonly required?: boolean;
  readonly type?: string;
  readonly default?: string;
  readonly options?: readonly string[];
}

export interface WorkflowStep {
  readonly name?: string;
  readonly id?: string;
  readonly if?: string;
  readonly uses?: string;
  readonly run?: string;
  readonly shell?: string;
  readonly env: Readonly<Record<string, string>>;
  readonly with: Readonly<Record<string, string>>;
}

/**
 * GitHub Actions `permissions`. `read-all` and `write-all` are the scalar forms;
 * `map` is a scope map. A job value is effective: when the job omits the key it
 * inherits the workflow value instead of an empty map.
 */
export interface WorkflowPermissions {
  readonly mode: 'map' | 'read-all' | 'write-all';
  /** Scope names for `map`. Empty for `read-all` and `write-all`. */
  readonly scopes: Readonly<Record<string, string>>;
}

export interface WorkflowJob {
  readonly id: string;
  readonly needs: readonly string[];
  readonly if?: string;
  readonly permissions: WorkflowPermissions;
  readonly environment?: string;
  readonly runsOn?: string;
  readonly uses?: string;
  readonly with: Readonly<Record<string, string>>;
  readonly env: Readonly<Record<string, string>>;
  readonly steps: readonly WorkflowStep[];
}

export interface WorkflowFile {
  readonly name?: string;
  readonly env: Readonly<Record<string, string>>;
  readonly permissions: WorkflowPermissions;
  readonly dispatchInputs: Readonly<Record<string, WorkflowInput>>;
  readonly callInputs: Readonly<Record<string, WorkflowInput>>;
  readonly jobs: readonly WorkflowJob[];
  /** Parsed document. Comments are already discarded. */
  readonly document: unknown;
}

export interface ShellCommand {
  /** Continuation-joined command with quotes preserved and whitespace collapsed. */
  readonly text: string;
  /** Argv of `text` with quotes removed. */
  readonly tokens: readonly string[];
}

function normalizeSpace(value: string): string {
  return value.replace(/\s+/gu, ' ').trim();
}

export function parseWorkflow(text: string): WorkflowFile {
  const document: unknown = parse(text);
  const root = asRecord(document) ?? {};
  const trigger = root.on;
  const permissions = workflowPermissions(root);
  return {
    name: asString(root.name),
    env: stringMap(root.env),
    permissions,
    dispatchInputs: inputsFrom(trigger, 'workflow_dispatch'),
    callInputs: inputsFrom(trigger, 'workflow_call'),
    jobs: jobsFrom(root.jobs, permissions),
    document,
  };
}

/** `id-token` access. `write-all` grants write and `read-all` grants read. */
export function idTokenPermission(permissions: WorkflowPermissions): string | undefined {
  if (permissions.mode === 'write-all') return 'write';
  if (permissions.mode === 'read-all') return 'read';
  return permissions.scopes['id-token'];
}

export function requireJob(workflow: WorkflowFile, id: string): WorkflowJob {
  const job = workflow.jobs.find((candidate) => candidate.id === id);
  if (!job) throw new Error(`workflow is missing job ${id}`);
  return job;
}

/** Every string key and scalar in a parsed workflow, comments excluded. */
export function workflowScalars(value: unknown): readonly string[] {
  const found: string[] = [];
  const seen = new WeakSet<object>();
  const visit = (item: unknown): void => {
    if (typeof item === 'string' || typeof item === 'number' || typeof item === 'boolean') {
      found.push(String(item));
      return;
    }
    if (Array.isArray(item)) {
      if (seen.has(item)) return;
      seen.add(item);
      for (const entry of item) visit(entry);
      return;
    }
    const record = asRecord(item);
    if (!record || seen.has(record)) return;
    seen.add(record);
    for (const [key, entry] of Object.entries(record)) {
      found.push(key);
      visit(entry);
    }
  };
  visit(value);
  return found;
}

/**
 * Executable commands in a step `run`. Line continuations join, and `&&`, `||`,
 * `|`, and `;` split only outside quotes, substitutions, and `case` bodies.
 * Whitespace is collapsed in each command.
 */
export function commandsIn(run: string): readonly ShellCommand[] {
  const commands: ShellCommand[] = [];
  let caseDepth = 0;
  let caseText = '';
  for (const line of logicalLines(run)) {
    const scanned = scanLine(line, caseDepth);
    if (caseDepth > 0) {
      const [continued, ...after] = scanned.parts;
      caseText = `${caseText} ${continued ?? ''}`.trim();
      if (scanned.caseDepth === 0) {
        pushCommand(commands, caseText);
        caseText = '';
        for (const part of after) pushCommand(commands, part);
      } else if (after.length > 0) {
        throw new Error('shell case must close before another command on the same line');
      }
    } else if (scanned.caseDepth > 0) {
      const opened = scanned.parts[scanned.parts.length - 1] ?? '';
      for (const part of scanned.parts.slice(0, -1)) pushCommand(commands, part);
      caseText = opened;
    } else {
      for (const part of scanned.parts) pushCommand(commands, part);
    }
    caseDepth = scanned.caseDepth;
  }
  if (caseDepth !== 0) throw new Error('shell case is missing esac');
  return commands;
}

export function commandsInvoking(
  commands: readonly ShellCommand[],
  script: string,
): readonly ShellCommand[] {
  return commands.filter((command) =>
    command.tokens.some(
      (token, index) =>
        command.tokens[index - 1] === 'node' && (token === script || token.endsWith(`/${script}`)),
    ),
  );
}

/** Value of `--flag value` or `--flag=value`. Distinguishes `--flag` from `--flag-extra`. */
export function flagValue(command: ShellCommand, flag: string): string | undefined {
  const index = command.tokens.indexOf(flag);
  if (index >= 0) return command.tokens[index + 1];
  const prefix = `${flag}=`;
  const inline = command.tokens.find((token) => token.startsWith(prefix));
  return inline?.slice(prefix.length);
}

function jobsFrom(value: unknown, inherited: WorkflowPermissions): WorkflowJob[] {
  const record = asRecord(value);
  if (!record) return [];
  return Object.entries(record).map(([id, entry]) => {
    const job = asRecord(entry) ?? {};
    return {
      id,
      needs: needsOf(job.needs),
      if: optionalSpace(job.if),
      permissions: jobPermissions(job, inherited),
      environment: environmentName(job.environment),
      runsOn: runsOnName(job['runs-on']),
      uses: asString(job.uses),
      with: stringMap(job.with),
      env: stringMap(job.env),
      steps: stepsFrom(job.steps),
    };
  });
}

function stepsFrom(value: unknown): WorkflowStep[] {
  if (!Array.isArray(value)) return [];
  return value.map((entry) => {
    const step = asRecord(entry) ?? {};
    return {
      name: asString(step.name),
      id: asString(step.id),
      if: optionalSpace(step.if),
      uses: asString(step.uses),
      run: typeof step.run === 'string' ? step.run : undefined,
      shell: asString(step.shell),
      env: stringMap(step.env),
      with: stringMap(step.with),
    };
  });
}

function inputsFrom(
  trigger: unknown,
  eventName: 'workflow_dispatch' | 'workflow_call',
): Record<string, WorkflowInput> {
  const event = asRecord(asRecord(trigger)?.[eventName]);
  const inputs = asRecord(event?.inputs);
  if (!inputs) return {};
  const result: Record<string, WorkflowInput> = {};
  for (const [name, value] of Object.entries(inputs)) {
    const input = asRecord(value) ?? {};
    result[name] = {
      description: asString(input.description),
      required: typeof input.required === 'boolean' ? input.required : undefined,
      type: asString(input.type),
      default: input.default === undefined ? undefined : String(input.default),
      options: Array.isArray(input.options) ? input.options.map((option) => String(option)) : undefined,
    };
  }
  return result;
}

function needsOf(value: unknown): readonly string[] {
  if (typeof value === 'string') return [value];
  if (!Array.isArray(value)) return [];
  return value.filter((entry): entry is string => typeof entry === 'string');
}

function environmentName(value: unknown): string | undefined {
  if (typeof value === 'string') return value;
  return asString(asRecord(value)?.name);
}

function runsOnName(value: unknown): string | undefined {
  if (typeof value === 'string') return value;
  if (!Array.isArray(value)) return undefined;
  return value.map((entry) => String(entry)).join(',');
}

function optionalSpace(value: unknown): string | undefined {
  const text = asString(value);
  if (text === undefined) return undefined;
  const normalized = normalizeSpace(text);
  return normalized.length > 0 ? normalized : undefined;
}

function stringMap(value: unknown): Record<string, string> {
  const record = asRecord(value);
  if (!record) return {};
  const result: Record<string, string> = {};
  for (const [key, entry] of Object.entries(record)) {
    const text = asString(entry);
    if (text !== undefined) result[key] = text;
  }
  return result;
}

function workflowPermissions(source: Record<string, unknown>): WorkflowPermissions {
  if (!Object.hasOwn(source, 'permissions')) return { mode: 'map', scopes: {} };
  return permissionsFrom(source.permissions);
}

function jobPermissions(job: Record<string, unknown>, inherited: WorkflowPermissions): WorkflowPermissions {
  if (!Object.hasOwn(job, 'permissions')) return clonePermissions(inherited);
  return permissionsFrom(job.permissions);
}

function clonePermissions(permissions: WorkflowPermissions): WorkflowPermissions {
  return { mode: permissions.mode, scopes: { ...permissions.scopes } };
}

function permissionsFrom(value: unknown): WorkflowPermissions {
  if (value === 'read-all' || value === 'write-all') return { mode: value, scopes: {} };
  if (typeof value === 'string') {
    throw new Error(`permissions scalar must be read-all or write-all, got ${JSON.stringify(value)}`);
  }
  const record = asRecord(value);
  if (!record) throw new Error('permissions must be read-all, write-all, or a scope map');
  return { mode: 'map', scopes: scopeMap(record) };
}

function scopeMap(value: Record<string, unknown>): Record<string, string> {
  const scopes: Record<string, string> = {};
  for (const [key, entry] of Object.entries(value)) {
    const text = asString(entry);
    if (text === undefined) throw new Error(`permission ${key} must be read, write, or none`);
    scopes[key] = text;
  }
  return scopes;
}

function pushCommand(commands: ShellCommand[], command: string): void {
  const text = normalizeSpace(command);
  if (!text) return;
  commands.push({ text, tokens: tokenize(command) });
}

function logicalLines(run: string): readonly string[] {
  const lines: string[] = [];
  let buffer = '';
  let joining = false;
  for (const raw of run.split(/\r?\n/u)) {
    const code = stripComment(raw.trimEnd()).trim();
    // A comment or blank line is not a continuation, even when it ends in ` or \.
    if (code.length === 0) {
      if (!joining) continue;
      lines.push(buffer);
      buffer = '';
      joining = false;
      continue;
    }
    const continued = /(?:`|\\)$/u.test(code);
    const piece = (continued ? code.slice(0, -1) : code).trim();
    buffer = joining ? `${buffer} ${piece}` : piece;
    if (continued) {
      joining = true;
      continue;
    }
    lines.push(buffer);
    buffer = '';
    joining = false;
  }
  if (buffer.length > 0) lines.push(buffer);
  return lines;
}

function stripComment(line: string): string {
  let quote: '"' | "'" | null = null;
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index] ?? '';
    if (quote === '"') {
      if (character === '\\') {
        index += 1;
        continue;
      }
      if (character === '"') quote = null;
      continue;
    }
    if (quote === "'") {
      if (character === "'") quote = null;
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
      continue;
    }
    if (character === '\\') {
      index += 1;
      continue;
    }
    if (character === '#' && startsWord(line, index)) return line.slice(0, index).trimEnd();
  }
  return line;
}

/** A shell word starts at the beginning of the line or after whitespace or a metacharacter. */
function startsWord(line: string, index: number): boolean {
  if (index === 0) return true;
  return /[\s;|&()<>]/u.test(line[index - 1] ?? '');
}

type ShellFrame = 'squote' | 'dquote' | 'subst' | 'paren';

interface LineScan {
  readonly parts: readonly string[];
  readonly caseDepth: number;
}

/**
 * Splits one logical line. `case`/`esac` stay intact because `|` and `;;` are
 * pattern syntax there. `$(...)` and parentheses keep their separators.
 * Heredocs, `|&`, and unquoted backticks are rejected.
 */
function scanLine(line: string, caseDepth: number): LineScan {
  const parts: string[] = [];
  const stack: ShellFrame[] = [];
  let current = '';
  let depth = caseDepth;
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index] ?? '';
    const top = stack[stack.length - 1];
    if (top === 'squote') {
      current += character;
      if (character === "'") stack.pop();
      continue;
    }
    if (character === '\\') {
      current += character;
      const escaped = line[index + 1];
      if (escaped !== undefined) {
        current += escaped;
        index += 1;
      }
      continue;
    }
    if (top === 'dquote') {
      if (character === '$' && line[index + 1] === '(') {
        current += '$(';
        stack.push('subst');
        index += 1;
        continue;
      }
      current += character;
      if (character === '"') stack.pop();
      continue;
    }
    if (character === '`') throw new Error('shell backtick substitution is not supported');
    if (character === '"' || character === "'") {
      current += character;
      stack.push(character === '"' ? 'dquote' : 'squote');
      continue;
    }
    if (character === '$' && line[index + 1] === '(') {
      current += '$(';
      stack.push('subst');
      index += 1;
      continue;
    }
    if (character === '(') {
      current += character;
      stack.push('paren');
      continue;
    }
    if (character === ')') {
      current += character;
      if (top === 'subst' || top === 'paren') stack.pop();
      continue;
    }
    if (stack.length > 0) {
      current += character;
      continue;
    }
    if (character === '<' && line[index + 1] === '<') {
      throw new Error('shell heredoc is not supported');
    }
    if (character === '|' && line[index + 1] === '&') {
      throw new Error('shell operator |& is not supported');
    }
    const width = separatorWidth(line, index);
    if (width > 0 && depth === 0) {
      current = pushPart(parts, current);
      index += width - 1;
      continue;
    }
    if (/[A-Za-z_]/u.test(character) && startsWord(line, index)) {
      const word = readWord(line, index);
      if (word === 'case') depth += 1;
      else if (word === 'esac' && depth > 0) depth -= 1;
      current += word;
      index += word.length - 1;
      continue;
    }
    current += character;
  }
  pushPart(parts, current);
  return { parts, caseDepth: depth };
}

function separatorWidth(line: string, index: number): number {
  const character = line[index];
  const next = line[index + 1];
  if (character === '&' && next === '&') return 2;
  if (character === '|' && next === '|') return 2;
  if (character === '|' && next !== '&') return 1;
  if (character === ';' && next !== ';') return 1;
  return 0;
}

function readWord(line: string, index: number): string {
  let end = index;
  while (end < line.length && /[A-Za-z0-9_]/u.test(line[end] ?? '')) end += 1;
  return line.slice(index, end);
}

function pushPart(parts: string[], current: string): string {
  const text = current.trim();
  if (text.length > 0) parts.push(text);
  return '';
}

function tokenize(command: string): readonly string[] {
  const tokens: string[] = [];
  let current = '';
  let quote: '"' | "'" | null = null;
  let hasToken = false;
  for (let index = 0; index < command.length; index += 1) {
    const character = command[index] ?? '';
    if (quote === '"') {
      if (character === '\\') {
        current += command[index + 1] ?? '';
        index += 1;
        continue;
      }
      if (character === '"') quote = null;
      else current += character;
      continue;
    }
    if (quote === "'") {
      if (character === "'") quote = null;
      else current += character;
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
      hasToken = true;
      continue;
    }
    if (character === ' ' || character === '\t') {
      if (hasToken) tokens.push(current);
      current = '';
      hasToken = false;
      continue;
    }
    current += character;
    hasToken = true;
  }
  if (hasToken) tokens.push(current);
  return tokens;
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  return value as Record<string, unknown>;
}

function asString(value: unknown): string | undefined {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return undefined;
}
