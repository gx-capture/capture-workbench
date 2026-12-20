import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  signal,
} from '@angular/core';
import type {
  CaptureRequirementId,
  RuntimeRequirement,
} from '@gx-capture/capture-workbench-ui';
import { RouterLink } from '@angular/router';
import { HlmButtonImports } from '@spartan-ng/helm/button';
import { HlmCardImports } from '@spartan-ng/helm/card';
import { HlmTableImports } from '@spartan-ng/helm/table';
import { InstallProgress } from '../engine-card/install-progress';
import { desktopMessages } from '../i18n/desktop-messages';
import {
  captureStatusChipClasses,
  captureStatusChipVariant,
  type CaptureUserStatus,
} from '../services/capture-user-status';
import { formatApproximateBytes } from '../services/desktop-formatting.service';
import {
  describeRowRequirement,
  installableSizeText,
  isReuseCheckActive,
  isUpdateRequirement,
  type RowRequirementState,
} from '../services/recognition-requirements';
import { OcrQueueStore } from '../services/ocr-queue.store';
import { RecognitionFeaturesStore } from '../services/recognition-features.store';

@Component({
  selector: 'app-ocr-page',
  templateUrl: './ocr-page.html',
  imports: [
    HlmButtonImports,
    HlmCardImports,
    HlmTableImports,
    InstallProgress,
    RouterLink,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class OcrPage {
  protected readonly features = inject(RecognitionFeaturesStore);
  protected readonly queue = inject(OcrQueueStore);
  protected readonly m = desktopMessages;

  private readonly manualSelection = signal<ReadonlySet<CaptureRequirementId> | null>(
    null,
  );

  constructor() {
    this.queue.attach();
  }

  protected readonly ocrRequirement = computed(() =>
    this.findInstallable('text-recognition'),
  );
  protected readonly asrRequirement = computed(() =>
    this.findInstallable('speech-recognition'),
  );
  protected readonly speakersRequirement = computed(() =>
    this.findInstallable('speaker-diarization'),
  );

  protected readonly selectedIds = computed<readonly CaptureRequirementId[]>(() => {
    const available = new Set(
      this.features.firstRunInstallableRequirements().map((u) => u.requirementId),
    );
    const manual = this.manualSelection();
    if (manual === null) {
      return available.has('text-recognition') ? ['text-recognition'] : [];
    }
    return [...manual].filter((id) => available.has(id));
  });

  protected readonly selectedSizeLabel = computed(() => {
    const ids = new Set(this.selectedIds());
    const requirements = this.features
      .firstRunInstallableRequirements()
      .filter((u) => ids.has(u.requirementId));
    const totalBytes = requirements.reduce(
      (sum, requirement) =>
        typeof requirement.downloadBytes === 'number' && requirement.downloadBytes > 0
          ? sum + requirement.downloadBytes
          : sum,
      0,
    );
    return formatApproximateBytes(totalBytes > 0 ? totalBytes : null);
  });

  protected readonly activeRunningInstallation = computed(() => {
    const active = this.features.activeInstallation();
    if (!active) return null;
    return active.status === 'queued' || active.status === 'running'
      ? active
      : null;
  });

  /** The running installation's status requests are failing and being retried. */
  protected readonly activeProgressUnavailable = computed(() => {
    const running = this.activeRunningInstallation();
    return running !== null && this.features.isProgressUnavailable(running.requirementId);
  });

  /** Shown from the click on: the start request takes a moment to answer. */
  protected readonly installProgressShown = computed(
    () =>
      this.activeRunningInstallation() !== null ||
      this.features.startingRequirementId() !== null,
  );

  protected readonly ocrReady = computed(() =>
    this.features.isFeatureReady('ocr'),
  );

  private readonly textRecognitionRequirement = computed(
    () =>
      this.features
        .requirements()
        .find((item) => item.requirementId === 'text-recognition') ?? null,
  );

  protected readonly ocrIsUpdate = computed(() =>
    isUpdateRequirement(this.textRecognitionRequirement()),
  );

  protected readonly ocrIsReuseChecking = computed(() =>
    isReuseCheckActive(
      this.textRecognitionRequirement(),
      this.features.installationFor?.('text-recognition') ?? null,
    ),
  );

  protected readonly ocrUpdateHint = computed(() => {
    const requirement = this.textRecognitionRequirement();
    if (!requirement) return null;
    return installableSizeText(
      requirement,
      formatApproximateBytes(requirement.downloadBytes),
      this.m(),
    );
  });

  protected readonly dropzoneHint = computed(() => {
    if (this.ocrReady()) return this.m().ocrDropSupported;
    if (this.ocrIsReuseChecking()) return this.m().installProgressChecking;
    if (this.ocrIsUpdate()) {
      return this.ocrUpdateHint() ?? this.m().ocrDropNotInstalledHint;
    }
    return this.m().ocrDropNotInstalledHint;
  });

  protected readonly canCancelActiveInstall = computed(() => {
    const running = this.activeRunningInstallation();
    if (!running) return false;
    const requirement = this.features
      .requirements()
      .find((item) => item.requirementId === running.requirementId);
    return !isReuseCheckActive(requirement, running);
  });

  protected rowRequirement(row: {
    readonly needsInstall: boolean;
    readonly installPercent: number | null;
  }): RowRequirementState {
    const size = this.queue.ocrSizeLabel();
    return describeRowRequirement({
      needsInstall: row.needsInstall,
      installPercent: row.installPercent,
      isReuseChecking: this.ocrIsReuseChecking(),
      isUpdate: this.ocrIsUpdate(),
      updateHint: this.ocrUpdateHint(),
      installProgressLabel: this.queue.ocrInstallLabel(),
      fallbackHint: this.m().ocrNeedsRequirement(size),
      installButtonLabel: size
        ? this.m().installWithSize(size)
        : this.m().offerInstall,
      messages: this.m(),
    });
  }

  protected rowInstallAriaLabel(fileName: string): string {
    return this.ocrIsUpdate()
      ? this.m().ocrUpdateNamed(fileName)
      : this.m().ocrInstallNamed(fileName);
  }

  protected chipClass(status: CaptureUserStatus): string {
    return captureStatusChipClasses(captureStatusChipVariant(status));
  }

  protected isSelected(requirementId: CaptureRequirementId): boolean {
    return this.selectedIds().includes(requirementId);
  }

  protected toggleRequirement(
    requirementId: CaptureRequirementId,
    checked: boolean,
  ): void {
    const next = new Set(this.selectedIds());
    if (checked) {
      next.add(requirementId);
      if (
        requirementId === 'speaker-diarization' &&
        this.asrRequirement() !== null
      ) {
        next.add('speech-recognition');
      }
    } else {
      next.delete(requirementId);
      if (requirementId === 'speech-recognition') {
        next.delete('speaker-diarization');
      }
    }
    this.manualSelection.set(next);
  }

  protected sizeFor(requirement: RuntimeRequirement | null): string | null {
    if (!requirement) return null;
    return (
      formatApproximateBytes(requirement.downloadBytes) ??
      (requirement.status === 'installable' && requirement.installStrategy === 'runtime-catalog'
        ? this.m().alreadyOnThisComputer
        : null)
    );
  }

  protected installSelected(): void {
    this.features.installFirstRunSelection(this.selectedIds());
  }

  protected dismiss(): void {
    this.features.dismissFirstRun();
  }

  protected chooseFiles(): void {
    this.queue.chooseFiles();
  }

  protected onPagesInput(event: Event): void {
    const input = event.target;
    if (input instanceof HTMLInputElement) this.queue.pageListText.set(input.value);
  }

  private findInstallable(
    requirementId: CaptureRequirementId,
  ): RuntimeRequirement | null {
    return (
      this.features
        .firstRunInstallableRequirements()
        .find((requirement) => requirement.requirementId === requirementId) ?? null
    );
  }
}
