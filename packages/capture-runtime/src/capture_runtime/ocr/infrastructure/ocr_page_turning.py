"""Bring the positions of a page that was put upright back to the page as given.

A turn is the number of degrees the given page is turned clockwise. Recognition, reading
order and the vertical reader work on the upright picture; the result leaves the adapter
in the coordinates of the page as given, so hosts and the contract see no turn.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from capture_runtime.ocr.domain import UnwrittenLine
from capture_runtime.ocr.infrastructure.ocr_composite_regions import CompositeSplit
from capture_runtime.ocr.infrastructure.ocr_page_result import (
    OcrLayoutEvidence,
    OcrRegion,
    OcrTextResult,
)

Point = tuple[float, float]
Size = tuple[int, int]
Box = tuple[float, float, float, float]


def turn_points(points: Iterable[Point], size: Size, turn: int) -> tuple[Point, ...]:
    """Where points of a picture of this size lie after it is turned clockwise."""

    width, height = size
    if turn == 0:
        return tuple(points)
    if turn == 90:
        return tuple((height - y, x) for x, y in points)
    if turn == 180:
        return tuple((width - x, height - y) for x, y in points)
    if turn == 270:
        return tuple((y, width - x) for x, y in points)
    raise ValueError("A page turn must be 0, 90, 180 or 270 degrees.")


def turn_box(box: Box, size: Size, turn: int) -> Box:
    (a, b), (c, d) = turn_points(((box[0], box[1]), (box[2], box[3])), size, turn)
    return min(a, c), min(b, d), max(a, c), max(b, d)


def _turn_regions(regions: tuple[OcrRegion, ...], size: Size, turn: int) -> tuple[OcrRegion, ...]:
    return tuple(
        replace(region, polygon=turn_points(region.polygon, size, turn)) for region in regions
    )


def _turn_split(split: CompositeSplit, size: Size, turn: int) -> CompositeSplit:
    """The cut and the raster intervals are measured in the line's own crop and stay."""

    first, second = split.children
    gaps = split.supporting_band_gaps
    if turn != 270:
        # Intervals along the columns: from the top of the upright picture, which is the
        # right side of a page turned by 90 degrees, and the left side of one by 270.
        height = size[1]
        gaps = tuple((height - end, height - start) for start, end in gaps)
    return replace(
        split,
        children=(
            replace(first, polygon=turn_points(first.polygon, size, turn)),
            replace(second, polygon=turn_points(second.polygon, size, turn)),
        ),
        supporting_band_gaps=gaps,
    )


def _turn_layout(layout: OcrLayoutEvidence, size: Size, turn: int) -> OcrLayoutEvidence:
    plan = layout.reading_plan
    articles = tuple(
        replace(article, bbox=turn_box(article.bbox, size, turn)) for article in plan.articles
    )
    return replace(
        layout,
        reading_plan=replace(plan, articles=articles),
        splits=tuple(_turn_split(split, size, turn) for split in layout.splits),
        parent_regions=_turn_regions(layout.parent_regions, size, turn),
    )


def _turn_lines(
    lines: tuple[UnwrittenLine, ...], size: Size, turn: int
) -> tuple[UnwrittenLine, ...]:
    """Each line keeps its start in reading direction, as a box keeps the order of its corners."""

    return tuple(
        replace(line, start=start, end=end)
        for line in lines
        for start, end in [turn_points((line.start, line.end), size, turn)]
    )


def result_as_given(result: OcrTextResult, turn: int) -> OcrTextResult:
    """The result of the upright picture, with every position on the page as given."""

    if turn == 0:
        return result
    if result.raster_width is None or result.raster_height is None:
        raise ValueError("The upright picture of a turned page has no size.")
    size = result.raster_width, result.raster_height
    width, height = size if turn == 180 else size[::-1]
    layout = result.layout_evidence
    return replace(
        result,
        regions=_turn_regions(result.regions, size, turn),
        unwritten_lines=_turn_lines(result.unwritten_lines, size, turn),
        raster_width=width,
        raster_height=height,
        layout_evidence=None if layout is None else _turn_layout(layout, size, turn),
        page_turn=turn,
    )


__all__ = ["result_as_given", "turn_box", "turn_points"]
