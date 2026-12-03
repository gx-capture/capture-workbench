import { defer, map, of, switchMap, take, throwError, type Observable } from 'rxjs';
import type { CaptureDocument, RawCapture } from '@gx-capture/capture-workbench-ui';
import { buildOcrEvidence, type OcrEvidenceExpectedIdentity } from '../contracts';
import { desktopMessages } from '../i18n/desktop-messages';
import type { DesktopCaptureOperation, DesktopRuntimeClientService } from './desktop-runtime-client.service';

/** The error of a terminal status the Workbench does not accept for a document. */
export function unsupportedTerminalStatus(status: string): Error {
  return new Error(`Capture Runtime returned unsupported terminal status: ${status}`);
}

/**
 * The Workbench structures documents itself, so the runtime completes a
 * document capture only when recognition found no text: its document then has
 * no blocks. A completed document with blocks is refused.
 */
function readEmptyCompletedResult(
  runtime: DesktopRuntimeClientService,
  operation: DesktopCaptureOperation,
): Observable<{ raw: RawCapture | null; result: CaptureDocument }> {
  return defer(() => runtime.getResult(operation.captureId)).pipe(
    take(1),
    switchMap((terminal) => terminal.result.blocks.length === 0
      ? of({ raw: terminal.raw, result: terminal.result })
      : throwError(() => unsupportedTerminalStatus(operation.status))),
  );
}

/** Read and verify the OCR result before the host stores its terminal outcome. */
export function readOcrCaptureResult(
  runtime: DesktopRuntimeClientService,
  operation: DesktopCaptureOperation,
  expected: OcrEvidenceExpectedIdentity,
  requestedPages: readonly number[] | null,
) {
  const rawResult$: Observable<{ raw: RawCapture | null; result: CaptureDocument | undefined }> = operation.status === 'completed'
    ? readEmptyCompletedResult(runtime, operation)
    : defer(() => runtime.getRaw(operation.captureId)).pipe(map((raw) => ({ raw, result: undefined })));
  return rawResult$.pipe(
    take(1),
    switchMap(({ raw, result }) => raw
      ? runtime.getOcr(operation.captureId).pipe(take(1), map((projection) => ({ raw, result, projection })))
      : throwError(() => new Error(desktopMessages().missingRawResult))),
    switchMap(({ raw, result, projection }) => {
      if (projection.status !== 'completed' || projection.pages.some((page) => page.status === 'failed')) {
        return throwError(() => new Error('Capture Runtime OCR checkpoint is not complete.'));
      }
      return buildOcrEvidence({ projection, expected, requestedPages })
        .pipe(map((ocrEvidence) => ({ raw, result, ocrEvidence })));
    }),
  );
}
