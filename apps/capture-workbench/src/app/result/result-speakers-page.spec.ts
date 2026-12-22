import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import type { DesktopLibraryDetail } from '../contracts';
import { setDesktopLocale } from '../i18n/desktop-messages';
import type { ResultSpeakerView } from '../services/result-review';
import { ResultReviewStore } from '../services/result-review.store';
import { ResultSpeakersPage } from './result-speakers-page';

describe('ResultSpeakersPage', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  function setup(speakers: readonly ResultSpeakerView[]) {
    const store = {
      detail: signal<DesktopLibraryDetail | null>({
        documentId: 'b'.repeat(32),
        fileName: 'meeting.m4a',
        mediaType: 'audio/mp4',
        byteLength: 4096,
        createdAtMs: 100,
        updatedAtMs: 200,
        status: 'completed',
      }),
      hasResult: signal(true),
      statusText: signal('完成'),
      playbackUnavailableMessage: signal<string | null>(null),
      speakers: signal(speakers),
      nameSpeaker: vi.fn(),
      loadSource: vi.fn(),
      onMediaError: vi.fn(),
    };

    TestBed.configureTestingModule({
      imports: [ResultSpeakersPage],
      providers: [{ provide: ResultReviewStore, useValue: store }],
    });

    const fixture = TestBed.createComponent(ResultSpeakersPage);
    fixture.detectChanges();
    return { store, el: fixture.nativeElement as HTMLElement };
  }

  it('commits speaker names on Enter and blur, including clearing the name', () => {
    const { el, store } = setup([{ speakerId: 'sp1', displayName: 'Speaker', sampleUrl: null }]);
    const input = el.querySelector('[data-testid="result-speaker-input"]') as HTMLInputElement;
    expect(input.maxLength).toBe(100);
    expect(input.getAttribute('aria-label')).toBe('這位說話者的名字');
    input.value = 'Alice';
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    expect(store.nameSpeaker).toHaveBeenCalledWith('sp1', 'Alice');
    input.value = '';
    input.dispatchEvent(new Event('blur'));
    expect(store.nameSpeaker).toHaveBeenLastCalledWith('sp1', '');
  });

  it('renders speaker names and sample audio elements', () => {
    const { el, store } = setup([
      { speakerId: 'SPEAKER_00', displayName: '王律師', sampleUrl: 'blob:rec#t=1,3' },
    ]);

    const rows = el.querySelectorAll('[data-testid="result-speaker-row"]');
    expect(rows.length).toBe(1);
    expect(rows[0].querySelector('[data-testid="result-speaker-name"]')?.textContent?.trim()).toBe('王律師');
    const audio = rows[0].querySelector('[data-testid="result-speaker-sample"]') as HTMLAudioElement;
    expect(audio.getAttribute('preload')).toBe('none');
    expect(audio.getAttribute('src')).toBe('blob:rec#t=1,3');

    audio.dispatchEvent(new Event('error'));
    expect(store.onMediaError).toHaveBeenCalledWith('b'.repeat(32));
  });

  it('shows playbackUnavailableMessage when speaker sample cannot be played', () => {
    const store = {
      detail: signal<DesktopLibraryDetail | null>({
        documentId: 'b'.repeat(32),
        fileName: 'memo.amr',
        mediaType: 'audio/amr',
        byteLength: 4096,
        createdAtMs: 100,
        updatedAtMs: 200,
        status: 'completed',
      }),
      hasResult: signal(true),
      statusText: signal('完成'),
      playbackUnavailableMessage: signal<string | null>('這種格式無法在這裡播放，仍可查看逐字稿。'),
      speakers: signal<readonly ResultSpeakerView[]>([
        { speakerId: 'SPEAKER_00', displayName: '王律師', sampleUrl: null },
      ]),
      nameSpeaker: vi.fn(),
      loadSource: vi.fn(),
      onMediaError: vi.fn(),
    };

    TestBed.configureTestingModule({
      imports: [ResultSpeakersPage],
      providers: [{ provide: ResultReviewStore, useValue: store }],
    });

    const fixture = TestBed.createComponent(ResultSpeakersPage);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="result-speaker-sample"]')).toBeNull();
    expect(el.querySelector('[data-testid="result-speaker-no-sample"]')?.textContent?.trim()).toBe(
      '這種格式無法在這裡播放，仍可查看逐字稿。',
    );
  });

  it('shows an empty message when no speakers are present', () => {
    const { el } = setup([]);

    expect(el.querySelector('[data-testid="result-speakers-empty"]')?.textContent?.trim()).toBe(
      '這段錄音沒有標記說話者。',
    );
  });
});
