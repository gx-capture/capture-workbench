import type { RawCapture } from '@gx-capture/capture-workbench-ui';
import { DESKTOP_MESSAGES } from '../i18n/desktop-messages';
import { recognitionIssueView } from './recognition-issues';

const zh = DESKTOP_MESSAGES['zh-TW'];
const time = (startMs: number, endMs: number) => ({ kind: 'time', startMs, endMs });

/** Two lines: s1 from 1 s to 2 s, s2 from 2 s to 3 s. */
function recording(recognitionIssues?: readonly unknown[]): RawCapture {
  return {
    segments: [
      { segmentId: 's1', order: 0, text: '甲', locator: time(1000, 2000) },
      { segmentId: 's2', order: 1, text: '乙', locator: time(2000, 3000) },
    ],
    recognitionIssues,
  } as unknown as RawCapture;
}

describe('recognition issues', () => {
  it('shows nothing for a result without the list or without issues', () => {
    const empty = { rows: [], lineReasons: new Map() };
    expect(recognitionIssueView(undefined, zh)).toEqual(empty);
    expect(recognitionIssueView(recording(), zh)).toEqual(empty);
    expect(recognitionIssueView(recording([]), zh)).toEqual(empty);
  });

  it('lists clips in time order, unknown places last, and a later code with the general reason', () => {
    const { rows } = recognitionIssueView(recording([
      { code: 'repetition_stopped', locator: null },
      { code: 'a_later_code', locator: time(2000, 3000) },
      { code: 'generation_limit_reached', locator: time(1000, 2000) },
      { code: 'generation_limit_reached', locator: null },
    ]), zh);
    expect(rows).toEqual([
      { startMs: 1000, timeLabel: '0:01–0:02', reason: '結尾可能缺字' },
      { startMs: 2000, timeLabel: '0:02–0:03', reason: '這段建議核對' },
      { startMs: null, timeLabel: '位置不明', reason: '有重複的文字，已收合；結尾可能缺字' },
    ]);
  });

  it('shows one row for one place with every reason, and the shorter of two clips that start together first', () => {
    const { rows } = recognitionIssueView(recording([
      { code: 'repetition_stopped', locator: time(1000, 3000) },
      { code: 'generation_limit_reached', locator: time(1000, 2000) },
      { code: 'repetition_stopped', locator: time(1000, 2000) },
    ]), zh);
    expect(rows).toEqual([
      { startMs: 1000, timeLabel: '0:01–0:02', reason: '結尾可能缺字；有重複的文字，已收合' },
      { startMs: 1000, timeLabel: '0:01–0:03', reason: '有重複的文字，已收合' },
    ]);
  });

  it('marks only the lines a clip overlaps, not the ones it touches', () => {
    const marked = (startMs: number, endMs: number) => [...recognitionIssueView(recording([
      { code: 'generation_limit_reached', locator: time(startMs, endMs) },
    ]), zh).lineReasons.keys()];
    expect(marked(0, 1000)).toEqual([]);
    expect(marked(0, 1001)).toEqual(['s1']);
    expect(marked(1999, 2000)).toEqual(['s1']);
    expect(marked(2000, 2001)).toEqual(['s2']);
    expect(marked(1999, 2001)).toEqual(['s1', 's2']);
    expect(marked(3000, 4000)).toEqual([]);
  });

  it('names each reason of a line once', () => {
    const { lineReasons } = recognitionIssueView(recording([
      { code: 'generation_limit_reached', locator: time(1000, 1500) },
      { code: 'generation_limit_reached', locator: time(1500, 2000) },
      { code: 'repetition_stopped', locator: time(1500, 2000) },
      { code: 'repetition_stopped', locator: null },
    ]), zh);
    expect(lineReasons).toEqual(new Map([['s1', '結尾可能缺字；有重複的文字，已收合']]));
  });

  it('has the same texts in English', () => {
    const { rows, lineReasons } = recognitionIssueView(recording([
      { code: 'generation_limit_reached', locator: time(1000, 2000) },
      { code: 'repetition_stopped', locator: null },
      { code: 'a_later_code', locator: null },
    ]), DESKTOP_MESSAGES.en);
    expect(rows.map(({ timeLabel, reason }) => [timeLabel, reason])).toEqual([
      ['0:01–0:02', 'Words may be missing at the end'],
      ['Unknown position', 'Repeated text was collapsed; Check this clip'],
    ]);
    expect([...lineReasons.values()]).toEqual(['Words may be missing at the end']);
  });
});
