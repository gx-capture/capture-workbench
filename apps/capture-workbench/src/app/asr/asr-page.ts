import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
} from '@angular/core';
import { HlmButtonImports } from '@spartan-ng/helm/button';
import { HlmTableImports } from '@spartan-ng/helm/table';
import { EngineCard } from '../engine-card/engine-card';
import { InstallProgress } from '../engine-card/install-progress';
import { desktopMessages } from '../i18n/desktop-messages';
import {
  ASR_SPOKEN_LANGUAGES,
  type AsrQueueView,
  type AsrSpokenLanguage,
} from '../services/asr-queue';
import { AsrQueueStore } from '../services/asr-queue.store';
import { formatApproximateBytes } from '../services/desktop-formatting.service';
import { RecognitionFeaturesStore } from '../services/recognition-features.store';
import {
  highAccuracyUnitLabels,
  optionalUnitOffer,
  speakerUnitLabels,
  type OptionalUnitInstall,
  type OptionalUnitLabels,
  type OptionalUnitOffer,
} from '../services/optional-unit-offer';
import {
  describeRowRequirement,
  installableSizeText,
  isReuseCheckActive,
  isUpdateRequirement,
  type RowRequirementState,
} from '../services/recognition-requirements';

@Component({
  selector: 'app-asr-page',
  templateUrl: './asr-page.html',
  imports: [EngineCard, InstallProgress, HlmButtonImports, HlmTableImports],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AsrPage {
  protected readonly queue = inject(AsrQueueStore);
  protected readonly features = inject(RecognitionFeaturesStore);
  protected readonly m = desktopMessages;
  protected readonly languages = ASR_SPOKEN_LANGUAGES;

  constructor() {
    this.queue.attach();
  }

  private readonly speechRequirement = computed(
    () =>
      this.features
        .requirements()
        .find((item) => item.requirementId === 'speech-recognition') ?? null,
  );

  protected readonly speechIsUpdate = computed(() =>
    isUpdateRequirement(this.speechRequirement()),
  );

  protected readonly speechIsReuseChecking = computed(() =>
    isReuseCheckActive(
      this.speechRequirement(),
      this.features.installationFor('speech-recognition'),
    ),
  );

  private readonly speechUpdateHint = computed(() => {
    const requirement = this.speechRequirement();
    if (!requirement) return null;
    return installableSizeText(
      requirement,
      formatApproximateBytes(requirement.downloadBytes),
      this.m(),
    );
  });

  protected readonly installPanelTitle = computed(() => {
    if (this.speechIsReuseChecking()) return this.m().installProgressChecking;
    if (this.speechIsUpdate()) return this.m().asrUpdateTitle;
    return this.m().asrInstallTitle;
  });

  protected readonly installPanelHint = computed(() => {
    if (this.speechIsReuseChecking()) return this.m().asrCheckingHint;
    if (this.speechIsUpdate()) return this.m().asrUpdateHint;
    return this.m().asrInstallHint;
  });

  protected readonly emptyQueueHint = computed(() => {
    if (this.queue.speechReady()) return this.m().asrEmptyHintReady;
    if (this.speechIsReuseChecking()) return this.m().asrEmptyHintChecking;
    if (this.speechIsUpdate()) return this.m().asrEmptyHintUpdate;
    return this.m().asrEmptyHintInstall;
  });

  protected speakerInstallation() {
    return this.features.installationFor('speaker-diarization');
  }

  protected readonly speakerInstall = computed(() =>
    this.unitOffer(
      this.queue.optionalSpeakerInstall(),
      'speaker-diarization',
      speakerUnitLabels(this.m()),
    ),
  );

  protected highAccuracyInstallation() {
    return this.features.installationFor('speech-recognition-high-accuracy');
  }

  protected readonly highAccuracyInstall = computed(() =>
    this.unitOffer(
      this.queue.optionalHighAccuracyInstall(),
      'speech-recognition-high-accuracy',
      highAccuracyUnitLabels(this.m()),
    ),
  );

  private unitOffer(
    base: OptionalUnitInstall | null,
    requirementId: 'speaker-diarization' | 'speech-recognition-high-accuracy',
    labels: OptionalUnitLabels,
  ): OptionalUnitOffer | null {
    if (!base) return null;
    const requirement =
      this.features
        .requirements()
        .find((candidate) => candidate.requirementId === requirementId) ?? null;
    return optionalUnitOffer(
      base,
      { requirement, installation: this.features.installationFor(requirementId) },
      labels,
      this.m(),
    );
  }

  protected rowRequirement(
    row: Pick<AsrQueueView, 'needsInstall' | 'installPercent'>,
  ): RowRequirementState {
    return describeRowRequirement({
      needsInstall: row.needsInstall,
      installPercent: row.installPercent,
      isReuseChecking: this.speechIsReuseChecking(),
      isUpdate: this.speechIsUpdate(),
      updateHint: this.speechUpdateHint(),
      installProgressLabel: `${row.installPercent ?? 0}%`,
      fallbackHint: this.m().asrInstallTitle,
      installButtonLabel: this.m().offerInstall,
      messages: this.m(),
    });
  }

  protected rowInstallAriaLabel(fileName: string): string {
    return this.speechIsUpdate()
      ? this.m().asrUpdateNamed(fileName)
      : this.m().asrInstallNamed(fileName);
  }

  protected onLanguageChange(event: Event): void {
    const value = (event.target as HTMLSelectElement).value as AsrSpokenLanguage;
    this.queue.setSpokenLanguage(value);
  }

  protected onIdentifySpeakersChange(event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    this.queue.setIdentifySpeakers(checked);
  }

  protected chipClasses(status: AsrQueueView['userStatus']): string {
    switch (status) {
      case 'processing':
        return 'bg-secondary text-secondary-foreground';
      case 'done':
        return 'bg-muted text-secondary-foreground';
      case 'needs-attention':
        return 'bg-destructive/15 text-destructive';
      default:
        return 'border border-border text-muted-foreground';
    }
  }
}
