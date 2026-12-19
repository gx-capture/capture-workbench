import assert from 'node:assert/strict';
import test from 'node:test';

import {
  commandsIn,
  flagValue,
  idTokenPermission,
  parseWorkflow,
  requireJob,
} from './workflow-structure.ts';

test('scalar permissions are explicit and jobs inherit them only when they omit the key', () => {
  const workflow = parseWorkflow(`
permissions: write-all
jobs:
  inherited:
    runs-on: ubuntu-latest
  locked:
    runs-on: ubuntu-latest
    permissions: {}
  narrowed:
    runs-on: ubuntu-latest
    permissions: read-all
`);
  assert.equal(workflow.permissions.mode, 'write-all');
  assert.equal(idTokenPermission(workflow.permissions), 'write');
  assert.equal(requireJob(workflow, 'inherited').permissions.mode, 'write-all');
  assert.equal(idTokenPermission(requireJob(workflow, 'inherited').permissions), 'write');
  assert.deepEqual(requireJob(workflow, 'locked').permissions, { mode: 'map', scopes: {} });
  assert.equal(idTokenPermission(requireJob(workflow, 'locked').permissions), undefined);
  assert.equal(requireJob(workflow, 'narrowed').permissions.mode, 'read-all');
  assert.equal(idTokenPermission(requireJob(workflow, 'narrowed').permissions), 'read');
});

test('a job that omits permissions inherits a workflow id-token grant', () => {
  const workflow = parseWorkflow(`
permissions:
  contents: read
  id-token: write
jobs:
  child:
    runs-on: ubuntu-latest
  own:
    runs-on: ubuntu-latest
    permissions:
      contents: read
`);
  assert.equal(idTokenPermission(requireJob(workflow, 'child').permissions), 'write');
  assert.equal(idTokenPermission(requireJob(workflow, 'own').permissions), undefined);
  assert.equal(idTokenPermission(parseWorkflow('jobs: { plain: { runs-on: ubuntu-latest } }').permissions), undefined);
});

test('an unknown permissions scalar is rejected', () => {
  assert.throws(() => parseWorkflow('permissions: admin\njobs: {}\n'), /read-all or write-all/u);
});

test('comment lines do not swallow the next command', () => {
  assert.deepEqual(
    commandsIn('# uses `foo`\necho kept').map((command) => command.text),
    ['echo kept'],
  );
  assert.deepEqual(
    commandsIn('# comment \\\necho kept').map((command) => command.text),
    ['echo kept'],
  );
  assert.equal(commandsIn('echo foo \\\nbar')[0]?.text, 'echo foo bar');
  assert.deepEqual(commandsIn('node tool `\n  --flag value')[0]?.tokens, ['node', 'tool', '--flag', 'value']);
});

test('a hash starts a comment only at the beginning of a word', () => {
  assert.deepEqual(commandsIn('echo foo # bar').map((command) => command.text), ['echo foo']);
  assert.equal(commandsIn('test "${#arr[@]}" -eq 1')[0]?.tokens.includes('${#arr[@]}'), true);
  assert.equal(commandsIn('curl http://example.com/a#frag')[0]?.tokens[1], 'http://example.com/a#frag');
  assert.deepEqual(commandsIn('echo "a#b" # c')[0]?.tokens, ['echo', 'a#b']);
});

test('separators split outside quotes and stay intact inside quotes, substitutions, and case', () => {
  assert.deepEqual(
    commandsIn('echo a; echo b || echo c | grep d && echo e').map((command) => command.text),
    ['echo a', 'echo b', 'echo c', 'grep d', 'echo e'],
  );
  assert.equal(commandsIn('echo "a; b || c | d && e"')[0]?.tokens[1], 'a; b || c | d && e');
  const substituted = commandsIn(
    // text-contract: shell-parser fixture string, not a repository file read
    `manifest="$(node -e "readFile('promotion-input/promotion-evidence.json','utf8'); if(!ok) throw new Error('x');")" && echo after`,
  );
  assert.equal(substituted.length, 2);
  assert.equal(substituted[0]?.text.includes('promotion-input/promotion-evidence.json'), true);
  assert.equal(substituted[1]?.text, 'echo after');
  const quotedOr = commandsIn(
    `node -e "if(r.workflowName!=='Release Runtime Candidate'||r.headSha!=='abc') throw new Error('no')"`,
  );
  assert.equal(quotedOr.length, 1);
  assert.match(quotedOr[0]?.text ?? '', /Release Runtime Candidate'\|\|r\.headSha/u);
  const pipeline = commandsIn('value=(Get-Content file -Raw | ConvertFrom-Json)');
  assert.equal(pipeline.length, 1);
  assert.match(pipeline[0]?.text ?? '', /Get-Content file -Raw \| ConvertFrom-Json/u);
  const cases = commandsIn(`case "$x" in
  identical:identical|identical:ahead) ;;
  *) echo no; exit 1 ;;
esac
echo after`);
  assert.equal(cases.length, 2);
  assert.match(cases[0]?.text ?? '', /identical:identical\|identical:ahead\) ;;/u);
  assert.match(cases[0]?.text ?? '', /echo no; exit 1 ;;/u);
  assert.equal(cases[1]?.text, 'echo after');
});

test('empty quoted arguments stay put and double-quoted escapes are literal', () => {
  const command = commandsIn('tool --flag "" --next keep')[0];
  assert.ok(command);
  assert.deepEqual(command.tokens, ['tool', '--flag', '', '--next', 'keep']);
  assert.equal(flagValue(command, '--flag'), '');
  assert.deepEqual(commandsIn('echo "a\\"b"')[0]?.tokens, ['echo', 'a"b']);
  assert.equal(commandsIn('echo "<<"')[0]?.tokens[1], '<<');
  assert.match(commandsIn('name="Capture_$env:VERSION`_x64-setup.exe"')[0]?.text ?? '', /`_x64-setup/u);
});

test('heredocs, |&, unquoted backticks, and an unclosed case are rejected', () => {
  assert.throws(() => commandsIn('cat <<EOF\nhello'), /heredoc/u);
  assert.throws(() => commandsIn('echo a |& grep b'), /\|&/u);
  assert.throws(() => commandsIn('echo `date` next'), /backtick/u);
  assert.throws(() => commandsIn('case x in\n  a) ;;'), /missing esac/u);
});
