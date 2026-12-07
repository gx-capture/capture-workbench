// Diagnostic for #532 (never merged): starts Windows PowerShell the way the window
// helpers do (-NoLogo -NoProfile -NonInteractive -STA -File, a minimal environment,
// a fresh TEMP) and reports when each marker of startup-probe.ps1 arrives, for
// several environments, three runs each.
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const systemRoot = process.env.SystemRoot ?? process.env.SYSTEMROOT;
const powershell = join(systemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
const script = join(import.meta.dirname, 'startup-probe.ps1');
const root = mkdtempSync(join(tmpdir(), 'ps-probe-'));
const cacheDir = join(root, 'analysis-cache');
mkdirSync(cacheDir);

const minimal = (temporary) => ({
  SystemRoot: systemRoot,
  Path: process.env.Path ?? process.env.PATH ?? '',
  TEMP: temporary,
  TMP: temporary,
});
const variants = {
  'minimal (as the helpers)': (t) => minimal(t),
  'minimal + LOCALAPPDATA, APPDATA, USERPROFILE': (t) => ({
    ...minimal(t),
    LOCALAPPDATA: process.env.LOCALAPPDATA,
    APPDATA: process.env.APPDATA,
    USERPROFILE: process.env.USERPROFILE,
  }),
  'minimal + PSModulePath = $PSHOME\\Modules': (t) => ({
    ...minimal(t),
    PSModulePath: join(systemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'Modules'),
  }),
  'minimal + PSModuleAnalysisCachePath (kept across runs)': (t) => ({
    ...minimal(t),
    PSModuleAnalysisCachePath: join(cacheDir, 'ModuleAnalysisCache'),
  }),
  'full environment': (t) => ({ ...process.env, TEMP: t, TMP: t }),
};

function runOnce(env) {
  return new Promise((resolve) => {
    const started = performance.now();
    const marks = [];
    let buffer = '';
    const child = spawn(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive', '-STA', '-File', script], {
      env,
      stdio: ['ignore', 'ignore', 'pipe'],
      windowsHide: true,
    });
    child.stderr.on('data', (chunk) => {
      const lines = (buffer + chunk.toString('utf8')).split('\n');
      buffer = lines.pop() ?? '';
      for (const line of lines) {
        const marker = /^PROBE:([a-z-]+)\r?$/u.exec(line);
        if (marker) marks.push(`${marker[1]} ${Math.round(performance.now() - started)}`);
        else if (line.trim()) marks.push(`stderr: ${line.trim().slice(0, 160)}`);
      }
    });
    child.once('close', (code) => {
      marks.push(`closed ${Math.round(performance.now() - started)} (exit ${code})`);
      resolve(marks.join(', '));
    });
  });
}

let run = 0;
for (let round = 1; round <= 3; round += 1) {
  for (const [name, envFor] of Object.entries(variants)) {
    run += 1;
    const temporary = join(root, `temp-${run}`);
    mkdirSync(temporary);
    console.log(`PROBE_RESULT round ${round} | ${name} | ${await runOnce(envFor(temporary))}`);
  }
}

// How many modules the runner's default module path holds.
const count = await new Promise((resolve) => {
  const child = spawn(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
    '"$((Get-Module -ListAvailable).Count) modules; PSModulePath=$env:PSModulePath"'], { stdio: ['ignore', 'pipe', 'pipe'] });
  let out = '';
  child.stdout.on('data', (chunk) => { out += chunk.toString('utf8'); });
  child.once('close', () => resolve(out.trim()));
});
console.log(`PROBE_MODULES ${count}`);
