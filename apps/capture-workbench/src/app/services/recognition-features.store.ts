import {
  computed,
  DestroyRef,
  effect,
  Injectable,
  inject,
  signal,
} from '@angular/core';
import { rxResource, takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { finalize } from 'rxjs';
import type {
  CaptureRequirementId,
  RuntimeInstallation,
  StructuringModelOption,
  RuntimeRequirement,
} from '@gx-capture/capture-workbench-ui';
import { DesktopRuntimeClientService } from './desktop-runtime-client.service';
import { DesktopInstallationService } from './desktop-installation.service';
import {
  activeModelOption as selectActiveModelOption,
  isFeatureReady,
  modelSelectionRequired as selectModelSelectionRequired,
  type RecognitionFeature,
  selectFeatureMissing,
  selectFirstRunInstallableRequirements,
  selectInstallableRequirements,
  selectRecognitionRequirements,
  selectRequestedMissing,
  selectSpeechPack,
} from './recognition-requirements';
import { errorMessage, uninstallFailureMessage } from './desktop-errors';
import { installationPercent, modelInstallationPercent, modelInstallationPhase } from './installation-progress';
import { desktopMessages } from '../i18n/desktop-messages';

export const FIRST_RUN_DISMISSED_STORAGE_KEY =
  'capture-workbench.first-run-dismissed';

const FIRST_RUN_REQUIREMENT_IDS: readonly CaptureRequirementId[] = [
  'text-recognition',
  'speech-recognition',
  'speaker-diarization',
];

function readFirstRunDismissed(): boolean {
  try {
    return (
      globalThis.localStorage?.getItem(FIRST_RUN_DISMISSED_STORAGE_KEY) ===
      'true'
    );
  } catch {
    return false;
  }
}

@Injectable({ providedIn: 'root' })
/**
 * Recognition features state: runtime requirements, per-feature readiness,
 * requirement installations, first-run choice, and re-attaching after a reload.
 */
export class RecognitionFeaturesStore {
  private readonly runtime = inject(DesktopRuntimeClientService);
  private readonly installation = inject(DesktopInstallationService);
  private readonly destroyRef = inject(DestroyRef);

  readonly runtimeStarted = this.runtime.started;
  readonly installing = this.installation.installing;
  readonly activeInstallation = this.installation.activeInstallation;
  readonly startingRequirementId = this.installation.startingRequirementId;
  readonly activeModelInstallation = this.installation.activeModelInstallation;
  readonly modelProgressUnavailable = this.installation.modelProgressUnavailable;
  readonly selectedModelOptionId = this.installation.selectedModelOptionId;
  readonly installationPercent = computed(() =>
    installationPercent(this.activeInstallation()),
  );
  readonly modelInstallationPercent = computed(() =>
    modelInstallationPercent(this.activeModelInstallation()),
  );
  readonly modelInstallationPhase = computed(() =>
    modelInstallationPhase(this.activeModelInstallation()),
  );

  readonly requestedRequirements = signal<ReadonlySet<CaptureRequirementId>>(
    new Set(),
  );
  readonly message = signal('');
  readonly firstRunDismissed = signal<boolean>(readFirstRunDismissed());
  private readonly removingIds = signal<ReadonlySet<CaptureRequirementId>>(
    new Set(),
  );
  private readonly removalErrors = signal<
    ReadonlyMap<CaptureRequirementId, string>
  >(new Map());
  /**
   * Requirement returned by uninstall. It covers the runtime list until that
   * list leaves `ready`, so readiness updates before the reload lands.
   */
  private readonly uninstalled = signal<
    ReadonlyMap<CaptureRequirementId, RuntimeRequirement>
  >(new Map());

  private reattachedForStart = false;

  readonly requirementsResource = rxResource<
    readonly RuntimeRequirement[],
    { readonly ready: true } | undefined
  >({
    defaultValue: [],
    params: () => (this.runtimeStarted() ? { ready: true } : undefined),
    stream: ({ abortSignal }) => this.runtime.getRequirements(abortSignal),
  });

  readonly modelOptionsResource = rxResource<
    readonly StructuringModelOption[],
    { readonly ready: true } | undefined
  >({
    defaultValue: [],
    params: () => (this.runtimeStarted() ? { ready: true } : undefined),
    stream: ({ abortSignal }) => this.runtime.getModelOptions(abortSignal),
  });

  readonly requirements = computed(() => {
    const listed = this.requirementsResource.hasValue()
      ? this.requirementsResource.value()
      : [];
    const removed = this.uninstalled();
    if (removed.size === 0) return listed;
    return listed.map((item) => {
      const override = removed.get(item.requirementId);
      if (!override || item.status !== 'ready') return item;
      return override;
    });
  });

  readonly modelOptions = computed<readonly StructuringModelOption[]>(() =>
    this.modelOptionsResource.hasValue()
      ? this.modelOptionsResource.value()
      : [],
  );

  readonly ocrReady = computed(() => isFeatureReady(this.requirements(), 'ocr'));
  readonly asrReady = computed(() => isFeatureReady(this.requirements(), 'asr'));
  readonly speakersReady = computed(() =>
    isFeatureReady(this.requirements(), 'asr.speakers'),
  );

  readonly recognitionRequirements = computed(() =>
    selectRecognitionRequirements(this.requirements()),
  );
  readonly speechPack = computed(() => selectSpeechPack(this.requirements()));
  readonly requestedMissing = computed(() =>
    selectRequestedMissing(this.requirements(), this.requestedRequirements()),
  );
  readonly installableRequestedRequirements = computed(() =>
    selectInstallableRequirements(
      this.requirements(),
      this.requestedRequirements(),
    ),
  );
  readonly modelSelectionRequired = computed(() =>
    selectModelSelectionRequired(this.modelOptions()),
  );
  readonly activeModelOption = computed(() =>
    selectActiveModelOption(this.modelOptions()),
  );

  readonly firstRunInstallableRequirements = computed(() =>
    selectFirstRunInstallableRequirements(
      this.requirements(),
      FIRST_RUN_REQUIREMENT_IDS,
    ),
  );
  readonly showFirstRunCard = computed(
    () =>
      !this.firstRunDismissed() &&
      (this.firstRunInstallableRequirements().length > 0 || this.installing()),
  );

  /**
   * Drops an uninstall overlay once the runtime list no longer says ready.
   * A finished reinstall drops it in installAvailableRequirements, so the next ready
   * state is not stuck on not-installed.
   */
  private readonly releaseUninstalledOverlay = effect(() => {
    const removed = this.uninstalled();
    if (removed.size === 0) return;
    const listed = this.requirementsResource.hasValue()
      ? this.requirementsResource.value()
      : [];
    if (listed.length === 0) return;
    const stale = [...removed.keys()].filter((requirementId) => {
      const listedRequirement = listed.find(
        (item) => item.requirementId === requirementId,
      );
      return !listedRequirement || listedRequirement.status !== 'ready';
    });
    if (stale.length === 0) return;
    this.forgetUninstalled(stale);
  });

  /**
   * Every installation end refreshes what depends on it, when it happens: a
   * failed requirement installation shows its own message, a completed one the
   * re-check notice, while other installations keep being polled.
   */
  private readonly requirementEnds = this.installation.requirementEnded$
    .pipe(takeUntilDestroyed(this.destroyRef))
    .subscribe((end) => {
      this.runtime.reload();
      this.requirementsResource.reload();
      // A `reuse` check installs nothing: its end is shown by the requirement it leaves
      // (ready, or an `update` offer), not by an installation notice or error.
      if (end.record?.installKind === 'reuse') return;
      if (end.outcome === 'completed') {
        this.message.set(desktopMessages().recheck);
      } else if (end.outcome === 'failed' && end.record) {
        const requirementId = end.record.requirementId;
        const name = this.requirements().find((item) => item.requirementId === requirementId)?.displayName
          ?? requirementId;
        this.message.set(errorMessage(end.record.error?.message ?? desktopMessages().requirementFailed(name)));
      }
    });

  private readonly modelEnds = this.installation.modelEnded$
    .pipe(takeUntilDestroyed(this.destroyRef))
    .subscribe(() => {
      this.modelOptionsResource.reload();
      this.requirementsResource.reload();
    });

  private readonly reattachEffect = effect(() => {
    const started = this.runtimeStarted();
    if (!started) {
      this.reattachedForStart = false;
      return;
    }
    if (this.reattachedForStart) return;
    this.reattachedForStart = true;
    this.reattachInstallations();
  });

  /** Reloads requirements, model options, and re-attaches any running installation. */
  initialize(): void {
    this.firstRunDismissed.set(readFirstRunDismissed());
    this.requirementsResource.reload();
    this.modelOptionsResource.reload();
    if (this.runtimeStarted()) {
      this.reattachedForStart = true;
      this.reattachInstallations();
    }
  }

  /** Checks whether all requirements for a feature are ready. */
  isFeatureReady(feature: RecognitionFeature): boolean {
    return isFeatureReady(this.requirements(), feature);
  }

  /** Returns requirements for a feature that are not yet ready. */
  missingFor(feature: RecognitionFeature): readonly RuntimeRequirement[] {
    return selectFeatureMissing(this.requirements(), feature);
  }

  /** True while this requirement's installation status requests fail and are being retried. */
  isProgressUnavailable(requirementId: CaptureRequirementId): boolean {
    return this.installation.isProgressUnavailable(requirementId);
  }

  /** Latest installation record for a requirement, if any. */
  installationFor(
    requirementId: CaptureRequirementId,
  ): RuntimeInstallation | null {
    return this.installation.installationFor(requirementId);
  }

  /** Installs one recognition requirement chosen by the user. */
  installRequirement(requirementId: CaptureRequirementId): void {
    this.installRequirements([requirementId]);
  }

  /** Installs the selected recognition requirements in deterministic order. */
  installRequirements(requirementIds: readonly CaptureRequirementId[]): void {
    const installable = selectInstallableRequirements(
      this.requirements(),
      requirementIds,
    );
    this.installAvailableRequirements(installable);
  }

  /** Installs all requested missing requirements in deterministic order. */
  installRequestedRequirements(): void {
    this.installAvailableRequirements(this.installableRequestedRequirements());
  }

  /**
   * Retries a failed or cancelled installation; the runtime reuses the
   * files it already verified (they are cached by SHA-256).
   */
  retryInstallation(requirementId: CaptureRequirementId): void {
    this.installRequirements([requirementId]);
  }

  /** True while this requirement's uninstall request is in flight. */
  isRemoving(requirementId: CaptureRequirementId): boolean {
    return this.removingIds().has(requirementId);
  }

  /** The last uninstall error for this requirement, if the runtime still reports it. */
  removalError(requirementId: CaptureRequirementId): string | null {
    return this.removalErrors().get(requirementId) ?? null;
  }

  /**
   * Removes an installed requirement after the user confirms.
   * Refuses while that requirement is installing; a capture in progress is refused
   * by the runtime and shown on the row.
   */
  removeRequirement(requirementId: CaptureRequirementId): void {
    if (this.removingIds().has(requirementId)) return;
    const installation = this.installation.installationFor(requirementId);
    if (
      installation?.status === 'queued' ||
      installation?.status === 'running'
    ) {
      return;
    }
    if (!this.runtimeStarted()) return;
    const requirement = this.requirements().find(
      (item) => item.requirementId === requirementId,
    );
    if (!requirement || requirement.status !== 'ready') return;
    this.removingIds.update(
      (current) => new Set([...current, requirementId]),
    );
    this.clearRemovalError(requirementId);
    this.runtime
      .uninstallRequirement(requirementId)
      .pipe(
        finalize(() => {
          this.removingIds.update((current) => {
            if (!current.has(requirementId)) return current;
            const next = new Set(current);
            next.delete(requirementId);
            return next;
          });
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe({
        next: (requirement) => {
          this.clearRemovalError(requirementId);
          this.rememberUninstalled(requirementId, requirement);
          this.requirementsResource.reload();
          this.runtime.reload();
        },
        error: (error: unknown) => {
          this.removalErrors.update((current) => {
            const next = new Map(current);
            next.set(requirementId, uninstallFailureMessage(error));
            return next;
          });
          this.requirementsResource.reload();
        },
      });
  }

  /** Cancels a running installation and stops the rest of its install queue. */
  cancelInstallation(installationId?: string): void {
    this.installation
      .cancelInstallation$(installationId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.requirementsResource.reload();
        },
        // The installation is still being polled: only the cancel request failed.
        error: (error: unknown) => this.message.set(errorMessage(error)),
      });
  }

  /** Remembers that the user dismissed the first-run setup card. */
  dismissFirstRun(): void {
    this.firstRunDismissed.set(true);
    try {
      globalThis.localStorage?.setItem(FIRST_RUN_DISMISSED_STORAGE_KEY, 'true');
    } catch {
      // Dismissal still applies for this session when storage is unavailable.
    }
  }

  /** Remembers the first-run choice and installs the selected requirements. */
  installFirstRunSelection(
    requirementIds: readonly CaptureRequirementId[],
  ): void {
    this.dismissFirstRun();
    this.installRequirements(requirementIds);
  }

  /** Offer an optional requirement that a finished capture said it missed. */
  requestRequirement(requirementId: CaptureRequirementId): void {
    this.requestedRequirements.update(
      (current) => new Set([...current, requirementId]),
    );
  }

  /** Selects the model option used by the next installation command. */
  selectModelOption(optionId: string): void {
    this.installation.selectModelOption(optionId);
  }

  /** Starts the selected model installation and refreshes dependent resources. */
  installSelectedModel(): void {
    const optionId = this.selectedModelOptionId();
    if (!this.runtimeStarted() || this.installing() || !optionId) return;
    this.installation
      .installSelectedModel$(optionId)
      .pipe(
        finalize(() => {
          this.modelOptionsResource.reload();
          this.requirementsResource.reload();
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe({
        error: (error: unknown) => this.message.set(errorMessage(error)),
      });
  }

  /**
   * Re-attaches to the installations the runtime reports: each running one is
   * followed (never twice); a call while a listing is pending joins it. Their
   * ends arrive through the installation end subscriptions.
   */
  reattachInstallations(): void {
    if (!this.runtimeStarted()) return;
    this.installation.reattachInstallations$().pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      error: (error: unknown) => {
        this.requirementsResource.reload();
        this.message.set(errorMessage(error));
      },
    });
  }

  private installAvailableRequirements(
    installable: readonly RuntimeRequirement[],
  ): void {
    if (!this.runtimeStarted() || this.installing()) return;
    if (installable.length === 0) return;
    const ids = installable.map((item) => item.requirementId);
    this.installation.installRequirements$(installable).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: (installation) => {
        this.forgetUninstalled([installation.requirementId]);
      },
      complete: () => {
        this.runtime.reload();
        this.requirementsResource.reload();
        if (this.activeInstallation()?.status === 'completed') {
          this.message.set(desktopMessages().recheck);
        }
      },
      error: (error: unknown) => {
        this.forgetUninstalled(ids);
        this.requirementsResource.reload();
        this.message.set(errorMessage(error));
      },
    });
  }

  private rememberUninstalled(
    requirementId: CaptureRequirementId,
    requirement: RuntimeRequirement,
  ): void {
    this.uninstalled.update((current) => {
      const next = new Map(current);
      next.set(requirementId, requirement);
      return next;
    });
  }

  private forgetUninstalled(ids: readonly CaptureRequirementId[]): void {
    if (ids.length === 0) return;
    this.uninstalled.update((current) => {
      if (!ids.some((id) => current.has(id))) return current;
      const next = new Map(current);
      for (const id of ids) next.delete(id);
      return next;
    });
  }

  private clearRemovalError(requirementId: CaptureRequirementId): void {
    this.removalErrors.update((current) => {
      if (!current.has(requirementId)) return current;
      const next = new Map(current);
      next.delete(requirementId);
      return next;
    });
  }
}
