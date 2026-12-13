import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import type { DesktopLibraryDetail } from '../contracts';
import { setDesktopLocale } from '../i18n/desktop-messages';
import { RecognitionIssuesStore } from './recognition-issues.store';
import type { ResultKind } from './result-review';
import { ResultReviewStore } from './result-review.store';

describe('RecognitionIssuesStore', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  function setup(count: number) {
    const locator = { kind: 'time', startMs: 0, endMs: 1000 } as const;
    const review = {
      documentId: signal('a'.repeat(32)),
      kind: signal<ResultKind>('asr'),
      emptyResultMessage: signal<string | null>(null),
      detail: signal({
        raw: {
          segments: [{ segmentId: 'first', text: '海', order: 0, locator }],
          recognitionIssues: Array.from({ length: count }, (_, index) => ({
            code: index === count - 1 ? 'repetition_stopped' : 'generation_limit_reached',
            locator: { ...locator, startMs: index * 100 },
          })),
        },
      } as unknown as DesktopLibraryDetail),
    };
    TestBed.configureTestingModule({
      providers: [RecognitionIssuesStore, { provide: ResultReviewStore, useValue: review }],
    });
    return { store: TestBed.inject(RecognitionIssuesStore), review };
  }

  it('lists five clips until all are asked for, and starts short again for another document', () => {
    const { store, review } = setup(6);
    expect(store.total()).toBe(6);
    expect(store.rows()).toHaveLength(5);
    // The mark of a line also covers the clip that is not listed yet.
    expect(store.lineReasons().get('first')).toBe('結尾可能缺字；有重複的文字，已收合');
    store.showAll();
    expect(store.rows()).toHaveLength(6);
    review.documentId.set('b'.repeat(32));
    expect(store.rows()).toHaveLength(5);
  });

  it('keeps the page of a recording without text while it has a clip to review', () => {
    const { store, review } = setup(1);
    review.emptyResultMessage.set('沒有辨識到語音。');
    expect(store.emptyPageMessage()).toBeNull();
    // Clips belong to recordings only: a document without text shows the message alone.
    review.kind.set('ocr');
    expect(store.emptyPageMessage()).toBe('沒有辨識到語音。');
  });

  it('lists nothing for a document', () => {
    const { store, review } = setup(2);
    review.kind.set('ocr');
    expect(store.total()).toBe(0);
    expect(store.lineReasons().size).toBe(0);
  });
});
