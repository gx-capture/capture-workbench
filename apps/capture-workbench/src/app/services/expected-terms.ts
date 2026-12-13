// Reads the terms a person expects in a recording, under the rules of the runtime contract.
import type { DesktopMessages } from '../i18n/desktop-messages';

const MAX_TERMS = 20;
/** Code points, as the runtime counts them. */
const MAX_TERM_LENGTH = 64;
/** Control characters, lone surrogates, and line and paragraph separators. */
const REFUSED_CHARACTER = /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u;

export type ExpectedTermsProblem =
  | { readonly kind: 'too-many'; readonly count: number }
  | { readonly kind: 'too-long' | 'refused-character'; readonly line: number };

export interface ExpectedTerms {
  /** Distinct terms in the order they were entered; usable only without a problem. */
  readonly terms: readonly string[];
  /** The first line that cannot be sent, else a list that is too long. */
  readonly problem: ExpectedTermsProblem | null;
}

/** One term per line. Blank lines and repeats are ignored. */
export function parseExpectedTerms(text: string): ExpectedTerms {
  const terms = new Set<string>();
  let problem: ExpectedTermsProblem | null = null;
  for (const [index, line] of text.split(/\r\n?|\n/u).entries()) {
    const term = line.trim();
    if (!term || terms.has(term)) continue;
    terms.add(term);
    problem ??= termProblem(term, index + 1);
  }
  if (terms.size > MAX_TERMS) problem ??= { kind: 'too-many', count: terms.size };
  return { terms: [...terms], problem };
}

function termProblem(term: string, line: number): ExpectedTermsProblem | null {
  if ([...term].length > MAX_TERM_LENGTH) return { kind: 'too-long', line };
  return REFUSED_CHARACTER.test(term) ? { kind: 'refused-character', line } : null;
}

/** Names the line or the count, never the term itself. */
export function expectedTermsProblemText(
  problem: ExpectedTermsProblem,
  messages: DesktopMessages,
): string {
  switch (problem.kind) {
    case 'too-many':
      return messages.asrTooManyTerms(problem.count);
    case 'too-long':
      return messages.asrTermTooLong(problem.line);
    case 'refused-character':
      return messages.asrTermInvalid(problem.line);
  }
}
