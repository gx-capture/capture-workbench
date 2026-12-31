import { CaptureRuntimeProtocolError } from './errors.js';
import { asRecord, assertExactFields, isSafeIntegerAtLeast } from './record-validation.js';

const MAX_UNWRITTEN_LINES = 10_000;

/** A point of the page: finite, not negative and inside the raster. */
export function assertInsideRaster(value: unknown, rasterValue: unknown, label: string): void {
  const point = asRecord(value, label);
  const raster = asRecord(rasterValue, 'OCR raster');
  assertExactFields(point, ['x', 'y'], label);
  const inside = (coordinate: unknown, limit: unknown): boolean =>
    typeof coordinate === 'number' &&
    Number.isFinite(coordinate) &&
    coordinate >= 0 &&
    coordinate <= (limit as number);
  if (!inside(point['x'], raster['width']) || !inside(point['y'], raster['height'])) {
    throw new CaptureRuntimeProtocolError(
      `Capture Runtime returned an ${label} that is not finite, non-negative and inside the raster.`,
    );
  }
}

/** The printed lines without writing: each inside the raster, at a place in the text of a box. */
export function validateUnwrittenLines(page: Record<string, unknown>): void {
  const lines = page['unwrittenLines'];
  if (lines === undefined) return;
  if (!Array.isArray(lines) || lines.length > MAX_UNWRITTEN_LINES) {
    throw new CaptureRuntimeProtocolError('Capture Runtime returned invalid OCR unwritten lines.');
  }
  if (lines.length > 0 && page['status'] !== 'recognized') {
    throw new CaptureRuntimeProtocolError('Only recognized OCR pages have unwritten lines.');
  }
  for (const value of lines) {
    const line = asRecord(value, 'OCR unwritten line');
    assertExactFields(line, ['start', 'end', 'textPosition'], 'OCR unwritten line');
    assertInsideRaster(line['start'], page['raster'], 'OCR line end');
    assertInsideRaster(line['end'], page['raster'], 'OCR line end');
    if (line['textPosition'] !== null) validateTextPosition(line['textPosition'], page['boxes']);
  }
}

function validateTextPosition(value: unknown, boxes: unknown): void {
  const position = asRecord(value, 'OCR text position');
  assertExactFields(position, ['boxIndex', 'offset'], 'OCR text position');
  const { boxIndex, offset } = position;
  const box: unknown =
    Array.isArray(boxes) && isSafeIntegerAtLeast(boxIndex, 0) ? boxes[boxIndex] : undefined;
  // Offsets count code points; the length of a string counts UTF-16 units.
  if (
    box === undefined ||
    !isSafeIntegerAtLeast(offset, 0) ||
    offset > Array.from((box as { readonly text: string }).text).length
  ) {
    throw new CaptureRuntimeProtocolError(
      'Capture Runtime OCR unwritten lines must stand in the text of a box of their page.',
    );
  }
}
