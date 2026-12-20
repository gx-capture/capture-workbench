import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
} from '@angular/core';
import { desktopMessages } from '../i18n/desktop-messages';
import {
  installationProgress,
  installationProgressLabel,
  type InstallationProgressSource,
} from '../services/installation-progress';

/**
 * The progress of one requirement's installation: a line that says what is happening
 * and a bar. The bar shows the downloaded share while downloading and pulses
 * while there is no figure to show (before the download size is known, and
 * while the downloaded requirement is being installed).
 */
@Component({
  selector: 'app-install-progress',
  templateUrl: './install-progress.html',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class InstallProgress {
  /** The running installation; `null` while its start request is in flight. */
  readonly installation = input<InstallationProgressSource | null>(null);
  /** True when verifying an existing engine (`reuse`) rather than downloading/installing. */
  readonly checking = input(false);
  /** Status requests are failing and being retried: the progress shown is the last known one. */
  readonly retrying = input(false);

  protected readonly m = desktopMessages;

  protected readonly progress = computed(() =>
    installationProgress(this.installation()),
  );
  protected readonly isChecking = computed(
    () => this.checking() || this.installation()?.installKind === 'reuse',
  );
  protected readonly label = computed(() =>
    this.isChecking()
      ? this.m().installProgressChecking
      : installationProgressLabel(this.progress(), desktopMessages()),
  );
  protected readonly determinate = computed(
    () => this.progress().phase === 'downloading' || this.progress().phase === 'overall',
  );
  /** A short stub before the download starts, the full bar once it is done. */
  protected readonly fill = computed(() => {
    const progress = this.progress();
    if (progress.phase === 'preparing') return 0.08;
    if (progress.phase === 'installing') return 1;
    return progress.percent / 100;
  });
}
