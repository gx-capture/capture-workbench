import assert from 'node:assert/strict';
import { join } from 'node:path';
import { test } from 'node:test';

import {
  decideVerdict,
  deviceScenarios,
  formatCleanupFailure,
  formatResultSummary,
  parseNvidiaSamples,
  parseWindowsSamples,
  preflightScenario,
  renderMarkdownReport,
  resolveEngineDirectory,
  scenarioCases,
  scenarioOnMachine,
  speechWorkerEvidence,
  terminalOutcome,
  summarizeObservation,
  summarizeResults,
  type GpuAdapter,
  type ReportedCapture,
} from './real-engine-devices.ts';

const discrete = '000000000000d001';
const integrated = '000000000000a001';
const adapters: readonly GpuAdapter[] = [
  { luid: integrated, adapterClass: 'integrated', description: 'Integrated test GPU' },
  { luid: discrete, adapterClass: 'dedicated', description: 'Discrete test GPU' },
];
const speech = 'speech-recognition';
const speaker = 'speaker-diarization';
const ocr = 'text-recognition';
const scenario = (id: string) => {
  const found = deviceScenarios().find((item) => item.id === id);
  assert.ok(found, `no device scenario ${id}`);
  return found;
};
const speechScenario = scenario('speech-development');
const ocrScenario = scenario('ocr-default');
const speakerScenario = scenario('speaker-identification');
const cpuScenario = scenario('speech-cpu-pack');
const baseline = 'cpu,2026-11-20T00:00:00.000Z,10,5,1,True';
const poll = 'cpu,2026-11-20T00:00:02.000Z,11,5,2,True';
const finalPoll = 'cpu,2026-11-20T00:00:10.000Z,10,5,1,True';
const worker = (kind: string, identity = '40:639307296010000000') => `worker,2026-11-20T00:00:02.000Z,${identity},${kind},1.25`;
const burst = (kind: string, luid = discrete, identity = '40:639307296010000000') => `busy,2026-11-20T00:00:02.000Z,${identity},${luid},0,Compute,7000000,${kind}`;
const observe = (kind: string, ...rows: string[]) => summarizeObservation({
  ...parseWindowsSamples([baseline, ...rows, finalPoll].join('\n')), adapters, nvidia: [], worker: kind,
});
const speechCapture: ReportedCapture = {
  input: 'audio', status: 'awaiting_structuring', engine: speech, model: 'tea-asr-1.1-mini',
  device: 'cuda', fallbackWarnings: [], stages: [],
};
const ocrCapture: ReportedCapture = {
  input: 'pdf', status: 'awaiting_structuring', engine: ocr, device: 'directml', fallbackWarnings: [], stages: [],
};
const ocrCompute = { mode: 'gpu', adapterClass: 'dedicated' };

test('engine directory uses the host app data or the runtime data layout', () => {
  assert.equal(resolveEngineDirectory('host-data'), join(process.cwd(), 'host-data', 'runtime', 'engines'));
  assert.equal(resolveEngineDirectory(undefined, 'runtime-data'), join(process.cwd(), 'runtime-data', 'engines'));
  assert.equal(resolveEngineDirectory(), undefined);
  assert.throws(() => resolveEngineDirectory('host-data', 'runtime-data'), /--observe-app-data and --observe-runtime-data cannot be used together/u);
  assert.throws(() => resolveEngineDirectory(''), /--observe-app-data must name a directory/u);
  assert.throws(() => resolveEngineDirectory(undefined, ' '), /--observe-runtime-data must name a directory/u);
});

test('engine directory resolves forward slashes and trailing separators', () => {
  assert.equal(resolveEngineDirectory(undefined, 'data/runtime/'), join(process.cwd(), 'data', 'runtime', 'engines'));
});

test('observation counts CPU process samples by named worker', () => {
  const rows = [baseline, worker('runtime-tree'), worker(speech), worker(speech, '41:639307296010000000'), worker(speaker, '42:639307296010000000'), poll];
  const observation = summarizeObservation({ ...parseWindowsSamples(rows.join('\n')), adapters, nvidia: [] });
  assert.deepEqual(observation.sampleCountsByWorker, { [speech]: 2, [speaker]: 1 });
  const unnamed = summarizeObservation({ ...parseWindowsSamples([baseline, worker('runtime-tree'), poll].join('\n')), adapters, nvidia: [] });
  assert.deepEqual(unnamed.sampleCountsByWorker, {});
});

test('preflight requires a GPU for DirectML OCR and the NVIDIA driver only for CUDA speech packs', () => {
  assert.equal(preflightScenario(ocrScenario, [adapters[0]], false), undefined);
  assert.match(preflightScenario(ocrScenario, [], true) ?? '', /no GPU/u);
  assert.equal(preflightScenario(ocrScenario, adapters, false), undefined);
  assert.equal(preflightScenario(cpuScenario, [], false), undefined);
  for (const cudaScenario of [speechScenario, speakerScenario, scenario('speech-gpu-preference-off')]) {
    const unavailable = preflightScenario(cudaScenario, adapters, false);
    assert.ok(unavailable !== undefined);
    assert.match(unavailable, /nvcuda/u);
    assert.equal(decideVerdict({ scenario: cudaScenario, captures: [], observations: {}, unavailable }).verdict, 'not runnable');
    assert.equal(cudaScenario.environment['CAPTURE_SPEECH_RECOGNITION_VARIANT'], 'cuda');
    assert.equal(cudaScenario.environment['CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK'], 'false');
    assert.equal(preflightScenario(cudaScenario, adapters, true), undefined);
  }
  assert.equal(cpuScenario.environment['CAPTURE_SPEECH_RECOGNITION_VARIANT'], 'cpu');
});

test('OCR on a machine that lists only an integrated GPU must be reported and seen on it', () => {
  const onIntegrated = scenarioOnMachine(ocrScenario, [adapters[0]]);
  const use = (luid: string) => observe(ocr, worker(ocr), burst(ocr, luid), poll);
  const seen = (extraction: ReturnType<typeof use>) => ({ pdf: { extraction }, image: { extraction } });
  const input = {
    scenario: onIntegrated,
    captures: [ocrCapture, { ...ocrCapture, input: 'image' as const }],
    ocrCompute: { mode: 'gpu', adapterClass: 'integrated' },
  };
  assert.equal(decideVerdict({ ...input, observations: seen(use(integrated)) }).verdict, 'pass');
  assert.equal(decideVerdict({ ...input, observations: seen(use(discrete)) }).verdict, 'mismatch');
  assert.equal(decideVerdict({ ...input, ocrCompute, observations: seen(use(integrated)) }).verdict, 'mismatch');
  assert.equal(scenarioOnMachine(ocrScenario, adapters), ocrScenario, 'a listed discrete GPU keeps the discrete design');
  assert.equal(scenarioOnMachine(speechScenario, [adapters[0]]), speechScenario, 'speech keeps its own design');
});

test('sampler parses complete ticks, strips the BOM and skips malformed rows', () => {
  const parsed = parseWindowsSamples(`\uFEFF${baseline}\ncpu,2026-11-20T00:00:02.000Z,x,40,5,True\n${worker(speech)}\n${poll}\n${burst(speech)}`);
  assert.equal(parsed.cpu.length, 2);
  assert.equal(parsed.cpu[0].gpuOk, true);
  assert.equal(parsed.workers[0].worker, speech);
  assert.equal(parsed.busy[0].runningTime, 7_000_000);
  assert.deepEqual(parseNvidiaSamples('2026/01/01 00:00:00.000, 37, 2048\r\nbad line\n'), [
    { time: '2026/01/01 00:00:00.000', utilization: 37, memoryUsedMiB: 2048 },
  ]);
});

test('a single post-baseline worker burst survives worker exit', () => {
  const observed = observe(speech, worker(speech), burst(speech), poll);
  assert.equal(observed.observedDevice, 'dedicated-gpu');
  assert.equal(observed.ownedAdapterUse[0].busySeconds, 0.7);
  assert.equal(observed.ownedCpuSeconds, 1.25);
});

test('seven-field utilization rows classify the integrated GPU and expose dual-GPU activity', () => {
  const integratedRows = [
    `gpu,2026-11-20T00:00:02.000Z,owned,${integrated},Compute,20,${speech}`,
    `gpu,2026-11-20T00:00:10.000Z,owned,${integrated},Compute,25,${speech}`,
  ];
  assert.deepEqual(parseWindowsSamples(integratedRows[0]).gpu, [
    { time: '2026-11-20T00:00:02.000Z', owned: true, luid: integrated, engineType: 'Compute', utilization: 20, worker: speech },
  ]);
  const single = observe(speech, worker(speech), poll, ...integratedRows);
  assert.equal(single.observedDevice, 'integrated-gpu');
  assert.equal(single.ownedAdapterUse[0].activeSamples, 2);
  const dual = observe(speech, worker(speech), poll, ...integratedRows,
    `gpu,2026-11-20T00:00:02.000Z,owned,${discrete},Compute,30,${speech}`,
    `gpu,2026-11-20T00:00:10.000Z,owned,${discrete},Compute,35,${speech}`);
  assert.equal(dual.conflictingAdapters, true);
  assert.equal(dual.observedDevice, null);
});

test('NVIDIA summary reports peak utilization and memory increase from the first sample', () => {
  const nvidia = parseNvidiaSamples([
    '2026/01/01 00:00:00.000, 5, 1024',
    '2026/01/01 00:00:01.000, 37, 2048',
    '2026/01/01 00:00:02.000, 10, 1536',
  ].join('\n'));
  const observed = summarizeObservation({ ...parseWindowsSamples(baseline), adapters, nvidia });
  assert.equal(observed.nvidiaMaxUtilization, 37);
  assert.equal(observed.nvidiaMemoryRiseMiB, 1024);
});

test('existing worker cumulative time is subtracted; an uncompleted tick is ignored', () => {
  const observed = observe(speech, 'worker,2026-11-20T00:00:00.000Z,40:639307296010000000,speech-recognition,1.25', worker(speech),
    burst(speech).replace(',2026-11-20T00:00:02.000Z,', ',2026-11-20T00:00:00.000Z,'), burst(speech), poll, burst(speech, integrated).replace(',2026-11-20T00:00:02.000Z,', ',incomplete,'));
  assert.equal(observed.ownedCpuSeconds, 0);
  assert.equal(observed.ownedAdapterUse[0].busySeconds, 0);
  assert.equal(observed.observedDevice, null);
});

test('CPU requires positive worker CPU time and complete, quiet GPU telemetry', () => {
  assert.equal(observe(speech, worker(speech), poll).observedDevice, 'cpu');
  assert.equal(observe(speech, worker(speaker), poll).observedDevice, null);
  assert.equal(observe(speech, worker(speech), poll.replace('True', 'False')).observedDevice, null);
  assert.equal(observe(speech, worker(speech), burst(speech).replace('7000000', '1'), poll).observedDevice, null);
  assert.equal(observe(speech, worker(speech), burst(speech).replace(/,compute,/iu, ',Copy,'), poll).observedDevice, null);
  assert.equal(observe(speech, worker(speech).replace('1.25', '0'), poll).observedDevice, null);
});

test('OCR needs independent PDF and image evidence and rejects simultaneous GPU activity', () => {
  const extraction = observe(ocr, worker(ocr), burst(ocr), poll);
  const both = observe(ocr, worker(ocr), burst(ocr), burst(ocr, integrated), poll);
  const input = { scenario: ocrScenario, captures: [ocrCapture, { ...ocrCapture, input: 'image' as const }], ocrCompute };
  assert.equal(decideVerdict({ ...input, observations: { pdf: { extraction }, image: { extraction } } }).verdict, 'pass');
  assert.equal(decideVerdict({ ...input, observations: { pdf: { extraction } } }).verdict, 'not observed');
  assert.equal(decideVerdict({ ...input, observations: { pdf: { extraction }, image: { extraction: both } } }).verdict, 'mismatch');
  assert.equal(decideVerdict({ ...input, ocrCompute: { mode: 'gpu', adapterClass: 'integrated' }, observations: { pdf: { extraction }, image: { extraction } } }).verdict, 'mismatch');
});

test('speaker identification requires its own CPU evidence, not speech GPU activity', () => {
  const extraction = observe(speech, worker(speech), burst(speech), poll);
  const speakerCpu = observe(speaker, worker(speech), burst(speech), worker(speaker, '41:639307296010000000'), poll);
  const speakerGpu = observe(speaker, worker(speaker), burst(speaker), poll);
  const input = { scenario: speakerScenario, captures: [{ ...speechCapture, diarizationDevice: 'cpu' }], installedPack: 'cuda' };
  assert.equal(decideVerdict({ ...input, observations: { audio: { extraction, speaker: speakerCpu } } }).verdict, 'pass');
  assert.equal(decideVerdict({ ...input, observations: { audio: { extraction } } }).verdict, 'not observed');
  assert.equal(decideVerdict({ ...input, observations: { audio: { extraction, speaker: speakerGpu } } }).verdict, 'mismatch');
});

test('verified installed pack and matching provenance are required', () => {
  const extraction = observe(speech, worker(speech), burst(speech), poll);
  const input = { scenario: speechScenario, captures: [speechCapture], observations: { audio: { extraction } } };
  assert.equal(decideVerdict({ ...input, installedPack: 'cuda' }).verdict, 'pass');
  assert.equal(decideVerdict(input).verdict, 'not observed');
  assert.equal(decideVerdict({ ...input, installedPack: 'cuda', captures: [{ ...speechCapture, device: null }] }).verdict, 'not observed');
  assert.equal(decideVerdict({ ...input, installedPack: 'cpu' }).verdict, 'mismatch');
  assert.equal(decideVerdict({ ...input, installedPack: 'cuda', captures: [{ ...speechCapture, device: 'cpu', fallbackWarnings: ['GPU fallback'] }] }).verdict, 'mismatch');
  assert.equal(decideVerdict({ ...input, captures: [{ ...speechCapture, status: 'failed' }] }).verdict, 'failed');
  assert.equal(decideVerdict({ scenario: cpuScenario, captures: [{ ...speechCapture, device: 'cpu' }],
    observations: { audio: { extraction: observe(speech, worker(speech), poll) } }, installedPack: 'cpu' }).verdict, 'pass');
});

test('observe mode does not report an empty process tree as CPU use', () => {
  const observation = summarizeObservation({ ...parseWindowsSamples('cpu,2026-11-20T00:00:00.000Z,0,10,0,True\ncpu,2026-11-20T00:00:02.000Z,0,20,0,True'), adapters, nvidia: [] });
  assert.equal(observation.matchingProcessObserved, false);
  assert.equal(observation.observedDevice, null);
  const markdown = renderMarkdownReport({ title: 'Device check', preamble: [], pending: ['speech-cpu-pack'], results: [{
    scenario: speechScenario.id, summary: speechScenario.summary, expectation: speechScenario.expectation,
    environment: speechScenario.environment, ocrCompute: null, captures: [speechCapture], observations: { audio: { extraction: observation } },
    verdict: 'not observed', reasons: [], evidenceDirectory: 'evidence/speech-development',
  }] });
  assert.match(markdown, /not observed \(no matching process\)/u);
  assert.match(markdown, /speech-cpu-pack \| \| \| \| not run yet/u);
});

test('exit decision returns 0 for pass and not runnable alone, and 1 for any failure verdict', () => {
  const allPass = summarizeResults([
    { scenario: 'ocr-default', verdict: 'pass' },
    { scenario: 'speech-cpu-pack', verdict: 'pass' },
  ]);
  assert.deepEqual(allPass, { pass: 2, fail: 0, notRunnable: 0, notRunnableScenarios: [], exitCode: 0 });
  assert.equal(formatResultSummary(allPass), 'Summary: 2 pass, 0 fail, 0 not runnable');

  const withNotRunnable = summarizeResults([
    { scenario: 'ocr-default', verdict: 'pass' },
    { scenario: 'speech-development', verdict: 'not runnable' },
    { scenario: 'speaker-identification', verdict: 'not runnable' },
  ]);
  assert.deepEqual(withNotRunnable, {
    pass: 1,
    fail: 0,
    notRunnable: 2,
    notRunnableScenarios: ['speech-development', 'speaker-identification'],
    exitCode: 0,
  });
  assert.equal(
    formatResultSummary(withNotRunnable),
    'Summary: 1 pass, 0 fail, 2 not runnable (speech-development, speaker-identification)',
  );

  for (const failingVerdict of ['failed', 'mismatch', 'not observed'] as const) {
    const summary = summarizeResults([
      { scenario: 'ocr-default', verdict: 'pass' },
      { scenario: 'speech-development', verdict: 'not runnable' },
      { scenario: 'speech-cpu-pack', verdict: failingVerdict },
    ]);
    assert.equal(summary.exitCode, 1);
    assert.equal(summary.pass, 1);
    assert.equal(summary.fail, 1);
    assert.equal(summary.notRunnable, 1);
    assert.deepEqual(summary.notRunnableScenarios, ['speech-development']);
  }

  assert.equal(summarizeResults([]).exitCode, 0);
});

test('cleanup failure report names process image, pid and wait duration', () => {
  const message = formatCleanupFailure({
    processes: [{ pid: 4321, name: 'python' }],
    listeners: [],
    waitMs: 35_000,
  });
  assert.equal(
    message,
    'Owned Capture Runtime cleanup left 1 process(es) (python (pid 4321)) and 0 listener(s) after 35 s wait.',
  );

  const withListener = formatCleanupFailure({
    processes: [],
    listeners: [{ pid: 9999, port: 18421 }],
    waitMs: 10_000,
  });
  assert.equal(
    withListener,
    'Owned Capture Runtime cleanup left 0 process(es) and 1 listener(s) (pid 9999 port 18421) after 10 s wait.',
  );
});

const counterObservation = (instances: readonly { identity: string; values: readonly (number | string | undefined)[] }[]) => {
  const rows = ['cpu,2026-11-20T00:00:00.000Z,0,0,0,True'];
  for (let index = 0; index < 5; index += 1) {
    const time = new Date(Date.UTC(2026, 10, 20, 0, 0, 2 + index * 2)).toISOString();
    for (const instance of instances) {
      const value = instance.values[index];
      if (value !== undefined) rows.push(`busy,${time},${instance.identity},${discrete},0,3D,${value},${speech}`);
    }
    rows.push(`cpu,${time},1,0,1,True`);
  }
  return summarizeObservation({ ...parseWindowsSamples(rows.join('\n')), adapters, nvidia: [], worker: speech }).ownedAdapterUse[0].busySeconds;
};

test('late unsigned wrapped counters count only the few seconds observed', () => {
  const seconds = counterObservation([{ identity: '27156:639307296010000000', values: [
    '18446744071665208880', '18446744071678173805', '18446744071697336103',
    '18446744071717395543', '18446744071717395543',
  ] }]);
  assert.ok(seconds > 5.2 && seconds < 5.3, String(seconds));
});

test('late plausible counters count from zero, while old or impossible starts rebase', () => {
  assert.equal(counterObservation([{ identity: '40:639307296010000000', values: [7_000_000] }]), 0.7);
  assert.equal(counterObservation([{ identity: '40:639307295990000000', values: [7_000_000] }]), 0);
  assert.equal(counterObservation([{ identity: '40:639307296010000000', values: [20_000_000, 25_000_000] }]), 0.5);
});

test('counter resets start a new segment and impossible increases are bounded', () => {
  assert.equal(counterObservation([{ identity: '40:639307296010000000', values: [7_000_000, 17_000_000, 1_000_000, 6_000_000] }]), 2.2);
  assert.equal(counterObservation([{ identity: '40:639307296010000000', values: [0, 1e19] }]), 2);
});

test('restarting instances on one adapter accumulate independently', () => {
  assert.equal(counterObservation([
    { identity: '40:639307296010000000', values: [7_000_000, 17_000_000] },
    { identity: '40:639307296030000000', values: [undefined, 5_000_000, 15_000_000] },
    { identity: '41:639307296050000000', values: [undefined, undefined, 4_000_000] },
  ]), 3.6);
});

test('strict scenarios override the disabled preference with development speech settings', () => {
  const cases = scenarioCases(scenario('speech-gpu-unavailable'));
  assert.deepEqual(cases.map((item) => item.appData), ['cpu-pack', 'cuda-pack', 'cuda-pack']);
  assert.deepEqual(cases.map((item) => item.identifySpeakers), [false, false, true]);
  for (const item of [scenario('speech-gpu-required'), scenario('speech-gpu-required-with-speakers'), ...cases]) {
    assert.equal(item.requireSpeechRecognitionGpu, true);
    assert.deepEqual(item.captures, ['audio']);
    assert.equal(item.identifySpeakers, item.id.endsWith('-with-speakers') || item === cases[2]);
    assert.deepEqual(item.requirements, item.identifySpeakers ? [speech, speaker] : [speech]);
    assert.equal(item.expectUnavailable, cases.includes(item));
    if (!item.expectUnavailable) assert.equal(item.appData, 'cuda-pack');
    assert.deepEqual(item.environment, {
      CAPTURE_SPEECH_RECOGNITION_VARIANT: item.appData === 'cpu-pack' ? 'cpu' : 'cuda',
      CAPTURE_SPEECH_RECOGNITION_MODEL: 'tea-asr-1.1-mini',
      CAPTURE_SPEECH_PREFER_GPU: 'false',
      CAPTURE_SPEECH_RECOGNITION_ALLOW_CPU_FALLBACK: 'false',
    });
  }
});

test('strict success requires completion, provenance and independent worker samples', () => {
  for (const id of ['speech-gpu-required', 'speech-gpu-required-with-speakers']) {
    const item = scenario(id);
    const extraction = observe(speech, worker(speech), burst(speech), poll);
    const cpu = observe(speaker, worker(speaker), poll);
    const path = item.identifySpeakers ? 'one-shot' : 'session';
    const trace = path + '\nselection=1\nattempt=cuda';
    const capture = { ...speechCapture, workerEvidence: speechWorkerEvidence(trace), ...terminalOutcome({ status: 'completed' }), ...(item.identifySpeakers
      ? { diarizationEngine: speaker, diarizationDevice: 'cpu' } : {}) };
    const input = { scenario: item, installedPack: 'cuda', captures: [capture],
      observations: { audio: { extraction, speaker: cpu } } };
    assert.equal(decideVerdict(input).verdict, 'pass');
    const terminal = terminalOutcome({ status: 'completed', error: { code: 'unexpected' } });
    assert.equal(terminal.errorCode, 'unexpected');
    for (const invalid of ['', 'attempt=cuda', trace + '\nattempt=cuda', trace + '\nfallback',
      trace.replace('attempt=cuda', 'attempt=cpu\nattempt=cuda'), trace.replace('cuda', 'cpu'),
      trace.replace('selection=1', 'selection=0'), trace.replace(path, item.identifySpeakers ? 'session' : 'one-shot')]) {
      const workerEvidence = speechWorkerEvidence(invalid);
      assert.notEqual(decideVerdict({ ...input, captures: [{ ...capture, workerEvidence }] }).verdict, 'pass');
    }
    assert.equal(speechWorkerEvidence(trace + '\n' + trace).cudaOnly, !item.identifySpeakers);
    for (const change of [terminal, { workerEvidence: undefined }, { status: 'failed' }, { status: 'awaiting_structuring' }, { model: 'other' },
      { engine: 'other' }, { device: 'cpu' }, { fallbackWarnings: ['GPU fallback'] },
      ...(item.identifySpeakers ? [{ diarizationEngine: undefined }, { diarizationDevice: 'cuda' }] : [])]) {
      assert.notEqual(decideVerdict({ ...input, captures: [{ ...capture, ...change }] }).verdict, 'pass');
    }
    for (const installedPack of ['cpu', undefined]) {
      assert.notEqual(decideVerdict({ ...input, installedPack }).verdict, 'pass');
    }
    for (const wrong of [cpu, observe(speech, worker(speech), burst(speaker), poll),
      { ...extraction, ownedAdapterUse: [] }, { ...extraction, sampleCountsByWorker: {} }, { ...extraction, matchingProcessObserved: false }]) {
      assert.notEqual(decideVerdict({ ...input, observations: { audio: { extraction: wrong, speaker: cpu } } }).verdict, 'pass');
    }
    if (item.identifySpeakers) {
      for (const wrong of [undefined, extraction, { ...cpu, ownedCpuSeconds: 0 }, { ...cpu, sampleCountsByWorker: {} }]) {
        assert.notEqual(decideVerdict({ ...input, observations: { audio: { extraction, speaker: wrong } } }).verdict, 'pass');
      }
    }
  }
});

test('unavailability requires exact failure, absent outputs and worker proof without attempts or retries', () => {
  for (const item of scenarioCases(scenario('speech-gpu-unavailable'))) {
    const cpu = item.appData === 'cpu-pack';
    const trace = cpu ? 'cpu-rejected-before-dispatch' : (item.identifySpeakers ? 'one-shot' : 'session') + '\nselection=0';
    const capture: ReportedCapture = {
      input: 'audio', status: 'failed', errorCode: 'speech_recognition_gpu_unavailable',
      rawUnavailable: true, resultUnavailable: true, workerEvidence: speechWorkerEvidence(trace),
      stages: [], fallbackWarnings: [],
    };
    const input = { scenario: item, installedPack: cpu ? 'cpu' : 'cuda', captures: [capture], observations: {} };
    assert.equal(decideVerdict(input).verdict, 'pass');
    assert.equal(decideVerdict({ ...input, installedPack: cpu ? 'cuda' : 'cpu' }).verdict, 'failed');
    for (const change of [{ status: 'completed' }, { status: 'cancelled' }, { errorCode: 'requirement_unavailable' },
      { rawUnavailable: false }, { resultUnavailable: false }, { device: 'cpu' }, { workerEvidence: undefined },
      { fallbackWarnings: ['GPU fallback'] }]) {
      assert.equal(decideVerdict({ ...input, captures: [{ ...capture, ...change }] }).verdict, 'failed');
    }
    for (const invalid of ['', 'probe=0', 'selection=0', cpu ? 'session\nselection=0' : trace.replace('0', '1'),
      item.identifySpeakers ? 'session\nselection=0' : 'one-shot\nselection=0',
      ...['attempt=cpu', 'attempt=cuda', 'fallback', 'selection=0', 'unknown'].map((event) => trace + '\n' + event)]) {
      const workerEvidence = speechWorkerEvidence(invalid);
      assert.equal(decideVerdict({ ...input, captures: [{ ...capture, workerEvidence }] }).verdict, 'failed');
    }
  }
});
