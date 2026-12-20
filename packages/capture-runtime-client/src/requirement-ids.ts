import type { CaptureRequirementId } from './contracts.js';

// Every requirement id of the contract, checked by the compiler: a new id in the
// generated contract fails the build here until it is listed.
const KNOWN: Readonly<Record<CaptureRequirementId, true>> = {
  'text-recognition': true,
  'speech-recognition': true,
  'speech-recognition-high-accuracy': true,
  'speaker-diarization': true,
  'vertical-japanese-reader': true,
  'structuring-runtime': true,
  'structuring-model': true,
};

/** The requirement ids a decoded runtime response may name. */
export const REQUIREMENT_IDS: ReadonlySet<unknown> = new Set(Object.keys(KNOWN));
