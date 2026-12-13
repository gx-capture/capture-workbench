// Projects the places where speech recognition had a problem for the result page.
import type { RawCapture } from '@gx-capture/capture-workbench-ui';
import type { DesktopMessages } from '../i18n/desktop-messages';
import { formatRecordingTime } from './recording-transcript';

type RecognitionIssue = NonNullable<RawCapture['recognitionIssues']>[number];

/** One clip a person should compare with the recording. */
export interface RecognitionIssueRow {
  /** Null when the runtime could not tell where the clip is. */
  readonly startMs: number | null;
  readonly timeLabel: string;
  /** Every problem of the clip, each named once. */
  readonly reason: string;
}

export interface RecognitionIssueView {
  /** One row for each place in the recording, in time order; an unknown place comes last. */
  readonly rows: readonly RecognitionIssueRow[];
  /** The reason beside each transcript line that overlaps a clip, by segment ID. */
  readonly lineReasons: ReadonlyMap<string, string>;
}

/** Results stored by earlier versions have no list, so they show no clips. */
export function recognitionIssueView(
  raw: RawCapture | undefined,
  messages: DesktopMessages,
): RecognitionIssueView {
  const issues = raw?.recognitionIssues ?? [];
  const lineReasons = new Map<string, string>();
  if (issues.length === 0) return { rows: [], lineReasons };
  for (const { segmentId, locator: line } of raw?.segments ?? []) {
    if (line.kind !== 'time') continue;
    const overlapping = issues.filter(({ locator }) =>
      locator && locator.startMs < line.endMs && locator.endMs > line.startMs);
    if (overlapping.length > 0) lineReasons.set(segmentId, joinReasons(overlapping, messages));
  }
  return { rows: issueRows(issues, messages), lineReasons };
}

function issueRows(
  issues: readonly RecognitionIssue[],
  messages: DesktopMessages,
): readonly RecognitionIssueRow[] {
  const clips = new Map<string, RecognitionIssue[]>();
  for (const issue of issues) {
    const { locator } = issue;
    const place = locator ? `${locator.startMs}-${locator.endMs}` : '';
    clips.set(place, [...(clips.get(place) ?? []), issue]);
  }
  return [...clips.values()]
    .map((clip) => ({ locator: clip[0].locator, reason: joinReasons(clip, messages) }))
    .sort((a, b) =>
      (a.locator?.startMs ?? Number.MAX_VALUE) - (b.locator?.startMs ?? Number.MAX_VALUE)
      || (a.locator?.endMs ?? 0) - (b.locator?.endMs ?? 0))
    .map(({ locator, reason }) => ({
      startMs: locator?.startMs ?? null,
      timeLabel: locator
        ? `${formatRecordingTime(locator.startMs)}–${formatRecordingTime(locator.endMs)}`
        : messages.resultUnknownPosition,
      reason,
    }));
}

function joinReasons(issues: readonly RecognitionIssue[], messages: DesktopMessages): string {
  const reasons = new Set(issues.map(({ code }) => issueReason(code, messages)));
  return [...reasons].join(messages.resultReasonSeparator);
}

/** A later runtime may name a problem this version does not know. */
function issueReason(code: string, messages: DesktopMessages): string {
  switch (code) {
    case 'generation_limit_reached':
      return messages.resultMissingWords;
    case 'repetition_stopped':
      return messages.resultRepeatedText;
    default:
      return messages.resultCheckClip;
  }
}
