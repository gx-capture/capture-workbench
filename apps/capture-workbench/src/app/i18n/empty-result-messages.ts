import { desktopLocale } from './desktop-messages';

export function emptyResultText(recording: boolean): string {
  if (desktopLocale() === 'en') return recording ? 'No speech was recognized.' : 'No text was recognized.';
  return recording ? '沒有辨識到語音。' : '沒有辨識到文字。';
}
