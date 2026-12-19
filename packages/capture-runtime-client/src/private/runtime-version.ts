import { RUNTIME_VERSION } from '../contracts.js';

const RUNTIME_VERSION_PATTERN = /^([0-9]+)\.([0-9]+)\.[0-9]+$/u;

function parseRuntimeMajorMinor(
  version: unknown,
): readonly [number, number] | null {
  if (typeof version !== 'string') return null;
  const match = RUNTIME_VERSION_PATTERN.exec(version);
  if (!match) return null;
  return [Number.parseInt(match[1], 10), Number.parseInt(match[2], 10)];
}

const CLIENT_MAJOR_MINOR = parseRuntimeMajorMinor(RUNTIME_VERSION);

/** Return whether a runtime version is compatible with this client's release line. */
export function isSameRuntimeMinor(version: unknown): boolean {
  const actual = parseRuntimeMajorMinor(version);
  return (
    actual !== null &&
    CLIENT_MAJOR_MINOR !== null &&
    actual[0] === CLIENT_MAJOR_MINOR[0] &&
    (CLIENT_MAJOR_MINOR[0] !== 0 || actual[1] === CLIENT_MAJOR_MINOR[1])
  );
}
