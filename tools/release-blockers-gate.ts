import { execFileSync } from 'node:child_process';

import { releaseFindings } from './release-blockers.ts';
import { ISSUES_QUERY, parseIssues } from './wiki-overview.ts';

try {
  const args = process.argv.slice(2);
  if (args[0] === '--') args.shift();
  if (args.length !== 2 || args[0] !== '--issue' || !/^[1-9]\d*$/u.test(args[1]))
    throw new Error('Usage: pnpm run release-blockers:check -- --issue <n>');

  const pages = execFileSync(
    'gh',
    [
      'api', 'graphql', '--paginate', '--slurp',
      '-F', 'owner={owner}', '-F', 'name={repo}', '-f', `query=${ISSUES_QUERY}`,
    ],
    { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 },
  );
  const { issues } = parseIssues(JSON.parse(pages));
  const findings = releaseFindings(issues, Number(args[1]));
  for (const { issue, action } of findings)
    process.stdout.write(`${issue.key} ${issue.title} — ${action}\n`);
  if (findings.length) process.exitCode = 1;
  else process.stdout.write(`#${args[1]} 沒有阻擋發行的項目。\n`);
} catch (error) {
  process.stderr.write(`release-blockers: ${(error as Error).message}\n`);
  process.exitCode = 2;
}
