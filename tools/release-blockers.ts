import type { Issue, IssueRef } from './wiki-overview.ts';

interface Finding {
  issue: IssueRef;
  action: string;
}

function cores(issue: Issue): string[] {
  return issue.labels.filter(
    (label) => /^core:.+/u.test(label) && label !== 'core:none',
  );
}

export function coreFindings(
  issues: Issue[],
  releases = issues.filter((i) => i.open && i.labels.includes('release')),
): Finding[] {
  const findings: Finding[] = [];
  const open = issues.filter((issue) => issue.open);
  const epics = new Map(open.filter((i) => i.epic).map((i) => [i.key, i]));
  const counts = new Map<string, number>();
  for (const issue of open) {
    if (issue.epic) continue;
    for (const core of cores(issue))
      counts.set(core, (counts.get(core) ?? 0) + 1);
  }

  for (const issue of open) {
    const labels = cores(issue);
    const parent = issue.parent ? epics.get(issue.parent) : undefined;
    if (!issue.epic && !parent) {
      for (const core of labels) {
        if ((counts.get(core) ?? 0) < 2) continue;
        const epic = open.find((i) => i.epic && i.labels.includes(core));
        findings.push({
          issue,
          action: epic
            ? `將此 issue 加入 ${core} 的 epic ${epic.key} ${epic.title}。`
            : `為 ${core} 建立 epic，將同一核心的 issue 一起加入。`,
        });
      }
    }
    if (!labels.length) {
      if (
        !issue.epic &&
        issue.labels.includes('runtime') &&
        !issue.labels.includes('core:none')
      ) {
        findings.push({
          issue,
          action: '加上 core: 標籤；若不涉及共用核心，請標記 core:none。',
        });
      }
      continue;
    }
    if (!issue.labels.includes('bug')) continue;
    if (!releases.length) {
      findings.push({
        issue,
        action: '建立標記為 release 的發行追蹤 issue，將此 bug 列為阻擋項目。',
      });
    }
    for (const release of releases) {
      const blocks = release.blockers.some(
        (b) => b.open && (b.key === issue.key || b.key === parent?.key),
      );
      if (!blocks) {
        findings.push({
          issue,
          action: `將此 bug${parent ? ` 或其 epic ${parent.key}` : ''} 加入發行追蹤 issue ${release.key} 的「Blocked by」。`,
        });
      }
    }
  }
  return findings;
}

function acceptedIssues(body: string): Set<string> {
  const accepted = new Set<string>();
  let inSection = false;
  for (const line of body.split(/\r?\n/u)) {
    if (/^#{1,6}\s/u.test(line)) {
      inSection = /^##\s+不納入的理由\s*$/u.test(line);
    } else if (inSection) {
      const entry = /^-\s+(#[1-9]\d*):\s*\S/u.exec(line);
      if (entry) accepted.add(entry[1]);
    }
  }
  return accepted;
}

export function releaseFindings(issues: Issue[], number: number): Finding[] {
  const release = issues.find((issue) => issue.number === number);
  if (!release?.open || !release.labels.includes('release'))
    throw new Error(`#${number} is not an open release tracking issue.`);
  const accepted = acceptedIssues(release.body);
  const findings = coreFindings(issues, [release]).filter(
    ({ issue }) => !accepted.has(issue.key),
  );
  // A reason cannot waive an actual dependency.
  for (const issue of release.blockers) {
    if (issue.open)
      findings.push({ issue, action: `解決此 issue 後才能發行（${release.key}）。` });
  }
  return findings;
}
