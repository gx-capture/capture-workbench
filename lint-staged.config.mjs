// The hook runs only checks CI already enforces, with the same configuration and the same file scope, so it never rejects a staged file a repository lint target accepts.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = path.dirname(fileURLToPath(import.meta.url));

// Flat-config projects whose CI `lint` target runs ESLint. Longer directory
// names come first because each prefix ends with `/`. Angular projects also
// lint `.html` templates. `capture-runtime-client` uses the root config.
// `capture-tools` lint is excluded from CI, so tools files are not checked here.
const ESLINT_TREES = [
  [
    'apps/capture-workbench-desktop/',
    'apps/capture-workbench-desktop/eslint.config.mjs',
    false,
  ],
  [
    'apps/capture-workbench-e2e/',
    'apps/capture-workbench-e2e/eslint.config.mjs',
    false,
  ],
  ['apps/capture-workbench/', 'apps/capture-workbench/eslint.config.mjs', true],
  [
    'packages/capture-workbench-ui/src/',
    'packages/capture-workbench-ui/eslint.config.mjs',
    true,
  ],
  ['packages/capture-runtime-client/src/', 'eslint.config.mjs', false],
];

const SCRIPT_EXTENSIONS = new Set(['.ts', '.mts', '.js', '.mjs']);

// Crates whose `cargo-fmt-check` target runs in CI. Other `*.rs` files,
// including the deterministic-runtime fixture, are skipped.
const RUSTFMT_ROOTS = [
  'packages/capture-sidecar-launcher/',
  'apps/capture-workbench-desktop/src-tauri/',
];

// Directories each Python lint target passes to Ruff. The client target does
// not run `ruff format`. `--force-exclude` makes an explicit file honor
// excludes, which a directory argument already does.
const PYTHON_PROJECTS = [
  {
    root: 'packages/capture-runtime-client-python/',
    dirs: ['src/', 'tests/'],
    commands: [
      'uv run --project packages/capture-runtime-client-python ruff check --force-exclude',
    ],
  },
  {
    root: 'packages/capture-runtime/',
    dirs: ['src/', 'scripts/', 'tests/'],
    commands: [
      'uv run --project packages/capture-runtime --python 3.13 ruff check --force-exclude',
      'uv run --project packages/capture-runtime --python 3.13 ruff format --check --force-exclude',
    ],
  },
];

function toRelative(file) {
  const rel = path.relative(repoRoot, file).split(path.sep).join('/');
  if (rel.startsWith('../') || rel === '..' || path.isAbsolute(rel)) {
    throw new Error(`Staged path is outside the repository: ${file}`);
  }
  return rel;
}

// lint-staged splits the command with string-argv (no backslash escapes) and
// spawns without a shell. Double quotes keep spaces, apostrophes, and
// non-ASCII characters in one argument.
function quotePath(rel) {
  return `"${rel}"`;
}

function command(prefix, files) {
  return [prefix, ...files.map(quotePath)].join(' ');
}

function readIfExists(file) {
  try {
    return readFileSync(file, 'utf8');
  } catch (error) {
    if (error && error.code === 'ENOENT') return null;
    throw error;
  }
}

function stripTomlComment(line) {
  let quote = '';
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index];
    if (quote) {
      if (character === quote) quote = '';
      continue;
    }
    if (character === '"' || character === "'") {
      quote = character;
      continue;
    }
    if (character === '#') return line.slice(0, index);
  }
  return line;
}

function editionFromPackageTable(text) {
  let inPackage = false;
  for (const raw of text.split(/\r?\n/)) {
    const line = stripTomlComment(raw).trim();
    const header = /^\[([^\]]+)]$/.exec(line);
    if (header) {
      inPackage = header[1] === 'package';
      continue;
    }
    if (!inPackage) continue;
    const match = /^edition\s*=\s*"([^"]+)"/.exec(line);
    if (match) return match[1];
  }
  return null;
}

function crateEdition(rel) {
  let dir = path.posix.dirname(rel);
  while (dir !== '.' && dir !== '') {
    const text = readIfExists(path.join(repoRoot, dir, 'Cargo.toml'));
    if (text) {
      const edition = editionFromPackageTable(text);
      if (edition) return edition;
    }
    const parent = path.posix.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return null;
}

function eslintConfigFor(rel) {
  const extension = path.posix.extname(rel);
  for (const [prefix, config, html] of ESLINT_TREES) {
    if (!rel.startsWith(prefix)) continue;
    if (SCRIPT_EXTENSIONS.has(extension)) return config;
    if (html && extension === '.html') return config;
    return null;
  }
  return null;
}

function eslintCommands(rels) {
  const groups = new Map();
  for (const rel of rels) {
    const config = eslintConfigFor(rel);
    if (!config) continue;
    const list = groups.get(config);
    if (list) list.push(rel);
    else groups.set(config, [rel]);
  }
  return [...groups.entries()].map(([config, group]) =>
    command(`pnpm exec eslint --no-warn-ignored --config ${config}`, group),
  );
}

function pythonCommands(rels) {
  const commands = [];
  for (const project of PYTHON_PROJECTS) {
    const files = rels.filter(
      (rel) =>
        path.posix.extname(rel) === '.py' &&
        rel.startsWith(project.root) &&
        project.dirs.some((dir) => rel.startsWith(`${project.root}${dir}`)),
    );
    if (files.length === 0) continue;
    for (const prefix of project.commands) commands.push(command(prefix, files));
  }
  return commands;
}

function rustCommands(rels) {
  const groups = new Map();
  for (const rel of rels) {
    if (path.posix.extname(rel) !== '.rs') continue;
    if (!RUSTFMT_ROOTS.some((root) => rel.startsWith(root))) continue;
    const edition = crateEdition(rel);
    if (!/^[0-9]{4}$/.test(edition ?? '')) continue;
    const list = groups.get(edition);
    if (list) list.push(rel);
    else groups.set(edition, [rel]);
  }
  return [...groups.entries()].map(([edition, group]) =>
    command(`rustfmt --check --edition ${edition}`, group),
  );
}

// Knip's lint-staged plugin calls this with no files and reads the strings.
// lint-staged skips the task when no file is staged.
export default async function lintStaged(files) {
  if (files.length === 0) {
    return ['pnpm exec eslint --no-warn-ignored'];
  }
  const rels = files.map(toRelative);
  return [
    ...eslintCommands(rels),
    ...pythonCommands(rels),
    ...rustCommands(rels),
  ];
}
