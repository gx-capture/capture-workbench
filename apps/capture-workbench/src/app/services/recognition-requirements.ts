// Selects recognition requirements and model options for the desktop app.
import type {
  CaptureRequirementId,
  RuntimeInstallation,
  RuntimeRequirement,
  StructuringModelOption,
} from '@gx-capture/capture-workbench-ui';
import type { DesktopLibrarySummary } from '../contracts';
import type { DesktopMessages } from '../i18n/desktop-messages';
import { isRecordingMediaType } from './capture-media-types';

export type RecognitionFeature = 'ocr' | 'asr' | 'asr.speakers';

/** Recognition features and the runtime requirements each one needs. */
export const FEATURE_REQUIREMENTS: Readonly<
  Record<RecognitionFeature, readonly CaptureRequirementId[]>
> = {
  ocr: ['text-recognition'],
  asr: ['speech-recognition'],
  'asr.speakers': ['speaker-diarization'],
};

/** User-facing recognition requirements shown in settings and cards. */
export const RECOGNITION_REQUIREMENTS: readonly CaptureRequirementId[] = [
  'text-recognition',
  'speech-recognition',
  'speech-recognition-high-accuracy',
  'speaker-diarization',
  'vertical-japanese-reader',
];

export const INSTALLATION_ORDER = new Map<CaptureRequirementId, number>([
  ['text-recognition', 0],
  ['speech-recognition', 1],
  ['speech-recognition-high-accuracy', 2],
  ['speaker-diarization', 3],
  ['vertical-japanese-reader', 4],
  ['structuring-runtime', 5],
  ['structuring-model', 6],
]);

/**
 * The optional Taiwan speech pack: speech-to-text first, then speaker
 * identification, which only adds to a transcript. The user downloads either
 * one when they want it; neither is needed for documents.
 */
export const OPTIONAL_SPEECH_REQUIREMENTS: readonly CaptureRequirementId[] = [
  'speech-recognition',
  'speaker-diarization',
];

/** The optional speech requirements this runtime reports, in display order. */
export function selectSpeechPack(
  requirements: readonly RuntimeRequirement[],
): readonly RuntimeRequirement[] {
  return OPTIONAL_SPEECH_REQUIREMENTS.flatMap((requirementId) =>
    requirements.filter((requirement) => requirement.requirementId === requirementId));
}

/** The recognition requirements this runtime reports, in display order. */
export function selectRecognitionRequirements(
  requirements: readonly RuntimeRequirement[],
): readonly RuntimeRequirement[] {
  return RECOGNITION_REQUIREMENTS.flatMap((requirementId) =>
    requirements.filter((requirement) => requirement.requirementId === requirementId));
}

/** Whether every requirement for a recognition feature is installed (`ready`). */
export function isFeatureReady(
  requirements: readonly RuntimeRequirement[],
  feature: RecognitionFeature,
): boolean {
  const requiredIds = FEATURE_REQUIREMENTS[feature];
  return requiredIds.every((id) =>
    requirements.some(
      (requirement) =>
        requirement.requirementId === id && requirement.status === 'ready',
    ),
  );
}

/** Selects requirements for a recognition feature that are not yet `ready`. */
export function selectFeatureMissing(
  requirements: readonly RuntimeRequirement[],
  feature: RecognitionFeature,
): readonly RuntimeRequirement[] {
  const requiredIds = new Set(FEATURE_REQUIREMENTS[feature]);
  return requirements.filter(
    (requirement) =>
      requiredIds.has(requirement.requirementId)
      && requirement.status !== 'ready',
  );
}

/** Selects explicitly requested requirements that are not yet `ready`. */
export function selectRequestedMissing(
  requirements: readonly RuntimeRequirement[],
  requestedRequirements: ReadonlySet<CaptureRequirementId>,
): readonly RuntimeRequirement[] {
  return requirements.filter(
    (requirement) =>
      requestedRequirements.has(requirement.requirementId)
      && requirement.status !== 'ready',
  );
}

/** Selects and orders installable requirements from the requested IDs. */
export function selectInstallableRequirements(
  requirements: readonly RuntimeRequirement[],
  requestedRequirements: Iterable<CaptureRequirementId>,
): readonly RuntimeRequirement[] {
  const requested = new Set(requestedRequirements);
  return requirements
    .filter(
      (requirement) =>
        requested.has(requirement.requirementId)
        && requirement.status === 'installable',
    )
    .slice()
    .sort(
      (left, right) =>
        (INSTALLATION_ORDER.get(left.requirementId) ?? Number.MAX_SAFE_INTEGER)
        - (INSTALLATION_ORDER.get(right.requirementId) ?? Number.MAX_SAFE_INTEGER),
    );
}

/** True when a requirement is installable for the first time (`install` or absent `installKind`). */
export function isFirstRunInstallable(requirement: RuntimeRequirement): boolean {
  return (
    requirement.status === 'installable' &&
    (requirement.installKind == null || requirement.installKind === 'install')
  );
}

/** Selects and orders first-run installable requirements (never `update` or `reuse`). */
export function selectFirstRunInstallableRequirements(
  requirements: readonly RuntimeRequirement[],
  requestedRequirements: Iterable<CaptureRequirementId>,
): readonly RuntimeRequirement[] {
  return selectInstallableRequirements(requirements, requestedRequirements).filter(
    isFirstRunInstallable,
  );
}

/** True when an installable requirement is an update to an already-installed engine. */
export function isUpdateRequirement(
  requirement: RuntimeRequirement | null | undefined,
): boolean {
  return requirement?.status === 'installable' && requirement.installKind === 'update';
}

/** True when a requirement or its running/queued installation is performing a `reuse` check. */
export function isReuseCheckActive(
  requirement: RuntimeRequirement | null | undefined,
  installation: RuntimeInstallation | null | undefined,
): boolean {
  if (installation?.status === 'queued' || installation?.status === 'running') {
    return installation.installKind === 'reuse' || requirement?.installKind === 'reuse';
  }
  if (installation?.status === 'failed' || installation?.status === 'cancelled') {
    return false;
  }
  return requirement?.status === 'installable' && requirement.installKind === 'reuse';
}

/**
 * True when an installation ended in a failure or cancellation the user sees and can retry.
 * A failed `reuse` check is not one: the runtime turns the requirement into an `update`
 * offer with its download size, so the screens show that offer instead of an error.
 */
export function isVisibleInstallFailure(
  requirement: RuntimeRequirement,
  installation: RuntimeInstallation | null | undefined,
): boolean {
  const status = installation?.status;
  return (
    (status === 'failed' || status === 'cancelled') &&
    requirement.status !== 'ready' &&
    installation?.installKind !== 'reuse'
  );
}

/** Formats the size/status line for a requirement based on its `status` and `installKind`. */
export function installableSizeText(
  requirement: RuntimeRequirement,
  sizeLabel: string | null,
  messages: Pick<DesktopMessages, 'updateAvailableWithSize' | 'alreadyOnThisComputer'>,
): string | null {
  if (requirement.status !== 'installable') return sizeLabel;
  if (requirement.installKind === 'reuse') return null;
  if (requirement.installKind === 'update') {
    if (sizeLabel) return messages.updateAvailableWithSize(sizeLabel);
    return requirement.installStrategy === 'runtime-catalog'
      ? messages.alreadyOnThisComputer
      : null;
  }
  if (sizeLabel) return sizeLabel;
  return requirement.installStrategy === 'runtime-catalog'
    ? messages.alreadyOnThisComputer
    : null;
}

export interface RowRequirementState {
  readonly showInstallButton: boolean;
  readonly showProgressTestId: boolean;
  readonly hintText: string;
  readonly buttonLabel: string;
}

/** Computes the row-level install/update/reuse hint and button state for a queue row. */
export function describeRowRequirement(options: {
  readonly needsInstall: boolean;
  readonly installPercent: number | null;
  readonly isReuseChecking: boolean;
  readonly isUpdate: boolean;
  readonly updateHint: string | null;
  readonly installProgressLabel: string;
  readonly fallbackHint: string;
  readonly installButtonLabel: string;
  readonly messages: Pick<DesktopMessages, 'installProgressChecking' | 'offerUpdate'>;
}): RowRequirementState {
  const {
    needsInstall,
    installPercent,
    isReuseChecking,
    isUpdate,
    updateHint,
    installProgressLabel,
    fallbackHint,
    installButtonLabel,
    messages,
  } = options;
  let hintText = fallbackHint;
  if (isReuseChecking) {
    hintText = messages.installProgressChecking;
  } else if (installPercent !== null) {
    hintText = installProgressLabel;
  } else if (isUpdate && updateHint) {
    hintText = updateHint;
  }
  return {
    showInstallButton: needsInstall && installPercent === null && !isReuseChecking,
    showProgressTestId: installPercent !== null || isReuseChecking,
    hintText,
    buttonLabel: isUpdate ? messages.offerUpdate : installButtonLabel,
  };
}

/**
 * Why the high-accuracy speech unit is not used or not offered. The runtime lists it
 * `unavailable` on the cpu speech content and, when an earlier copy is still there,
 * `ready` with a detail: installed, removable, never used. Other rows have no note.
 */
export function highAccuracyNote(
  requirement: RuntimeRequirement,
  messages: Pick<DesktopMessages, 'highAccuracyNotUsed' | 'highAccuracyGpuOnly'>,
): string | null {
  if (requirement.requirementId !== 'speech-recognition-high-accuracy') return null;
  if (requirement.status === 'unavailable') return messages.highAccuracyGpuOnly;
  if (requirement.status === 'ready' && requirement.detail) {
    return messages.highAccuracyNotUsed;
  }
  return null;
}

/** Indicates whether an active model option must be selected by the user. */
export function modelSelectionRequired(
  options: readonly StructuringModelOption[],
): boolean {
  return options.length > 0 && !options.some((option) => option.status === 'active');
}

/** Returns the active model option, if the catalog has one. */
export function activeModelOption(
  options: readonly StructuringModelOption[],
): StructuringModelOption | null {
  return options.find((option) => option.status === 'active') ?? null;
}

const SPEECH_CAPTURE_REQUIREMENTS = new Set<CaptureRequirementId>([
  'speech-recognition',
  'speech-recognition-high-accuracy',
  'speaker-diarization',
]);

const OCR_CAPTURE_REQUIREMENTS = new Set<CaptureRequirementId>([
  'text-recognition',
  'vertical-japanese-reader',
]);

/**
 * Whether a capture that is still processing or saving needs this requirement.
 * The runtime does not record which engine a capture used, so a recording
 * blocks both speech requirements and a document blocks both OCR requirements.
 */
export function captureNeedsRequirement(
  requirementId: CaptureRequirementId,
  documents: readonly DesktopLibrarySummary[],
): boolean {
  const active = documents.filter(
    (document) => document.status === 'processing' || document.status === 'persisting',
  );
  if (active.length === 0) return false;
  if (SPEECH_CAPTURE_REQUIREMENTS.has(requirementId)) {
    return active.some((document) => isRecordingMediaType(document.mediaType));
  }
  if (OCR_CAPTURE_REQUIREMENTS.has(requirementId)) {
    return active.some((document) => !isRecordingMediaType(document.mediaType));
  }
  return true;
}
