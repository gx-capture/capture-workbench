// Verifies requirement selection and removal guards for recognition features.
import type { RuntimeRequirement } from '@gx-capture/capture-workbench-ui';
import type { DesktopLibrarySummary } from '../contracts';
import { desktopMessages, setDesktopLocale } from '../i18n/desktop-messages';
import {
  captureNeedsRequirement,
  FEATURE_REQUIREMENTS,
  highAccuracyNote,
  installableSizeText,
  isFeatureReady,
  isReuseCheckActive,
  isUpdateRequirement,
  selectFeatureMissing,
  selectFirstRunInstallableRequirements,
  selectInstallableRequirements,
  selectRecognitionRequirements,
  selectRequestedMissing,
  selectSpeechPack,
} from './recognition-requirements';

function requirement(
  requirementId: RuntimeRequirement['requirementId'],
  status: RuntimeRequirement['status'] = 'installable',
  downloadBytes?: number | null,
  installKind?: RuntimeRequirement['installKind'],
): RuntimeRequirement {
  return {
    requirementId,
    kind: requirementId,
    displayName: requirementId,
    status,
    requiredFor: [],
    installStrategy: 'runtime-catalog',
    optional: requirementId !== 'text-recognition',
    ...(downloadBytes === undefined ? {} : { downloadBytes }),
    ...(installKind === undefined ? {} : { installKind }),
  };
}

describe('feature requirements and speech pack', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  const requirements = [
    requirement('vertical-japanese-reader', 'installable', 120_000_000),
    requirement('speaker-diarization', 'installable', 300_000_000),
    requirement('text-recognition', 'ready', 144_000_000),
    requirement('speech-recognition', 'installable', 2_800_000_000),
  ];

  it('maps each recognition feature to its own requirement', () => {
    expect(FEATURE_REQUIREMENTS).toEqual({
      ocr: ['text-recognition'],
      asr: ['speech-recognition'],
      'asr.speakers': ['speaker-diarization'],
    });
    expect(isFeatureReady(requirements, 'ocr')).toBe(true);
    expect(isFeatureReady(requirements, 'asr')).toBe(false);
    expect(isFeatureReady(requirements, 'asr.speakers')).toBe(false);
    expect(
      selectFeatureMissing(requirements, 'asr').map((item) => item.requirementId),
    ).toEqual(['speech-recognition']);
  });

  it('never asks an ASR-only user for OCR when speech recognition is ready', () => {
    const asrOnly = [
      requirement('text-recognition', 'installable'),
      requirement('speech-recognition', 'ready'),
      requirement('speaker-diarization', 'installable'),
    ];
    expect(isFeatureReady(asrOnly, 'asr')).toBe(true);
    expect(selectFeatureMissing(asrOnly, 'asr')).toEqual([]);
    expect(isFeatureReady(asrOnly, 'ocr')).toBe(false);
  });

  it('lists speech-to-text before speaker identification and nothing else', () => {
    expect(
      selectSpeechPack(requirements).map((item) => item.requirementId),
    ).toEqual(['speech-recognition', 'speaker-diarization']);
  });

  it('lists recognition requirements in canonical order', () => {
    expect(
      selectRecognitionRequirements(requirements).map((item) => item.requirementId),
    ).toEqual([
      'text-recognition',
      'speech-recognition',
      'speaker-diarization',
      'vertical-japanese-reader',
    ]);
  });

  it('lists high-accuracy speech after speech-to-text, outside the speech pack and the recording requirements', () => {
    const withUnit = [
      ...requirements,
      requirement('speech-recognition-high-accuracy', 'installable', 4_090_000_000),
    ];
    expect(
      selectRecognitionRequirements(withUnit).map((item) => item.requirementId),
    ).toEqual([
      'text-recognition',
      'speech-recognition',
      'speech-recognition-high-accuracy',
      'speaker-diarization',
      'vertical-japanese-reader',
    ]);
    expect(
      selectInstallableRequirements(withUnit, [
        'speaker-diarization',
        'speech-recognition-high-accuracy',
        'speech-recognition',
      ]).map((item) => item.requirementId),
    ).toEqual(['speech-recognition', 'speech-recognition-high-accuracy', 'speaker-diarization']);
    expect(
      selectSpeechPack(withUnit).map((item) => item.requirementId),
    ).toEqual(['speech-recognition', 'speaker-diarization']);
    const speechReady = [
      requirement('speech-recognition', 'ready'),
      requirement('speech-recognition-high-accuracy', 'installable', 4_090_000_000),
    ];
    expect(isFeatureReady(speechReady, 'asr')).toBe(true);
    expect(selectFeatureMissing(speechReady, 'asr')).toEqual([]);
  });

  it.each(['zh-TW', 'en'] as const)('says why high-accuracy speech is not used or not offered (%s)', (locale) => {
    setDesktopLocale(locale);
    const messages = desktopMessages();
    const unit = (
      status: RuntimeRequirement['status'],
      detail: string | null,
    ): RuntimeRequirement => ({ ...requirement('speech-recognition-high-accuracy', status), detail });
    expect(highAccuracyNote(unit('unavailable', 'runs only with the cuda content'), messages)).toBe(
      messages.highAccuracyGpuOnly,
    );
    expect(highAccuracyNote(unit('ready', 'Installed but not used'), messages)).toBe(
      messages.highAccuracyNotUsed,
    );
    expect(highAccuracyNote(unit('ready', null), messages)).toBeNull();
    expect(highAccuracyNote(unit('installable', null), messages)).toBeNull();
    expect(
      highAccuracyNote({ ...requirement('speech-recognition', 'ready'), detail: 'model not installed' }, messages),
    ).toBeNull();
    expect(messages.highAccuracyGpuOnly).toBe(
      locale === 'zh-TW'
        ? '只能搭配 GPU 版語音辨識使用；這台電腦使用 CPU 版。'
        : 'Works only with the GPU version of speech recognition; this computer uses the CPU version.',
    );
  });

  it('never holds up documents until the user asks for a requirement', () => {
    expect(selectRequestedMissing(requirements, new Set())).toEqual([]);
    expect(
      selectRequestedMissing(
        requirements,
        new Set(['speech-recognition']),
      ).map((item) => item.requirementId),
    ).toEqual(['speech-recognition']);
    expect(
      selectInstallableRequirements(requirements, [
        'speaker-diarization',
        'speech-recognition',
      ]).map((item) => item.requirementId),
    ).toEqual(['speech-recognition', 'speaker-diarization']);
  });

  it('excludes update and reuse requirements from first-run install prompts', () => {
    const mixed = [
      requirement('text-recognition', 'installable', 144_000_000, 'update'),
      requirement('speech-recognition', 'installable', null, 'reuse'),
      requirement('speaker-diarization', 'installable', 300_000_000, 'install'),
      requirement('vertical-japanese-reader', 'installable', 120_000_000),
    ];
    expect(
      selectFirstRunInstallableRequirements(mixed, [
        'text-recognition',
        'speech-recognition',
        'speaker-diarization',
        'vertical-japanese-reader',
      ]).map((item) => item.requirementId),
    ).toEqual(['speaker-diarization', 'vertical-japanese-reader']);
  });

  it('formats installKind states and size text in both locales', () => {
    const updateWithSize = requirement('text-recognition', 'installable', 144_000_000, 'update');
    const updateNoSize = requirement('speech-recognition', 'installable', null, 'update');
    const reuseReq = requirement('speaker-diarization', 'installable', null, 'reuse');
    expect(isUpdateRequirement(updateWithSize)).toBe(true);
    expect(isReuseCheckActive(reuseReq, null)).toBe(true);
    expect(
      isReuseCheckActive(updateWithSize, {
        installationId: 'inst-1',
        requirementId: 'text-recognition',
        status: 'failed',
        installKind: 'reuse',
        progress: 0.2,
        createdAt: '2026-12-20T00:00:00Z',
        updatedAt: '2026-12-20T00:00:00Z',
      }),
    ).toBe(false);

    expect(installableSizeText(updateWithSize, '約 144 MB', desktopMessages())).toBe(
      '有新版本，需下載約 144 MB',
    );
    expect(installableSizeText(updateNoSize, null, desktopMessages())).toBe(
      '已在這台電腦上，不需下載',
    );
    expect(installableSizeText(reuseReq, null, desktopMessages())).toBeNull();

    setDesktopLocale('en');
    expect(installableSizeText(updateWithSize, '~144 MB', desktopMessages())).toBe(
      'A new version is available; about 144 MB to download',
    );
    expect(installableSizeText(updateNoSize, null, desktopMessages())).toBe(
      'Already on this computer, no download needed',
    );
  });
});

describe('captureNeedsRequirement', () => {
  const document = (
    status: DesktopLibrarySummary['status'],
    mediaType: string,
  ): DesktopLibrarySummary => ({
    documentId: 'b'.repeat(32),
    fileName: 'source',
    mediaType,
    byteLength: 8,
    createdAtMs: 1,
    updatedAtMs: 1,
    status,
  });

  it('blocks the requirements that kind of active capture needs', () => {
    const pdf = document('processing', 'application/pdf');
    const image = document('persisting', 'image/png');
    const audio = document('processing', 'audio/mpeg');
    const video = document('persisting', 'video/mp4');
    expect(captureNeedsRequirement('text-recognition', [pdf])).toBe(true);
    expect(captureNeedsRequirement('vertical-japanese-reader', [image])).toBe(true);
    expect(captureNeedsRequirement('speech-recognition', [pdf])).toBe(false);
    expect(captureNeedsRequirement('speech-recognition', [audio])).toBe(true);
    expect(captureNeedsRequirement('speaker-diarization', [video])).toBe(true);
    expect(captureNeedsRequirement('speech-recognition-high-accuracy', [audio])).toBe(true);
    expect(captureNeedsRequirement('speech-recognition-high-accuracy', [pdf])).toBe(false);
    expect(captureNeedsRequirement('text-recognition', [audio])).toBe(false);
    expect(captureNeedsRequirement('structuring-runtime', [pdf])).toBe(true);
    expect(captureNeedsRequirement('text-recognition', [])).toBe(false);
    expect(
      captureNeedsRequirement('text-recognition', [
        document('queued', 'application/pdf'),
        document('awaiting_confirmation', 'application/pdf'),
      ]),
    ).toBe(false);
  });
});
