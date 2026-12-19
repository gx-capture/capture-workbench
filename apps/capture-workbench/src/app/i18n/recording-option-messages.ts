import type { DesktopLocale } from './desktop-messages';

/** The choices for the recordings added next on the speech page, and what refuses or fails them. */
export interface RecordingOptionMessages {
  readonly asrLanguageLabel: string;
  readonly asrSpokenLanguage: Readonly<Record<'zh' | 'en' | 'ja', string>>;
  readonly asrSpeakersLabel: string;
  readonly asrSpeakersNoPartialHint: string;
  readonly asrTerms: string;
  readonly asrTermsHint: string;
  readonly asrTooManyTerms: (count: number) => string;
  readonly asrTermTooLong: (line: number) => string;
  readonly asrTermInvalid: (line: number) => string;
  readonly asrGpuOnly: string;
  readonly asrGpuOnlyHint: string;
  readonly asrGpuUnavailable: string;
  readonly asrMemoryExhausted: string;
}

export const RECORDING_OPTION_MESSAGES: Readonly<Record<DesktopLocale, RecordingOptionMessages>> = {
  'zh-TW': {
    asrLanguageLabel: '語言',
    asrSpokenLanguage: { zh: '中文', en: '英文', ja: '日文' },
    asrSpeakersLabel: '分辨說話者',
    asrSpeakersNoPartialHint: '分辨說話者時，要整段完成才看得到逐字稿。',
    asrTerms: '可能出現的詞彙',
    asrTermsHint: '人名、公司或專案名稱等，每行一個，最多 20 個。可提高寫對的機會，不保證每次都寫對。',
    asrTooManyTerms: (count) => `共有 ${count} 個不同的詞，最多 20 個。`,
    asrTermTooLong: (line) => `第 ${line} 行的詞超過 64 個字元。`,
    asrTermInvalid: (line) => `第 ${line} 行含有無法使用的字元，請重新輸入這個詞。`,
    asrGpuOnly: '只用 GPU 辨識',
    asrGpuOnlyHint: 'GPU 無法使用時直接失敗，不改用較慢的 CPU。',
    asrGpuUnavailable: 'GPU 無法使用，這段錄音沒有轉錄。請確認 GPU 可用後重新開始，或重新加入這段錄音並取消「只用 GPU 辨識」。',
    asrMemoryExhausted: '記憶體不足，這段錄音沒有轉錄。請關閉其他程式後按「重新開始」。',
  },
  en: {
    asrLanguageLabel: 'Language',
    asrSpokenLanguage: { zh: 'Chinese', en: 'English', ja: 'Japanese' },
    asrSpeakersLabel: 'Identify speakers',
    asrSpeakersNoPartialHint: 'When identifying speakers, the transcript appears once the full recording finishes.',
    asrTerms: 'Expected terms',
    asrTermsHint: 'Enter names of people, companies or projects, one per line, up to 20. This can improve spelling but does not guarantee it.',
    asrTooManyTerms: (count) => `You entered ${count} distinct terms. Use at most 20.`,
    asrTermTooLong: (line) => `The term on line ${line} exceeds 64 characters.`,
    asrTermInvalid: (line) => `Line ${line} contains an unsupported character. Please retype that term.`,
    asrGpuOnly: 'Use only the GPU for speech recognition',
    asrGpuOnlyHint: 'If the GPU is unavailable, transcription fails without switching to the slower CPU.',
    asrGpuUnavailable: 'The GPU was unavailable, so this recording was not transcribed. Check that the GPU is available and start again, or turn off “Use only the GPU for speech recognition” and add the recording again.',
    asrMemoryExhausted: 'There was not enough memory, so this recording was not transcribed. Close other programs, then choose Start again.',
  },
};
