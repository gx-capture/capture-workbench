import { DESKTOP_MESSAGES } from '../i18n/desktop-messages';
import { expectedTermsProblemText, parseExpectedTerms } from './expected-terms';

describe('expected terms', () => {
  it('keeps the first of repeated terms after trimming and skips blank lines', () => {
    expect(parseExpectedTerms('  星潮 \r\n \n星潮\n　雲帆　')).toEqual({
      terms: ['星潮', '雲帆'], problem: null,
    });
    expect(parseExpectedTerms(' \n ')).toEqual({ terms: [], problem: null });
  });

  it('counts characters as code points, so a rare character counts once', () => {
    expect(parseExpectedTerms('𠮷'.repeat(64)).problem).toBeNull();
    expect(parseExpectedTerms('\n' + '𠮷'.repeat(65)).problem).toEqual({ kind: 'too-long', line: 2 });
  });

  it.each(['\t', '\u0080', ' ', ' ', '\ud800'])(
    'refuses a character the runtime refuses and names its line',
    (character) => {
      expect(parseExpectedTerms(`星潮\n星潮\n甲${character}乙`).problem)
        .toEqual({ kind: 'refused-character', line: 3 });
    },
  );

  it('allows 20 distinct terms and counts repeats once', () => {
    const lines = Array.from({ length: 20 }, (_, index) => `詞${index}`);
    expect(parseExpectedTerms([...lines, '詞0'].join('\n')).problem).toBeNull();
    expect(parseExpectedTerms([...lines, '詞20', '詞21'].join('\n')).problem)
      .toEqual({ kind: 'too-many', count: 22 });
  });

  it('reports the first line that cannot be sent before the length of the list', () => {
    const lines = Array.from({ length: 21 }, (_, index) => `詞${index}`);
    expect(parseExpectedTerms([...lines, '甲\t乙', '長'.repeat(65)].join('\n')).problem)
      .toEqual({ kind: 'refused-character', line: 22 });
  });

  it.each([
    ['zh-TW', ['共有 22 個不同的詞，最多 20 個。', '第 2 行的詞超過 64 個字元。', '第 3 行含有無法使用的字元，請重新輸入這個詞。']],
    ['en', ['You entered 22 distinct terms. Use at most 20.', 'The term on line 2 exceeds 64 characters.',
      'Line 3 contains an unsupported character. Please retype that term.']],
  ] as const)('explains every problem in %s', (locale, texts) => {
    const messages = DESKTOP_MESSAGES[locale];
    expect([
      expectedTermsProblemText({ kind: 'too-many', count: 22 }, messages),
      expectedTermsProblemText({ kind: 'too-long', line: 2 }, messages),
      expectedTermsProblemText({ kind: 'refused-character', line: 3 }, messages),
    ]).toEqual(texts);
  });
});
