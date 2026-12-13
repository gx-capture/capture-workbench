import type { DesktopLocale } from './desktop-messages';

/** The clips to review on the result page of a recording. */
export interface RecognitionIssueMessages {
  readonly resultReviewClips: string;
  readonly resultReviewMark: string;
  readonly resultMissingWords: string;
  readonly resultRepeatedText: string;
  readonly resultCheckClip: string;
  /** Between two reasons of one clip or line. */
  readonly resultReasonSeparator: string;
  readonly resultUnknownPosition: string;
  readonly resultShowAllClips: (count: number) => string;
}

export const RECOGNITION_ISSUE_MESSAGES: Readonly<Record<DesktopLocale, RecognitionIssueMessages>> = {
  'zh-TW': {
    resultReviewClips: '建議核對的片段',
    resultReviewMark: '建議核對',
    resultMissingWords: '結尾可能缺字',
    resultRepeatedText: '有重複的文字，已收合',
    resultCheckClip: '這段建議核對',
    resultReasonSeparator: '；',
    resultUnknownPosition: '位置不明',
    resultShowAllClips: (count) => `顯示全部 ${count} 段`,
  },
  en: {
    resultReviewClips: 'Clips to review',
    resultReviewMark: 'Review',
    resultMissingWords: 'Words may be missing at the end',
    resultRepeatedText: 'Repeated text was collapsed',
    resultCheckClip: 'Check this clip',
    resultReasonSeparator: '; ',
    resultUnknownPosition: 'Unknown position',
    resultShowAllClips: (count) => `Show all ${count} clips`,
  },
};
