import assert from 'node:assert/strict';

interface PdfPageAnchor {
  readonly page: number;
  readonly text: string;
}

interface PdfPageSegment {
  readonly locator: { readonly kind: string; readonly page?: number };
  readonly text: string;
}

interface PdfPageExpectation {
  readonly pages: number;
  readonly anchors: readonly PdfPageAnchor[];
}

const maxPages = 500;

function normalizedText(value: string): string {
  return value.normalize('NFKC').replace(/\s+/gu, '');
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function parsePdfPageExpectationText(text: string): PdfPageExpectation {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error('PDF page expectation must contain valid JSON.');
  }
  if (!isRecord(value)) {
    throw new Error('PDF page expectation must be a JSON object.');
  }
  if (Object.keys(value).some((key) => !['schemaVersion', 'pages', 'anchors'].includes(key))) {
    throw new Error('PDF page expectation contains an unknown key.');
  }
  if (!('pages' in value) || !('anchors' in value)) {
    throw new Error('PDF page expectation needs both pages and anchors.');
  }
  const pages = value['pages'];
  if (
    !Number.isSafeInteger(pages) ||
    Number(pages) < 1 ||
    Number(pages) > maxPages
  ) {
    throw new Error(
      'PDF page expectation pages must be an integer from 1 through 500.',
    );
  }
  return { pages: Number(pages), anchors: parseAnchors(value['anchors'], Number(pages)) };
}

function parseAnchors(value: unknown, pages: number): PdfPageAnchor[] {
  if (!Array.isArray(value) || value.length === 0) {
    throw new Error('PDF page expectation anchors must be a non-empty array.');
  }
  return value.map((item) => {
    if (
      !isRecord(item) ||
      Object.keys(item).some((key) => key !== 'page' && key !== 'text') ||
      Number(item['page']) > pages ||
      !Number.isSafeInteger(item['page']) ||
      Number(item['page']) < 1 ||
      typeof item['text'] !== 'string' ||
      !item['text'].trim()
    ) {
      throw new Error(
        'PDF page expectation anchors need a page within the expected range and non-empty text.',
      );
    }
    return { page: Number(item['page']), text: item['text'].trim() };
  });
}

export function assertPdfPageCoverage(
  segments: readonly PdfPageSegment[],
  expectedPages: number,
  expectedAnchors: readonly PdfPageAnchor[],
): void {
  const pages = [
    ...new Set(
      segments.flatMap((segment) =>
        segment.locator.kind === 'page' &&
        Number.isSafeInteger(segment.locator.page)
          ? [Number(segment.locator.page)]
          : [],
      ),
    ),
  ].sort((left, right) => left - right);
  assert.deepEqual(
    pages,
    Array.from({ length: expectedPages }, (_item, index) => index + 1),
  );
  const textByPage = new Map<number, string>();
  for (const segment of segments) {
    const page = segment.locator.page;
    if (segment.locator.kind !== 'page' || !Number.isSafeInteger(page)) {
      continue;
    }
    textByPage.set(
      Number(page),
      `${textByPage.get(Number(page)) ?? ''}\n${segment.text}`,
    );
  }
  for (const page of pages) {
    assert.ok(
      normalizedText(textByPage.get(page) ?? '').length > 0,
      `Text-recognition output on page ${page} was empty.`,
    );
  }
  for (const anchor of expectedAnchors) {
    assert.ok(
      normalizedText(textByPage.get(anchor.page) ?? '').includes(
        normalizedText(anchor.text),
      ),
      `Text-recognition output on page ${anchor.page} did not contain its required semantic anchor.`,
    );
  }
}
