import assert from 'node:assert/strict';
import test from 'node:test';
import {
  findingsIn,
  parseReportArgs,
  renderFindings,
  testPathsIn,
  type TextOnlyFinding,
} from './text-only-test-report.ts';

// Call names are assembled so this file's own source is not a text-only finding.
const readFileSyncCall = 'readFileSync';
const readTextCall = 'read_text';
const openCall = 'open';

function tsRead(file: string, body: string): string {
  return `const text = ${readFileSyncCall}('${file}', 'utf8');\n${body}`;
}

function reported(file: string, line: number, read: string): TextOnlyFinding {
  return { path: file, line, read };
}

test('a raw regex over a read workflow is reported', () => {
  const file = 'pkg/workflow.test.ts';
  assert.deepEqual(findingsIn(file, tsRead('workflow.yml', 'assert.match(text, /jobs/);')), [
    reported(file, 1, 'workflow.yml'),
  ]);
  const split = `const text = ${readFileSyncCall}(\n  join(root, 'ci.yml'),\n  'utf8',\n);\nexpect(text).toMatch(/name/);`;
  assert.deepEqual(findingsIn(file, split), [reported(file, 1, 'ci.yml')]);
  assert.deepEqual(findingsIn(file, tsRead('image.png', 'assert.match(text, /jobs/);')), []);
  assert.deepEqual(findingsIn(file, tsRead('workflow.yml', 'const n = text.length;')), []);
});

test('the same read followed by parse( is not reported', () => {
  const file = 'pkg/workflow.test.ts';
  for (const body of [
    'const doc = parse(text);\nassert.match(text, /jobs/);',
    'const doc = yaml.safe_load(text);\nassert.match(text, /jobs/);',
  ]) {
    assert.deepEqual(findingsIn(file, tsRead('workflow.yml', body)), []);
  }
  const toml = [
    'def test_config():',
    `    text = Path("pyproject.toml").${readTextCall}()`,
    '    doc = tomllib.loads(text)',
    '    assert re.search(r"name", text)',
  ].join('\n');
  assert.deepEqual(findingsIn('pkg/test_config.py', toml), []);
});

test('a JSON read parsed with JSON.parse or json.loads is not reported', () => {
  const file = 'pkg/manifest.test.ts';
  assert.deepEqual(
    findingsIn(file, tsRead('package.json', 'const doc = JSON.parse(text);\nassert.match(text, /name/);')),
    [],
  );
  assert.deepEqual(findingsIn(file, tsRead('package.json', 'assert.match(text, /name/);')), [
    reported(file, 1, 'package.json'),
  ]);
  const loads = [
    'def test_manifest():',
    `    text = Path("package.json").${readTextCall}()`,
    '    doc = json.loads(text)',
    '    assert re.search(r"name", text)',
  ].join('\n');
  assert.deepEqual(findingsIn('pkg/test_manifest.py', loads), []);
});

test('a text-contract comment with a reason on the line before the read suppresses it', () => {
  const file = 'pkg/workflow.test.ts';
  const allowed = [
    '// text-contract: generated workflow text is the contract',
    tsRead('workflow.yml', 'assert.match(text, /jobs/);'),
  ].join('\n');
  assert.deepEqual(findingsIn(file, allowed), []);
  const python = [
    '# text-contract: the workflow source is the contract',
    `    text = Path("ci.yml").${readTextCall}()`,
    '    assert re.search(r"jobs", text)',
  ].join('\n');
  assert.deepEqual(findingsIn('pkg/test_ci.py', python), []);
  const bare = ['// text-contract:', tsRead('workflow.yml', 'assert.match(text, /jobs/);')].join('\n');
  assert.deepEqual(findingsIn(file, bare), [reported(file, 2, 'workflow.yml')]);
});

test('Python read_text plus re.search is reported', () => {
  const file = 'pkg/test_worker.py';
  const source = [
    'def test_worker():',
    `    text = Path("worker.py").${readTextCall}()`,
    '    assert re.search(r"def run", text)',
  ].join('\n');
  assert.deepEqual(findingsIn(file, source), [reported(file, 2, 'worker.py')]);
});

test('chained open().read() is reported and open() alone is not', () => {
  const file = 'pkg/test_script.py';
  const chained = [
    'def test_script():',
    `    text = ${openCall}("run.sh").read()`,
    '    assert re.search(r"set", text)',
  ].join('\n');
  assert.deepEqual(findingsIn(file, chained), [reported(file, 2, 'run.sh')]);
  const bare = [
    'def test_script():',
    `    handle = ${openCall}("run.sh")`,
    '    assert re.search(r"set", handle.read())',
  ].join('\n');
  assert.deepEqual(findingsIn(file, bare), []);
});

test('a finding is one line, and a GitHub Actions warning annotation when asked', () => {
  const finding = reported('pkg/workflow.test.ts', 4, 'workflow.yml');
  const message = 'pkg/workflow.test.ts:4: reads workflow.yml and matches its raw text';
  assert.deepEqual(renderFindings([finding], false), [message]);
  assert.deepEqual(renderFindings([finding], true), [
    message,
    `::warning file=pkg/workflow.test.ts,line=4::${message}`,
  ]);
});

test('arguments default to origin/main and reject a bad combination', () => {
  assert.deepEqual(parseReportArgs([]), { all: false, base: 'origin/main' });
  assert.deepEqual(parseReportArgs(['--base', 'origin/release']), { all: false, base: 'origin/release' });
  assert.deepEqual(parseReportArgs(['--all']), { all: true, base: 'origin/main' });
  assert.throws(() => parseReportArgs(['--base']), /--base needs a git ref/u);
  assert.throws(() => parseReportArgs(['--all', '--base', 'origin/main']), /--all/u);
  assert.throws(() => parseReportArgs(['--ci']), /unknown argument --ci/u);
});

test('changed and untracked paths keep test files only', () => {
  const listed = 'pkg/worker_test.py\0src/lib.rs\0dir\\sample.test.ts\0';
  const status = '?? sample.test.ts\0 M notes.md\0?? pkg/test_worker.py\0?? pkg/nested/example.spec.mts\0';
  assert.deepEqual(testPathsIn(listed, status), [
    'dir/sample.test.ts',
    'pkg/nested/example.spec.mts',
    'pkg/test_worker.py',
    'pkg/worker_test.py',
    'sample.test.ts',
  ]);
});
