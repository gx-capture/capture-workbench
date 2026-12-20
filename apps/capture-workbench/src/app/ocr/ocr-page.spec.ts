import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import type { RuntimeInstallation, RuntimeRequirement } from '@gx-capture/capture-workbench-ui';
import { of } from 'rxjs';
import { setDesktopLocale } from '../i18n/desktop-messages';
import { OcrQueueStore } from '../services/ocr-queue.store';
import { DesktopLibraryService } from '../services/desktop-library.service';
import { DesktopRuntimeClientService } from '../services/desktop-runtime-client.service';
import { DesktopCaptureService } from '../services/desktop-capture.service';
import { isFeatureReady, type RecognitionFeature } from '../services/recognition-requirements';
import { LibraryStore } from '../services/library.store';
import { FIRST_RUN_DISMISSED_STORAGE_KEY, RecognitionFeaturesStore } from '../services/recognition-features.store';
import type { DesktopLibrarySummary } from '../contracts';
import { OcrPage } from './ocr-page';

describe('OcrPage queue', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  it('shows a waiting install prompt from downloadBytes and exports only when raw text exists', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      requirement('text-recognition', 'installable', 144_000_000),
    ]);
    const installRequirement = vi.fn();
    const documents = [
      doc({ documentId: 'b'.repeat(32), fileName: 'charge.pdf', status: 'queued' }),
      doc({
        documentId: 'c'.repeat(32),
        fileName: 'done.pdf',
        status: 'awaiting_confirmation',
        hasRaw: true,
      }),
      doc({
        documentId: 'd'.repeat(32),
        fileName: 'empty.pdf',
        status: 'completed',
        hasRaw: false,
      }),
    ];
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: { list: () => of(documents), get: vi.fn() } },
        {
          provide: DesktopRuntimeClientService,
          useValue: {
            started: signal(true),
            ready: signal(true),
            pdfPageNumbers: signal(undefined),
            ocrCompute: signal(null),
          },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installations: signal({}),
            installing: signal(false),
            firstRunDismissed: signal(true),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            installRequirement,
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        {
          provide: LibraryStore,
          useValue: { allDocuments: signal(documents), refreshDocuments: vi.fn() },
        },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });

    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[data-testid="ocr-dropzone"]')?.textContent).toContain('拖曳 PDF 或圖片到這裡');
    expect(page.querySelector('[data-testid="ocr-vertical-japanese"]')).toBeNull();
    expect(page.querySelector('[data-testid="ocr-file-input"]')).toBeNull();
    const waiting = row(page, 'charge.pdf');
    expect(waiting.textContent).toContain('需要文字辨識（約 144 MB）');
    expect(waiting.querySelector('[data-testid="ocr-row-install"]')).not.toBeNull();

    (waiting.querySelector('[data-testid="ocr-row-install"]') as HTMLButtonElement).click();
    expect(installRequirement).toHaveBeenCalledWith('text-recognition');
    // A waiting file really waits for its turn: it can be cancelled.
    const cancel = vi.spyOn(TestBed.inject(OcrQueueStore), 'cancel').mockImplementation(() => undefined);
    (waiting.querySelector('[data-testid="ocr-row-cancel"]') as HTMLButtonElement).click();
    expect(cancel).toHaveBeenCalledExactlyOnceWith('b'.repeat(32));

    const doneExport = row(page, 'done.pdf').querySelector(
      '[data-testid="ocr-row-export-txt"]',
    ) as HTMLButtonElement;
    const emptyExport = row(page, 'empty.pdf').querySelector(
      '[data-testid="ocr-row-export-txt"]',
    ) as HTMLButtonElement;
    expect(doneExport.disabled).toBe(false);
    expect(emptyExport.disabled).toBe(true);
    expect(row(page, 'done.pdf').querySelector('[data-testid="ocr-row-view"]')?.getAttribute('href'))
      .toBe(`/history/${'c'.repeat(32)}`);
  });

  it('shows that a fully cached requirement needs no download and still offers install', async () => {
    const cached = requirement('text-recognition', 'installable', null);
    const unknown: RuntimeRequirement = {
      ...requirement('speech-recognition', 'installable', null),
      installStrategy: 'winget',
    };
    const documents = [doc({ documentId: 'b'.repeat(32), fileName: 'charge.pdf', status: 'queued' })];
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: { list: () => of(documents), get: vi.fn() } },
        {
          provide: DesktopRuntimeClientService,
          useValue: { started: signal(true), ready: signal(true), pdfPageNumbers: signal(undefined), ocrCompute: signal(null) },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements: signal([cached, unknown]),
            installations: signal({}),
            installing: signal(false),
            firstRunDismissed: signal(false),
            firstRunInstallableRequirements: signal([cached, unknown]),
            showFirstRunCard: signal(true),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: () => false,
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        { provide: LibraryStore, useValue: { allDocuments: signal(documents), refreshDocuments: vi.fn() } },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });
    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[data-testid="first-run-size-asr"]')).toBeNull();
    const size = page.querySelector('[data-testid="first-run-size-ocr"]');
    expect(size?.textContent).toContain('已在這台電腦上，不需下載');
    const install = page.querySelector('[data-testid="first-run-install"]') as HTMLButtonElement;
    expect(install.disabled).toBe(false);
    expect(install.textContent).toContain('安裝所選');
    expect(install.textContent).not.toMatch(/GB|NaN/);
    const waiting = row(page, 'charge.pdf');
    expect(waiting.textContent).toContain('需要文字辨識');
    expect(waiting.textContent).not.toMatch(/GB|NaN/);
    const rowInstall = waiting.querySelector('[data-testid="ocr-row-install"]') as HTMLButtonElement;
    expect(rowInstall.textContent?.trim()).toBe('安裝');
  });

  it('keeps the Cancel of a running file from being pressed again while its cancel is applied', async () => {
    const running = doc({ documentId: 'b'.repeat(32), fileName: 'running.pdf', status: 'processing', captureId: 'capture-1' });
    const waiting = doc({ documentId: 'c'.repeat(32), fileName: 'waiting.pdf', status: 'queued', createdAtMs: 2 });
    const requirements = signal<readonly RuntimeRequirement[]>([requirement('text-recognition', 'ready', 144_000_000)]);
    const cancellingIds = signal<ReadonlySet<string>>(new Set());
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: {} },
        { provide: DesktopRuntimeClientService, useValue: { started: signal(true), ready: signal(true) } },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installing: signal(false),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            requestedRequirements: signal(new Set()),
          },
        },
        { provide: LibraryStore, useValue: { allDocuments: signal([waiting, running]), refreshDocuments: vi.fn() } },
        {
          provide: DesktopCaptureService,
          useValue: {
            busyIds: signal<ReadonlySet<string>>(new Set([running.documentId])),
            oneShotOperations: signal(new Map()),
            unstoredOutcomes: signal<ReadonlyMap<string, string | null>>(new Map()),
            cancellingIds,
          },
        },
        OcrQueueStore,
      ],
    });
    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    const page = fixture.nativeElement as HTMLElement;
    const cancelDisabled = () => ['running.pdf', 'waiting.pdf'].map((name) =>
      (row(page, name).querySelector('[data-testid="ocr-row-cancel"]') as HTMLButtonElement).disabled);
    expect(cancelDisabled()).toEqual([false, false]);

    cancellingIds.set(new Set([running.documentId]));
    fixture.detectChanges();

    expect(cancelDisabled()).toEqual([true, false]);
  });

  it('shows why this run could not start or end a row under its status', async () => {
    const passedBy = doc({ documentId: 'b'.repeat(32), fileName: 'passed-by.pdf', status: 'queued' });
    const requirements = signal<readonly RuntimeRequirement[]>([requirement('text-recognition', 'ready', 144_000_000)]);
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: {} },
        { provide: DesktopRuntimeClientService, useValue: { started: signal(true), ready: signal(true) } },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installing: signal(false),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            requestedRequirements: signal(new Set()),
          },
        },
        { provide: LibraryStore, useValue: { allDocuments: signal([passedBy]), refreshDocuments: vi.fn() } },
        {
          provide: DesktopCaptureService,
          useValue: {
            busyIds: signal<ReadonlySet<string>>(new Set()),
            oneShotOperations: signal(new Map()),
            unstoredOutcomes: signal<ReadonlyMap<string, string | null>>(new Map([[passedBy.documentId, 'Capture library list failed.']])),
            cancellingIds: signal<ReadonlySet<string>>(new Set()),
          },
        },
        OcrQueueStore,
      ],
    });
    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    const page = fixture.nativeElement as HTMLElement;

    expect(row(page, 'passed-by.pdf').querySelector('[data-testid="ocr-row-status"]')?.textContent)
      .toContain('需要處理');
    expect(row(page, 'passed-by.pdf').querySelector('[data-testid="ocr-row-reason"]')?.textContent?.trim())
      .toBe('Capture library list failed.');
  });

  it('shows the install percentage on a waiting row and hides the install button', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      requirement('text-recognition', 'installable', 144_000_000),
    ]);
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        {
          provide: DesktopLibraryService,
          useValue: {
            list: () => of([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            get: vi.fn(),
          },
        },
        {
          provide: DesktopRuntimeClientService,
          useValue: { started: signal(true), ready: signal(true), pdfPageNumbers: signal(undefined), ocrCompute: signal(null) },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installing: signal(true),
            firstRunDismissed: signal(true),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal({
              installationId: 'inst-1',
              requirementId: 'text-recognition',
              status: 'running',
              progress: 0.4,
              createdAt: '2026-11-10T00:00:00Z',
              updatedAt: '2026-11-10T00:00:00Z',
            } as RuntimeInstallation),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        {
          provide: LibraryStore,
          useValue: {
            allDocuments: signal([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            refreshDocuments: vi.fn(),
          },
        },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });

    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const waiting = row(fixture.nativeElement as HTMLElement, 'charge.pdf');
    expect(waiting.querySelector('[data-testid="ocr-row-install"]')).toBeNull();
    expect(waiting.querySelector('[data-testid="ocr-row-install-progress"]')?.textContent).toContain('正在安裝 40%');
    const card = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="ocr-install-progress"]');
    expect(card?.querySelector('[data-testid="install-progress-label"]')?.textContent).toContain('正在安裝 40%');
    expect(card?.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow')).toBe('40');
    expect(card?.querySelector('progress')).toBeNull();
  });

  it('keeps the last known progress on the card with a hint while status requests fail', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      requirement('text-recognition', 'installable', 144_000_000),
    ]);
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        {
          provide: DesktopLibraryService,
          useValue: {
            list: () => of([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            get: vi.fn(),
          },
        },
        {
          provide: DesktopRuntimeClientService,
          useValue: { started: signal(true), ready: signal(true), pdfPageNumbers: signal(undefined), ocrCompute: signal(null) },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installing: signal(true),
            firstRunDismissed: signal(true),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal(null),
            isProgressUnavailable: (requirementId: string) => requirementId === 'text-recognition',
            activeInstallation: signal({
              installationId: 'inst-1',
              requirementId: 'text-recognition',
              status: 'running',
              progress: 0.4,
              createdAt: '2026-11-10T00:00:00Z',
              updatedAt: '2026-11-10T00:00:00Z',
            } as RuntimeInstallation),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        {
          provide: LibraryStore,
          useValue: {
            allDocuments: signal([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            refreshDocuments: vi.fn(),
          },
        },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });

    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const card = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="ocr-install-progress"]');
    expect(card?.querySelector('[data-testid="install-progress-label"]')?.textContent).toContain('正在安裝 40%');
    expect(card?.querySelector('[data-testid="install-progress-retrying"]')?.textContent).toContain(
      '暫時無法取得安裝進度，持續重試中。',
    );
    expect(card?.querySelector('[data-testid="ocr-install-cancel"]')).not.toBeNull();
  });

  it('shows the progress card as soon as an installation is requested, before the runtime has answered', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      requirement('text-recognition', 'installable', 144_000_000),
    ]);
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        {
          provide: DesktopLibraryService,
          useValue: {
            list: () => of([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            get: vi.fn(),
          },
        },
        {
          provide: DesktopRuntimeClientService,
          useValue: { started: signal(true), ready: signal(true), pdfPageNumbers: signal(undefined), ocrCompute: signal(null) },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installing: signal(true),
            firstRunDismissed: signal(true),
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            startingRequirementId: signal('text-recognition'),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        {
          provide: LibraryStore,
          useValue: {
            allDocuments: signal([doc({ fileName: 'charge.pdf', status: 'queued' })]),
            refreshDocuments: vi.fn(),
          },
        },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });

    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const card = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="ocr-install-progress"]');
    expect(card?.getAttribute('data-requirement-id')).toBe('text-recognition');
    expect(card?.querySelector('[data-testid="install-progress-label"]')?.textContent).toContain('正在準備安裝…');
    // Nothing to cancel until the runtime has answered with an installation.
    expect(card?.querySelector('[data-testid="ocr-install-cancel"]')).toBeNull();
  });

  it('renders header, drop zone, first-run card, and queue in the approved design', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      requirement('text-recognition', 'installable', 144_000_000),
      requirement('speech-recognition', 'installable', 2_800_000_000),
      requirement('speaker-diarization', 'installable', 300_000_000),
    ]);
    const documents = [
      doc({ fileName: 'charge.pdf', status: 'queued' }),
    ];
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: { list: () => of(documents), get: vi.fn() } },
        {
          provide: DesktopRuntimeClientService,
          useValue: {
            started: signal(true),
            ready: signal(true),
            pdfPageNumbers: signal(undefined),
            ocrCompute: signal(null),
          },
        },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            installations: signal({}),
            installing: signal(false),
            firstRunDismissed: signal(false),
            firstRunInstallableRequirements: signal(requirements()),
            showFirstRunCard: signal(true),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            activeInstallation: signal<RuntimeInstallation | null>(null),
            isFeatureReady: (feature: RecognitionFeature) => isFeatureReady(requirements(), feature),
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        {
          provide: LibraryStore,
          useValue: { allDocuments: signal(documents), refreshDocuments: vi.fn() },
        },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });

    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const page = fixture.nativeElement as HTMLElement;

    // Header
    const header = page.querySelector('header');
    expect(header?.textContent).toContain('文件轉文字');
    expect(header?.textContent).toContain('讀出掃描檔與照片裡的文字。檔案與結果都留在這台電腦。');

    // First-run card
    const firstRunCard = page.querySelector('[data-testid="first-run-card"]');
    expect(firstRunCard).not.toBeNull();
    expect(firstRunCard?.textContent).toContain('要安裝哪些辨識功能？');
    expect(firstRunCard?.textContent).toContain('只安裝你勾選的項目，之後也可以在「設定」裡加裝或移除。');
    expect(firstRunCard?.querySelector('[data-testid="first-run-install"]')).not.toBeNull();
    expect(firstRunCard?.querySelector('[data-testid="first-run-dismiss"]')).not.toBeNull();

    // Drop zone
    const dropzone = page.querySelector('[data-testid="ocr-dropzone"]');
    expect(dropzone?.textContent).toContain('拖曳 PDF 或圖片到這裡');
    expect(dropzone?.textContent).toContain('頁碼');
    const pagesInput = page.querySelector('[data-testid="ocr-pages"]') as HTMLInputElement;
    expect(pagesInput.type).toBe('text');
    expect(pagesInput.inputMode).toBe('text');
    expect(pagesInput.placeholder).toBe('1-5, 8, 10-12');
    expect(pagesInput.getAttribute('aria-invalid')).toBeNull();
    expect(page.querySelector('[data-testid="ocr-pages-error"]')).toBeNull();

    pagesInput.value = '5-1';
    pagesInput.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(pagesInput.getAttribute('aria-invalid')).toBe('true');
    expect(pagesInput.getAttribute('aria-describedby')).toBe('ocr-pages-error');
    const pagesError = page.querySelector('[data-testid="ocr-pages-error"]');
    expect(pagesError?.getAttribute('role')).toBe('alert');
    expect(pagesError?.textContent?.trim()).toBeTruthy();

    // Queue section
    const queueTitle = page.querySelector('#queue-title');
    expect(queueTitle?.textContent).toBe('佇列');
    const queueSection = queueTitle?.closest('section');
    expect(queueSection?.textContent).toContain('1 個檔案');

    // Status chip styling
    const waitingRow = row(page, 'charge.pdf');
    const statusChip = waitingRow.querySelector('[data-testid="ocr-row-status"] span');
    expect(statusChip?.textContent?.trim()).toBe('等待中');
    expect(statusChip?.className).toContain('border-border');
  });

  it('hides the first-run card and shows update wording when text-recognition installKind is update', async () => {
    globalThis.localStorage?.removeItem(FIRST_RUN_DISMISSED_STORAGE_KEY);
    const updateRequirements: readonly RuntimeRequirement[] = [
      { ...requirement('text-recognition', 'installable', 144_000_000), installKind: 'update' },
    ];
    const documents = [doc({ documentId: 'c'.repeat(32), fileName: 'scan.pdf', status: 'queued' })];
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: { selectSources: vi.fn(), importFiles: vi.fn(), listDocuments: vi.fn(() => of([])), startCapture: vi.fn(), readDocument: vi.fn(), exportDocument: vi.fn() } },
        {
          provide: DesktopRuntimeClientService,
          useValue: {
            started: signal(true),
            reload: vi.fn(),
            deleteCapture: vi.fn(),
            getCaptureEvents: vi.fn(),
            readCapture: vi.fn(),
            getRequirements: vi.fn(() => of(updateRequirements)),
            listInstallations: vi.fn(() => of([])),
            getModelOptions: vi.fn(() => of([])),
            listModelInstallations: vi.fn(() => of([])),
          },
        },
        RecognitionFeaturesStore,
        { provide: LibraryStore, useValue: { allDocuments: signal(documents), refreshDocuments: vi.fn() } },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });
    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[data-testid="first-run-card"]')).toBeNull();
    expect(page.querySelector('[data-testid="ocr-dropzone"]')?.textContent).toContain(
      '有新版本，需下載約 144 MB',
    );
    const waitingRow = row(page, 'scan.pdf');
    expect(waitingRow.textContent).toContain('有新版本，需下載約 144 MB');
    const rowBtn = waitingRow.querySelector('[data-testid="ocr-row-install"]');
    expect(rowBtn?.textContent?.trim()).toBe('更新');
    expect(rowBtn?.getAttribute('aria-label')).toBe('更新文字辨識以處理 scan.pdf');

    setDesktopLocale('en');
    fixture.detectChanges();
    expect(rowBtn?.textContent?.trim()).toBe('Update');
    expect(rowBtn?.getAttribute('aria-label')).toBe('Update text recognition for scan.pdf');
  });

  it('shows checking the engine without install or cancel buttons when text-recognition installKind is reuse', async () => {
    const requirements = signal<readonly RuntimeRequirement[]>([
      { ...requirement('text-recognition', 'installable', null), installKind: 'reuse' },
    ]);
    const reuseInstall: RuntimeInstallation = {
      installationId: 'inst-reuse-ocr',
      requirementId: 'text-recognition',
      status: 'running',
      installKind: 'reuse',
      progress: 0.4,
      createdAt: '2026-12-20T00:00:00Z',
      updatedAt: '2026-12-20T00:00:00Z',
    };
    const documents = [doc({ documentId: 'd'.repeat(32), fileName: 'waiting.pdf', status: 'queued' })];
    TestBed.configureTestingModule({
      imports: [OcrPage],
      providers: [
        provideRouter([]),
        { provide: DesktopLibraryService, useValue: { selectSources: vi.fn(), importFiles: vi.fn(), listDocuments: vi.fn(() => of([])), startCapture: vi.fn(), readDocument: vi.fn(), exportDocument: vi.fn() } },
        { provide: DesktopRuntimeClientService, useValue: { started: signal(true), reload: vi.fn(), deleteCapture: vi.fn(), getCaptureEvents: vi.fn(), readCapture: vi.fn() } },
        {
          provide: RecognitionFeaturesStore,
          useValue: {
            requirements,
            firstRunInstallableRequirements: signal([]),
            showFirstRunCard: signal(false),
            installing: signal(false),
            activeInstallation: signal(reuseInstall),
            startingRequirementId: signal(null),
            isProgressUnavailable: () => false,
            installationFor: (id: string) => (id === 'text-recognition' ? reuseInstall : null),
            isFeatureReady: () => false,
            installRequirement: vi.fn(),
            installFirstRunSelection: vi.fn(),
            cancelInstallation: vi.fn(),
            dismissFirstRun: vi.fn(),
            requestedRequirements: signal(new Set()),
          },
        },
        { provide: LibraryStore, useValue: { allDocuments: signal(documents), refreshDocuments: vi.fn() } },
        DesktopCaptureService,
        OcrQueueStore,
      ],
    });
    const fixture = TestBed.createComponent(OcrPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const page = fixture.nativeElement as HTMLElement;
    expect(page.querySelector('[data-testid="first-run-card"]')).toBeNull();
    expect(page.querySelector('[data-testid="ocr-install-progress"]')?.textContent).toContain('正在確認引擎');
    expect(page.querySelector('[data-testid="ocr-install-cancel"]')).toBeNull();
    const waitingRow = row(page, 'waiting.pdf');
    expect(waitingRow.querySelector('[data-testid="ocr-row-install"]')).toBeNull();
    expect(waitingRow.querySelector('[data-testid="ocr-row-install-progress"]')?.textContent?.trim()).toBe('正在確認引擎');
  });
});

function row(page: HTMLElement, fileName: string): HTMLElement {
  const found = [...page.querySelectorAll('[data-testid="ocr-queue-row"]')]
    .find((item) => item.textContent?.includes(fileName));
  if (!(found instanceof HTMLElement)) throw new Error(`Missing row ${fileName}`);
  return found;
}

function requirement(
  requirementId: RuntimeRequirement['requirementId'],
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

function doc(partial: Partial<DesktopLibrarySummary>): DesktopLibrarySummary {
  return {
    documentId: 'b'.repeat(32),
    fileName: 'charge.pdf',
    mediaType: 'application/pdf',
    byteLength: 8,
    createdAtMs: 1,
    updatedAtMs: 1,
    status: 'queued',
    ...partial,
  };
}
