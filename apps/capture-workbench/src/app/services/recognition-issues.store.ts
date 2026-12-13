import { computed, inject, Injectable, linkedSignal } from '@angular/core';
import { desktopMessages } from '../i18n/desktop-messages';
import { recognitionIssueView } from './recognition-issues';
import { ResultReviewStore } from './result-review.store';

/** Clips listed before the person asks for all of them. */
const FIRST_CLIPS = 5;

/** The clips to review of the recording open in `ResultReviewStore` (provided by `ResultPage`). */
@Injectable()
export class RecognitionIssuesStore {
  private readonly review = inject(ResultReviewStore);

  private readonly view = computed(() => recognitionIssueView(
    this.review.kind() === 'asr' ? this.review.detail()?.raw : undefined,
    desktopMessages(),
  ));
  /** Another document starts with the short list again. */
  private readonly allShown = linkedSignal({
    source: this.review.documentId,
    computation: () => false,
  });

  readonly total = computed(() => this.view().rows.length);
  readonly lineReasons = computed(() => this.view().lineReasons);
  readonly rows = computed(() =>
    this.allShown() ? this.view().rows : this.view().rows.slice(0, FIRST_CLIPS),
  );

  /**
   * The empty-result message when the page has nothing else to show. A recording
   * without text but with clips keeps its player, so a person can listen there.
   */
  readonly emptyPageMessage = computed(() =>
    this.total() === 0 ? this.review.emptyResultMessage() : null,
  );

  showAll(): void {
    this.allShown.set(true);
  }
}
