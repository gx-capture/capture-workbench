// eslint-disable-next-line @nx/enforce-module-boundaries -- repository tooling reads shared release intent.
import { RELEASE_VERSION } from '../../../tools/release/release-intent.ts';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import {
  assertPdfPageCoverage,
  parsePdfPageExpectationText,
} from './pdf-page-coverage.ts';
import {
  assertRealMediaEvidence,
  assertRealMediaRequirementsAvailable,
  dependencyOrder,
  expectedProvenanceFromSourceLock,
  extractHostCaptureResult,
  isAwaitingStructuringOrTerminal,
  observeKnownRuntimeProcesses,
  observeOwnedRuntimeTree,
  readPdfPageExpectation,
  ownedRuntimeObserverTimeoutMs,
  parseOwnedRuntimeEvidence,
  runtimeEnvironment,
} from './real-media-smoke.ts';

const unavailableCatalog = {
  catalogVersion: '2',
  runtimeVersion: '0.3.8',
  requirements: dependencyOrder.map((requirementId) => ({
    requirementId,
    artifacts: [],
    modelFiles: null,
    unavailableReason: `${requirementId} is not published`,
  })),
};

function modelEnabledCatalog(runtimeVersion = RELEASE_VERSION) {
  return {
    catalogVersion: '2',
    runtimeVersion,
    requirements: dependencyOrder.map((requirementId) => ({
      requirementId,
      // The high-accuracy speech unit is models only.
      artifacts:
        requirementId === 'speech-recognition-high-accuracy'
          ? []
          : [{ fileName: `${requirementId}.zip` }],
      modelFiles: { entryPoint: 'model' },
      unavailableReason: null,
    })),
  };
}

test('real-media preflight names every unavailable requirement', () => {
  assert.throws(
    () =>
      assertRealMediaRequirementsAvailable(
        {
          approval: {
            approvedAt: null,
            approvedBy: null,
            blockers: ['approval remains blocked'],
            status: 'blocked',
          },
          requirements: [],
        },
        unavailableCatalog,
      ),
    (error: unknown) => {
      assert.match(
        error instanceof Error ? error.message : String(error),
        /before release-artifact build or app startup/u,
      );
      assert.match(
        error instanceof Error ? error.message : String(error),
        /unavailable requirements: text-recognition \([\s\S]*speech-recognition/u,
      );
      assert.match(
        error instanceof Error ? error.message : String(error),
        /embedded engine catalog marks it unavailable/u,
      );
      return true;
    },
  );
});

test('approved model-enabled lock preserves the generated-catalog path', () => {
  assert.doesNotThrow(() =>
    assertRealMediaRequirementsAvailable(
      {
        approval: { blockers: [], status: 'approved' },
        releaseVersion: RELEASE_VERSION,
        requirements: dependencyOrder.map((requirementId) => ({
          requirementId,
        })),
      },
      modelEnabledCatalog(),
    ),
  );
});

const approvedModelLock = {
  approval: { blockers: [], status: 'approved' },
  releaseVersion: RELEASE_VERSION,
  requirements: dependencyOrder.map((requirementId) => ({ requirementId })),
};

function speechContentsCatalog(cpuUnavailable = false) {
  return {
    catalogVersion: '2',
    runtimeVersion: RELEASE_VERSION,
    requirements: [
      {
        requirementId: 'text-recognition',
        artifacts: [{ fileName: 'text-recognition.zip' }],
        modelFiles: { entryPoint: 'model' },
        unavailableReason: null,
      },
      {
        requirementId: 'speech-recognition',
        contents: [
          {
            id: 'cuda',
            artifacts: [{ fileName: 'speech-cuda.zip' }],
            modelFiles: { entryPoint: 'model' },
            unavailableReason: null,
          },
          {
            id: 'cpu',
            artifacts: cpuUnavailable ? [] : [{ fileName: 'speech-cpu.zip' }],
            modelFiles: cpuUnavailable ? null : { entryPoint: 'model' },
            unavailableReason: cpuUnavailable
              ? 'cpu speech worker is not published'
              : null,
          },
        ],
      },
      {
        requirementId: 'speech-recognition-high-accuracy',
        artifacts: [],
        modelFiles: { entryPoint: 'model' },
        unavailableReason: null,
      },
    ],
  };
}

test('real-media preflight needs the models-only high-accuracy speech unit, without a worker', () => {
  type Entry = Record<string, unknown>;
  const catalog = speechContentsCatalog() as unknown as { requirements: Entry[] };
  const withWorker = structuredClone(catalog);
  const unit = withWorker.requirements[2];
  assert.ok(unit);
  unit['artifacts'] = [{ fileName: 'speech-recognition-high-accuracy.zip' }];
  const without = { ...catalog, requirements: catalog.requirements.slice(0, 2) };
  assert.throws(
    () => assertRealMediaRequirementsAvailable(approvedModelLock, withWorker),
    /speech-recognition-high-accuracy \(embedded engine catalog does not contain a complete worker\/model delivery\)/u,
  );
  assert.throws(
    () => assertRealMediaRequirementsAvailable(approvedModelLock, without),
    /speech-recognition-high-accuracy \(embedded engine catalog does not expose it\)/u,
  );
});

test('real-media preflight accepts a speech requirement whose contents are both complete', () => {
  assert.doesNotThrow(() =>
    assertRealMediaRequirementsAvailable(approvedModelLock, speechContentsCatalog()),
  );
});

test('real-media preflight rejects a speech content that is unavailable', () => {
  assert.throws(
    () =>
      assertRealMediaRequirementsAvailable(
        approvedModelLock,
        speechContentsCatalog(true),
      ),
    (error: unknown) => {
      const message = error instanceof Error ? error.message : String(error);
      assert.match(message, /speech-recognition/u);
      assert.match(message, /marks it unavailable/u);
      return true;
    },
  );
});

test('real-media preflight rejects a speech content without a worker, or a malformed contents list', () => {
  type SpeechEntry = Record<string, unknown> & { contents: Array<Record<string, unknown>> };
  const changed = (change: (speech: SpeechEntry) => void) => {
    const catalog = speechContentsCatalog() as unknown as { requirements: SpeechEntry[] };
    const speech = catalog.requirements[1];
    assert.ok(speech);
    change(speech);
    return catalog;
  };
  const withoutWorker = changed((speech) => {
    const cpu = speech.contents[1];
    assert.ok(cpu);
    cpu.artifacts = [];
  });
  const malformed = changed((speech) => {
    speech.contents = [];
  });
  for (const catalog of [withoutWorker, malformed]) {
    assert.throws(
      () => assertRealMediaRequirementsAvailable(approvedModelLock, catalog),
      /speech-recognition \(embedded engine catalog does not contain a complete worker\/model delivery\)/u,
    );
  }
});

test('model-enabled preflight rejects immutable v0.3.8', () => {
  assert.throws(
    () =>
      assertRealMediaRequirementsAvailable(
        {
          approval: { blockers: [], status: 'approved' },
          releaseVersion: '0.3.8',
          requirements: dependencyOrder.map((requirementId) => ({
            requirementId,
          })),
        },
        modelEnabledCatalog('0.3.8'),
      ),
    /unused successor version.*v0\.3\.8 is immutable core-only/u,
  );
});

test('real-media runtime environment removes ambient provider and model overrides', () => {
  const legacyModelDirectoryKey = 'CAPTURE_WHISPER_MODELS_DIR';
  const environment = runtimeEnvironment(
    'C:\\owned-app-data',
    43123,
    't'.repeat(64),
    {
      ocrModel: 'pp-ocrv6-medium',
      speechModel: 'tea-asr-1.1-mini',
      speechDevice: 'cpu',
      speechPreferGpu: true,
    },
    {
      PATH: 'C:\\Windows\\System32',
      CAPTURE_EXTRACTION_PROVIDER: 'fake',
      [legacyModelDirectoryKey]: 'C:\\ambient-legacy-models',
      CAPTURE_SPEECH_PREFER_GPU: 'false',
      CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK: 'false',
      CAPTURE_REAL_MEDIA_PDF: 'C:\\secret-fixture.pdf',
      CAPTURE_SPEECH_RECOGNITION_VARIANT: 'cpu',
      OLLAMA_MODELS: 'C:\\ambient-ollama',
    },
  );

  assert.equal(environment.PATH, 'C:\\Windows\\System32');
  assert.equal(environment.CAPTURE_EXTRACTION_PROVIDER, 'runtime');
  assert.equal(environment[legacyModelDirectoryKey], undefined);
  assert.equal(environment.CAPTURE_REAL_MEDIA_PDF, undefined);
  assert.equal(environment.OLLAMA_MODELS, undefined);
  assert.equal(environment.CAPTURE_SPEECH_PREFER_GPU, 'true');
  assert.equal(environment.CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK, undefined);
  // An ambient cpu cannot reach the runtime: the smoke installs cuda on any machine.
  assert.equal(environment.CAPTURE_SPEECH_RECOGNITION_VARIANT, 'cuda');
  assert.equal(environment.CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN, undefined);
  assert.equal(environment.CAPTURE_SMOKE_WORKER_MIRROR_URL, undefined);
  assert.equal(environment.CAPTURE_ENGINE_CACHE_DIR, undefined);
});

test('real-media runtime environment forwards Windows cache/user variables and optional worker mirror', () => {
  const environment = runtimeEnvironment(
    'C:\\owned-app-data',
    43123,
    't'.repeat(64),
    {
      ocrModel: 'pp-ocrv6-medium',
      speechModel: 'tea-asr-1.1',
      speechDevice: 'cuda',
      speechPreferGpu: true,
    },
    {
      LocalAppData: 'C:\\Users\\tester\\AppData\\Local',
      Temp: 'C:\\Users\\tester\\AppData\\Local\\Temp',
      USERNAME: 'tester',
      USERPROFILE: 'C:\\Users\\tester',
    },
    'http://127.0.0.1:44123',
  );

  assert.equal(environment.LOCALAPPDATA, 'C:\\Users\\tester\\AppData\\Local');
  assert.equal(environment.TEMP, 'C:\\Users\\tester\\AppData\\Local\\Temp');
  assert.equal(environment.USERNAME, 'tester');
  assert.equal(environment.USERPROFILE, 'C:\\Users\\tester');
  assert.equal(environment.CAPTURE_SMOKE_WORKER_MIRROR_OPT_IN, '1');
  assert.equal(environment.CAPTURE_SMOKE_WORKER_MIRROR_URL, 'http://127.0.0.1:44123');
  assert.equal(environment.CAPTURE_ENGINE_CACHE_DIR, 'off');
});

test('isAwaitingStructuringOrTerminal recognizes v2 awaiting_structuring and terminal states', () => {
  for (const ready of ['awaiting_structuring', 'completed', 'failed', 'cancelled']) {
    assert.equal(isAwaitingStructuringOrTerminal(ready), true, `expected ${ready} to stop polling`);
  }
  for (const active of ['waiting_input', 'extracting', 'structuring']) {
    assert.equal(isAwaitingStructuringOrTerminal(active), false, `expected ${active} to keep polling`);
  }
});

test('extractHostCaptureResult reads nested v2 result and rejects invalid payloads', () => {
  const validDigest = `sha256:${'1'.repeat(64)}`;
  assert.deepEqual(
    extractHostCaptureResult(
      {
        operation: { captureId: 'cap-1', status: 'completed' },
        raw: { schemaVersion: '2' },
        result: {
          schemaVersion: '2',
          extractionEngine: { engine: 'text-recognition' },
          structuringEngine: { engine: 'host', digest: validDigest },
        },
      },
      'text-recognition',
    ),
    {
      schemaVersion: '2',
      extractionEngine: { engine: 'text-recognition' },
      structuringEngine: { engine: 'host', digest: validDigest },
    },
  );

  assert.throws(
    () =>
      extractHostCaptureResult(
        {
          schemaVersion: '2',
          extractionEngine: { engine: 'text-recognition' },
          structuringEngine: { engine: 'host', digest: validDigest },
        },
        'text-recognition',
      ),
    /v2 host structuring provenance/u,
  );

  assert.throws(
    () =>
      extractHostCaptureResult(
        {
          result: {
            schemaVersion: '2',
            extractionEngine: { engine: 'text-recognition' },
            structuringEngine: { engine: 'ollama', digest: validDigest },
          },
        },
        'text-recognition',
      ),
    /v2 host structuring provenance/u,
  );
});

test('source-lock speech role is the production worker model provenance', () => {
  const expected = expectedProvenanceFromSourceLock({
    fixtures: [
      {
        kind: 'ocr',
        expectedEngine: 'text-recognition',
        expectedModel: 'pp-ocrv6-medium',
        expectedDevice: 'directml',
      },
      {
        kind: 'speech-recognition',
        expectedEngine: 'speech-recognition',
        expectedModel: 'tea-asr-1.1-mini',
        expectedDevice: 'cpu',
        preferGpu: true,
      },
    ],
  });

  assert.equal(expected.speechModel, 'tea-asr-1.1-mini');
  assert.equal(expected.speechDevice, 'cpu');
  assert.equal(expected.speechPreferGpu, true);
});

test('owned runtime evidence keeps descendant and listener identities bounded', () => {
  assert.deepEqual(
    parseOwnedRuntimeEvidence({
      pids: [10, 11],
      listeners: [{ pid: 11, port: 43123 }],
    }),
    {
      pids: [10, 11],
      listeners: [{ pid: 11, port: 43123 }],
    },
  );
  assert.throws(
    () => parseOwnedRuntimeEvidence({ pids: [10], listeners: [{ pid: 11 }] }),
    /listener port was invalid/u,
  );
});

test(
  'Windows owned runtime observer captures and rechecks the exact process identity',
  { skip: process.platform !== 'win32' },
  () => {
    const tree = observeOwnedRuntimeTree(process.pid);
    assert.ok(tree.pids.includes(process.pid));
    const known = observeKnownRuntimeProcesses([process.pid]);
    assert.deepEqual(known.pids, [process.pid]);
  },
);

test('owned runtime observer leaves enough budget for hosted Windows process probes', () => {
  assert.ok(ownedRuntimeObserverTimeoutMs >= 45_000);
});

test('real-media diagnostic cannot claim release or consumer E2E acceptance', () => {
  const report = {
    evidenceKind: 'real-core-first-media-diagnostic' as const,
    releaseGateSatisfied: false as const,
    consumerE2e: false as const,
    dependencyOrder,
    pdf: {
      extractionEngine: 'text-recognition',
      model: 'pp-ocrv6-medium',
      device: 'directml',
      segmentCount: 1,
      pageLocators: 1,
    },
    image: {
      extractionEngine: 'text-recognition',
      model: 'pp-ocrv6-medium',
      device: 'directml',
      segmentCount: 1,
      pageLocators: 1,
    },
    audio: {
      extractionEngine: 'speech-recognition',
      model: 'tea-asr-1.1-mini',
      device: 'cpu',
      segmentCount: 1,
      timeLocators: 1,
    },
    pdfPageComparison: 'skipped' as const,
    hostStructuring: true as const,
    capturesDeletedAfterVerification: true as const,
    ownedProcessCleanupVerified: true as const,
  };
  assert.doesNotThrow(() => assertRealMediaEvidence(report));
  assert.doesNotThrow(() =>
    assertRealMediaEvidence({ ...report, pdfPageComparison: 'compared' }),
  );
  assert.throws(() =>
    assertRealMediaEvidence({ ...report, pdfPageComparison: 'pending' }),
  );
});

test('pdf page expectation is optional and stays free of the input path', async () => {
  assert.equal(
    await readPdfPageExpectation(
      'synthetic-missing-pdf-page-expectation/scan.pdf',
    ),
    undefined,
  );
  await assert.rejects(
    readPdfPageExpectation('synthetic-missing-pdf-page-expectation/scan.pdf', true),
    /required.*missing/iu,
  );
  for (const text of [
    '{}',
    '{"schemaVersion":1}',
    '{"pages":1,"anchors":[{"page":1,"text":"a"}],"extra":true}',
    '{"pages":1,"anchors":[{"page":1,"text":"a","extra":true}]}',
  ]) {
    assert.throws(() => parsePdfPageExpectationText(text));
  }
  assert.throws(
    () => parsePdfPageExpectationText('{"pages":1,"anchors":[{"page":2,"text":"a"}]}'),
    /expected range/u,
  );
  assert.deepEqual(
    parsePdfPageExpectationText(
      '{"schemaVersion":1,"pages":2,"anchors":[{"page":2,"text":" 食品の腐敗 "}]}',
    ),
    { pages: 2, anchors: [{ page: 2, text: '食品の腐敗' }] },
  );
  assert.throws(
    () => parsePdfPageExpectationText('{'),
    /valid JSON/u,
  );
  assert.throws(
    () => parsePdfPageExpectationText('{"pages":1}'),
    /both pages and anchors/u,
  );
  assert.throws(
    () => parsePdfPageExpectationText('{"anchors":[]}'),
    /both pages and anchors/u,
  );
  assert.throws(
    () => parsePdfPageExpectationText('{"pages":1,"anchors":[]}'),
    /non-empty/u,
  );
  for (const text of ['{', '{"pages":1}', '{"pages":0,"anchors":[{"page":1,"text":"a"}]}']) {
    assert.throws(() => parsePdfPageExpectationText(text), (error: unknown) => {
      assert.ok(error instanceof Error);
      assert.doesNotMatch(error.message, /[A-Za-z]:[\\/]/u);
      return true;
    });
  }
});

test('real-media target preflights before product runtime staging', async () => {
  const project = JSON.parse(
    await readFile(new URL('../project.json', import.meta.url), 'utf8'),
  ) as {
    readonly targets: {
      readonly ['smoke-real-media']: {
        readonly dependsOn?: unknown;
        readonly executor?: unknown;
        readonly options: {
          readonly commands: readonly string[];
          readonly parallel: boolean;
        };
      };
    };
  };
  const target = project.targets['smoke-real-media'];
  assert.equal(target.dependsOn, undefined);
  assert.equal(target.executor, 'nx:run-commands');
  assert.deepEqual(target.options.commands, [
    'node apps/capture-workbench-desktop/scripts/real-media-smoke.ts --preflight',
    'corepack pnpm nx run capture-workbench-desktop:stage-product-runtime',
    'node apps/capture-workbench-desktop/scripts/real-media-smoke.ts',
  ]);
  assert.equal(target.options.parallel, false);
});

test('PDF coverage requires every page and matches normalized text on its own page', () => {
  const first = { locator: { kind: 'page', page: 1 }, text: 'intro' };
  const second = { locator: { kind: 'page', page: 2 }, text: 'Ａ B' };
  const anchors = [{ page: 2, text: 'AB' }];
  assertPdfPageCoverage([first, second], 2, anchors);
  assert.throws(() => assertPdfPageCoverage([second], 2, anchors));
  assert.throws(() => assertPdfPageCoverage([first, second], 1, []));
  assert.throws(
    () => assertPdfPageCoverage([{ ...first, text: ' ' }, second], 2, anchors),
    /page 1 was empty/u,
  );
  assert.throws(
    () => assertPdfPageCoverage([first, second], 2, [{ page: 1, text: 'AB' }]),
    /page 1 did not contain/u,
  );
});
