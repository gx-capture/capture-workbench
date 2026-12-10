import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { decodeJson, type RuntimeResponseModel } from './codec';
import type {
  CaptureDocument,
  CaptureOperation,
  RawCapture,
  RuntimeInstallation,
  RuntimeRequirements,
  StructuringSession,
} from './contracts';

const samples = JSON.parse(
  readFileSync(
    resolve(
      __dirname,
      '../../capture-runtime/tests/fixtures/speaker-wire-samples.json',
    ),
    'utf8',
  ),
) as Record<string, unknown>;

function decode<T>(name: string, model: RuntimeResponseModel): Promise<T> {
  return decodeJson<T>(
    new Response(JSON.stringify(samples[name])),
    undefined,
    model,
  );
}

describe('what the runtime sends for speakers', () => {
  it.each([
    { elapsedMs: -1 },
    { elapsedMs: 1.5 },
    { elapsedMs: true },
    { stageMs: { inference: -1 } },
    { stageMs: { inference: true } },
    { stageMs: { ' ': 1 } },
  ])('rejects invalid engine timings in a provider %j', async (timings) => {
    const session = {
      protocolVersion: '2', sessionId: 'session', captureId: 'capture',
      sourceSha256: 'a'.repeat(64), contractSetSha256: 'b'.repeat(64),
      providerCapability: {
        provider: { engine: 'host', model: 'test', digest: `sha256:${'a'.repeat(64)}`, ...timings },
        schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
      },
      schemaDialect: 'https://json-schema.org/draft/2020-12/schema', batchCount: 1,
      nextBatchIndex: 0, sessionDigest: 'c'.repeat(64), status: 'open',
      createdAt: '2026-01-01T00:00:00Z', updatedAt: '2026-01-01T00:00:00Z',
    };
    await expect(decodeJson<StructuringSession>(Response.json(session), undefined, 'StructuringSession'))
      .rejects.toThrow('processing times');
  });

  it('preserves optional device processing times on both document engines', async () => {
    const original = await decode<CaptureDocument>('captureDocument', 'CaptureDocument');
    const extractionEngine = {
      ...original.extractionEngine,
      elapsedMs: 1500,
      stageMs: { modelLoad: 100, transcription: 900, alignerLoad: 100, alignment: 300 },
    };
    const diarizationEngine = {
      ...original.diarizationEngine!,
      elapsedMs: 2300,
      stageMs: { modelLoad: 200, inference: 1200, postprocessing: 0 },
    };
    const document = await decodeJson<CaptureDocument>(
      Response.json({ ...original, extractionEngine, diarizationEngine }),
      undefined,
      'CaptureDocument',
    );
    expect(document.extractionEngine).toEqual(extractionEngine);
    expect(document.diarizationEngine).toEqual(diarizationEngine);
  });

  it('decodes a capture with speakers, their samples and overlap', async () => {
    const raw = await decode<RawCapture>('rawCapture', 'RawCapture');
    expect(raw.segments.map((segment) => segment.speaker)).toEqual([
      'SPEAKER_00',
      null,
    ]);
    expect(raw.segments[1].speakerOverlap).toBe(true);
    expect(raw.speakers?.map((speaker) => speaker.speakerId)).toEqual([
      'SPEAKER_00',
      'SPEAKER_01',
    ]);
    expect(raw.speakers?.[0].sample).toEqual({
      kind: 'time',
      startMs: 0,
      endMs: 1000,
    });
    expect(raw.diarizationEngine?.engine).toBe('speaker-diarization');
    expect(raw.extractionEngine.expectedTermCount).toBe(2);
    expect(raw.diarizationEngine?.expectedTermCount).toBeUndefined();

    const document = await decode<CaptureDocument>(
      'captureDocument',
      'CaptureDocument',
    );
    expect(document.speakers).toEqual(raw.speakers);
    expect(document.extractionEngine.expectedTermCount).toBe(2);
    expect(raw.recognitionIssues).toEqual([
      { code: 'generation_limit_reached', locator: { kind: 'time', startMs: 0, endMs: 2000 } },
      { code: 'repetition_stopped', locator: null },
    ]);
    expect(document.recognitionIssues).toEqual(raw.recognitionIssues);
  });

  it('decodes a capture without speakers and an optional unit', async () => {
    const raw = await decode<RawCapture>(
      'rawCaptureWithoutSpeakers',
      'RawCapture',
    );
    expect(raw.speakers).toEqual([]);
    expect(raw.diarizationEngine).toBeNull();
    expect(raw.recognitionIssues).toEqual([]);

    const requirements = await decode<{
      items: { requirementId: string; optional?: boolean }[];
    }>('runtimeRequirements', 'RuntimeRequirements');
    expect(requirements.items[0]).toMatchObject({
      requirementId: 'speaker-diarization',
      optional: true,
    });
  });

  it.each([
    { code: 'gpu_fallback', locator: null },
    { code: 'repetition_stopped' },
    { code: 'generation_limit_reached', locator: { kind: 'time', startMs: 10, endMs: 10 } },
  ])('rejects malformed recognition issues %j', async (issue) => {
    const raw = await decode<RawCapture>('rawCapture', 'RawCapture');
    await expect(
      decodeJson<RawCapture>(
        Response.json({ ...raw, recognitionIssues: [issue] }),
        undefined,
        'RawCapture',
      ),
    ).rejects.toThrow('recognition issues');
  });

  it('decodes the download size and the bytes an install has downloaded', async () => {
    const requirements = await decode<RuntimeRequirements>(
      'runtimeRequirements',
      'RuntimeRequirements',
    );
    expect(requirements.items[1]).toMatchObject({
      requirementId: 'speech-recognition',
      downloadBytes: 10_480_000_000,
    });

    const installation = await decode<RuntimeInstallation>(
      'runtimeInstallation',
      'RuntimeInstallation',
    );
    expect([installation.downloadedBytes, installation.downloadBytes]).toEqual([
      2_950_000_000, 10_480_000_000,
    ]);
  });

  it('decodes page progress for a document and covered time for a recording', async () => {
    const document = await decode<CaptureOperation>(
      'documentCaptureOperation',
      'CaptureOperation',
    );
    expect([document.pagesDone, document.pagesTotal]).toEqual([9, 12]);
    expect(document.durationMs).toBeNull();

    const recording = await decode<CaptureOperation>(
      'recordingCaptureOperation',
      'CaptureOperation',
    );
    expect([recording.coveredUntilMs, recording.durationMs]).toEqual([
      724_000, 2_490_000,
    ]);
    expect(recording.pagesTotal).toBeNull();

    const event = samples['documentCaptureEvent'] as Record<string, unknown>;
    expect([event['pagesDone'], event['pagesTotal']]).toEqual([9, 12]);
  });
});
