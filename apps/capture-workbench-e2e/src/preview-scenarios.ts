import {
  fakeRequirement,
  type FakeDesktopConfig,
  type FakeDesktopOptions,
} from './fake-desktop.ts';

export interface PreviewScenario {
  readonly label: string;
  readonly description: string;
  readonly requirements: readonly Record<string, unknown>[];
  readonly options: FakeDesktopOptions;
  /** The page its link opens; the start page when absent. */
  readonly path?: string;
}

export const DEFAULT_PREVIEW_SCENARIO = 'ready';

const DEFAULT_INSTALL_TIMELINE = {
  startResponseMs: 500,
  preparingMs: 2000,
  downloadMs: 20000,
  installingMs: 6000,
};

function scenarioRequirements(status: string): readonly Record<string, unknown>[] {
  return [
    fakeRequirement('text-recognition', 'Text recognition', status, 296_000_000),
    fakeRequirement('speech-recognition', '本機語音轉文字', status, 6_400_000_000),
    fakeRequirement('speaker-diarization', '說話者辨識', status, 714_000_000),
  ];
}

// The optional TEA-ASR-1.1 unit as the runtime lists it: no detail unless it says why
// the unit is not used or not offered.
function highAccuracySpeechRequirement(
  status: string,
  fields: Readonly<Record<string, unknown>>,
): Record<string, unknown> {
  return {
    ...fakeRequirement('speech-recognition-high-accuracy', 'High-accuracy speech recognition', status),
    requiredFor: ['recording'],
    optional: true,
    detail: null,
    ...fields,
  };
}

export const PREVIEW_SCENARIOS: Readonly<Record<string, PreviewScenario>> = {
  'empty-document': {
    label: '文件沒有辨識到文字',
    description: '匯入文件後，每一頁皆為空白，擷取直接完成，結果顯示「沒有辨識到文字。」。',
    requirements: scenarioRequirements('ready'),
    options: { cudaAvailable: true, persistLibrary: true, ocrJourney: true, emptyCapture: true, installTimeline: DEFAULT_INSTALL_TIMELINE },
  },
  'recording-options': {
    label: '中文錄音的詞彙與 GPU 選項',
    description: '已填入兩個可能出現的詞彙，可勾選「只用 GPU 辨識」後加入錄音。改填超過 20 行、單行超過 64 個字元或含定位字元的內容，可看到三種提示。',
    path: '/asr',
    requirements: scenarioRequirements('ready'),
    options: { cudaAvailable: true, recordingJourney: true, typedExpectedTerms: ['星潮計畫', '霧島雲帆'] },
  },
  'recording-gpu-unavailable': {
    label: '錄音無法使用 GPU',
    description: '這段錄音要求只用 GPU 辨識。重新開始仍會使用原來的選項。',
    path: '/asr',
    requirements: scenarioRequirements('ready'),
    options: { cudaAvailable: false, recordingJourney: true, gpuFailedRecording: true },
  },
  'silent-recording': {
    label: '錄音沒有辨識到語音',
    description: '匯入錄音後，沒有辨識到語音，擷取直接完成，結果顯示「沒有辨識到語音。」。',
    requirements: scenarioRequirements('ready'),
    options: { cudaAvailable: true, persistLibrary: true, recordingJourney: true, emptyCapture: true, installTimeline: DEFAULT_INSTALL_TIMELINE },
  },
  'unplayable-recording': {
    label: '錄音格式無法播放',
    description: '已完成的錄音格式無法在這裡播放，播放器位置改顯示提示文字，逐字稿與說話者頁面仍可檢視。',
    path: `/history/${'c'.repeat(32)}`,
    requirements: scenarioRequirements('ready'),
    options: { cudaAvailable: true, unplayableRecording: true },
  },
  ready: {
    label: '已就緒（預設）',
    description: '三個辨識功能皆已安裝，具備 CUDA GPU、範例紀錄與編輯結果，可直接檢視完整操作流程。',
    requirements: scenarioRequirements('ready'),
    options: {
      cudaAvailable: true,
      editedResults: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
    },
  },
  'high-accuracy-speech-installable': {
    label: '高準確度語音辨識（可安裝）',
    description: '具備 CUDA GPU，語音辨識（GPU 版，預設 mini 模型）已安裝。錄音轉逐字稿頁提供選用的高準確度語音辨識（約 4.1 GB），按下後顯示準備、下載與安裝進度；錄音不需要等它。',
    path: '/asr',
    requirements: [
      ...scenarioRequirements('ready'),
      highAccuracySpeechRequirement('installable', { installKind: 'install', downloadBytes: 4_090_000_000 }),
    ],
    options: { cudaAvailable: true, installTimeline: DEFAULT_INSTALL_TIMELINE },
  },
  'high-accuracy-speech-reuse': {
    label: '高準確度語音辨識（沿用確認）',
    description: '應用程式更新後，執行環境正在確認已安裝的高準確度語音辨識可否沿用：顯示「正在確認引擎」與進度，不提供安裝、取消或重試，完成後轉為已安裝。',
    path: '/asr',
    requirements: [
      ...scenarioRequirements('ready'),
      highAccuracySpeechRequirement('installable', { installKind: 'reuse', downloadBytes: null }),
    ],
    options: {
      cudaAvailable: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      initialRunningInstallations: [
        {
          installationId: 'inst-reuse-high-accuracy',
          requirementId: 'speech-recognition-high-accuracy',
          status: 'running',
          installKind: 'reuse',
          progress: 0.25,
          downloadBytes: null,
          downloadedBytes: null,
          createdAt: '2026-12-20T00:00:00Z',
          updatedAt: '2026-12-20T00:00:00Z',
        },
      ],
    },
  },
  'high-accuracy-speech-unavailable': {
    label: '高準確度語音辨識（CPU 版不提供）',
    description: '沒有 NVIDIA 驅動程式，語音辨識是 CPU 版。錄音轉逐字稿頁不提供高準確度語音辨識；設定的引擎頁列出它「無法安裝」並說明原因，沒有操作按鈕。',
    path: '/asr',
    requirements: [
      ...scenarioRequirements('ready'),
      highAccuracySpeechRequirement('unavailable', {
        downloadBytes: null,
        detail: 'The high-accuracy speech model runs only with the cuda speech recognition content; this computer uses the cpu content.',
      }),
    ],
    options: { cudaAvailable: false, installTimeline: DEFAULT_INSTALL_TIMELINE },
  },
  'cached-speech': {
    label: '從快取安裝語音辨識',
    description: '語音辨識檔案已在這台電腦上，安裝時只顯示安裝進度。',
    path: '/asr',
    requirements: scenarioRequirements('ready').map((item) =>
      item['requirementId'] === 'speech-recognition'
        ? { ...item, status: 'installable', downloadBytes: null }
        : item,
    ),
    options: { cudaAvailable: true, installTimeline: DEFAULT_INSTALL_TIMELINE },
  },
  'first-run': {
    label: '首次啟動（尚未安裝）',
    description: '三個辨識功能皆尚未安裝，可檢視首次安裝卡片與模擬準備、下載、安裝階段進度。',
    requirements: scenarioRequirements('installable'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
    },
  },
  'after-app-update': {
    label: '應用程式更新後的引擎（沿用檢查與更新）',
    description: '應用程式更新後：文字辨識正在進行「沿用」確認（不提供取消，完成後轉為已安裝），語音辨識有新版本可「更新」並顯示需下載大小，說話者辨識已就緒。',
    path: '/settings/engines',
    requirements: scenarioRequirements('ready').map((item) => {
      if (item['requirementId'] === 'text-recognition') {
        return { ...item, status: 'installable', installKind: 'reuse', downloadBytes: null };
      }
      if (item['requirementId'] === 'speech-recognition') {
        return { ...item, status: 'installable', installKind: 'update', downloadBytes: 1_200_000_000 };
      }
      return item;
    }),
    options: {
      cudaAvailable: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      initialRunningInstallations: [
        {
          installationId: 'inst-reuse-ocr',
          requirementId: 'text-recognition',
          status: 'running',
          installKind: 'reuse',
          progress: 0.25,
          downloadBytes: null,
          downloadedBytes: null,
          createdAt: '2026-12-20T00:00:00Z',
          updatedAt: '2026-12-20T00:00:00Z',
        },
      ],
    },
  },
  'live-transcript': {
    label: '轉錄進行中（逐步顯示逐字稿）',
    description: '語音轉文字已安裝。在錄音轉逐字稿選擇檔案後，模擬執行環境依自己的時間軸分三句逐步發布逐字稿，然後經過等待結構化、結構化並完成；查詢時若還沒有新事件，回覆為空，畫面保留已發布的句子。模擬執行環境在開始後 startDelay 發布第一句，其後每隔安裝準備階段的時間（受 speed 縮放）發布一句，畫面在下一次查詢後顯示。',
    requirements: scenarioRequirements('ready'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      recordingJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
    },
  },
  'earlier-run': {
    label: '上次執行留下的檔案（已中斷）',
    description: '三個辨識功能皆已安裝。文件轉文字的佇列裡有上次執行留下的檔案：一份停在處理中並保有執行環境連結（已中斷，可重新開始）、一份先前版本以等待中保留了文字（已中斷，只能檢視）、一份先前版本清除失敗的失敗紀錄（需要處理，可重新開始）。啟動時 Workbench 請執行環境刪除這些連結的擷取。',
    requirements: scenarioRequirements('ready'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      earlierRunRows: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
    },
  },
  'no-gpu': {
    label: '無 NVIDIA GPU',
    description: '三個辨識功能皆已安裝，但模擬沒有 CUDA GPU 的電腦環境，可供檢視 CPU 運算狀態。',
    requirements: scenarioRequirements('ready'),
    options: {
      cudaAvailable: false,
      editedResults: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
    },
  },
  'install-status-recovers': {
    label: '安裝進度暫時查不到（重試後恢復）',
    description: '三個辨識功能尚未安裝；每筆辨識功能或模型安裝的進度查詢先失敗兩次，進度卡保留進度並提示持續重試，恢復後提示消失。',
    requirements: scenarioRequirements('installable'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      failInstallStatusChecks: 2,
    },
  },
  'install-status-unavailable': {
    label: '安裝進度長時間查不到（持續重試）',
    description: '三個辨識功能尚未安裝；每筆安裝的進度查詢連續失敗約兩分半鐘，期間進度卡保留最後進度並提示持續重試，之後恢復。',
    requirements: scenarioRequirements('installable'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      failInstallStatusChecks: 20,
    },
  },
  'install-status-not-found': {
    label: '安裝進度查無此安裝（自清單接回）',
    description: '三個辨識功能尚未安裝；每筆安裝的第一次進度查詢回覆查無此安裝，辨識功能自安裝清單接回並完成，模型安裝則移除進度並重新載入選項。',
    requirements: scenarioRequirements('installable'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      answerInstallStatusNotFoundOnce: true,
    },
  },
  'install-status-not-found-slow-listing': {
    label: '安裝進度查無此安裝（清單回覆緩慢）',
    description: '三個辨識功能尚未安裝；每筆安裝的第一次進度查詢回覆查無此安裝，之後的安裝清單要 15 秒才回覆，可在接回期間取消安裝。',
    requirements: scenarioRequirements('installable'),
    options: {
      cudaAvailable: true,
      persistLibrary: true,
      ocrJourney: true,
      installTimeline: DEFAULT_INSTALL_TIMELINE,
      answerInstallStatusNotFoundOnce: true,
      slowListingAfterNotFoundMs: 15_000,
    },
  },
};

export function previewScenarioConfig(
  name: string,
  speed: number,
  runtimeVersion: string,
  pdfFixtureBase64: string,
  startDelayMs?: number,
): FakeDesktopConfig {
  const scenario = PREVIEW_SCENARIOS[name];
  if (!scenario) {
    throw new Error(`Unknown preview scenario: ${name}`);
  }
  const baseTimeline = scenario.options.installTimeline ?? DEFAULT_INSTALL_TIMELINE;
  // startResponseMs simulates fixed IPC/runtime startup latency rather than phase
  // duration, so it is not scaled by `speed` (an explicit startDelayMs overrides it).
  const startResponseMs = startDelayMs ?? baseTimeline.startResponseMs ?? 0;
  return {
    runtimeRequirements: scenario.requirements,
    runtimeVersion,
    installOptions: {
      ...scenario.options,
      installTimeline: {
        startResponseMs,
        preparingMs: Math.max(1, Math.round(baseTimeline.preparingMs / speed)),
        downloadMs: Math.max(1, Math.round(baseTimeline.downloadMs / speed)),
        installingMs: Math.max(1, Math.round(baseTimeline.installingMs / speed)),
      },
    },
    pdfFixtureBase64,
  };
}
