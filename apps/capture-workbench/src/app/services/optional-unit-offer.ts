// How the speech page offers an optional unit (speaker identification, high-accuracy speech).
import type {
  RuntimeInstallation,
  RuntimeRequirement,
} from '@gx-capture/capture-workbench-ui';
import type { InstallationMessages } from '../i18n/installation-messages';
import { formatApproximateBytes } from './desktop-formatting.service';
import { installationProgress } from './installation-progress';
import {
  installableSizeText,
  isReuseCheckActive,
  isUpdateRequirement,
} from './recognition-requirements';

/** The words for one optional unit while it is offered, prepared, downloaded and installed. */
export interface OptionalUnitLabels {
  readonly install: (size: string | null) => string;
  readonly preparing: string;
  readonly installing: (percent: number) => string;
  readonly finishing: string;
  readonly update: string;
}

/** The unit's offer before the runtime's `installKind` is taken into account. */
export interface OptionalUnitInstall {
  readonly installing: boolean;
  readonly label: string;
}

/** What the speech page shows for an optional unit that is not installed. */
export interface OptionalUnitOffer extends OptionalUnitInstall {
  /** A `reuse` check: progress with 「正在確認引擎」 and no button. */
  readonly checking: boolean;
  /** The download an `update` needs, shown beside its button. */
  readonly sizeText: string | null;
  readonly ariaLabel: string | null;
}

/** The install button's label, or the progress line while the unit installs. */
export function optionalUnitInstall(
  requirement: RuntimeRequirement,
  installation: RuntimeInstallation | null,
  labels: OptionalUnitLabels,
): OptionalUnitInstall {
  const installing =
    installation?.status === 'queued' || installation?.status === 'running';
  if (!installing) {
    return {
      installing,
      label: labels.install(formatApproximateBytes(requirement.downloadBytes)),
    };
  }
  const progress = installationProgress(installation);
  return {
    installing,
    label:
      progress.phase === 'preparing'
        ? labels.preparing
        : progress.phase === 'installing'
          ? labels.finishing
          : labels.installing(progress.percent),
  };
}

/** The offer with a `reuse` check or an `update` replacing the first-install wording. */
export function optionalUnitOffer(
  base: OptionalUnitInstall,
  unit: {
    readonly requirement: RuntimeRequirement | null;
    readonly installation: RuntimeInstallation | null;
  },
  labels: Pick<OptionalUnitLabels, 'update'>,
  messages: Pick<
    InstallationMessages,
    'installProgressChecking' | 'updateAvailableWithSize' | 'alreadyOnThisComputer'
  >,
): OptionalUnitOffer {
  const { requirement, installation } = unit;
  if (isReuseCheckActive(requirement, installation)) {
    return {
      installing: true,
      checking: true,
      label: messages.installProgressChecking,
      sizeText: null,
      ariaLabel: null,
    };
  }
  if (!base.installing && requirement && isUpdateRequirement(requirement)) {
    return {
      installing: false,
      checking: false,
      label: labels.update,
      sizeText: installableSizeText(
        requirement,
        formatApproximateBytes(requirement.downloadBytes),
        messages,
      ),
      ariaLabel: labels.update,
    };
  }
  return { ...base, checking: false, sizeText: null, ariaLabel: null };
}

/** Speaker identification, which marks who said each segment. */
export function speakerUnitLabels(messages: InstallationMessages): OptionalUnitLabels {
  return {
    install: messages.asrInstallSpeakers,
    preparing: messages.asrPreparingSpeakers,
    installing: messages.asrInstallingSpeakers,
    finishing: messages.asrFinishingSpeakers,
    update: messages.asrUpdateSpeakers,
  };
}

/** The larger speech model, which runs only with the GPU speech recognition content. */
export function highAccuracyUnitLabels(messages: InstallationMessages): OptionalUnitLabels {
  return {
    install: messages.asrInstallHighAccuracy,
    preparing: messages.asrPreparingHighAccuracy,
    installing: messages.asrInstallingHighAccuracy,
    finishing: messages.asrFinishingHighAccuracy,
    update: messages.asrUpdateHighAccuracy,
  };
}
