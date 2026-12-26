import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

const packages = {
  nx: 'nx',
  playwright: '@playwright/test',
  tauri: '@tauri-apps/cli',
} as const;

/**
 * The script of a command-line tool this workspace installs, to run with this
 * Node.js: pnpm is a .cmd shim on Windows, which only a shell can start.
 */
export function workspaceCli(command: keyof typeof packages): string {
  // The package names its script: the location moves between major versions.
  const manifestPath = createRequire(import.meta.url).resolve(`${packages[command]}/package.json`);
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8')) as { bin: Record<string, string> };
  return join(dirname(manifestPath), manifest.bin[command]);
}
