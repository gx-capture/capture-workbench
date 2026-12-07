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
// Round 2: which standard Windows variable the minimal environment lacks.
const groups = {
  'program folders': ['ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432', 'CommonProgramFiles',
    'CommonProgramFiles(x86)', 'CommonProgramW6432', 'ProgramData', 'ALLUSERSPROFILE', 'PUBLIC'],
  'windir, ComSpec, PATHEXT, OS': ['windir', 'ComSpec', 'PATHEXT', 'OS'],
  'processor': ['PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER', 'PROCESSOR_LEVEL',
    'PROCESSOR_REVISION', 'NUMBER_OF_PROCESSORS'],
  'user and machine': ['COMPUTERNAME', 'USERNAME', 'USERDOMAIN', 'USERDOMAIN_ROAMINGPROFILE',
    'HOMEDRIVE', 'HOMEPATH', 'LOCALAPPDATA', 'APPDATA', 'USERPROFILE'],
};
const pick = (names) => Object.fromEntries(
  Object.entries(process.env).filter(([key]) => names.some((name) => name.toLowerCase() === key.toLowerCase())));
void groups;
// Round 3: the round-2 result pointed at a non-standard variable. The runner sets
// PSModuleAnalysisCachePath (a prepared cache) and PSModulePath; SystemDrive was in no group.
const without = (names) => Object.fromEntries(Object.entries(process.env).filter(([key]) =>
  !names.some((name) => name.toLowerCase() === key.toLowerCase())));
const variants = {
  'minimal (as the helpers)': (t) => minimal(t),
  'minimal + PSModuleAnalysisCachePath (runner value)': (t) => ({ ...minimal(t), ...pick(['PSModuleAnalysisCachePath']) }),
  'minimal + PSModulePath (runner value)': (t) => ({ ...minimal(t), ...pick(['PSModulePath']) }),
  'minimal + SystemDrive': (t) => ({ ...minimal(t), ...pick(['SystemDrive']) }),
  'full minus PSModuleAnalysisCachePath': (t) => ({ ...without(['PSModuleAnalysisCachePath']), TEMP: t, TMP: t }),
  'full environment': (t) => ({ ...process.env, TEMP: t, TMP: t }),
};
console.log(`PROBE_CACHE_PATH ${process.env.PSModuleAnalysisCachePath ?? '(unset)'}`);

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
for (let round = 1; round <= 2; round += 1) {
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
