import type { DesktopLocale } from './desktop-messages';

export interface InstallationMessages {
  readonly alreadyOnThisComputer: string;
  readonly installingProgress: (percent: number) => string;
  readonly downloadingProgress: (percent: number) => string;
  readonly installProgressPreparing: string;
  readonly installProgressRetrying: string;
  readonly installProgressInstalling: string;
}

export const INSTALLATION_MESSAGES: Readonly<Record<DesktopLocale, InstallationMessages>> = {
  'zh-TW': {
    alreadyOnThisComputer: '已在這台電腦上，不需下載',
    installingProgress: (percent) => percent === 100 ? '正在安裝…' : `正在安裝 ${percent}%`,
    downloadingProgress: (percent) => `正在下載 ${percent}%`,
    installProgressPreparing: '正在準備安裝…',
    installProgressRetrying: '暫時無法取得安裝進度，持續重試中。',
    installProgressInstalling: '下載完成，正在安裝…',
  },
  en: {
    alreadyOnThisComputer: 'Already on this computer, no download needed',
    installingProgress: (percent) => percent === 100 ? 'Installing…' : `Installing ${percent}%`,
    downloadingProgress: (percent) => `Downloading ${percent}%`,
    installProgressPreparing: 'Preparing installation…',
    installProgressRetrying: 'Installation progress is temporarily unavailable. Still trying.',
    installProgressInstalling: 'Download complete, installing…',
  },
};
