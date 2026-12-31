"""Find the printed horizontal lines beside text that have nothing written on them.

A blank to fill in, the line of a form field, the rule above a footnote and a rule of a
table look alike, so this module only says where such lines are. The recognized text, its
boxes and their order are read and never changed; what a line is for is the host's decision.

The thresholds were measured on 1,335 exam pages, 240 drawn pages and 291 public pages
(``.agents/RESEARCH/printed-blanks-2026-12-31.md``). They are constants and no part of the
OCR profile: the profile states what is recognized and how, and a new profile id would ask
every host to download the models again for the same text.

Imported only by the OCR worker, when a page is read: numpy and OpenCV are required.
"""

from __future__ import annotations

import importlib
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from heapq import heapify, heappop, heappush
from statistics import median
from typing import Any

from capture_runtime.contracts import MAX_UNWRITTEN_LINES
from capture_runtime.ocr.domain import PageRegion, TextPosition, UnwrittenLine
from capture_runtime.ocr.infrastructure.ocr_alignment import AlignmentRecord

cv2: Any = importlib.import_module("cv2")
np: Any = importlib.import_module("numpy")

# Lengths are multiples of the height of the text box beside the line, so that neither the
# scale of the page nor its type size changes the rule.
#
# A shorter line is a dash, a hyphen or a stroke of a character.
MINIMUM_LENGTH = 1.3
# Pixels. Smaller letters blur into bars that look like lines.
MINIMUM_TEXT = 12
# A thicker bar is a drawing or a redaction. Three pixels are always allowed: a hair line of
# small print is that thick after scanning.
MAXIMUM_THICKNESS, HAIR_LINE = 0.2, 3.0
# Height gained for each unit of length: a page scanned a little askew, and no slanted stroke.
MAXIMUM_SLOPE = 0.09
# How far below the foot of the text a line lies (negative: above it).
AT_FOOT = (-0.25, 0.2)
# The gap between a line and the text it belongs to, and between two lines of one row, where
# a sign that was not recognized may stand between them.
REACH, ROW_REACH = 2.5, 5.0
# What stands on a line reaches into this height above it; what hangs from it, as the sides
# of a frame or the next cells of a table do, shows in this height below it.
CLEAR_ABOVE, CLEAR_BELOW = 0.65, 0.2
# Up to this share of the length may be specks of the scan.
SPECKS = 0.03
# The faint rest of ink at the end of a line, and a letter that touches it. Ink that goes on
# further makes the line a piece of a longer rule.
MAXIMUM_REST, ONE_LETTER = 0.4, 1.3
# How much darker than its surroundings ink is, and the palest trace of it, in grey levels,
# and the least of both in multiples of the noise of the paper.
INK, PALE = 14, 6
INK_ABOVE_NOISE, PALE_ABOVE_NOISE = 4.5, 3.5
# The side of the square that counts as the surroundings, in pixels.
SURROUNDINGS = 41
# A box that is tilted further belongs to a drawing.
MAXIMUM_TILT = 0.12
# How far the foot of a text box may lie from a line on the same row.
SAME_ROW = 0.45
# The recognizer lays a box this much taller than wide on its side: its text is vertical.
VERTICAL_TEXT = 1.5


@dataclass(frozen=True, slots=True)
class _Stroke:
    left: float
    right: float
    left_y: float
    right_y: float
    thickness: float

    @property
    def length(self) -> float:
        return self.right - self.left

    def y(self, x: float) -> float:
        share = (min(max(x, self.left), self.right) - self.left) / max(self.length, 1)
        return self.left_y + share * (self.right_y - self.left_y)

    def fits(self, height: float) -> bool:
        """Long and thin enough for text of this height."""
        thickest = max(HAIR_LINE, MAXIMUM_THICKNESS * height)
        return self.length >= MINIMUM_LENGTH * height and self.thickness <= thickest


@dataclass(frozen=True, slots=True)
class _TextBox:
    left: float
    right: float
    bottom: float
    height: float
    slope: float

    @classmethod
    def of(cls, polygon: Sequence[tuple[float, float]]) -> _TextBox:
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = polygon
        top, bottom = (y0 + y1) / 2, (y2 + y3) / 2
        # The tilt of a box of one or two characters says nothing.
        slope = (y1 - y0) / (x1 - x0) if x1 - x0 > 2 * abs(bottom - top) else 0.0
        return cls(min(x0, x3), max(x1, x2), bottom, bottom - top, slope)

    @property
    def readable(self) -> bool:
        wide = self.right - self.left >= 0.6 * self.height
        return wide and self.height >= MINIMUM_TEXT and abs(self.slope) < MAXIMUM_TILT

    def bottom_at(self, x: float) -> float:
        return self.bottom + self.slope * (x - (self.left + self.right) / 2)

    def holds(self, stroke: _Stroke) -> bool:
        x = (stroke.left + stroke.right) / 2
        bottom = self.bottom_at(x)
        return self.left < x < self.right and bottom - self.height < stroke.y(x) < bottom

    def beside(self, stroke: _Stroke) -> bool:
        """The stroke continues this line of text, or lies at the foot of its box."""
        x = min(max((self.left + self.right) / 2, stroke.left), stroke.right)
        below = stroke.y(x) - self.bottom_at(x)
        apart = max(stroke.left - self.right, self.left - stroke.right)
        return (
            stroke.fits(self.height)
            and AT_FOOT[0] * self.height <= below <= AT_FOOT[1] * self.height
            and apart <= REACH * self.height
        )


class _Picture:
    """The ink of one page, as far as the rule asks for it."""

    def __init__(self, gray: Any) -> None:
        self._gray = gray
        self._noise = self._noise_of(gray)
        self.ink = self._darker(gray, max(INK, INK_ABOVE_NOISE * self._noise))

    @staticmethod
    def _noise_of(gray: Any) -> float:
        """The noise of the paper as a standard deviation; a drawn page has none."""
        part = gray[::3, ::3].copy()
        if part.shape[1] < 2:
            return 0.0
        steps = cv2.absdiff(part[:, 1:], part[:, :-1])
        # The median, from a count of the 256 levels: sorting takes ten times as long.
        up_to = cv2.calcHist([steps], [0], None, [256], [0, 256]).ravel().cumsum(dtype=float)
        middles = np.searchsorted(up_to, [(steps.size - 1) // 2, steps.size // 2], side="right")
        return 1.4826 * float(middles.mean()) / 2**0.5

    @staticmethod
    def _darker(gray: Any, levels: float) -> Any:
        """Where a picture is this much darker than its surroundings."""
        method, kind = cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV
        return cv2.adaptiveThreshold(gray, 255, method, kind, SURROUNDINGS, levels)

    def strokes(self, height: float) -> list[_Stroke]:
        """The thin horizontal strokes of the page, from left to right."""
        run = np.ones((1, max(9, round(0.5 * height))), np.uint8)
        flat = cv2.morphologyEx(self.ink, cv2.MORPH_OPEN, run)
        _, labels, stats, _ = cv2.connectedComponentsWithStats(flat, connectivity=8)
        wide, high = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
        thin = (wide >= 3 * high) & (high <= 0.25 * height + MAXIMUM_SLOPE * wide)
        thin &= wide >= 0.3 * height
        thin[0] = False  # the paper
        found = []
        for label in np.flatnonzero(thin):
            x, y, w, h, area = map(int, stats[label])
            left_y = right_y = y + (h - 1) / 2
            if area < w * h:  # not a level bar
                end = max(1, min(w // 4, 12))
                own = labels[y : y + h, x : x + w] == label
                left_y = y + float(np.nonzero(own[:, :end])[0].mean())
                right_y = y + float(np.nonzero(own[:, -end:])[0].mean())
            found.append(_Stroke(x, x + w, left_y, right_y, area / w))
        return sorted(found, key=lambda stroke: stroke.left)

    def unwritten_part(self, stroke: _Stroke, height: float, shortest: float) -> _Stroke | None:
        """The line without the letter that touches one of its ends; None if it is written on."""
        left, right = int(stroke.left), int(stroke.right)
        low = int(min(stroke.left_y, stroke.right_y) - max(2, stroke.thickness)) - 1
        high = max(0, int(low - CLEAR_ABOVE * height))
        if low <= high:
            return None
        zone = self.ink[high:low, left:right].any(0)
        trim = int(min(0.2 * height, stroke.length / 6))
        written = np.flatnonzero(zone[trim : len(zone) - trim]) + trim
        if len(written) <= SPECKS * len(zone) + 1:
            return stroke
        if stroke.length < shortest:
            return None  # A bar of a character. Pages of text and charts have thousands.
        # A letter at an end stands from there on; a word in the middle has the line around it.
        letter, gap = ONE_LETTER * height, 0.2 * height
        first, last = int(written[0]), int(written[-1])
        if last < letter and _reaches_the_end(zone[: last + 1], gap):
            left += last + 1
        elif len(zone) - 1 - first < letter and _reaches_the_end(zone[first:][::-1], gap):
            right = left + first
        else:
            return None
        return replace(
            stroke, left=left, right=right, left_y=stroke.y(left), right_y=stroke.y(right)
        )

    def is_printed_line(self, stroke: _Stroke, height: float) -> bool:
        """Nothing hangs from the line, and it is no piece of a longer rule."""
        top = int(max(stroke.left_y, stroke.right_y) + max(2, stroke.thickness)) + 2
        bottom = top + max(2, int(CLEAR_BELOW * height))
        zone = self.ink[top:bottom, int(stroke.left) : int(stroke.right)].any(0)
        clear = np.count_nonzero(zone) <= SPECKS * len(zone) + 1
        return bool(clear) and self._ends(stroke, height)

    def _ends(self, stroke: _Stroke, height: float) -> bool:
        """Also the faintest ink around the line ends with it, but for a letter at one end."""
        # Only ink that goes on for more than a letter decides: a part of the page is enough.
        margin = int(ONE_LETTER * height) + 3
        top = int(min(stroke.left_y, stroke.right_y))
        bottom = int(max(stroke.left_y, stroke.right_y)) + 2
        left, right = int(stroke.left), int(stroke.right)
        x0, y0 = max(0, left - margin), max(0, top - margin)
        labels, stats = self._pale_parts(x0, y0, right + margin, bottom + margin)
        near = labels[max(0, top - 1) - y0 : bottom - y0, left - x0 : right - x0]
        counts = np.bincount(near[near > 0])
        if not len(counts):
            return True
        x, _, w, h, _ = map(int, stats[counts.argmax()])
        before, after = stroke.left - x0 - x, x0 + x + w - stroke.right
        tall = h - abs(stroke.right_y - stroke.left_y) - stroke.thickness
        rest = MAXIMUM_REST * height
        if max(before, after) > rest:
            return min(before, after) <= rest and max(before, after, tall) <= ONE_LETTER * height
        return tall <= rest

    def _pale_parts(self, x0: int, y0: int, x1: int, y1: int) -> tuple[Any, Any]:
        """The connected parts of the faintest ink in a part of the page."""
        # What surrounds the outermost pixels belongs to their measure.
        edge = SURROUNDINGS // 2
        left, top = max(0, x0 - edge), max(0, y0 - edge)
        gray = np.ascontiguousarray(self._gray[top : y1 + edge, left : x1 + edge])
        pale = self._darker(gray, max(PALE, PALE_ABOVE_NOISE * self._noise))
        pale = np.ascontiguousarray(pale[y0 - top : y1 - top, x0 - left : x1 - left])
        _, labels, stats, _ = cv2.connectedComponentsWithStats(pale, connectivity=8)
        return labels, stats


def _reaches_the_end(zone: Any, gap: float) -> bool:
    """Ink stands from the end of the line on, without a wider gap than inside a letter."""
    return bool(np.diff(np.flatnonzero(zone), prepend=0).max() <= gap)


def _joined(strokes: Sequence[_Stroke], height: float) -> list[_Stroke]:
    """The pieces of one printed line, broken by the scan or by the gaps of a typeface."""
    result: list[_Stroke] = []
    # The lines that end at each level, so that a stroke is compared with its neighbours only.
    ends: defaultdict[int, list[int]] = defaultdict(list)
    for stroke in strokes:
        level = int(stroke.left_y)
        near = (i for y in range(level - 3, level + 4) for i in ends.get(y, ()))
        for i in sorted(near, reverse=True):
            before = result[i]
            gap = stroke.left - before.right
            if -2 <= gap <= max(2, 0.08 * height) and abs(stroke.left_y - before.right_y) <= 2:
                ends[int(before.right_y)].remove(i)
                thickness = max(before.thickness, stroke.thickness)
                result[i] = replace(
                    stroke, left=before.left, left_y=before.left_y, thickness=thickness
                )
                break
        else:
            i = len(result)
            result.append(stroke)
        ends[int(stroke.right_y)].append(i)
    return result


def _same_row(stroke: _Stroke, other: _Stroke, height: float) -> bool:
    left, right = (other, stroke) if other.left < stroke.left else (stroke, other)
    level = abs(left.right_y - right.left_y) <= 0.15 * height
    return level and right.left - left.right <= ROW_REACH * height


def _with_their_rows(
    beside_text: dict[_Stroke, float],
    apart: Sequence[_Stroke],
    printed: Callable[[_Stroke, float], bool],
) -> list[_Stroke]:
    """Add the lines far from the text that stand in a row with one beside it.

    The smallest text comes first: a line that several texts reach is measured with the
    smallest, from whichever side its row begins.
    """
    found: dict[_Stroke, float] = {}
    waiting = [
        (height, index, stroke) for index, (stroke, height) in enumerate(beside_text.items())
    ]
    heapify(waiting)
    judged: set[tuple[_Stroke, float]] = set()
    while waiting:
        height, _, stroke = heappop(waiting)
        if stroke in found:
            continue
        found[stroke] = height
        for other in apart:
            if other in found or (other, height) in judged or not other.fits(height):
                continue
            if not _same_row(other, stroke, height):
                continue
            judged.add((other, height))
            if printed(other, height):
                heappush(waiting, (height, len(beside_text) + len(judged), other))
    return list(found)


def _strokes_beside_text(gray: Any, boxes: Sequence[_TextBox]) -> list[_Stroke]:
    boxes = [box for box in boxes if box.readable]
    if not boxes:
        return []
    height = median(box.height for box in boxes)
    picture = _Picture(gray)
    shortest = MINIMUM_LENGTH * min(box.height for box in boxes)
    parts = [
        part
        for stroke in picture.strokes(height)
        if (part := picture.unwritten_part(stroke, height, shortest)) is not None
    ]
    beside_text: dict[_Stroke, float] = {}
    apart = []
    # A letter cut off at the start moves a line to the right.
    for stroke in _joined(sorted(parts, key=lambda part: part.left), height):
        if stroke.length < shortest:
            continue
        # Inside a box, a line at another height is part of a character or strikes it out.
        if not all(box.beside(stroke) for box in boxes if box.holds(stroke)):
            continue
        heights = [box.height for box in boxes if box.beside(stroke)]
        if not heights:
            apart.append(stroke)
        elif picture.is_printed_line(stroke, min(heights)):
            beside_text[stroke] = min(heights)
    return _with_their_rows(beside_text, apart, picture.is_printed_line)


def _character_middles(
    region: PageRegion, box: _TextBox, record: AlignmentRecord | None
) -> list[float]:
    """Where the characters of a text line stand on the page, as recognition read them."""
    count = len(region.text)
    if record is None or record.rotated_90:
        # Without the reading, as if all characters were equally wide.
        return [box.left + (box.right - box.left) * (i + 0.5) / count for i in range(count)]
    (left, _), (right, _) = region.polygon[:2]
    # From the time steps of the recognizer to shares of the width of the line.
    step = record.batch_width / record.time_steps / record.resize_content_width
    middles = [
        left + (right - left) * min(1, (run.start + run.end) / 2 * step)
        for run in record.runs
        for _ in run.token
    ]
    leading = len(record.text) - len(record.text.lstrip())
    return middles[leading : leading + count]


def _text_position(
    stroke: _Stroke,
    regions: Sequence[PageRegion],
    boxes: Sequence[_TextBox | None],
    records: dict[tuple[str, tuple[tuple[float, float], ...]], AlignmentRecord],
) -> TextPosition | None:
    """The place in the text of the row: inside a box, else after the text on the left."""
    middle = (stroke.left + stroke.right) / 2
    before: list[tuple[float, int]] = []
    after: list[tuple[float, int]] = []
    for index, box in enumerate(boxes):
        if box is None or box.height <= 0:
            continue
        x = min(max(middle, box.left), box.right)
        if abs(stroke.y(x) - box.bottom_at(x)) > SAME_ROW * box.height:
            continue
        if box.left <= middle <= box.right:
            region = regions[index]
            middles = _character_middles(region, box, records.get((region.text, region.polygon)))
            return TextPosition(index, sum(place < middle for place in middles))
        if box.right < middle:
            before.append((middle - box.right, index))
        else:
            after.append((box.left - middle, index))
    if before:
        index = min(before)[1]
        return TextPosition(index, len(regions[index].text))
    return TextPosition(min(after)[1], 0) if after else None


def _is_vertical(region: PageRegion, box: _TextBox) -> bool:
    return len(region.text) > 1 and box.height >= VERTICAL_TEXT * (box.right - box.left)


def _in_text_order(line: UnwrittenLine) -> tuple[float, ...]:
    position = line.text_position
    if position is None:
        return 1, line.start[1], line.start[0]
    return 0, position.region_index, position.offset, line.start[0]


def find_unwritten_lines(
    gray: Any,
    regions: Sequence[PageRegion],
    records: Sequence[AlignmentRecord] | None = None,
) -> tuple[UnwrittenLine, ...]:
    """The unwritten lines of an upright page, given its grey picture and its text in order."""
    # A text line that was cut into two boxes is vertical and has other corners.
    boxes = [
        _TextBox.of(region.polygon) if len(region.polygon) == 4 else None for region in regions
    ]
    horizontal = [
        None if box is None or _is_vertical(region, box) else box
        for region, box in zip(regions, boxes, strict=True)
    ]
    strokes = _strokes_beside_text(gray, [box for box in horizontal if box is not None])
    if len(strokes) > MAX_UNWRITTEN_LINES:
        # Not a part of them, which a host would take for all.
        return ()
    known = {(record.text.strip(), record.polygon): record for record in records or ()}
    lines = [
        UnwrittenLine(
            (stroke.left, stroke.left_y),
            (stroke.right, stroke.right_y),
            _text_position(stroke, regions, horizontal, known),
        )
        for stroke in strokes
    ]
    return tuple(sorted(lines, key=_in_text_order))


__all__ = ["find_unwritten_lines"]
