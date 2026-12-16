"""Read side-by-side panes in turn, preserving detector order within each pane."""

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

GUTTER = 1.5  # Both panes contribute padding. Smaller gaps can be within a row.
RUNNING = 4  # Exclude times, read marks, badges and short labels beside a message.
FACING = 3  # One or two pairs of lines can coincide by chance.
SPREAD = 0.25  # A single card or header clusters its lines in a short stretch.
LEVEL = 0.25  # Cells of one grid row share top and bottom this closely, in line heights.


@dataclass(frozen=True, slots=True)
class AnalysisBox:
    slot: int
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


def _row_count(boxes: Sequence[AnalysisBox]) -> int:
    """Group centers within half a median line height of the first in each row."""
    tolerance = median(b.h for b in boxes) / 2
    count = 0
    first = -float("inf")
    for center in sorted(b.cy for b in boxes):
        if center - first >= tolerance:
            first = center
            count += 1
    return count


def _facing(left: list[AnalysisBox], right: list[AnalysisBox], unit: float) -> tuple[int, float]:
    """Count distinct rows on both sides so fragments cannot inflate the count.

    A grid row does not count. Its cells (answer choices, form fields, table
    cells) are level with each other and more than GUTTER apart, and it holds
    a third cell besides the two that face each other. Such a row continues
    across the strip, so it is no sign of panes.
    """
    sides = [[b for b in side if b.w > RUNNING * unit] for side in (left, right)]

    def cells(a: AnalysisBox, b: AnalysisBox) -> bool:
        level = abs(a.y0 - b.y0) <= LEVEL * unit and abs(a.y1 - b.y1) <= LEVEL * unit
        return level and max(a.x0, b.x0) - min(a.x1, b.x1) > GUTTER * unit

    def beside(a: AnalysisBox, b: AnalysisBox) -> bool:
        if cells(a, b) and any(cells(a, c) and cells(b, c) for side in sides for c in side):
            return False
        return min(a.y1, b.y1) - max(a.y0, b.y0) > min(a.h, b.h) / 2

    met = [
        [a for a in own if any(beside(a, b) for b in other)] for own, other in (sides, sides[::-1])
    ]
    if not all(met):
        return 0, 0
    spread = max(b.y1 for side in met for b in side) - min(b.y0 for side in met for b in side)
    return min(_row_count(side) for side in met), spread


def _free_run(
    blocked: list[tuple[float, float]], top: float, bottom: float
) -> tuple[float, float, float]:
    """Find the longest clear stretch, preferring the later one on ties."""
    start, run = top, (0.0, top, top)
    for y0, y1 in [*sorted(blocked), (bottom, bottom)]:
        run = max(run, (y0 - start, start, y0))
        start = max(start, y1)
    return run


def _pane_gutter(
    boxes: Sequence[AnalysisBox], top: float, bottom: float
) -> tuple[float, float, float] | None:
    """Choose the largest clear area with sustained running text on both sides."""
    unit = median(b.h for b in boxes)
    area = 0.0
    best = None
    for x in sorted({b.x0 for b in boxes}):
        beside = [b for b in boxes if b.x0 < x]
        for bank in sorted({b.x1 for b in beside if b.x1 < x}, reverse=True):
            length, start, end = _free_run(
                [(b.y0, b.y1) for b in beside if b.x1 > bank], top, bottom
            )
            # Window bars may cross the gutter, but most of its height must be
            # clear. Widening it further can only shorten the free stretch.
            if length * 2 <= bottom - top:
                break
            width = x - bank
            if width <= GUTTER * unit or width * length <= area:
                continue
            inside = [b for b in boxes if start < b.cy < end]
            count, spread = _facing(
                [b for b in inside if b.x0 < x], [b for b in inside if b.x0 >= x], unit
            )
            if count >= FACING and spread > SPREAD * length:
                area = width * length
                best = x, start, end
    return best


def pane_order(
    boxes: Sequence[AnalysisBox], top: float, bottom: float
) -> tuple[tuple[int, ...], int]:
    """Return source slots and the number of gutters, including nested splits."""
    if not boxes:
        return (), 0
    gutter = _pane_gutter(boxes, top, bottom)
    if gutter is None:
        return tuple(b.slot for b in boxes), 0
    x, start, end = gutter
    before = [b.slot for b in boxes if b.cy <= start]
    after = [b.slot for b in boxes if b.cy >= end]
    inside = [b for b in boxes if start < b.cy < end]
    left, left_count = pane_order([b for b in inside if b.x0 < x], start, end)
    right, right_count = pane_order([b for b in inside if b.x0 >= x], start, end)
    return (*before, *left, *right, *after), 1 + left_count + right_count
