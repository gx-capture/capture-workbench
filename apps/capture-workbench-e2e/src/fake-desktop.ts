export interface FakeDesktopOptions {
  readonly cudaAvailable?: boolean;
  /** Types these expected terms on the speech page: the app keeps them only for its run. */
  readonly typedExpectedTerms?: readonly string[];
  /** Adds a recording that failed because the GPU it required could not be used. */
  readonly gpuFailedRecording?: boolean;
  /** Adds a completed recording whose bytes the web view cannot play. */
  readonly unplayableRecording?: boolean;
  readonly editedResults?: boolean;
  readonly completeInstallOnPoll?: number;
  readonly holdRunningUntilCancel?: boolean;
  /**
   * Fail the status request of each runtime or model installation
   * (`runtime_get_installation`, `runtime_get_structuring_model_installation`)
   * this many times in a row before answering.
   */
  readonly failInstallStatusChecks?: number;
  /**
   * Answer the first status request of each runtime or model installation
   * with HTTP 404, as a restarted runtime would. A runtime installation stays
   * in the installation list (its next status request answers again); a model
   * installation is gone, so every later read of it answers 404 too.
   */
  readonly answerInstallStatusNotFoundOnce?: boolean;
  /** Once a status request was answered 404, answer each installation listing this much later. */
  readonly slowListingAfterNotFoundMs?: number;
  readonly initialRunningInstallations?: readonly Record<string, unknown>[];
  /**
   * Script OCR captures: each create gets its own capture id and reaches its
   * checkpoint after a few status reads; a delete forgets the capture.
   */
  readonly ocrJourney?: boolean;
  /**
   * Script recording captures: the simulated runtime publishes partial
   * revisions, then structures and completes, on its own timeline
   * (`installTimeline`: `startResponseMs` before the first partial, then
   * `preparingMs` per step). `runtime_get_capture_events` returns the events
   * after `lastEventId`, or an empty batch after a short wait when none
   * arrived. A test can hold revisions with `__captureRecordingHold`, read
   * every answered events read in `__captureRecordingEventReads`, and hold
   * the partial read that follows an empty events reply
   * (`__captureRecordingHoldPartialAfterEmptyEvents`).
   */
  readonly recordingJourney?: boolean;
  /** Recognition succeeds with no text, and completes without structuring. */
  readonly emptyCapture?: boolean;
  /** Keep the fake library in sessionStorage so a reload still lists it. */
  readonly persistLibrary?: boolean;
  /**
   * Start the library with documents another app run left behind: one
   * stored processing with its runtime link (interrupted, Start again), one
   * an earlier version stored waiting with its raw text (interrupted, View
   * only), and an earlier version's failed cleanup after a failure.
   */
  readonly earlierRunRows?: boolean;
  /** Simulated installation phases with visible elapsed-time progress. */
  readonly installTimeline?: {
    readonly startResponseMs?: number;
    readonly preparingMs: number;
    readonly downloadMs: number;
    readonly installingMs: number;
  };
}

export interface FakeDesktopConfig {
  readonly runtimeRequirements: readonly Record<string, unknown>[];
  readonly runtimeVersion: string;
  readonly installOptions: FakeDesktopOptions;
  readonly pdfFixtureBase64: string;
}

/**
 * Installs a simulated Tauri desktop bridge onto `globalThis`.
 *
 * This function MUST remain completely self-contained: it is serialised with
 * `Function.prototype.toString()` (by Playwright and by `preview-server.ts`)
 * and evaluated alone inside the browser page. Do not reference any import,
 * module-level helper/constant, or Node API inside its body.
 */
export function installFakeDesktop(config: FakeDesktopConfig): void {
  const { runtimeRequirements, runtimeVersion, installOptions, pdfFixtureBase64 } = config;
  interface TauriTestGlobal {
    isTauri: boolean;
    __captureInvokedCommands: string[];
    __captureStartedRequirementIds: string[];
    __captureCreatedPdfPageNumbers: (readonly number[] | null)[];
    __TAURI_INTERNALS__: {
      invoke: (command: string, args?: unknown) => Promise<unknown>;
      metadata: {
        currentWindow: { label: string };
        currentWebview: { label: string };
      };
      transformCallback: (...args: unknown[]) => number;
    };
    /** The capture id of every `runtime_delete_capture`, in order. */
    __captureDeletedCaptureIds: string[];
    __captureDropSources?: (fileName: string) => void;
    __captureNativeSourcesReady?: boolean;
    /**
     * Every answered `runtime_get_capture_events` read, in order: the cursor
     * it was asked with (0: from the start) and the events it returned as
     * `[sequence, eventType, partialRevision]`. Recording journey only.
     */
    __captureRecordingEventReads?: {
      readonly captureId: string;
      readonly lastEventId: number;
      readonly events: readonly (readonly [number, string, number | null])[];
    }[];
    /**
     * Holds partial revisions from `fromRevision` on until called again
     * (null: publish on the simulated timeline). Recording journey only.
     */
    __captureRecordingHold?: (fromRevision: number | null) => void;
    /**
     * From now on, the first events read answered with an empty batch is
     * noted and the next `runtime_get_partial` of its capture is not answered
     * until `__captureRecordingReleasePartial`. Recording journey only.
     */
    __captureRecordingHoldPartialAfterEmptyEvents?: () => void;
    /**
     * Set while that partial read waits: the index in
     * `__captureRecordingEventReads` of the empty reply it followed.
     */
    __captureRecordingHeldPartial?: { readonly emptyEventRead: number } | null;
    /** Answers the held partial read with the capture's partial as it is then. */
    __captureRecordingReleasePartial?: () => void;
  }
  const target = globalThis as unknown as TauriTestGlobal;
  let nextCallbackId = 1;
  let nextInstallSeq = 1;
  const callbacks = new Map<number, (eventData: unknown) => void>();
  let sourceChannel: { onmessage?: (batch: unknown) => void } | undefined;
  let sequence = 0;
  const selected = new Map<string, { selectionToken: string; fileName: string; byteLength: number; mediaType: string }>();
  const batchFor = (fileName: string) => {
    const selectionToken = (++sequence).toString(16).padStart(32, '0');
    const item = { selectionToken, fileName, byteLength: 12,
      mediaType: fileName.endsWith('.png') ? 'image/png'
        : fileName.endsWith('.jpg') || fileName.endsWith('.jpeg') ? 'image/jpeg'
        : installOptions.recordingJourney && fileName.endsWith('.mp3') ? 'audio/mpeg'
        : 'application/pdf' };
    selected.set(selectionToken, item);
    return { selections: [item], rejected: [] };
  };
  const sendBatch = (batch: unknown) => {
    sourceChannel?.onmessage?.(batch);
  };
  const mutableRequirements = runtimeRequirements.map((item) => ({ ...item }));
  const installations = new Map<string, Record<string, unknown>>();
  const pollCounts = new Map<string, number>();
  const statusFailures = new Map<string, number>();
  const statusNotFoundAnswered = new Set<string>();
  // A failed host command rejects with its message as a plain string, the
  // form the page gets from Tauri and from the dev-host bridge.
  const commandFailed = (message: string): Promise<never> => Promise.reject(message);
  /** The simulated failure message for this status request, if any. */
  const statusRequestFailure = (installationId: string): string | null => {
    if (installOptions.answerInstallStatusNotFoundOnce && !statusNotFoundAnswered.has(installationId)) {
      statusNotFoundAnswered.add(installationId);
      return 'Capture Runtime request was rejected with HTTP 404.';
    }
    const failedSoFar = statusFailures.get(installationId) ?? 0;
    if (failedSoFar >= (installOptions.failInstallStatusChecks ?? 0)) return null;
    statusFailures.set(installationId, failedSoFar + 1);
    return 'Capture Runtime response could not be read.';
  };
  const modelInstallations = new Map<string, Record<string, unknown>>();
  let nextModelInstallSeq = 1;
  /** The model option a completed model installation made active. */
  let activeModelOptionId = 'qwen3.5-0.8b-v1';
  const installedBytes: Record<string, number> = {
    'text-recognition': 296_000_000,
    'speech-recognition': 6_400_000_000,
    'speech-recognition-high-accuracy': 4_090_000_000,
    'speaker-diarization': 714_000_000,
  };
  function installByteTotal(
    installation: Record<string, unknown> | undefined,
    requirement: Record<string, unknown> | undefined,
  ): number | null {
    const value = installation?.['downloadBytes'] === undefined
      ? requirement?.['downloadBytes']
      : installation['downloadBytes'];
    if (value === undefined) return 6_400_000_000;
    return typeof value === 'number' && value > 0 ? value : null;
  }
  const installStartedAtMs = new Map<string, number>();
  const installDownloadBytes = new Map<string, number | null>();
  const syncTimelineInstallation = (record: Record<string, unknown>): void => {
    const timeline = installOptions.installTimeline;
    if (!timeline || record['status'] !== 'running') return;
    const id = String(record['installationId'] ?? '');
    const startedAt = installStartedAtMs.get(id) ?? Date.now();
    const elapsed = Math.max(0, Date.now() - startedAt);
    const totalBytes = installDownloadBytes.get(id) ?? null;
    const doneAt = timeline.preparingMs + timeline.downloadMs + timeline.installingMs;
    if (elapsed < timeline.preparingMs) {
      record['status'] = 'running';
      record['progress'] = 0.05;
      record['downloadedBytes'] = null;
      record['downloadBytes'] = null;
      return;
    }
    if (totalBytes == null && elapsed < doneAt) {
      const span = doneAt - timeline.preparingMs;
      record['progress'] = 0.05 + 0.94 * ((elapsed - timeline.preparingMs) / span);
      record['downloadBytes'] = null;
      record['downloadedBytes'] = null;
      return;
    }
    if (totalBytes != null && elapsed < timeline.preparingMs + timeline.downloadMs) {
      const downloadElapsed = elapsed - timeline.preparingMs;
      const share = timeline.downloadMs > 0
        ? Math.min(1, Math.max(0, downloadElapsed / timeline.downloadMs))
        : 1;
      const downloadedBytes = totalBytes > 0
        ? Math.min(totalBytes - 1, Math.floor(totalBytes * share))
        : 0;
      record['status'] = 'running';
      record['downloadBytes'] = totalBytes;
      record['downloadedBytes'] = downloadedBytes;
      record['progress'] = totalBytes > 0 ? (downloadedBytes / totalBytes) * 0.9 : 0;
      return;
    }
    if (elapsed < doneAt) {
      record['status'] = 'running';
      record['downloadBytes'] = totalBytes;
      record['downloadedBytes'] = totalBytes;
      record['progress'] = 0.95;
      return;
    }
    record['status'] = 'completed';
    record['downloadBytes'] = totalBytes;
    record['downloadedBytes'] = totalBytes;
    record['progress'] = 1;
    const req = mutableRequirements.find(
      (item) => item['requirementId'] === record['requirementId'],
    );
    if (req) {
      req['status'] = 'ready';
      req['installKind'] = null;
      if (req['downloadBytes'] === null && req['installStrategy'] === 'runtime-catalog') {
        req['downloadBytes'] = installedBytes[String(req['requirementId'])] ?? 1_000_000;
      }
    }
  };
  let cancelledOnce = false;
  let preferGpu = true;
  const historyId = 'a'.repeat(32);
  const libraryKey = 'capture-workbench.e2e-ocr-library';
  interface StoredDoc {
    documentId: string;
    fileName: string;
    mediaType: string;
    byteLength: number;
    createdAtMs: number;
    updatedAtMs: number;
    status: string;
    stage?: string;
    captureId?: string;
    errorCode?: string;
    errorMessage?: string;
    recoveryCode?: string;
    recoveryMessage?: string;
    captureOptions?: Record<string, unknown>;
    hasRaw?: boolean;
    pageCount?: number;
    durationMs?: number;
  }
  const historyDocument = (): StoredDoc => ({
    documentId: historyId,
    fileName: 'history.pdf',
    mediaType: 'application/pdf',
    byteLength: 2048,
    createdAtMs: 1,
    updatedAtMs: 1,
    status: 'completed',
    stage: 'completed',
    pageCount: 3,
  });
  let documents: StoredDoc[] = [historyDocument()];
  if (installOptions.gpuFailedRecording) {
    documents.push({
      documentId: 'f'.repeat(32),
      fileName: '星潮會議.mp3',
      mediaType: 'audio/mpeg',
      byteLength: 1200,
      createdAtMs: 2,
      updatedAtMs: 3,
      status: 'failed',
      stage: 'failed',
      captureOptions: { spokenLanguage: 'zh', requireSpeechRecognitionGpu: true },
      errorCode: 'speech_recognition_gpu_unavailable',
      errorMessage: 'Speech recognition requires an available GPU.',
    });
  }
  const { typedExpectedTerms } = installOptions;
  if (typedExpectedTerms) {
    const observer = new MutationObserver(() => {
      const box = document.querySelector<HTMLTextAreaElement>('#asr-terms');
      if (!box) return;
      observer.disconnect();
      box.value = typedExpectedTerms.join('\n');
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    observer.observe(document, { childList: true, subtree: true });
  }
  const rawByDocument = new Map<string, unknown>();
  // The structured document stored beside the raw result, as the host keeps both.
  const resultByDocument = new Map<string, unknown>();
  const editsByDocument = new Map<string, Record<string, unknown>>();
  // OCR evidence, write-once once completed, as the host keeps it.
  const evidenceByDocument = new Map<string, Record<string, unknown>>();
  if (installOptions.earlierRunRows) {
    const earlier = (documentId: string, fileName: string, fields: Partial<StoredDoc>): StoredDoc => ({
      documentId, fileName, mediaType: 'application/pdf', byteLength: 12, createdAtMs: 2, updatedAtMs: 2,
      status: 'processing', ...fields,
    });
    documents.push(
      earlier('e'.repeat(32), 'left-running.pdf', { stage: 'extracting', captureId: 'capture-earlier-run' }),
      earlier('f'.repeat(32), 'kept-result.pdf', { status: 'queued', stage: 'uploading' }),
      earlier('c'.repeat(32), 'cleanup-failed.pdf', {
        status: 'recovery_required', stage: 'failed', captureId: 'capture-earlier-cleanup',
        errorCode: 'capture_failed', errorMessage: 'The capture failed.',
        recoveryCode: 'runtime_cleanup_failed', recoveryMessage: 'The runtime capture could not be deleted.',
      }),
    );
    rawByDocument.set('f'.repeat(32), {
      sourceText: '先前版本保留的文字',
      segments: [{ segmentId: 'page-1', order: 0, locator: { kind: 'page', page: 1 }, text: '先前版本保留的文字' }],
    });
  }
  if (installOptions.editedResults) {
    rawByDocument.set(historyId, {
      sourceText: 'recognized page',
      segments: [
        { segmentId: 'page-3', order: 0, locator: { kind: 'page', page: 3 }, text: 'recognized page' },
      ],
      extractionEngine: {
        engine: 'text-recognition',
        model: 'pp-ocrv6-medium',
        digest: `sha256:${'d'.repeat(64)}`,
        device: 'directml',
      },
    });
    editsByDocument.set(historyId, { schemaVersion: 1, updatedAtMs: 1,
      ocrPages: { '3': 'Edited page three' }, transcriptLines: {}, speakerNames: { sp1: 'Named speaker' } });
    const recordingId = 'b'.repeat(32);
    documents.push({ ...historyDocument(), documentId: recordingId, fileName: 'meeting.mp3', mediaType: 'audio/mpeg', pageCount: undefined, durationMs: 65_000 });
    rawByDocument.set(recordingId, { sourceText: 'recognized line', speakers: [{ speakerId: 'sp1', displayName: 'Recognized speaker' }], segments: [
      { segmentId: 'line-1', order: 0, locator: { kind: 'time', startMs: 0, endMs: 1000 }, speaker: 'sp1', text: 'recognized line' },
    ] });
    editsByDocument.set(recordingId, { schemaVersion: 1, updatedAtMs: 1,
      ocrPages: {}, transcriptLines: { 'line-1': 'Edited transcript line' }, speakerNames: { sp1: 'Named speaker' } });
  }
  if (installOptions.unplayableRecording) {
    const unplayableId = 'c'.repeat(32);
    documents.push({
      ...historyDocument(),
      documentId: unplayableId,
      fileName: 'dictation.wma',
      mediaType: 'video/x-ms-asf',
      pageCount: undefined,
      durationMs: 42_000,
    });
    rawByDocument.set(unplayableId, {
      sourceText: '無法播放的錄音仍有逐字稿。',
      speakers: [
        { speakerId: 'sp1', displayName: '王律師', sample: { startMs: 0, endMs: 1200 } },
      ],
      segments: [
        {
          segmentId: 'line-1',
          order: 0,
          locator: { kind: 'time', startMs: 0, endMs: 1200 },
          speaker: 'sp1',
          text: '無法播放的錄音仍有逐字稿。',
        },
      ],
    });
  }
  /** A WAV file of 8-bit mono samples at 8 kHz. */
  const silentWav = (samples: number): ArrayBuffer => {
    const bytes = new Uint8Array(44 + samples).fill(128, 44);
    const view = new DataView(bytes.buffer);
    const tag = (offset: number, text: string): void => {
      for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i));
    };
    tag(0, 'RIFF');
    view.setUint32(4, 36 + samples, true);
    tag(8, 'WAVEfmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 8_000, true);
    view.setUint32(28, 8_000, true);
    view.setUint16(32, 1, true);
    view.setUint16(34, 8, true);
    tag(36, 'data');
    view.setUint32(40, samples, true);
    return bytes.buffer;
  };
  const rememberLibrary = (): void => {
    if (!installOptions.persistLibrary) return;
    sessionStorage.setItem(libraryKey, JSON.stringify({
      documents,
      raw: [...rawByDocument.entries()],
      results: [...resultByDocument.entries()],
      edits: [...editsByDocument.entries()],
      evidence: [...evidenceByDocument.entries()],
    }));
  };
  if (installOptions.persistLibrary) {
    try {
      const stored = sessionStorage.getItem(libraryKey);
      if (stored) {
        const parsed = JSON.parse(stored) as {
          documents?: StoredDoc[];
          raw?: readonly (readonly [string, unknown])[];
          results?: readonly (readonly [string, unknown])[];
          edits?: readonly (readonly [string, Record<string, unknown>])[];
          evidence?: readonly (readonly [string, Record<string, unknown>])[];
        };
        if (Array.isArray(parsed.documents) && parsed.documents.length > 0) {
          documents = parsed.documents;
        }
        for (const entry of parsed.raw ?? []) {
          if (Array.isArray(entry) && typeof entry[0] === 'string') {
            rawByDocument.set(entry[0], entry[1]);
          }
        }
        for (const entry of parsed.results ?? []) {
          if (Array.isArray(entry) && typeof entry[0] === 'string') {
            resultByDocument.set(entry[0], entry[1]);
          }
        }
        for (const [id, edits] of parsed.edits ?? []) editsByDocument.set(id, edits);
        for (const [id, evidence] of parsed.evidence ?? []) evidenceByDocument.set(id, evidence);
      }
    } catch {
      documents = [historyDocument()];
      rawByDocument.clear();
      resultByDocument.clear();
      editsByDocument.clear();
      evidenceByDocument.clear();
    }
    if (!documents.some((item) => item.documentId === historyId)) {
      documents = [historyDocument(), ...documents];
    }
  }
  const listedSummary = (document: StoredDoc): StoredDoc => {
    const hasRaw = rawByDocument.has(document.documentId) || document.hasRaw === true;
    const raw = rawByDocument.get(document.documentId) as {
      ocrPageScope?: { sourcePageCount?: number; processedPageNumbers?: readonly number[] };
      segments?: readonly { text: string; locator: { kind: string; page?: number; endMs?: number } }[];
    } | undefined;
    const summary = hasRaw ? { ...document, hasRaw: true } : { ...document };
    if (/^(audio|video)\//u.test(document.mediaType)) {
      const durationMs = Math.max(0, ...(raw?.segments ?? [])
        .filter((segment) => segment.locator.kind === 'time')
        .map((segment) => segment.locator.endMs ?? 0));
      delete summary.pageCount;
      if (durationMs > 0) summary.durationMs = durationMs;
    } else if (raw) {
      const pages = new Set([
        ...(raw.segments ?? []).filter((segment) =>
          segment.locator.kind === 'page' && segment.text.trim() !== '',
        ).map((segment) => segment.locator.page),
        ...(raw.ocrPageScope?.processedPageNumbers ?? []),
      ]);
      const chosen = document.captureOptions?.['pdfPageCount'];
      summary.pageCount = raw.ocrPageScope?.sourcePageCount
        ?? (pages.size > 0 ? pages.size :
          document.mediaType === 'application/pdf' ? (typeof chosen === 'number' ? chosen : undefined) : 1);
    }
    return summary;
  };
  // OCR captures this simulated runtime knows, by id. Every create gets a new
  // id, as at the runtime; a delete forgets the capture, and an id this
  // runtime does not know is not found.
  interface OcrCapture {
    polls: number;
    readonly pages: readonly number[] | null;
  }
  const ocrCaptures = new Map<string, OcrCapture>();
  const ocrCaptureIdPrefix = 'capture-ocr-';
  const sourceSha = 'a'.repeat(64);
  const ocrJob = (ocrCaptureId: string, status: string): Record<string, unknown> => ({
    protocolVersion: '2',
    ingestionId: `ingestion-${ocrCaptureId}`,
    captureId: ocrCaptureId,
    partialRevision: 0,
    lastEventSequence: 0,
    createdAt: '2026-07-20T00:00:00Z',
    updatedAt: '2026-07-20T00:00:00Z',
    status,
    progress: status === 'extracting' ? 0.75 : 1,
    pagesDone: 9,
    pagesTotal: 12,
    source: {
      sha256: sourceSha,
      fileName: 'charge.pdf',
      mediaType: 'application/pdf',
      bytes: 12,
    },
  });
  const ocrProvenance = {
    status: 'resolved',
    engine: 'text-recognition',
    model: 'pp-ocrv6-medium',
    modelDigest: `sha256:${'d'.repeat(64)}`,
    device: 'RTX4060',
    profileId: 'profile-1',
    profileSpecSha256: 'e'.repeat(64),
  };
  const ocrProjection = (ocrCaptureId: string, capture: OcrCapture): Record<string, unknown> => {
    const pageNumbers = capture.pages ?? [1];
    return {
      apiVersion: '2.0',
      schemaVersion: '3',
      captureId: ocrCaptureId,
      status: 'completed',
      source: {
        sha256: sourceSha,
        fileName: 'charge.pdf',
        mediaType: 'application/pdf',
        bytes: 12,
      },
      pages: pageNumbers.map((page) => ({
        page,
        status: 'recognized',
        raster: { width: 1200, height: 800, scale: 1, coordinateSystem: 'pixel' },
        text: `OCR text ${page}`,
        boxes: [{
          polygon: [
            { x: 100, y: 120 },
            { x: 220, y: 120 },
            { x: 220, y: 160 },
            { x: 100, y: 160 },
          ],
          text: `OCR text ${page}`,
          confidence: 0.875,
        }],
        confidence: 0.875,
        provenance: ocrProvenance,
        ...(installOptions.emptyCapture ? { status: 'empty', text: '', boxes: [], confidence: null } : {}),
      })),
      processedPageCount: pageNumbers.length,
      runtimeVersion,
      contractSetSha256: 'a'.repeat(64),
      provenance: ocrProvenance,
      createdAt: '2026-07-20T00:00:00Z',
    };
  };
  const ocrRaw = (capture: OcrCapture): Record<string, unknown> => {
    const pageNumbers = installOptions.emptyCapture ? [] : capture.pages ?? [1, 2];
    const pageText = (page: number) => page === 1 ? '第一頁' : page === 2 ? '第二頁' : `第 ${page} 頁`;
    return {
      schemaVersion: '2',
      diagnosticOnly: true,
      source: {
        sha256: sourceSha,
        fileName: 'charge.pdf',
        mediaType: 'application/pdf',
        bytes: 12,
      },
      segments: pageNumbers.map((page, index) => ({
        segmentId: `seg-${page}`,
        order: index,
        locator: { kind: 'page', page },
        text: pageText(page),
      })),
      sourceText: pageNumbers.map(pageText).join('\n'),
      extractionEngine: {
        engine: 'text-recognition',
        model: 'pp-ocrv6-medium',
        digest: `sha256:${'d'.repeat(64)}`,
        device: 'directml',
      },
      createdAt: '2026-07-20T00:00:00Z',
    };
  };
  // preview.spec.ts asserts these sentences, one partial revision each.
  const recordingLines = installOptions.emptyCapture ? [] : [
    '這是第一句虛構逐字稿。',
    '這是第二句虛構逐字稿。',
    '這是第三句虛構逐字稿。',
  ];
  const recordingLineMs = 1200;
  const recordingDurationMs = recordingLines.length * recordingLineMs;
  const recordingStepMs = Math.max(1, installOptions.installTimeline?.preparingMs ?? 400);
  const recordingStartMs = Math.max(0, installOptions.installTimeline?.startResponseMs ?? 0);
  // How long an events read waits for something new before it answers with an empty batch.
  const recordingEmptyWaitMs = Math.max(20, Math.min(250, Math.round(recordingStepMs / 4)));
  const recordingEngine = {
    engine: 'speech-recognition',
    model: 'fixture-speech',
    digest: `sha256:${'e'.repeat(64)}`,
    device: installOptions.cudaAvailable ? 'cuda' : 'cpu',
  };
  // The simulated runtime's own timeline after a recording capture starts:
  // one partial revision per line, then runtime structuring and completion.
  // Each step is due `afterMs` after the previous one, whoever reads.
  const recordingSteps: readonly { readonly step: string; readonly afterMs: number }[] = [
    ...recordingLines.map((_, index) => ({
      step: 'revision',
      afterMs: index === 0 ? recordingStartMs : recordingStepMs,
    })),
    ...(installOptions.emptyCapture ? [] : [
      { step: 'awaiting_structuring', afterMs: recordingStepMs },
      { step: 'structuring', afterMs: Math.round(recordingStepMs / 2) },
    ]),
    { step: 'completed', afterMs: Math.round(recordingStepMs / 2) },
  ];
  interface RecordingCapture {
    readonly engine: typeof recordingEngine & { readonly expectedTermCount?: number };
    readonly captureId: string;
    readonly ingestionId: string;
    readonly source: Record<string, unknown>;
    readonly createdAtMs: number;
    status: string;
    progress: number;
    revision: number;
    nextStep: number;
    lastStepAtMs: number;
    updatedAtMs: number;
    completedAtMs: number | null;
    error?: { code: string; message: string; stage: 'extraction'; retryable: false };
    readonly events: Record<string, unknown>[];
  }
  // These commands answer for recording capture ids. An id names one capture
  // for good: like the runtime's, it is random, so a page reload (which keeps
  // the library and restarts this runtime) never hands an old id to a new capture.
  const recordingCaptureIdPrefix = 'capture-recording-';
  const recordingCommands: readonly string[] = [
    'runtime_get_capture_events',
    'runtime_get_partial',
    'runtime_get_result',
    'runtime_get_capture',
    'runtime_delete_capture',
  ];
  const recordingCaptures = new Map<string, RecordingCapture>();
  // A test can hold partial revisions from this number on (null: none held).
  let recordingHeldRevision: number | null = null;
  let recordingHoldChangedAtMs = 0;
  const recordingEventReads: NonNullable<TauriTestGlobal['__captureRecordingEventReads']> = [];
  // A test can hold the partial read after an empty events reply:
  // 'armed' until that reply, then the capture whose next partial read waits.
  let recordingPartialHold: 'armed' | { readonly captureId: string; readonly emptyEventRead: number } | null = null;
  let answerHeldRecordingPartial: (() => void) | null = null;
  const captureNotFound = (): Promise<never> => commandFailed(
    'Capture Runtime request was rejected with HTTP 404.',
  );
  const recordingSegment = (index: number): Record<string, unknown> => ({
    segmentId: `segment-${String(index + 1)}`,
    order: index,
    locator: { kind: 'time', startMs: index * recordingLineMs, endMs: (index + 1) * recordingLineMs },
    text: recordingLines[index],
  });
  const recordingSegments = (count: number): Record<string, unknown>[] => (
    recordingLines.slice(0, count).map((_, index) => recordingSegment(index))
  );
  const recordingSourceText = (count: number): string => recordingLines.slice(0, count).join('\n');
  // Like the runtime's event log: sequences start at 1 with `accepted`, and an
  // event carries the operation's progress when it does not state its own.
  const appendRecordingEvent = (
    capture: RecordingCapture,
    eventType: string,
    stage: string,
    atMs: number,
    fields: Record<string, unknown> = {},
  ): void => {
    const sequence = capture.events.length + 1;
    capture.events.push({
      protocolVersion: '2',
      eventId: `${capture.captureId}/${String(sequence)}`,
      sequence,
      captureId: capture.captureId,
      kind: 'recording',
      eventType,
      stage,
      progress: capture.progress,
      segments: [],
      createdAt: new Date(atMs).toISOString(),
      ...fields,
    });
  };
  // Progress values follow the runtime's status transitions.
  const applyRecordingStep = (capture: RecordingCapture, step: string, atMs: number): void => {
    if (step === 'revision') {
      capture.revision += 1;
      appendRecordingEvent(capture, 'segment', 'extracting', atMs, {
        partialRevision: capture.revision,
        coveredUntilMs: capture.revision * recordingLineMs,
        segments: [recordingSegment(capture.revision - 1)],
        durationMs: recordingDurationMs,
      });
    } else if (step === 'awaiting_structuring') {
      capture.status = 'awaiting_structuring';
      capture.progress = 0.9;
      appendRecordingEvent(capture, 'checkpoint', 'awaiting_structuring', atMs, {
        partialRevision: capture.revision,
      });
    } else if (step === 'structuring') {
      capture.status = 'structuring';
      capture.progress = 0.95;
    } else {
      capture.status = 'completed';
      capture.progress = 1;
      capture.completedAtMs = atMs;
      appendRecordingEvent(capture, 'completed', 'completed', atMs);
    }
  };
  // Applies every step due by `nowMs`; the result depends only on the time
  // and the hold, never on how often or by which command the capture is read.
  const advanceRecording = (capture: RecordingCapture, nowMs: number): void => {
    while (capture.completedAtMs === null && capture.status !== 'cancelled') {
      const next = recordingSteps[capture.nextStep];
      if (!next) return;
      if (
        next.step === 'revision'
        && recordingHeldRevision !== null
        && capture.revision + 1 >= recordingHeldRevision
      ) {
        return;
      }
      const dueMs = Math.max(capture.lastStepAtMs + next.afterMs, recordingHoldChangedAtMs);
      if (dueMs > nowMs) return;
      applyRecordingStep(capture, next.step, dueMs);
      capture.nextStep += 1;
      capture.lastStepAtMs = dueMs;
      capture.updatedAtMs = dueMs;
    }
  };
  const readRecording = (id: string): RecordingCapture | undefined => {
    const capture = recordingCaptures.get(id);
    if (capture) advanceRecording(capture, Date.now());
    return capture;
  };
  const recordingOperation = (capture: RecordingCapture): Record<string, unknown> => ({
    protocolVersion: '2',
    captureId: capture.captureId,
    ingestionId: capture.ingestionId,
    kind: 'recording',
    status: capture.status,
    ...(capture.error ? { error: capture.error } : {}),
    progress: capture.progress,
    partialRevision: capture.revision,
    lastEventSequence: capture.events.length,
    source: capture.source,
    createdAt: new Date(capture.createdAtMs).toISOString(),
    updatedAt: new Date(capture.updatedAtMs).toISOString(),
    durationMs: recordingDurationMs,
    coveredUntilMs: capture.revision * recordingLineMs,
    ...(capture.completedAtMs === null
      ? {}
      : { completedAt: new Date(capture.completedAtMs).toISOString() }),
  });
  const recordingPartial = (capture: RecordingCapture): Record<string, unknown> => ({
    protocolVersion: '2',
    captureId: capture.captureId,
    source: capture.source,
    revision: capture.revision,
    coveredUntilMs: capture.revision * recordingLineMs,
    segments: recordingSegments(capture.revision),
    sourceText: recordingSourceText(capture.revision),
    extractionEngine: capture.engine,
    updatedAt: new Date(capture.updatedAtMs).toISOString(),
  });
  const startRecording = (
    current: StoredDoc,
    requireGpu: boolean,
    terms: unknown,
  ): Record<string, unknown> => {
    const nowMs = Date.now();
    const capture: RecordingCapture = {
      engine: Array.isArray(terms) && terms.length > 0
        ? { ...recordingEngine, expectedTermCount: terms.length }
        : recordingEngine,
      captureId: `${recordingCaptureIdPrefix}${crypto.randomUUID()}`,
      ingestionId: `ingestion-recording-${crypto.randomUUID()}`,
      source: {
        sha256: 'c'.repeat(64),
        fileName: current.fileName,
        mediaType: current.mediaType,
        bytes: current.byteLength,
      },
      createdAtMs: nowMs,
      status: 'waiting_input',
      progress: 0,
      revision: 0,
      nextStep: 0,
      lastStepAtMs: nowMs,
      updatedAtMs: nowMs,
      completedAtMs: null,
      events: [],
    };
    appendRecordingEvent(capture, 'accepted', 'queued', nowMs);
    capture.status = 'extracting';
    capture.progress = 0.1;
    appendRecordingEvent(capture, 'input_checkpoint', 'extracting', nowMs);
    if (requireGpu && !installOptions.cudaAvailable) {
      capture.status = 'failed';
      capture.completedAtMs = nowMs;
      capture.error = {
        code: 'speech_recognition_gpu_unavailable',
        stage: 'extraction',
        retryable: false,
        message: 'Speech recognition requires an available GPU.',
      };
      appendRecordingEvent(capture, 'failed', 'failed', nowMs, { error: capture.error });
    }
    recordingCaptures.set(capture.captureId, capture);
    return recordingOperation(capture);
  };
  // Like the fixed host (#479): the events after `lastEventId` that exist now;
  // when there are none, a short wait and then whatever arrived, possibly none.
  const recordingEvents = (
    input: { readonly id?: string; readonly lastEventId?: number | null } | undefined,
  ): Promise<unknown> => {
    const id = String(input?.id ?? '');
    const rawCursor = input?.lastEventId;
    const after = rawCursor === null || rawCursor === undefined ? 0 : Number(rawCursor);
    if (!Number.isInteger(after) || after < 0) {
      return commandFailed('Capture Runtime request was rejected with HTTP 422.');
    }
    const capture = readRecording(id);
    if (!capture) return captureNotFound();
    const since = (): Record<string, unknown>[] => capture.events.filter(
      (event) => Number(event['sequence']) > after,
    );
    const answered = (events: Record<string, unknown>[]): Record<string, unknown>[] => {
      recordingEventReads.push({
        captureId: id,
        lastEventId: after,
        events: events.map((event) => [
          Number(event['sequence']),
          String(event['eventType']),
          typeof event['partialRevision'] === 'number' ? event['partialRevision'] : null,
        ] as const),
      });
      if (events.length === 0 && recordingPartialHold === 'armed') {
        recordingPartialHold = { captureId: id, emptyEventRead: recordingEventReads.length - 1 };
      }
      return events;
    };
    const available = since();
    if (available.length > 0) return Promise.resolve(answered(available));
    return new Promise((resolve) => {
      setTimeout(() => {
        // Simulated outcome: a capture deleted during the wait publishes
        // nothing more, and the waiting read is answered with no event. The
        // real host has other outcomes too: the runtime records a
        // cancellation before it removes a capture that still runs, so a
        // waiting read can return that event, or fail when the stream breaks.
        if (recordingCaptures.get(id) !== capture) {
          resolve(answered([]));
          return;
        }
        advanceRecording(capture, Date.now());
        resolve(answered(since()));
      }, recordingEmptyWaitMs);
    });
  };
  // Answers a partial read, or keeps it waiting when a test holds it.
  const recordingPartialRead = (id: string): Promise<unknown> => {
    const answer = (): Promise<unknown> => {
      const capture = readRecording(id);
      // A capture this fake never started, or one deleted since, is not found.
      if (!capture) return captureNotFound();
      // The host answers null where the runtime has no partial yet (409).
      return Promise.resolve(capture.revision < 1 ? null : recordingPartial(capture));
    };
    const hold = recordingPartialHold;
    if (hold === null || hold === 'armed' || hold.captureId !== id) return answer();
    recordingPartialHold = null;
    return new Promise((resolve) => {
      answerHeldRecordingPartial = () => resolve(answer());
      target.__captureRecordingHeldPartial = { emptyEventRead: hold.emptyEventRead };
    });
  };
  const recordingResult = (capture: RecordingCapture): Promise<unknown> => {
    if (capture.status !== 'completed') {
      return commandFailed('Capture Runtime request was rejected with HTTP 409.');
    }
    const segments = recordingSegments(recordingLines.length);
    const sourceText = recordingSourceText(recordingLines.length);
    const createdAt = new Date(capture.createdAtMs).toISOString();
    const completedAt = new Date(capture.completedAtMs ?? capture.updatedAtMs).toISOString();
    return Promise.resolve({
      operation: recordingOperation(capture),
      raw: {
        schemaVersion: '2',
        diagnosticOnly: true,
        source: capture.source,
        segments,
        sourceText,
        extractionEngine: capture.engine,
        createdAt,
      },
      result: {
        schemaVersion: '2',
        source: capture.source,
        rawSegments: segments,
        blocks: segments.map((segment, index) => ({
          blockId: `block-${String(index + 1)}`,
          order: index,
          type: 'transcript',
          sourceSegmentId: segment['segmentId'],
          locator: segment['locator'],
          sourceText: segment['text'],
          targetText: segment['text'],
        })),
        sourceText,
        targetText: sourceText,
        extractionEngine: capture.engine,
        structuringEngine: segments.length === 0 ? null : {
          engine: 'structuring-runtime',
          model: 'fixture-structuring',
          digest: `sha256:${'f'.repeat(64)}`,
        },
        createdAt,
        completedAt,
      },
    });
  };

  for (const initial of installOptions.initialRunningInstallations ?? []) {
    const id = String(initial['installationId']);
    const record: Record<string, unknown> = { ...initial };
    installations.set(id, record);
    pollCounts.set(id, 0);
    if (installOptions.installTimeline) {
      installStartedAtMs.set(id, Date.now());
      const req = mutableRequirements.find(
        (item) => item['requirementId'] === initial['requirementId'],
      );
      const targetBytes = installByteTotal(initial, req);
      installDownloadBytes.set(id, targetBytes);
      syncTimelineInstallation(record);
    }
  }

  target.isTauri = true;
  target.__captureInvokedCommands = [];
  target.__captureStartedRequirementIds = [];
  target.__captureCreatedPdfPageNumbers = [];
  target.__captureDeletedCaptureIds = [];
  if (installOptions.recordingJourney) {
    target.__captureRecordingEventReads = recordingEventReads;
    target.__captureRecordingHold = (fromRevision) => {
      // Steps already due keep their times; a held revision is due from now on.
      const nowMs = Date.now();
      for (const capture of recordingCaptures.values()) advanceRecording(capture, nowMs);
      recordingHeldRevision = fromRevision;
      recordingHoldChangedAtMs = nowMs;
    };
    target.__captureRecordingHeldPartial = null;
    target.__captureRecordingHoldPartialAfterEmptyEvents = () => {
      recordingPartialHold = 'armed';
    };
    target.__captureRecordingReleasePartial = () => {
      const answerHeld = answerHeldRecordingPartial;
      answerHeldRecordingPartial = null;
      target.__captureRecordingHeldPartial = null;
      answerHeld?.();
    };
  }
  target.__captureDropSources = (fileName) => sendBatch(batchFor(fileName));
  target.__TAURI_INTERNALS__ = {
    metadata: {
      currentWindow: { label: 'main' },
      currentWebview: { label: 'main' },
    },
    transformCallback: (...args: unknown[]) => {
      const id = nextCallbackId++;
      const callback = args[0];
      if (typeof callback === 'function') {
        callbacks.set(id, callback as (eventData: unknown) => void);
      }
      return id;
    },
    invoke: (command: string, rawArgs?: unknown): Promise<unknown> => {
      target.__captureInvokedCommands.push(command);
      const args = (rawArgs ?? {}) as {
        readonly input?: {
          readonly id?: string;
          readonly installationId?: string;
          readonly requirementId?: string;
          readonly optionId?: string;
          readonly documentId?: string;
          readonly requireSpeechRecognitionGpu?: boolean;
          readonly expectedTerms?: readonly string[];
          readonly lastEventId?: number | null;
        };
        readonly request?: Record<string, unknown>;
        readonly update?: Record<string, unknown>;
        readonly onEvent?: { onmessage?: (batch: unknown) => void };
      };
      if (command === 'runtime_delete_capture') {
        target.__captureDeletedCaptureIds.push(String(args.input?.id ?? ''));
      }
      if (command === 'desktop_runtime_status') {
        return Promise.resolve({ status: 'ready', detail: 'Capture Runtime 已準備完成。' });
      }
      if (command === 'desktop_speech_gpu_status') {
        return Promise.resolve({
          cudaAvailable: Boolean(installOptions.cudaAvailable),
          speechContentSupportsGpu: Boolean(installOptions.cudaAvailable),
          preferGpu,
        });
      }
      if (command === 'desktop_set_speech_prefer_gpu') {
        const payload = rawArgs as { readonly preferGpu?: boolean } | undefined;
        preferGpu = Boolean(payload?.preferGpu);
        return Promise.resolve({
          cudaAvailable: Boolean(installOptions.cudaAvailable),
          speechContentSupportsGpu: Boolean(installOptions.cudaAvailable),
          preferGpu,
        });
      }
      if (command === 'runtime_ready') {
        return Promise.resolve({
          ready: true,
          service: 'capture-runtime',
          apiVersion: '2.0',
          runtimeVersion,
          captureDocumentSchemaVersion: '2',
          contractSetVersion: '2',
          capabilities: {
            captureKinds: ['pdf', 'image', 'recording'],
            structuringModes: ['runtime', 'host'],
            supportsCancellation: true,
            supportsRawDiagnostics: true,
            maxUploadBytes: 50 * 1024 * 1024,
            maxChunkBytes: 4 * 1024 * 1024,
            checkpointIntervalMs: 300_000,
            heartbeatIntervalMs: 5_000,
            stallTimeoutMs: 90_000,
            supportsProgressiveRecording: true,
          },
          ocrCompute: {
            apiVersion: '2.0',
            schemaVersion: '1',
            service: 'capture-runtime',
            runtimeVersion,
            contractSetVersion: '2',
            contractSetSha256: 'a'.repeat(64),
            workerSha256: 'b'.repeat(64),
            mode: 'gpu',
            adapterClass: 'dedicated',
            reasonCode: null,
            userNoticeRequired: false,
            noticeCode: null,
          },
        });
      }
      if (command === 'runtime_requirements') {
        return Promise.resolve({ items: mutableRequirements.map((item) => ({ ...item })) });
      }
      if (command === 'runtime_list_installations') {
        const listing = () => {
          if (installOptions.installTimeline) {
            for (const item of installations.values()) {
              syncTimelineInstallation(item);
            }
          }
          // Newest first, like the runtime.
          return { items: [...installations.values()].reverse().map((item) => ({ ...item })) };
        };
        const slowMs = installOptions.slowListingAfterNotFoundMs ?? 0;
        if (slowMs > 0 && statusNotFoundAnswered.size > 0) {
          return new Promise((resolve) => {
            setTimeout(() => resolve(listing()), slowMs);
          });
        }
        return Promise.resolve(listing());
      }
      if (command === 'runtime_start_installation') {
        const requirementId = String(args.input?.requirementId ?? 'speech-recognition');
        target.__captureStartedRequirementIds.push(requirementId);
        const startInstallation = (): Record<string, unknown> => {
          const installationId = `inst-${nextInstallSeq++}`;
          const req = mutableRequirements.find((item) => item['requirementId'] === requirementId);
          const downloadBytes = installByteTotal(undefined, req);
          const record: Record<string, unknown> = {
            installationId,
            requirementId,
            status: 'running',
            progress: 0.5,
            downloadedBytes: downloadBytes == null ? null : Math.round(downloadBytes / 2),
            downloadBytes,
            ...(req?.['installKind'] !== undefined ? { installKind: req['installKind'] } : {}),
            createdAt: '2026-11-03T00:00:00Z',
            updatedAt: '2026-11-03T00:00:00Z',
          };
          installations.set(installationId, record);
          pollCounts.set(installationId, 0);
          if (installOptions.installTimeline) {
            installStartedAtMs.set(installationId, Date.now());
            installDownloadBytes.set(installationId, downloadBytes);
            syncTimelineInstallation(record);
          }
          return { ...record };
        };
        const rawDelay = installOptions.installTimeline?.startResponseMs ?? 0;
        const startResponseMs = Number.isFinite(rawDelay) && rawDelay > 0 ? rawDelay : 0;
        if (startResponseMs === 0) {
          return Promise.resolve(startInstallation());
        }
        // In the real runtime the installation exists only once the start request
        // is answered, so create the record and start the timeline clock then.
        return new Promise((resolve) => {
          setTimeout(() => {
            resolve(startInstallation());
          }, startResponseMs);
        });
      }
      if (command === 'runtime_get_installation') {
        const id = String(args.input?.id ?? args.input?.installationId ?? '');
        const record = installations.get(id);
        if (!record) {
          return commandFailed('Capture Runtime request was rejected with HTTP 404.');
        }
        const failure = statusRequestFailure(id);
        if (failure) return commandFailed(failure);
        if (installOptions.installTimeline) {
          syncTimelineInstallation(record);
          return Promise.resolve({ ...record });
        }
        const count = (pollCounts.get(id) ?? 0) + 1;
        pollCounts.set(id, count);
        const holdRunning = Boolean(installOptions.holdRunningUntilCancel) && !cancelledOnce;
        const targetPolls = installOptions.completeInstallOnPoll ?? 1;
        if (!holdRunning && record['status'] === 'running' && count >= targetPolls) {
          record['status'] = 'completed';
          record['progress'] = 1;
          record['downloadedBytes'] = record['downloadBytes'];
          const req = mutableRequirements.find(
            (item) => item['requirementId'] === record['requirementId'],
          );
          if (req) {
            req['status'] = 'ready';
            if (req['downloadBytes'] === null && req['installStrategy'] === 'runtime-catalog') {
              req['downloadBytes'] = installedBytes[String(req['requirementId'])] ?? 1_000_000;
            }
          }
        }
        return Promise.resolve({ ...record });
      }
      if (command === 'runtime_cancel_installation') {
        const id = String(args.input?.id ?? args.input?.installationId ?? '');
        cancelledOnce = true;
        const record = installations.get(id) ?? {
          installationId: id,
          requirementId: 'speech-recognition',
        };
        record['status'] = 'cancelled';
        installations.set(id, record);
        return Promise.resolve({ ...record });
      }
      if (command === 'runtime_uninstall_requirement') {
        const requirementId = String(args.input?.requirementId ?? '');
        const inUse = [...installations.values()].some((item) =>
          item['requirementId'] === requirementId
          && (item['status'] === 'queued' || item['status'] === 'running'));
        if (inUse) {
          return commandFailed('Capture Runtime request was rejected with HTTP 409.');
        }
        return new Promise((resolve) => {
          setTimeout(() => {
            const req = mutableRequirements.find(
              (item) => item['requirementId'] === requirementId,
            );
            if (req) req['status'] = 'installable';
            resolve(req ? { ...req } : {
              requirementId,
              displayName: requirementId,
              status: 'installable',
              kind: requirementId,
              requiredFor: ['capture'],
              installStrategy: 'runtime-catalog',
              detail: null,
            });
          }, 1500);
        });
      }
      if (command === 'runtime_start_structuring_model_installation') {
        const installationId = `model-inst-${nextModelInstallSeq++}`;
        const record: Record<string, unknown> = {
          installationId,
          optionId: String(args.input?.optionId ?? ''),
          status: 'running',
          progress: 0.1,
          createdAt: '2026-11-03T00:00:00Z',
          updatedAt: '2026-11-03T00:00:00Z',
        };
        modelInstallations.set(installationId, record);
        return Promise.resolve({ ...record });
      }
      if (command === 'runtime_get_structuring_model_installation') {
        const id = String(args.input?.id ?? '');
        const record = modelInstallations.get(id);
        if (!record) {
          return commandFailed('Capture Runtime request was rejected with HTTP 404.');
        }
        const failure = statusRequestFailure(id);
        if (failure) {
          // A restarted runtime no longer has the model installation: later reads agree.
          if (failure.includes('HTTP 404')) modelInstallations.delete(id);
          return commandFailed(failure);
        }
        // Each answered status request moves the download on by a tenth.
        if (record['status'] === 'running') {
          const progress = Math.min(1, Math.round((Number(record['progress'] ?? 0) + 0.1) * 10) / 10);
          record['progress'] = progress;
          if (progress >= 1) {
            record['status'] = 'completed';
            activeModelOptionId = String(record['optionId'] ?? activeModelOptionId);
          }
        }
        return Promise.resolve({ ...record });
      }
      if (command === 'runtime_structuring_model_options') {
        return Promise.resolve({
          catalogSha256: 'a'.repeat(64),
          items: [
            {
              optionId: 'qwen3.5-0.8b-v1',
              displayName: 'Qwen 3.5 0.8B',
              modelReference: 'qwen3.5:0.8b',
              expectedDigest: null,
              downloadBytes: null,
              profileId: 'qwen3.5-0.8b-structure-v1',
              profileSpecSha256: 'b'.repeat(64),
              status: activeModelOptionId === 'qwen3.5-0.8b-v1' ? 'active' : 'not-installed',
            },
            {
              optionId: 'qwen3.5-2b-v1',
              displayName: 'Qwen 3.5 2B',
              modelReference: 'qwen3.5:2b',
              expectedDigest: null,
              downloadBytes: null,
              profileId: 'qwen3.5-2b-structure-v1',
              profileSpecSha256: 'c'.repeat(64),
              status: activeModelOptionId === 'qwen3.5-2b-v1' ? 'active' : 'not-installed',
            },
            {
              optionId: 'qwen3.5-4b-v1',
              displayName: 'Qwen 3.5 4B',
              modelReference: 'qwen3.5:4b',
              expectedDigest: null,
              downloadBytes: null,
              profileId: 'qwen3.5-4b-structure-v1',
              profileSpecSha256: 'd'.repeat(64),
              status: activeModelOptionId === 'qwen3.5-4b-v1' ? 'active' : 'not-installed',
            },
          ],
        });
      }
      if (command === 'library_list') {
        return Promise.resolve(documents.map((item) => listedSummary(item)));
      }
      if (command === 'library_select_sources') {
        const kind = String(args.request?.['kind'] ?? '');
        const fileName = installOptions.recordingJourney && kind === 'recordings'
          ? 'sample-recording.mp3'
          : 'charge.pdf';
        return Promise.resolve(batchFor(fileName));
      }
      if (command === 'library_watch_native_sources') {
        sourceChannel = args.onEvent;
        target.__captureNativeSourcesReady = true;
        return Promise.resolve(null);
      }
      if (command === 'library_discard_selections') {
        const tokens = args.request?.['selectionTokens'];
        if (Array.isArray(tokens)) for (const token of tokens) selected.delete(String(token));
        return Promise.resolve(null);
      }
      if (command === 'library_import_selection') {
        const request = args.request ?? {};
        const token = String(request['selectionToken'] ?? '');
        const selection = selected.get(token);
        if (!selection) return commandFailed('Selected source is no longer available. Choose it again.');
        selected.delete(token);
        const { fileName, mediaType } = selection;
        const options = request['captureOptions'];
        const pdfPageCount = options !== null && typeof options === 'object'
          ? (options as { readonly pdfPageCount?: unknown }).pdfPageCount
          : undefined;
        const pdfPageNumbers = options !== null && typeof options === 'object'
          ? (options as { readonly pdfPageNumbers?: unknown }).pdfPageNumbers
          : undefined;
        const spokenLanguage = options !== null && typeof options === 'object'
          ? (options as { readonly spokenLanguage?: unknown }).spokenLanguage
          : undefined;
        const requireGpu = options !== null && typeof options === 'object'
          ? (options as { readonly requireSpeechRecognitionGpu?: unknown }).requireSpeechRecognitionGpu
          : undefined;
        const identifySpeakers = options !== null && typeof options === 'object'
          ? (options as { readonly identifySpeakers?: unknown }).identifySpeakers
          : undefined;
        const captureOptions: Record<string, unknown> = {};
        if (typeof pdfPageCount === 'number') captureOptions['pdfPageCount'] = pdfPageCount;
        else if (Array.isArray(pdfPageNumbers)) captureOptions['pdfPageNumbers'] = pdfPageNumbers;
        if (installOptions.recordingJourney && typeof spokenLanguage === 'string') {
          captureOptions['spokenLanguage'] = spokenLanguage;
        }
        const terms = options !== null && typeof options === 'object'
          ? (options as { readonly expectedTerms?: unknown }).expectedTerms
          : undefined;
        if (installOptions.recordingJourney && Array.isArray(terms) && terms.length > 0) {
          captureOptions['expectedTerms'] = [...terms];
        }
        if (installOptions.recordingJourney && requireGpu === true) {
          captureOptions['requireSpeechRecognitionGpu'] = requireGpu;
        }
        if (installOptions.recordingJourney && typeof identifySpeakers === 'boolean') {
          captureOptions['identifySpeakers'] = identifySpeakers;
        }
        const document: StoredDoc = {
          documentId: selection.selectionToken,
          fileName,
          mediaType,
          byteLength: 12,
          createdAtMs: Date.now(),
          updatedAtMs: Date.now(),
          status: 'queued',
          stage: 'uploading',
          ...(Object.keys(captureOptions).length > 0 ? { captureOptions } : {}),
        };
        documents = [
          document,
          ...documents.filter((item) => item.documentId !== document.documentId),
        ];
        rememberLibrary();
        return Promise.resolve(listedSummary(document));
      }
      if (command === 'library_get') {
        const documentId = String(args.request?.['documentId'] ?? '');
        const current = documents.find((item) => item.documentId === documentId);
        if (!current) return commandFailed(`Unknown document: ${documentId}`);
        return Promise.resolve({
          ...listedSummary(current),
          // As the host does: a missing raw text or result is answered as `null`,
          // missing edits and evidence are left out.
          raw: rawByDocument.get(documentId) ?? null,
          result: resultByDocument.get(documentId) ?? null,
          ...(editsByDocument.has(documentId) ? { edits: editsByDocument.get(documentId) } : {}),
          ...(evidenceByDocument.has(documentId) ? { ocrEvidence: evidenceByDocument.get(documentId) } : {}),
        });
      }
      if (command === 'library_export') {
        const documentId = String(args.request?.['documentId'] ?? '');
        const format = String(args.request?.['format'] ?? '');
        const pageLabel = String(args.request?.['pageLabel'] ?? '');
        const current = documents.find((item) => item.documentId === documentId);
        const raw = rawByDocument.get(documentId) as {
          sourceText: string;
          segments: readonly { segmentId: string; order: number; text: string; speaker?: string;
            locator: { kind: string; page?: number; startMs?: number; endMs?: number } }[];
        } | undefined;
        if (!current || !raw || !['text', 'markdown', 'srt', 'vtt', 'json'].includes(format)) {
          return commandFailed('Export unavailable');
        }
        const recording = /^(audio|video)\//u.test(current.mediaType);
        if (!recording && (format === 'srt' || format === 'vtt')) return commandFailed('Recording required');
        if ((format === 'text' || format === 'markdown') &&
          (pageLabel.length > 40 || pageLabel.split('{page}').length !== 2)) {
          return commandFailed('Invalid page label');
        }
        const edits = editsByDocument.get(documentId) as {
          ocrPages: Record<string, string>; transcriptLines: Record<string, string>; speakerNames: Record<string, string>;
        } | undefined;
        const segments = [...raw.segments].sort((a, b) => a.order - b.order);
        const time = (ms: number): string => {
          const value = Math.max(0, Math.floor(ms));
          return `${String(Math.floor(value / 3600000)).padStart(2, '0')}:${String(Math.floor(value / 60000) % 60).padStart(2, '0')}:${String(Math.floor(value / 1000) % 60).padStart(2, '0')}${format === 'srt' ? ',' : '.'}${String(value % 1000).padStart(3, '0')}`;
        };
        let content: string;
        if (format === 'json') content = JSON.stringify(raw);
        else if (format === 'srt' || format === 'vtt') {
          content = (format === 'vtt' ? 'WEBVTT\n\n' : '') + segments.map((segment, index) =>
            `${index + 1}\n${time(segment.locator.startMs ?? 0)} --> ${time(segment.locator.endMs ?? 0)}\n${edits?.transcriptLines[segment.segmentId] ?? segment.text}\n`,
          ).join('\n');
        } else if (recording) {
          content = segments.map((segment) => {
            const name = segment.speaker ? edits?.speakerNames[segment.speaker] ?? segment.speaker : '';
            return `${name ? `${name}: ` : ''}${edits?.transcriptLines[segment.segmentId] ?? segment.text}`;
          }).join('\n');
        } else {
          const pages = [...new Set(segments.filter((segment) => segment.locator.kind === 'page').map((segment) => segment.locator.page ?? 1))].sort((a, b) => a - b);
          content = pages.map((number) => {
            const text = edits?.ocrPages[String(number)] ?? segments.filter((segment) => segment.locator.page === number).map((segment) => segment.text).join('\n');
            return `${format === 'markdown' ? '## ' : ''}${pageLabel.replace('{page}', String(number))}\n\n${text}`;
          }).join('\n\n') || raw.sourceText;
        }
        const extensions: Readonly<Record<string, string>> = { text: 'txt', markdown: 'md', srt: 'srt', vtt: 'vtt', json: 'json' };
        const mediaTypes: Readonly<Record<string, string>> = { text: 'text/plain', markdown: 'text/markdown', srt: 'application/x-subrip', vtt: 'text/vtt', json: 'application/json' };
        const extension = extensions[format];
        const mediaType = mediaTypes[format];
        return Promise.resolve({ fileName: `${current.fileName.replace(/\.[^.]+$/u, '')}.${extension}`, mediaType, content });
      }
      if (command === 'library_save_edits') {
        const documentId = String(args.request?.['documentId'] ?? '');
        if (!documents.some((item) => item.documentId === documentId)) return commandFailed('Unknown document');
        if (!rawByDocument.has(documentId)) return commandFailed('edits require a raw result.');
        const maps = args.request?.['edits'] as {
          ocrPages: Record<string, string>; transcriptLines: Record<string, string>; speakerNames: Record<string, string>;
        };
        const edits = { ...maps, schemaVersion: 1, updatedAtMs: Date.now() };
        if ([maps.ocrPages, maps.transcriptLines, maps.speakerNames].every((map) => Object.keys(map).length === 0)) editsByDocument.delete(documentId);
        else editsByDocument.set(documentId, edits);
        rememberLibrary();
        return Promise.resolve(edits);
      }
      if (command === 'library_delete') {
        // Like the host, a linked document is deleted too; its runtime
        // capture is the Workbench's to delete.
        const documentId = String(args.request?.['documentId'] ?? '');
        documents = documents.filter((item) => item.documentId !== documentId);
        evidenceByDocument.delete(documentId);
        rawByDocument.delete(documentId);
        resultByDocument.delete(documentId);
        editsByDocument.delete(documentId);
        rememberLibrary();
        return Promise.resolve(null);
      }
      if (command === 'library_source_bytes') {
        const documentId = String(args.request?.['documentId'] ?? '');
        const current = documents.find((item) => item.documentId === documentId);
        if (!current) return commandFailed(`Unknown document: ${documentId}`);
        if (current.mediaType === 'application/pdf') {
          const binary = atob(pdfFixtureBase64);
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i += 1) {
            bytes[i] = binary.charCodeAt(i);
          }
          return Promise.resolve(bytes.buffer);
        }
        // One second of silence: the result pages take a recording away that does not play.
        if (current.mediaType.startsWith('audio/')) return Promise.resolve(silentWav(8_000));
        return Promise.resolve(
          new Uint8Array([
            137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0,
            0, 1, 0, 0, 0, 1, 8, 6, 0, 0, 0, 31, 21, 196, 137, 0, 0, 0, 10,
            73, 68, 65, 84, 120, 156, 99, 0, 1, 0, 0, 5, 0, 1, 13, 10, 45, 180,
            0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
          ]).buffer,
        );
      }
      if (command === 'library_update_capture') {
        const update = args.update ?? {};
        // Serialized fields of the host's LibraryCaptureUpdate.
        const allowedFields = new Set([
          'documentId', 'captureId', 'clearCaptureId', 'status', 'stage', 'raw',
          'result', 'errorCode', 'errorMessage', 'ocrEvidence', 'captureOptions',
        ]);
        const unknownField = Object.keys(update).find((field) => !allowedFields.has(field));
        if (unknownField !== undefined) return commandFailed(`unknown field \`${unknownField}\``);
        const documentId = String(update['documentId'] ?? '');
        const current = documents.find((item) => item.documentId === documentId);
        if (!current) return commandFailed(`Unknown document: ${documentId}`);
        const status = String(update['status'] ?? '');
        // Like the host: statuses of earlier versions are only read.
        if (status === 'persisting' || status === 'recovery_required') {
          return commandFailed('Capture library updates do not store the statuses of earlier versions.');
        }
        if (update['clearCaptureId'] === true && typeof update['captureId'] === 'string') {
          return commandFailed('Capture library update cannot set and clear a runtime identifier together.');
        }
        // Like the host: evidence states the update's status, or `completed`
        // on an OCR checkpoint; completed evidence is write-once, failed
        // evidence can be replaced. A refused write changes nothing.
        const evidence = update['ocrEvidence'];
        if (evidence !== undefined && evidence !== null) {
          const incoming = evidence as Record<string, unknown>;
          const evidenceStatus = incoming['status'];
          if (evidenceStatus !== status && !(evidenceStatus === 'completed' && status === 'awaiting_confirmation')) {
            return commandFailed('OCR evidence status must match the terminal library update.');
          }
          const existing = evidenceByDocument.get(documentId);
          if (existing && JSON.stringify(existing) !== JSON.stringify(incoming) && existing['status'] !== 'failed') {
            return commandFailed('OCR evidence is write-once and conflicts with existing evidence.');
          }
          evidenceByDocument.set(documentId, incoming);
        }
        // Raw and result are stored each on its own, and an update without
        // one of them leaves the stored one as it is. A different raw result
        // resets the edits made on the old one.
        if (update['raw'] !== undefined && update['raw'] !== null) {
          if (JSON.stringify(rawByDocument.get(documentId)) !== JSON.stringify(update['raw'])) {
            editsByDocument.delete(documentId);
          }
          rawByDocument.set(documentId, update['raw']);
          current.hasRaw = true;
        }
        if (update['result'] !== undefined && update['result'] !== null) {
          resultByDocument.set(documentId, update['result']);
        }
        if (update['clearCaptureId'] === true) delete current.captureId;
        else if (typeof update['captureId'] === 'string') current.captureId = update['captureId'];
        // Status, stage and error fields are written as the update states
        // them: an omitted one is cleared, and so are an earlier version's
        // recovery fields.
        const text = (field: string): string | undefined =>
          typeof update[field] === 'string' ? String(update[field]) : undefined;
        current.status = status;
        current.stage = text('stage');
        current.errorCode = text('errorCode');
        current.errorMessage = text('errorMessage');
        for (const field of ['stage', 'errorCode', 'errorMessage'] as const) {
          if (current[field] === undefined) delete current[field];
        }
        delete current.recoveryCode;
        delete current.recoveryMessage;
        current.updatedAtMs = Date.now();
        rememberLibrary();
        return Promise.resolve(listedSummary(current));
      }
      if (installOptions.recordingJourney && command === 'runtime_start_recording_capture') {
        const documentId = String(args.input?.documentId ?? '');
        const current = documents.find((item) => item.documentId === documentId);
        if (!current || !/^(audio|video)\//u.test(current.mediaType)) {
          return commandFailed('Progressive capture is available only for recordings.');
        }
        const requireGpu = args.input?.requireSpeechRecognitionGpu
          ?? current.captureOptions?.['requireSpeechRecognitionGpu'];
        const terms = args.input?.expectedTerms ?? current.captureOptions?.['expectedTerms'];
        return Promise.resolve(startRecording(current, requireGpu === true, terms));
      }
      const runtimeCaptureId = String(args.input?.id ?? '');
      if (
        installOptions.recordingJourney
        && runtimeCaptureId.startsWith(recordingCaptureIdPrefix)
        && recordingCommands.includes(command)
      ) {
        if (command === 'runtime_get_capture_events') return recordingEvents(args.input);
        if (command === 'runtime_get_partial') return recordingPartialRead(runtimeCaptureId);
        if (command === 'runtime_delete_capture') {
          // The runtime forgets a deleted capture, so later reads of its id
          // are not found and nothing more is published for it; the host
          // answers null for a delete the runtime rejects as not found.
          recordingCaptures.delete(runtimeCaptureId);
          return Promise.resolve(null);
        }
        const capture = readRecording(runtimeCaptureId);
        // A capture this fake never started is not found, as at the runtime.
        if (!capture) return captureNotFound();
        if (command === 'runtime_get_result') return recordingResult(capture);
        return Promise.resolve(recordingOperation(capture));
      }
      if (installOptions.ocrJourney && command === 'runtime_create_capture') {
        const input = (args.input ?? {}) as { readonly pdfPageNumbers?: readonly number[] };
        const pages = Array.isArray(input.pdfPageNumbers) ? [...input.pdfPageNumbers] : null;
        target.__captureCreatedPdfPageNumbers.push(pages);
        const ocrCaptureId = `${ocrCaptureIdPrefix}${crypto.randomUUID()}`;
        ocrCaptures.set(ocrCaptureId, { polls: 0, pages });
        return Promise.resolve(ocrJob(ocrCaptureId, 'extracting'));
      }
      if (
        installOptions.ocrJourney
        && runtimeCaptureId.startsWith(ocrCaptureIdPrefix)
        && ['runtime_get_capture', 'runtime_get_raw', 'runtime_get_ocr', 'runtime_get_result'].includes(command)
      ) {
        const capture = ocrCaptures.get(runtimeCaptureId);
        if (!capture) return captureNotFound();
        if (command === 'runtime_get_raw') return Promise.resolve(ocrRaw(capture));
        if (command === 'runtime_get_ocr') return Promise.resolve(ocrProjection(runtimeCaptureId, capture));
        if (command === 'runtime_get_result' && installOptions.emptyCapture) {
          const raw = ocrRaw(capture);
          return Promise.resolve({
            operation: ocrJob(runtimeCaptureId, 'completed'),
            raw,
            result: {
              schemaVersion: '2', source: raw['source'], rawSegments: [], blocks: [],
              sourceText: '', targetText: '', extractionEngine: raw['extractionEngine'],
              structuringEngine: null,
              createdAt: raw['createdAt'], completedAt: raw['createdAt'],
            },
          });
        }
        capture.polls += 1;
        return Promise.resolve(ocrJob(runtimeCaptureId, capture.polls <= 4 ? 'extracting' : installOptions.emptyCapture ? 'completed' : 'awaiting_structuring'));
      }
      if (command === 'runtime_delete_capture') {
        // The runtime stops and forgets the capture; the host answers null
        // also for one the runtime does not know.
        ocrCaptures.delete(runtimeCaptureId);
        return Promise.resolve(null);
      }
      return commandFailed(`Unexpected command: ${command}`);
    },
  };
}

export function fakeRequirement(
  requirementId: string,
  displayName: string,
  status: string,
  downloadBytes?: number | null,
): Record<string, unknown> {
  return {
    requirementId,
    displayName,
    status,
    kind: requirementId,
    requiredFor: ['capture'],
    installStrategy: 'runtime-catalog',
    detail: '需要使用者同意後才能安裝。',
    ...(downloadBytes !== undefined ? { downloadBytes } : {}),
  };
}
