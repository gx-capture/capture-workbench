import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { installFakeDesktop } from './fake-desktop.ts';
import { previewScenarioConfig } from './preview-scenarios.ts';

function desktop(context: TestContext, name: string, cudaAvailable = true, clock?: () => number) {
  const previous = Object.getOwnPropertyDescriptors(globalThis);
  const storage = new Map<string, string>();
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  } });
  context.after(() => {
    for (const key of Object.getOwnPropertyNames(globalThis)) {
      if (!/^(?:__capture|__TAURI|isTauri|sessionStorage)/u.test(key)) continue;
      const saved = previous[key];
      if (saved) Object.defineProperty(globalThis, key, saved);
      else Reflect.deleteProperty(globalThis, key);
    }
  });
  let nowMs = Date.UTC(2026, 10, 30);
  context.mock.method(Date, 'now', clock ?? (() => nowMs += 1000));
  const config = previewScenarioConfig(name, 100, '0.0.0', '', 0);
  installFakeDesktop({ ...config, installOptions: { ...config.installOptions, cudaAvailable } });
  const host = globalThis as unknown as {
    __TAURI_INTERNALS__: { invoke(command: string, args?: unknown): Promise<unknown> };
  };
  const invoke = async (command: string, args?: unknown) =>
    await host.__TAURI_INTERNALS__.invoke(command, args) as Record<string, unknown>;
  return invoke;
}

test('cached speech keeps progress through preparation and reports its installed size', async (context) => {
  let elapsed = 0;
  const invoke = desktop(context, 'cached-speech', true, () => elapsed);
  const started = await invoke('runtime_start_installation', { input: { requirementId: 'speech-recognition' } });
  const input = { id: started['installationId'] };
  assert.equal(started['progress'], 0.05);
  const timeline = previewScenarioConfig('cached-speech', 100, '0.0.0', '', 0).installOptions.installTimeline;
  assert.ok(timeline);
  elapsed = timeline.preparingMs;
  const boundary = await invoke('runtime_get_installation', { input });
  assert.equal(boundary['progress'], started['progress']);
  elapsed += timeline.downloadMs;
  const running = await invoke('runtime_get_installation', { input });
  assert.ok(Number(running['progress']) > 0.05 && Number(running['progress']) < 1);
  assert.equal(running['downloadBytes'], null);
  assert.equal(running['downloadedBytes'], null);
  elapsed += timeline.installingMs;
  const completed = await invoke('runtime_get_installation', { input });
  assert.equal(completed['progress'], 1);
  assert.equal(completed['downloadBytes'], null);
  const { items } = await invoke('runtime_requirements');
  assert.ok(Array.isArray(items));
  const speech = items.find(item => item.requirementId === 'speech-recognition');
  assert.equal(speech.status, 'ready');
  assert.equal(speech.downloadBytes, 10_500_000_000);
});

test('stored GPU requirement fails permanently unless explicitly disabled', async (context) => {
  const invoke = desktop(context, 'live-transcript', false);
  const batch = await invoke('library_select_sources', { request: { kind: 'recordings' } });
  const [selection] = batch['selections'] as { selectionToken: string }[];
  const captureOptions = { requireSpeechRecognitionGpu: true, expectedTerms: ['星潮', '雲帆'] };
  const document = await invoke('library_import_selection', {
    request: { selectionToken: selection.selectionToken, captureOptions },
  });
  assert.deepEqual(document['captureOptions'], captureOptions);
  const documentId = document['documentId'];
  const failed = await invoke('runtime_start_recording_capture', { input: { documentId } });
  assert.equal(failed['status'], 'failed');
  assert.partialDeepStrictEqual(failed['error'], {
    code: 'speech_recognition_gpu_unavailable', stage: 'extraction', retryable: false,
  });
  const input = { id: failed['captureId'] };
  const events = await invoke('runtime_get_capture_events', { input });
  assert.ok(Array.isArray(events));
  assert.deepEqual(events.map(event => event.eventType), ['accepted', 'input_checkpoint', 'failed']);
  assert.deepEqual(events.at(-1).error, failed['error']);
  const allowed = await invoke('runtime_start_recording_capture', {
    input: { documentId, requireSpeechRecognitionGpu: false },
  });
  const completed = await invoke('runtime_get_capture', { input: { id: allowed['captureId'] } });
  assert.equal(completed['status'], 'completed');
  const terminal = await invoke('runtime_get_result', { input: { id: allowed['captureId'] } });
  assert.partialDeepStrictEqual(terminal, {
    raw: { extractionEngine: { expectedTermCount: 2 } },
    result: { extractionEngine: { expectedTermCount: 2 } },
  });
  assert.deepEqual(await invoke('runtime_get_capture', { input }), failed);
});

for (const name of ['empty-document', 'silent-recording']) {
  test(`${name} returns a completed empty document without structuring`, async (context) => {
    const invoke = desktop(context, name);
    let operation: Record<string, unknown>;
    if (name === 'silent-recording') {
      const batch = await invoke('library_select_sources', { request: { kind: 'recordings' } });
      const [selection] = batch['selections'] as { selectionToken: string }[];
      const document = await invoke('library_import_selection', { request: { selectionToken: selection.selectionToken } });
      operation = await invoke('runtime_start_recording_capture', { input: { documentId: document['documentId'] } });
    } else {
      operation = await invoke('runtime_create_capture', { input: {} });
    }
    const id = operation['captureId'];
    for (let count = 0; count < 10 && operation['status'] !== 'completed'; count++) {
      assert.notEqual(operation['status'], 'awaiting_structuring');
      assert.notEqual(operation['status'], 'structuring');
      operation = await invoke('runtime_get_capture', { input: { id } });
    }
    assert.equal(operation['status'], 'completed');
    const terminal = await invoke('runtime_get_result', { input: { id } });
    assert.deepEqual((terminal['raw'] as Record<string, unknown>)['segments'], []);
    const result = terminal['result'] as Record<string, unknown>;
    assert.equal(result['schemaVersion'], '2');
    assert.deepEqual(result['rawSegments'], []);
    assert.deepEqual(result['blocks'], []);
    assert.equal(result['sourceText'], '');
    assert.equal(result['targetText'], '');
    assert.equal(result['structuringEngine'], null);
    if (name === 'empty-document') {
      const projection = await invoke('runtime_get_ocr', { input: { id } });
      assert.equal(projection['status'], 'completed');
      assert.deepEqual((projection['pages'] as Record<string, unknown>[]).map((page) => page['status']), ['empty']);
    }
  });
}
