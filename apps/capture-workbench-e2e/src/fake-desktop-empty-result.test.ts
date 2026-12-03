import assert from 'node:assert/strict';
import { test } from 'node:test';
import { installFakeDesktop } from './fake-desktop.ts';
import { previewScenarioConfig } from './preview-scenarios.ts';

for (const name of ['empty-document', 'silent-recording']) {
  test(`${name} returns a completed empty document without structuring`, async (context) => {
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
    context.mock.method(Date, 'now', () => nowMs += 1000);
    installFakeDesktop(previewScenarioConfig(name, 100, '0.0.0', '', 0));
    const host = globalThis as unknown as {
      __TAURI_INTERNALS__: { invoke(command: string, args?: unknown): Promise<unknown> };
    };
    const invoke = async (command: string, args?: unknown) =>
      await host.__TAURI_INTERNALS__.invoke(command, args) as Record<string, unknown>;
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
