import { computed, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import type {
  CaptureRequirementId,
  RuntimeInstallation,
  RuntimeRequirement,
} from '@gx-capture/capture-workbench-ui';
import { desktopMessages, setDesktopLocale } from '../i18n/desktop-messages';
import type {
  AsrLiveCaptureView,
  AsrQueueView,
  AsrSpokenLanguage,
} from '../services/asr-queue';
import { AsrQueueStore } from '../services/asr-queue.store';
import { MAX_PLAYBACK_BYTES } from '../services/recording-playback';
import { RecognitionFeaturesStore } from '../services/recognition-features.store';
import { AsrPage } from './asr-page';

function makeRequirement(
  requirementId: CaptureRequirementId,
  status: RuntimeRequirement['status'],
  downloadBytes: number | null,
): RuntimeRequirement {
  return {
    requirementId,
    displayName: requirementId,
    status,
    kind: requirementId,
    requiredFor: ['capture'],
    installStrategy: 'runtime-catalog',
    detail: null,
    downloadBytes,
  };
}

describe('AsrPage', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  function setup(options: {
    readonly speechReady?: boolean;
    readonly speakersReady?: boolean;
    readonly rows?: readonly AsrQueueView[];
    readonly liveCapture?: AsrLiveCaptureView | null;
    readonly importError?: string;
    readonly installation?: RuntimeInstallation;
    readonly speechDownloadBytes?: number | null;
  } = {}) {
    const speechStatus: RuntimeRequirement['status'] =
      options.speechReady === false ? 'installable' : 'ready';
    const speakersStatus: RuntimeRequirement['status'] =
      options.speakersReady ? 'ready' : 'installable';
    const requirements = signal<readonly RuntimeRequirement[]>([
      makeRequirement(
        'speech-recognition',
        speechStatus,
        options.speechDownloadBytes === undefined ? 2_800_000_000 : options.speechDownloadBytes,
      ),
      makeRequirement('speaker-diarization', speakersStatus, 300_000_000),
    ]);
    const spokenLanguage = signal<AsrSpokenLanguage>('zh');
    const identifySpeakers = signal(false);
    const speechReady = computed(() =>
      requirements().some(
        (r) => r.requirementId === 'speech-recognition' && r.status === 'ready',
      ),
    );
    const speakersReady = computed(() =>
      requirements().some(
        (r) => r.requirementId === 'speaker-diarization' && r.status === 'ready',
      ),
    );
    const queue = {
      attach: vi.fn(),
      speechReady,
      speakersReady,
      speechPack: requirements,
      optionalSpeakerInstall: signal({ installing: false, label: '安裝說話者辨識（約 300 MB）' }),
      optionalHighAccuracyInstall: signal<{ installing: boolean; label: string } | null>(null),
      spokenLanguage,
      expectedTermsText: signal(''),
      termsError: signal(''),
      canRequireGpu: signal(true),
      requireSpeechRecognitionGpu: signal(false),
      identifySpeakers,
      importError: signal(options.importError ?? ''),
      rows: signal<readonly AsrQueueView[]>(options.rows ?? []),
      liveCapture: signal<AsrLiveCaptureView | null>(options.liveCapture ?? null),
      speechSizeLabel: signal('約 2.8 GB'),
      setSpokenLanguage: vi.fn((lang: AsrSpokenLanguage) => spokenLanguage.set(lang)),
      setIdentifySpeakers: vi.fn((enabled: boolean) => identifySpeakers.set(enabled)),
      chooseFiles: vi.fn(),
      install: vi.fn(),
      installSpeakers: vi.fn(),
      installHighAccuracy: vi.fn(),
      cancel: vi.fn(),
      startAgain: vi.fn(),
      view: vi.fn(),
      exportTxt: vi.fn(),
      exportBusyIds: signal(new Set<string>()),
      cancellingIds: signal<ReadonlySet<string>>(new Set()),
    };

    const progressUnavailable = signal<ReadonlySet<CaptureRequirementId>>(new Set());
    const features = {
      requirements,
      installing: signal(false),
      startingRequirementId: signal<CaptureRequirementId | null>(null),
      progressUnavailable,
      isProgressUnavailable: (requirementId: CaptureRequirementId) => progressUnavailable().has(requirementId),
      installationFor: vi.fn((requirementId: CaptureRequirementId): RuntimeInstallation | null =>
        options.installation?.requirementId === requirementId ? options.installation : null),
      installRequirement: vi.fn(),
      cancelInstallation: vi.fn(),
      retryInstallation: vi.fn(),
    };

    TestBed.configureTestingModule({
      imports: [AsrPage],
      providers: [
        { provide: AsrQueueStore, useValue: queue },
        { provide: RecognitionFeaturesStore, useValue: features },
      ],
    });
    const fixture = TestBed.createComponent(AsrPage);
    fixture.detectChanges();
    return { fixture, queue, features };
  }

  it.each([true, false])('renders and clears the export error with speechReady=%s', (speechReady) => {
    const { fixture, queue } = setup({ speechReady, importError: desktopMessages().exportFailed });
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="asr-import-error"]')?.textContent).toContain(desktopMessages().exportFailed);
    expect(el.querySelector('[data-testid="asr-import-error"]')?.getAttribute('role')).toBe('alert');
    queue.importError.set('');
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="asr-import-error"]')).toBeNull();
  });

  it('shows the requirement as preparing from the click, before the runtime has answered', () => {
    const { fixture, features } = setup({ speechReady: false });
    const el = fixture.nativeElement as HTMLElement;
    const card = el.querySelector(
      '[data-testid="engine-card"][data-requirement-id="speech-recognition"]',
    ) as HTMLElement;
    expect(card.querySelector('[data-testid="engine-card-progress"]')).toBeNull();

    features.startingRequirementId.set('speech-recognition');
    fixture.detectChanges();

    expect(
      card.querySelector('[data-testid="engine-card-progress"] [data-testid="install-progress-label"]')
        ?.textContent?.trim(),
    ).toBe(desktopMessages().installProgressPreparing);
    // Nothing to start again and nothing to cancel until an installation exists.
    expect(card.querySelector('[data-testid="engine-card-install"]')).toBeNull();
    expect(card.querySelector('[data-testid="engine-card-cancel"]')).toBeNull();
    const other = el.querySelector(
      '[data-testid="engine-card"][data-requirement-id="speaker-diarization"]',
    ) as HTMLElement;
    expect(other.querySelector('[data-testid="engine-card-progress"]')).toBeNull();
  });

  it('keeps the engine card progress with a hint while status requests fail', () => {
    const { fixture, features } = setup({
      speechReady: false,
      installation: {
        installationId: 'inst-speech-1',
        requirementId: 'speech-recognition',
        status: 'running',
        progress: 0.3,
        createdAt: '2026-11-10T00:00:00Z',
        updatedAt: '2026-11-10T00:00:00Z',
      },
    });
    const el = fixture.nativeElement as HTMLElement;
    const card = el.querySelector(
      '[data-testid="engine-card"][data-requirement-id="speech-recognition"]',
    ) as HTMLElement;
    expect(card.querySelector('[data-testid="install-progress-retrying"]')).toBeNull();

    features.progressUnavailable.set(new Set(['speech-recognition']));
    fixture.detectChanges();

    expect(card.querySelector('[data-testid="install-progress-bar"]')).not.toBeNull();
    expect(card.querySelector('[data-testid="install-progress-retrying"]')?.textContent).toContain(
      desktopMessages().installProgressRetrying,
    );
    expect(card.querySelector('[data-testid="engine-card-cancel"]')).not.toBeNull();
  });

  it('leaves an unknown speech size blank', () => {
    const { fixture, queue } = setup({ speechReady: false });
    queue.speechPack.set([{
      ...makeRequirement('speech-recognition', 'installable', null),
      installStrategy: 'winget',
    }]);
    fixture.detectChanges();
    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[data-testid="engine-card-install"]')).not.toBeNull();
    expect(page.querySelector('[data-testid="engine-card-size"]')).toBeNull();
  });

  it('says speech is already on this computer when there is nothing to download', () => {
    const { fixture } = setup({ speechReady: false, speechDownloadBytes: null });
    expect(fixture.nativeElement.textContent).toContain('安裝期間其他功能照常可用。');
    const card = (fixture.nativeElement as HTMLElement).querySelector(
      '[data-testid="engine-card"][data-requirement-id="speech-recognition"]',
    ) as HTMLElement;
    expect(card.querySelector('[data-testid="engine-card-size"]')?.textContent).toContain(
      '已在這台電腦上，不需下載',
    );
    const button = card.querySelector('[data-testid="engine-card-install"]') as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    expect(button.textContent).toContain('安裝');
    expect(button.textContent).not.toContain('GB');
    expect(card.textContent).not.toContain('NaN');
  });

  it('shows the install panel and disabled empty-queue button when speech recognition is missing', () => {
    const { fixture, queue, features } = setup({
      speechReady: false,
      speakersReady: false,
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(queue.attach).toHaveBeenCalledTimes(1);
    expect(el.querySelector('[data-testid="asr-install-panel"]')).not.toBeNull();
    // The engine notes are folded by default; name, size and the install action stay visible.
    const details = el.querySelector('[data-testid="engine-card-details"]') as HTMLDetailsElement | null;
    expect(details).not.toBeNull();
    expect(details?.open).toBe(false);
    expect(el.querySelector('[data-testid="asr-dropzone"]')).toBeNull();
    expect(el.querySelector('[data-testid="asr-queue-empty"]')?.textContent).toContain(
      '還沒有錄音',
    );
    const emptyBtn = el.querySelector(
      '[data-testid="asr-empty-choose-files"]',
    ) as HTMLButtonElement;
    expect(emptyBtn.disabled).toBe(true);

    const installBtn = el.querySelector(
      '[data-testid="engine-card"][data-requirement-id="speech-recognition"] [data-testid="engine-card-install"]',
    ) as HTMLButtonElement;
    installBtn.click();
    expect(features.installRequirement).toHaveBeenCalledWith('speech-recognition');
  });

  it('links the terms alert, disables adding and hides unavailable options', () => {
    const { fixture, queue } = setup();
    const el = fixture.nativeElement as HTMLElement;
    const box = el.querySelector<HTMLTextAreaElement>('#asr-terms');
    expect(box?.rows).toBe(3);
    queue.termsError.set(desktopMessages().asrTermTooLong(2));
    fixture.detectChanges();
    expect(box?.getAttribute('aria-invalid')).toBe('true');
    expect(box?.getAttribute('aria-describedby')).toContain('asr-terms-error');
    expect(el.querySelector('#asr-terms-error[role="alert"]')?.textContent?.trim()).toBe(queue.termsError());
    expect(el.querySelector<HTMLButtonElement>('[data-testid="asr-choose-files"]')?.disabled).toBe(true);
    expect(el.querySelector<HTMLInputElement>('#asr-gpu')?.checked).toBe(false);
    queue.spokenLanguage.set('ja');
    queue.canRequireGpu.set(false);
    fixture.detectChanges();
    expect(el.querySelector('#asr-terms, #asr-gpu')).toBeNull();
  });

  it('renders drop zone, language selector, optional speaker install vs checkbox, and speaker note', () => {
    const { fixture: withoutSpeakers, queue: withoutSpeakersQueue, features: withoutSpeakersFeatures } = setup({
      speechReady: true,
      speakersReady: false,
    });
    const el1 = withoutSpeakers.nativeElement as HTMLElement;
    expect(el1.querySelector('[data-testid="asr-dropzone"]')).not.toBeNull();
    // With speech ready the drop zone carries 選擇檔案; the empty queue has no second button.
    expect(el1.querySelector('[data-testid="asr-empty-choose-files"]')).toBeNull();
    expect(el1.querySelector('[data-testid="asr-identify-speakers"]')).toBeNull();
    const optInstall = el1.querySelector(
      '[data-testid="asr-optional-speakers"] [data-testid="asr-install-speakers"]',
    ) as HTMLButtonElement;
    optInstall.click();
    expect(optInstall.textContent?.trim()).toBe('安裝說話者辨識（約 300 MB）');
    expect(withoutSpeakersQueue.installSpeakers).toHaveBeenCalledTimes(1);
    expect(el1.querySelector('[data-testid="asr-optional-speakers"] app-engine-card')).toBeNull();

    withoutSpeakersQueue.optionalSpeakerInstall.set({
      installing: true, label: '正在安裝說話者辨識 0%',
    });
    withoutSpeakers.detectChanges();
    expect(el1.querySelector('[data-testid="asr-install-speakers"]')).toBeNull();
    expect(el1.querySelector('[data-testid="asr-optional-speakers"]')?.textContent).toContain('正在安裝說話者辨識 0%');
    withoutSpeakersQueue.optionalSpeakerInstall.set({
      installing: true, label: '正在安裝說話者辨識 50%',
    });
    withoutSpeakers.detectChanges();
    expect(el1.querySelector('[data-testid="asr-optional-speakers"]')?.textContent).toContain('正在安裝說話者辨識 50%');
    expect(el1.querySelector('[data-testid="asr-speakers-progress-retrying"]')).toBeNull();
    withoutSpeakersFeatures.progressUnavailable.set(new Set(['speaker-diarization']));
    withoutSpeakers.detectChanges();
    expect(el1.querySelector('[data-testid="asr-speakers-progress-retrying"]')?.textContent).toContain(
      desktopMessages().installProgressRetrying,
    );
    expect(el1.querySelector('[data-testid="engine-card-cancel"]')).toBeNull();

    TestBed.resetTestingModule();
    const { fixture: withSpeakers, queue } = setup({
      speechReady: true,
      speakersReady: true,
    });
    const el2 = withSpeakers.nativeElement as HTMLElement;
    const select = el2.querySelector(
      '[data-testid="asr-language-select"]',
    ) as HTMLSelectElement;
    expect(select.value).toBe('zh');
    select.value = 'en';
    select.dispatchEvent(new Event('change'));
    expect(queue.setSpokenLanguage).toHaveBeenCalledWith('en');

    const checkbox = el2.querySelector(
      '[data-testid="asr-identify-speakers"]',
    ) as HTMLInputElement;
    checkbox.checked = true;
    checkbox.dispatchEvent(new Event('change'));
    expect(queue.setIdentifySpeakers).toHaveBeenCalledWith(true);
    expect(el2.querySelector('[data-testid="asr-speakers-note"]')?.textContent).toContain(
      '分辨說話者時，要整段完成才看得到逐字稿。',
    );
  });

  it.each([
    { speechReady: false, requirementId: 'speech-recognition' as const },
    { speechReady: false, requirementId: 'speaker-diarization' as const },
  ])('binds engine cancellation and retry for $requirementId', ({ speechReady, requirementId }) => {
    const installation: RuntimeInstallation = {
      installationId: 'install-1',
      requirementId,
      status: 'running',
      progress: 0.5,
      createdAt: '2026-11-13T00:00:00Z',
      updatedAt: '2026-11-13T00:00:00Z',
    };
    const { fixture, features } = setup({ speechReady, installation });
    const el = fixture.nativeElement as HTMLElement;
    const card = el.querySelector(`[data-requirement-id="${requirementId}"]`) as HTMLElement;

    (card.querySelector('[data-testid="engine-card-cancel"]') as HTMLButtonElement).click();
    expect(features.cancelInstallation).toHaveBeenCalledExactlyOnceWith('install-1');

    features.installationFor.mockReturnValue({ ...installation, status: 'failed' });
    fixture.changeDetectorRef.markForCheck();
    fixture.detectChanges();
    (card.querySelector('[data-testid="engine-card-retry"]') as HTMLButtonElement).click();
    expect(features.retryInstallation).toHaveBeenCalledExactlyOnceWith(requirementId);
  });

  it('renders the live capture card and queue table rows with status notes and actions', () => {
    const liveCapture: AsrLiveCaptureView = {
      documentId: '1'.repeat(32),
      fileName: '專案會議-1104.m4a',
      coveredUntilMs: 724_000,
      durationMs: 2_490_000,
      percent: 29,
      heardLabel: '已聽到 12:04／41:30',
      partialRevision: 3,
      lines: [
        { segmentId: 's1', timeLabel: '0:00', speaker: null, text: '好，那我們開始。', partial: false },
        { segmentId: 's2', timeLabel: '12:04', speaker: null, text: '我覺得先跑完驗收比較保險……', partial: true },
      ],
    };
    const rows: readonly AsrQueueView[] = [
      {
        documentId: '1'.repeat(32),
        fileName: '專案會議-1104.m4a',
        mediaType: 'audio/mp4',
        byteLength: 1000,
        durationLabel: '41:30',
        userStatus: 'processing',
        statusText: '處理中',
        needsInstall: false,
        installPercent: null,
        interrupted: false,
        canCancel: true,
        cancelling: false,
        canStartAgain: false,
        canView: false,
        speakerCount: null,
        playbackUnavailable: false,
        canExport: false,
        errorMessage: '',
        failureReason: null,
      },
      {
        documentId: '2'.repeat(32),
        fileName: '訪談-第二場.mp3',
        mediaType: 'audio/mpeg',
        byteLength: 1000,
        durationLabel: '28:12',
        userStatus: 'waiting',
        statusText: '等待中',
        needsInstall: false,
        installPercent: null,
        interrupted: false,
        canCancel: true,
        cancelling: false,
        canStartAgain: false,
        canView: false,
        speakerCount: null,
        playbackUnavailable: false,
        canExport: false,
        errorMessage: '',
        failureReason: null,
      },
      {
        documentId: '3'.repeat(32),
        fileName: '課堂錄音-第3週.wav',
        mediaType: 'audio/wav',
        byteLength: MAX_PLAYBACK_BYTES + 1,
        durationLabel: '52:40',
        userStatus: 'done',
        statusText: '完成',
        needsInstall: false,
        installPercent: null,
        interrupted: false,
        canCancel: false,
        cancelling: false,
        canStartAgain: false,
        canView: true,
        speakerCount: 3,
        playbackUnavailable: true,
        canExport: true,
        errorMessage: '',
        failureReason: null,
      },
      {
        documentId: '4'.repeat(32),
        fileName: '中斷的錄音.m4a',
        mediaType: 'audio/mp4',
        byteLength: 1000,
        durationLabel: '—',
        userStatus: 'needs-attention',
        statusText: '已中斷',
        needsInstall: false,
        installPercent: null,
        interrupted: true,
        canCancel: false,
        cancelling: false,
        canStartAgain: true,
        canView: false,
        speakerCount: null,
        playbackUnavailable: false,
        canExport: false,
        errorMessage: '',
        failureReason: null,
      },
    ];

    const { fixture, queue } = setup({ liveCapture, rows });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="asr-live-heard"]')?.textContent?.trim()).toBe(
      '已聽到 12:04／41:30',
    );
    expect(el.querySelector('[data-testid="asr-live-card"]')?.getAttribute('data-document-id'))
      .toBe(liveCapture.documentId);
    const partialSection = el.querySelector('[data-testid="streaming-partial"]') as HTMLElement;
    expect(partialSection.dataset['coveredUntilMs']).toBe('724000');
    expect(partialSection.dataset['partialRevision']).toBe('3');
    const lines = [...el.querySelectorAll('[data-testid="asr-live-line"]')] as HTMLElement[];
    expect(lines.map((line) => line.dataset['partial'])).toEqual(['false', 'true']);
    expect(el.querySelector('[data-testid="asr-live-note"]')?.textContent).toContain(
      '灰色的是即時結果，整段完成後會再校正。',
    );

    const renderedRows = [
      ...el.querySelectorAll('[data-testid="asr-queue-row"]'),
    ] as HTMLElement[];
    expect(renderedRows.length).toBe(4);
    expect(
      renderedRows[2].querySelector('[data-testid="asr-row-speakers"]')?.textContent?.trim(),
    ).toBe('3 位說話者');
    expect(
      renderedRows[2].querySelector('[data-testid="asr-row-playback-note"]')?.textContent?.trim(),
    ).toBe('這種格式無法在這裡播放，逐字稿照常可看。');

    (renderedRows[2].querySelector('[data-testid="asr-row-view"]') as HTMLButtonElement).click();
    expect(queue.view).toHaveBeenCalledWith('3'.repeat(32));
    (renderedRows[2].querySelector('[data-testid="asr-row-export"]') as HTMLButtonElement).click();
    expect(queue.exportTxt).toHaveBeenCalledWith('3'.repeat(32));
    (renderedRows[3].querySelector('[data-testid="asr-row-restart"]') as HTMLButtonElement).click();
    expect(queue.startAgain).toHaveBeenCalledWith('4'.repeat(32));

    // While a cancel is being applied to the running recording, its Cancel buttons wait.
    const cancelButtons = () => [
      el.querySelector('[data-testid="asr-live-cancel"]'),
      renderedRows[0].querySelector('[data-testid="asr-row-cancel"]'),
      renderedRows[1].querySelector('[data-testid="asr-row-cancel"]'),
    ].map((button) => (button as HTMLButtonElement).disabled);
    // One action per row state: only the interrupted recording offers Start again, only the finished one View.
    expect(renderedRows.map((item) => [
      item.querySelector('[data-testid="asr-row-cancel"]') !== null,
      item.querySelector('[data-testid="asr-row-restart"]') !== null,
      item.querySelector('[data-testid="asr-row-view"]') !== null,
    ])).toEqual([[true, false, false], [true, false, false], [false, false, true], [false, true, false]]);
    expect(cancelButtons()).toEqual([false, false, false]);
    queue.cancellingIds.set(new Set([liveCapture.documentId]));
    queue.rows.set(rows.map((item, index) => index === 0
      ? { ...item, statusText: '取消中', cancelling: true }
      : item));
    fixture.detectChanges();
    expect(cancelButtons()).toEqual([true, true, false]);
    expect(renderedRows[0].querySelector('[data-testid="asr-row-chip"]')?.textContent?.trim()).toBe('取消中');

    // An interrupted recording that holds a result is looked at, never captured again in place.
    queue.rows.set(rows.map((item, index) => index === 3 ? { ...item, canStartAgain: false, canView: true } : item));
    fixture.detectChanges();
    const keptRow = el.querySelectorAll('[data-testid="asr-queue-row"]')[3];
    expect(keptRow?.querySelector('[data-testid="asr-row-restart"]')).toBeNull();
    expect(keptRow?.querySelector('[data-testid="asr-row-view"]')).not.toBeNull();
  });

  it('shows update wording on the install panel, engine card, row button, and optional speakers when installKind is update', () => {
    const waitingRow: AsrQueueView = {
      documentId: '4'.repeat(32),
      fileName: 'meeting.mp3',
      mediaType: 'audio/mpeg',
      byteLength: 1000,
      durationLabel: '10:00',
      userStatus: 'waiting',
      statusText: '等待中',
      needsInstall: true,
      installPercent: null,
      interrupted: false,
      canCancel: false,
      cancelling: false,
      canStartAgain: false,
      canView: false,
      speakerCount: null,
      playbackUnavailable: false,
      canExport: false,
      errorMessage: '',
      failureReason: null,
    };
    const { fixture, features, queue } = setup({ speechReady: false, rows: [waitingRow] });
    const speechUpdate: RuntimeRequirement = {
      requirementId: 'speech-recognition',
      kind: 'speech-recognition',
      displayName: 'Speech recognition',
      status: 'installable',
      installKind: 'update',
      requiredFor: ['capture'],
      installStrategy: 'runtime-catalog',
      downloadBytes: 1_200_000_000,
    };
    const speakersUpdate: RuntimeRequirement = {
      requirementId: 'speaker-diarization',
      kind: 'speaker-diarization',
      displayName: 'Speaker diarization',
      status: 'installable',
      installKind: 'update',
      requiredFor: ['capture'],
      installStrategy: 'runtime-catalog',
      downloadBytes: 300_000_000,
    };
    features.requirements.set([speechUpdate, speakersUpdate]);
    fixture.detectChanges();

    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('#asr-install-title')?.textContent?.trim()).toBe('先更新語音辨識');
    expect(el.querySelector('[data-testid="asr-install-panel"] p')?.textContent?.trim()).toBe(
      '更新期間其他功能照常可用。',
    );
    const speechCard = el.querySelector('[data-testid="engine-card"][data-requirement-id="speech-recognition"]');
    expect(speechCard?.querySelector('[data-testid="engine-card-size"]')?.textContent?.trim()).toBe(
      '有新版本，需下載約 1.2 GB',
    );
    expect(speechCard?.querySelector('[data-testid="engine-card-install"]')?.textContent?.trim()).toBe('更新');

    const rowInstallBtn = el.querySelector('[data-testid="asr-row-install"]');
    expect(rowInstallBtn?.textContent?.trim()).toBe('更新');
    expect(rowInstallBtn?.getAttribute('aria-label')).toBe('更新語音辨識以處理 meeting.mp3');

    setDesktopLocale('en');
    fixture.detectChanges();
    expect(rowInstallBtn?.textContent?.trim()).toBe('Update');
    expect(rowInstallBtn?.getAttribute('aria-label')).toBe('Update speech recognition for meeting.mp3');
    setDesktopLocale('zh-TW');

    features.requirements.set([{ ...speechUpdate, status: 'ready' }, speakersUpdate]);
    queue.optionalSpeakerInstall.set({ installing: false, label: '安裝說話者辨識（約 300 MB）' });
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="asr-speakers-update-hint"]')?.textContent?.trim()).toBe(
      '有新版本，需下載約 300 MB',
    );
    expect(el.querySelector('[data-testid="asr-install-speakers"]')?.textContent?.trim()).toBe(
      '更新說話者辨識',
    );
    expect(el.querySelector('[data-testid="asr-install-speakers"]')?.getAttribute('aria-label')).toBe(
      '更新說話者辨識',
    );

    setDesktopLocale('en');
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="asr-install-speakers"]')?.textContent?.trim()).toBe(
      'Update speaker identification',
    );
    expect(el.querySelector('[data-testid="asr-install-speakers"]')?.getAttribute('aria-label')).toBe(
      'Update speaker identification',
    );
    setDesktopLocale('zh-TW');

    features.requirements.set([
      { ...speechUpdate, status: 'ready' },
      { ...speakersUpdate, downloadBytes: null },
    ]);
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="asr-speakers-update-hint"]')?.textContent?.trim()).toBe(
      '已在這台電腦上，不需下載',
    );
    expect(el.querySelector('[data-testid="asr-install-speakers"]')?.textContent?.trim()).toBe(
      '更新說話者辨識',
    );
  });

  it('shows checking progress bar and label for optional speaker pack reuse', () => {
    const { fixture, features, queue } = setup({ speechReady: true });
    const speechReady: RuntimeRequirement = makeRequirement('speech-recognition', 'ready', null);
    const speakersReuse: RuntimeRequirement = {
      ...makeRequirement('speaker-diarization', 'installable', null),
      installKind: 'reuse',
    };
    features.requirements.set([speechReady, speakersReuse]);
    features.installationFor.mockImplementation((id: CaptureRequirementId) =>
      id === 'speaker-diarization'
        ? {
            installationId: 'inst-reuse-speakers',
            requirementId: 'speaker-diarization',
            status: 'running',
            installKind: 'reuse',
            progress: 0.35,
            createdAt: '2026-12-20T00:00:00Z',
            updatedAt: '2026-12-20T00:00:00Z',
          }
        : null,
    );
    queue.optionalSpeakerInstall.set({ installing: true, label: '正在安裝說話者辨識 35%' });
    fixture.detectChanges();

    const optionalSpeakers = fixture.nativeElement.querySelector('[data-testid="asr-optional-speakers"]') as HTMLElement;
    expect(optionalSpeakers.querySelector('[data-testid="install-progress-label"]')?.textContent?.trim()).toBe(
      '正在確認引擎',
    );
    expect(optionalSpeakers.querySelector('[data-testid="install-progress-bar"]')?.getAttribute('aria-valuenow')).toBe(
      '35',
    );
    expect(optionalSpeakers.querySelector('[data-testid="asr-install-speakers"]')).toBeNull();

    features.installationFor.mockReturnValue(null);
    queue.optionalSpeakerInstall.set({ installing: false, label: '安裝說話者辨識' });
    fixture.detectChanges();
    expect(optionalSpeakers.querySelector('[data-testid="install-progress-label"]')?.textContent?.trim()).toBe(
      '正在確認引擎',
    );
    expect(optionalSpeakers.querySelector('[data-testid="install-progress-bar"]')?.getAttribute('aria-valuenow')).toBeNull();
  });

  it('shows checking the engine without install or cancel buttons when speech-recognition installKind is reuse', () => {
    const waitingRow: AsrQueueView = {
      documentId: '5'.repeat(32),
      fileName: 'queued.mp3',
      mediaType: 'audio/mpeg',
      byteLength: 1000,
      durationLabel: '05:00',
      userStatus: 'waiting',
      statusText: '等待中',
      needsInstall: true,
      installPercent: null,
      interrupted: false,
      canCancel: false,
      cancelling: false,
      canStartAgain: false,
      canView: false,
      speakerCount: null,
      playbackUnavailable: false,
      canExport: false,
      errorMessage: '',
      failureReason: null,
    };
    const { fixture, features } = setup({ speechReady: false, rows: [waitingRow] });
    const speechReuse: RuntimeRequirement = {
      requirementId: 'speech-recognition',
      kind: 'speech-recognition',
      displayName: 'Speech recognition',
      status: 'installable',
      installKind: 'reuse',
      requiredFor: ['capture'],
      installStrategy: 'runtime-catalog',
      downloadBytes: null,
    };
    features.requirements.set([speechReuse]);
    features.installationFor.mockReturnValue({
      installationId: 'inst-reuse-speech',
      requirementId: 'speech-recognition',
      status: 'running',
      installKind: 'reuse',
      progress: 0.35,
      createdAt: '2026-12-20T00:00:00Z',
      updatedAt: '2026-12-20T00:00:00Z',
    });
    fixture.detectChanges();

    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('#asr-install-title')?.textContent?.trim()).toBe('正在確認引擎');
    expect(el.querySelector('[data-testid="asr-install-panel"] p')?.textContent?.trim()).toBe(
      '確認期間其他功能照常可用。',
    );
    const speechCard = el.querySelector('[data-testid="engine-card"][data-requirement-id="speech-recognition"]');
    expect(speechCard?.querySelector('[data-testid="install-progress-label"]')?.textContent?.trim()).toBe(
      '正在確認引擎',
    );
    expect(speechCard?.querySelector('[data-testid="engine-card-install"]')).toBeNull();
    expect(speechCard?.querySelector('[data-testid="engine-card-cancel"]')).toBeNull();
    expect(el.querySelector('[data-testid="asr-row-install"]')).toBeNull();
    expect(el.querySelector('[data-testid="asr-row-install-progress"]')?.textContent?.trim()).toBe(
      '正在確認引擎',
    );
  });

  describe('optional high-accuracy speech recognition', () => {
    const offerLabels = {
      'zh-TW': {
        install: '安裝高準確度語音辨識（約 4.1 GB）',
        purpose: '更準確的語音轉逐字稿（僅限 GPU）',
        update: '更新高準確度語音辨識',
        updateHint: '有新版本，需下載約 1.2 GB',
        checking: '正在確認引擎',
      },
      en: {
        install: 'Install high-accuracy speech recognition (~4.1 GB)',
        purpose: 'More accurate speech transcription (GPU only)',
        update: 'Update high-accuracy speech recognition',
        updateHint: 'A new version is available; about 1.2 GB to download',
        checking: 'Checking the engine',
      },
    } as const;

    function highAccuracy(
      status: RuntimeRequirement['status'],
      fields: Partial<RuntimeRequirement> = {},
    ): RuntimeRequirement {
      return {
        ...makeRequirement('speech-recognition-high-accuracy', status, 4_090_000_000),
        ...fields,
      };
    }

    function offer(el: HTMLElement): HTMLElement | null {
      return el.querySelector('[data-testid="asr-optional-high-accuracy"]');
    }

    it.each(['zh-TW', 'en'] as const)('offers the unit with its size and purpose and installs it on click (%s)', (locale) => {
      setDesktopLocale(locale);
      const { fixture, features, queue } = setup({ speechReady: true });
      features.requirements.set([
        makeRequirement('speech-recognition', 'ready', null),
        highAccuracy('installable', { installKind: 'install' }),
      ]);
      queue.optionalHighAccuracyInstall.set({ installing: false, label: offerLabels[locale].install });
      fixture.detectChanges();

      const section = offer(fixture.nativeElement as HTMLElement) as HTMLElement;
      expect(section.querySelector('[data-testid="asr-high-accuracy-purpose"]')?.textContent?.trim()).toBe(
        offerLabels[locale].purpose,
      );
      const button = section.querySelector('[data-testid="asr-install-high-accuracy"]') as HTMLButtonElement;
      expect(button.textContent?.trim()).toBe(offerLabels[locale].install);
      expect(button.getAttribute('aria-describedby')).toBe('asr-high-accuracy-purpose');
      expect(section.querySelector('[data-testid="asr-high-accuracy-update-hint"]')).toBeNull();
      button.click();
      expect(queue.installHighAccuracy).toHaveBeenCalledOnce();
    });

    it('shows the progress line instead of the button while the unit installs', () => {
      const { fixture, features, queue } = setup({ speechReady: true });
      features.requirements.set([
        makeRequirement('speech-recognition', 'ready', null),
        highAccuracy('installable', { installKind: 'install' }),
      ]);
      queue.optionalHighAccuracyInstall.set({ installing: true, label: '正在安裝高準確度語音辨識 40%' });
      fixture.detectChanges();

      const section = offer(fixture.nativeElement as HTMLElement) as HTMLElement;
      expect(section.querySelector('[data-testid="asr-high-accuracy-progress"]')?.textContent?.trim()).toBe(
        '正在安裝高準確度語音辨識 40%',
      );
      expect(section.querySelector('[data-testid="asr-install-high-accuracy"]')).toBeNull();
    });

    it.each(['zh-TW', 'en'] as const)('shows a reuse check as checking the engine with progress and no button (%s)', (locale) => {
      setDesktopLocale(locale);
      const { fixture, features, queue } = setup({ speechReady: true });
      features.requirements.set([
        makeRequirement('speech-recognition', 'ready', null),
        highAccuracy('installable', { installKind: 'reuse', downloadBytes: null }),
      ]);
      features.installationFor.mockImplementation((id: CaptureRequirementId) =>
        id === 'speech-recognition-high-accuracy'
          ? {
              installationId: 'inst-reuse-high-accuracy',
              requirementId: 'speech-recognition-high-accuracy',
              status: 'running',
              installKind: 'reuse',
              progress: 0.4,
              createdAt: '2026-12-20T00:00:00Z',
              updatedAt: '2026-12-20T00:00:00Z',
            }
          : null,
      );
      queue.optionalHighAccuracyInstall.set({ installing: true, label: 'not shown during a reuse check' });
      fixture.detectChanges();

      const section = offer(fixture.nativeElement as HTMLElement) as HTMLElement;
      expect(section.querySelector('[data-testid="install-progress-label"]')?.textContent?.trim()).toBe(
        offerLabels[locale].checking,
      );
      expect(section.querySelector('[data-testid="install-progress-bar"]')?.getAttribute('aria-valuenow')).toBe('40');
      expect(section.querySelector('button')).toBeNull();
      expect(section.textContent).not.toContain('not shown during a reuse check');
    });

    it.each(['zh-TW', 'en'] as const)('offers an update with its download and the update button (%s)', (locale) => {
      setDesktopLocale(locale);
      const { fixture, features, queue } = setup({ speechReady: true });
      features.requirements.set([
        makeRequirement('speech-recognition', 'ready', null),
        highAccuracy('installable', { installKind: 'update', downloadBytes: 1_200_000_000 }),
      ]);
      queue.optionalHighAccuracyInstall.set({ installing: false, label: offerLabels[locale].install });
      fixture.detectChanges();

      const section = offer(fixture.nativeElement as HTMLElement) as HTMLElement;
      expect(section.querySelector('[data-testid="asr-high-accuracy-update-hint"]')?.textContent?.trim()).toBe(
        offerLabels[locale].updateHint,
      );
      const button = section.querySelector('[data-testid="asr-install-high-accuracy"]') as HTMLButtonElement;
      expect(button.textContent?.trim()).toBe(offerLabels[locale].update);
      expect(button.getAttribute('aria-label')).toBe(offerLabels[locale].update);
    });

    it('is hidden when the store offers nothing (ready, unavailable on cpu, or not listed)', () => {
      const { fixture, features } = setup({ speechReady: true });
      features.requirements.set([
        makeRequirement('speech-recognition', 'ready', null),
        highAccuracy('unavailable', { downloadBytes: null }),
      ]);
      fixture.detectChanges();
      expect(offer(fixture.nativeElement as HTMLElement)).toBeNull();
    });
  });
});
