import { TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';
import { setDesktopLocale } from '../i18n/desktop-messages';
import { InstallProgress } from './install-progress';

function render(
  installation: {
    progress: number;
    downloadedBytes?: number | null;
    downloadBytes?: number | null;
    installKind?: 'install' | 'update' | 'reuse' | null;
  } | null,
  checking = false,
) {
  const fixture = TestBed.createComponent(InstallProgress);
  fixture.componentRef.setInput('installation', installation);
  fixture.componentRef.setInput('checking', checking);
  fixture.detectChanges();
  const root = fixture.nativeElement as HTMLElement;
  const bar = root.querySelector('[data-testid="install-progress-bar"]') as HTMLElement;
  return {
    label: root.querySelector('[data-testid="install-progress-label"]')?.textContent?.trim(),
    phase: bar.getAttribute('data-phase'),
    now: bar.getAttribute('aria-valuenow'),
    name: bar.getAttribute('aria-label'),
    fill: (bar.firstElementChild as HTMLElement).style.transform,
    pulsing: (bar.firstElementChild as HTMLElement).classList.contains('animate-pulse'),
  };
}

describe('InstallProgress', () => {
  beforeEach(() => setDesktopLocale('zh-TW'));

  it('says it is preparing and shows no figure while the start request is in flight', () => {
    const view = render(null);
    expect(view.label).toBe('正在準備安裝…');
    expect(view.phase).toBe('preparing');
    expect(view.now).toBeNull();
    expect(view.pulsing).toBe(true);
  });

  it('shows installation progress without claiming a download when byte counts are absent', () => {
    const view = render({ progress: 0.4 });
    expect(view.label).toBe('正在安裝 40%');
    expect(view.now).toBe('40');
    expect(view.fill).toBe('scaleX(0.4)');
    expect(render({ progress: 1 }).label).toBe('正在安裝…');
  });

  it('shows the downloaded share as a figure and as the bar', () => {
    const view = render({ progress: 0.2, downloadedBytes: 370, downloadBytes: 1000 });
    expect(view.label).toBe('正在下載 37%');
    expect(view.phase).toBe('downloading');
    expect(view.now).toBe('37');
    expect(view.name).toBe('正在下載 37%');
    expect(view.fill).toBe('scaleX(0.37)');
    expect(view.pulsing).toBe(false);
  });

  it('says the download is complete once every byte has arrived, instead of staying at 100 %', () => {
    const view = render({ progress: 0.845, downloadedBytes: 1000, downloadBytes: 1000 });
    expect(view.label).toBe('下載完成，正在安裝…');
    expect(view.phase).toBe('installing');
    expect(view.now).toBeNull();
    expect(view.fill).toBe('scaleX(1)');
    expect(view.pulsing).toBe(true);
  });

  it('shows checking the engine for reuse installations and checking inputs in both locales', () => {
    const view = render({ progress: 0.4, installKind: 'reuse' });
    expect(view.label).toBe('正在確認引擎');
    expect(view.phase).toBe('overall');
    expect(view.now).toBe('40');

    setDesktopLocale('en');
    const enView = render(null, true);
    expect(enView.label).toBe('Checking the engine');
    expect(enView.phase).toBe('preparing');
    expect(enView.pulsing).toBe(true);
  });
});
