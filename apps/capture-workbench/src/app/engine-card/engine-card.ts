import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  output,
} from '@angular/core';
import {
  CAPTURE_UNIT_GUIDES,
  type CaptureRequirementId,
  type RuntimeInstallation,
  type RuntimeRequirement,
} from '@gx-capture/capture-workbench-ui';
import { HlmButtonImports } from '@spartan-ng/helm/button';
import { HlmCardImports } from '@spartan-ng/helm/card';
import { desktopLocale, desktopMessages } from '../i18n/desktop-messages';
import { formatApproximateBytes } from '../services/desktop-formatting.service';
import {
  installableSizeText,
  isReuseCheckActive,
  isUpdateRequirement,
  isVisibleInstallFailure,
} from '../services/recognition-requirements';
import { InstallProgress } from './install-progress';

/**
 * Displays one recognition requirement: its model guide facts from
 * `CAPTURE_UNIT_GUIDES`, formatted download size from the runtime requirement,
 * explicit install consent button with size, byte-based progress with cancel,
 * and retry after failure.
 */
@Component({
  selector: 'app-engine-card',
  templateUrl: './engine-card.html',
  imports: [HlmButtonImports, HlmCardImports, InstallProgress],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class EngineCard {
  readonly requirement = input.required<RuntimeRequirement>();
  readonly installation = input<RuntimeInstallation | null>(null);
  readonly installing = input(false);
  /** The start request for this requirement is in flight: progress shows with the click. */
  readonly starting = input(false);
  readonly optional = input(false);
  /** Status requests for this installation are failing and being retried. */
  readonly retrying = input(false);

  readonly install = output<CaptureRequirementId>();
  readonly cancelInstall = output<string>();
  readonly retry = output<CaptureRequirementId>();

  protected readonly m = desktopMessages;
  private readonly locale = desktopLocale;

  protected readonly guide = computed(
    () => CAPTURE_UNIT_GUIDES[this.locale()][this.requirement().requirementId],
  );
  protected readonly sizeLabel = computed(() =>
    formatApproximateBytes(this.requirement().downloadBytes),
  );
  /** Where the size was. Nothing left to fetch would otherwise leave a hole. */
  protected readonly sizeText = computed(() =>
    installableSizeText(this.requirement(), this.sizeLabel(), this.m()),
  );
  protected readonly isUpdate = computed(() =>
    isUpdateRequirement(this.requirement()),
  );
  protected readonly installLabel = computed(() =>
    this.isUpdate()
      ? this.m().offerUpdate
      : this.m().installWithSize(this.sizeLabel()),
  );
  protected readonly isRunning = computed(() => {
    const status = this.installation()?.status;
    return status === 'queued' || status === 'running';
  });
  protected readonly isFailed = computed(() =>
    isVisibleInstallFailure(this.requirement(), this.installation()),
  );
  protected readonly isReuseChecking = computed(() =>
    isReuseCheckActive(this.requirement(), this.installation()),
  );
  protected readonly canCancel = computed(
    () => this.isRunning() && !this.isReuseChecking(),
  );
  /** The installation whose progress is shown; none yet while the start request is in flight. */
  protected readonly runningInstallation = computed(() =>
    this.isRunning() ? this.installation() : null,
  );
  protected readonly showsProgress = computed(
    () => this.isRunning() || this.starting() || this.isReuseChecking(),
  );
}
