import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';

/**
 * The installed Nx command-line script of the workspace at `root`, to run with
 * this Node.js: pnpm is a .cmd shim on Windows, which only a shell can start.
 */
export function resolveNx(root: string): string {
  // Resolve the bin from nx's own package.json: its location moved between majors.
  const nxPackage = join(root, 'node_modules', 'nx', 'package.json');
  if (!existsSync(nxPackage)) {
    throw new Error(
      `nx is not installed (${nxPackage} is missing). Run \`pnpm install\` first.`,
    );
  }
  return join(
    dirname(nxPackage),
    JSON.parse(readFileSync(nxPackage, 'utf8')).bin.nx,
  );
}
