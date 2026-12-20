import type { DesktopLocale } from './desktop-messages';

export interface InstallationMessages {
  readonly alreadyOnThisComputer: string;
  readonly installingProgress: (percent: number) => string;
  readonly downloadingProgress: (percent: number) => string;
  readonly installProgressPreparing: string;
  readonly installProgressRetrying: string;
  readonly installProgressInstalling: string;
  // How an engine is offered, by the runtime's `installKind`: an `update` replaces an
  // installed engine with a new version; a `reuse` check only verifies installed files.
  readonly offerUpdate: string;
  readonly updateAvailable: string;
  readonly updateAvailableWithSize: (size: string) => string;
  readonly updateDownloadSize: (size: string) => string;
  readonly installProgressChecking: string;
  readonly ocrUpdateNamed: (name: string) => string;
  readonly asrUpdateNamed: (name: string) => string;
  readonly asrUpdateTitle: string;
  readonly asrUpdateSpeakers: string;
  readonly asrCheckingHint: string;
  readonly asrUpdateHint: string;
  readonly asrEmptyHintUpdate: string;
  readonly asrEmptyHintChecking: string;
}

export const INSTALLATION_MESSAGES: Readonly<Record<DesktopLocale, InstallationMessages>> = {
  'zh-TW': {
    alreadyOnThisComputer: '已在這台電腦上，不需下載',
    installingProgress: (percent) => percent === 100 ? '正在安裝…' : `正在安裝 ${percent}%`,
    downloadingProgress: (percent) => `正在下載 ${percent}%`,
    installProgressPreparing: '正在準備安裝…',
    installProgressRetrying: '暫時無法取得安裝進度，持續重試中。',
    installProgressInstalling: '下載完成，正在安裝…',
    offerUpdate: '更新',
    updateAvailable: '有新版本',
    updateAvailableWithSize: (size) =>
      `有新版本，需下載${size.startsWith('約') ? size : `約 ${size}`}`,
    updateDownloadSize: (size) =>
      `需下載${size.startsWith('約') ? size : `約 ${size}`}`,
    installProgressChecking: '正在確認引擎',
    ocrUpdateNamed: (name) => `更新文字辨識以處理 ${name}`,
    asrUpdateNamed: (name) => `更新語音辨識以處理 ${name}`,
    asrUpdateTitle: '先更新語音辨識',
    asrUpdateSpeakers: '更新說話者辨識',
    asrCheckingHint: '確認期間其他功能照常可用。',
    asrUpdateHint: '更新期間其他功能照常可用。',
    asrEmptyHintUpdate: '更新完成後，拖曳錄音或影片到這裡，或按「選擇檔案」。',
    asrEmptyHintChecking: '確認完成後，拖曳錄音或影片到這裡，或按「選擇檔案」。',
  },
  en: {
    alreadyOnThisComputer: 'Already on this computer, no download needed',
    installingProgress: (percent) => percent === 100 ? 'Installing…' : `Installing ${percent}%`,
    downloadingProgress: (percent) => `Downloading ${percent}%`,
    installProgressPreparing: 'Preparing installation…',
    installProgressRetrying: 'Installation progress is temporarily unavailable. Still trying.',
    installProgressInstalling: 'Download complete, installing…',
    offerUpdate: 'Update',
    updateAvailable: 'Update available',
    updateAvailableWithSize: (size) =>
      `A new version is available; about ${size.startsWith('~') ? size.slice(1) : size} to download`,
    updateDownloadSize: (size) =>
      `About ${size.startsWith('~') ? size.slice(1) : size} to download`,
    installProgressChecking: 'Checking the engine',
    ocrUpdateNamed: (name) => `Update text recognition for ${name}`,
    asrUpdateNamed: (name) => `Update speech recognition for ${name}`,
    asrUpdateTitle: 'Update speech recognition first',
    asrUpdateSpeakers: 'Update speaker identification',
    asrCheckingHint: 'Other features stay usable while the engine is checked.',
    asrUpdateHint: 'Other features stay usable during the update.',
    asrEmptyHintUpdate: 'Once updated, drag recordings or videos here or click Choose files.',
    asrEmptyHintChecking: 'Once the engine is checked, drag recordings or videos here or click Choose files.',
  },
};
