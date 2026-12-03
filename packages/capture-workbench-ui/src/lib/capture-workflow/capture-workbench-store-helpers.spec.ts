import { firstValueFrom, of, throwError } from 'rxjs';
import { retryUncertainResponse } from '../capture-client-errors';
import { CAPTURE_WORKBENCH_MESSAGES } from '../i18n/messages';
import { emptyCaptureMessage, partialCaptureToRaw, streamingStage } from './capture-workbench-store-helpers';
import type { PartialCapture } from '../contracts';
import { DOCUMENT } from '../testing/capture-test-support';

describe('empty capture text', () => {
  it.each(['pdf', 'image', 'recording'] as const)('labels an empty completed %s result', (sourceKind) => {
    const result = { ...DOCUMENT, rawSegments: [], blocks: [], sourceText: '', targetText: '', structuringEngine: null };
    const task = { status: 'completed' as const, sourceKind, result };
    expect(emptyCaptureMessage(task, CAPTURE_WORKBENCH_MESSAGES['zh-TW'])).toBe(
      sourceKind === 'recording' ? '沒有辨識到語音。' : '沒有辨識到文字。',
    );
    expect(emptyCaptureMessage({ ...task, status: 'processing' }, CAPTURE_WORKBENCH_MESSAGES['zh-TW'])).toBeNull();
    expect(emptyCaptureMessage({ ...task, result: DOCUMENT }, CAPTURE_WORKBENCH_MESSAGES['zh-TW'])).toBeNull();
  });
  it('preserves zero segments and empty text in a partial result', () => {
    const partial: PartialCapture = {
      protocolVersion: '2',
      captureId: 'empty-capture',
      source: { fileName: 'silence.wav', mediaType: 'audio/wav', bytes: 1, sha256: 'a'.repeat(64) },
      revision: 1,
      coveredUntilMs: 1000,
      segments: [],
      sourceText: '',
      extractionEngine: { engine: 'speech-recognition', model: 'test-model', digest: `sha256:${'b'.repeat(64)}`, device: 'cpu' },
      updatedAt: '2026-11-30T00:00:00Z',
    };
    expect(partialCaptureToRaw(partial)).toMatchObject({ segments: [], sourceText: '' });
  });
});

describe('speaker identification stages', () => {
  it.each(['loading-model', 'transcribing', 'identifying-speakers'] as const)(
    'keeps the runtime stage %s and labels it in every language',
    (stage) => {
      expect(streamingStage(stage)).toBe(stage);
      for (const messages of Object.values(CAPTURE_WORKBENCH_MESSAGES)) {
        expect(messages.taskStage[stage]).toBeTruthy();
      }
    },
  );

  it('shows an unknown runtime stage as preprocessing', () => {
    expect(streamingStage('some-future-stage')).toBe('preprocessing');
  });
});

describe('capture request retry policy', () => {
  it.each([
    { code: 'stream_validation_error', status: 400 },
    { code: 'stream_validation_error' },
    { status: 403 },
  ])('does not replay a definite host failure: %j', async (failure) => {
    const operation = vi.fn(() => throwError(() => failure));

    await expect(
      firstValueFrom(
        retryUncertainResponse(operation, new AbortController().signal),
      ),
    ).rejects.toBe(failure);
    expect(operation).toHaveBeenCalledTimes(1);
  });

  it.each([{ code: 'invalid_response' }, { status: 0 }, { status: 503 }])(
    'retries an uncertain response once: %j',
    async (failure) => {
      const operation = vi
        .fn()
        .mockImplementationOnce(() => throwError(() => failure))
        .mockImplementationOnce(() => of('accepted'));

      await expect(
        firstValueFrom(
          retryUncertainResponse(operation, new AbortController().signal),
        ),
      ).resolves.toBe('accepted');
      expect(operation).toHaveBeenCalledTimes(2);
    },
  );
});
