import { computed, signal, type Signal } from '@angular/core';
import type { DesktopLibraryDetail } from '../contracts';
import { desktopMessages } from '../i18n/desktop-messages';

/** Whole-file playback stays bounded until large-recording playback is available. */
export const MAX_PLAYBACK_BYTES = 50 * 1024 * 1024;

export function playbackUnavailable(byteLength: number): boolean {
  return byteLength > MAX_PLAYBACK_BYTES;
}

/** Whether the opened recording can be played here, and the sentence to show when it cannot. */
export class RecordingPlayback {
  private readonly failedDocumentId = signal<string | null>(null);

  constructor(private readonly recording: Signal<DesktopLibraryDetail | null>) {}

  readonly unavailableMessage = computed<string | null>(() => {
    const recording = this.recording();
    if (!recording) return null;
    if (playbackUnavailable(recording.byteLength)) {
      return desktopMessages().largeRecordingPlaybackUnavailable;
    }
    return this.failedDocumentId() === recording.documentId
      ? desktopMessages().unplayableRecordingPlaybackUnavailable
      : null;
  });

  readonly unavailable = computed(() => this.unavailableMessage() !== null);

  /** WMA shares its container media type with WMV but carries no picture. */
  readonly isVideo = computed(() => {
    const recording = this.recording();
    if (!recording?.mediaType.startsWith('video/')) return false;
    return !/\.wma$/iu.test(recording.fileName);
  });

  /** The media element is the judge of the format: a local blob fails only when it cannot be played. */
  reportFailure(documentId: string): void {
    this.failedDocumentId.set(documentId);
  }

  reset(): void {
    this.failedDocumentId.set(null);
  }
}
