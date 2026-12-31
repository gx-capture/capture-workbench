"""Printed lines with nothing written on them: the rule, on drawn pages. No OCR models."""

from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
import pytest

from capture_runtime.ocr.domain import PageRegion, TextPosition, UnwrittenLine
from capture_runtime.ocr.infrastructure import ocr_unwritten_lines
from capture_runtime.ocr.infrastructure.ocr_alignment import AlignmentRecord, CtcRun
from capture_runtime.ocr.infrastructure.ocr_unwritten_lines import find_unwritten_lines

FOOT = 124


@pytest.fixture
def page() -> Any:
    return np.full((400, 900), 255, np.uint8)


def _write(page: Any, left: int, right: int, foot: int = FOOT, text: str = "") -> PageRegion:
    """Letters of 20 pixels as upright bars, and the region recognition returns for them."""
    bars = range(left, right - 6, 12)
    for x in bars:
        page[foot - 20 : foot, x : x + 5] = 0
    corners = ((-2, -22), (2, -22), (2, 2), (-2, 2))
    polygon = tuple(
        (float(x + dx), float(foot + dy))
        for x, (dx, dy) in zip((left, right, right, left), corners, strict=True)
    )
    return PageRegion(text or "x" * len(bars), 0.9, polygon)


def _rule(page: Any, left: int, right: int, y: int = FOOT + 1, ink: int = 0) -> None:
    page[y : y + 2, left:right] = ink


def _box(page: Any, left: int, top: int, right: int, bottom: int) -> None:
    for y in (top, bottom):
        _rule(page, left, right, y)
    for x in (left, right - 2):
        page[top : bottom + 2, x : x + 2] = 0


def _near(value: float) -> Any:
    return pytest.approx(value, abs=2)


def _spans(lines: tuple[UnwrittenLine, ...]) -> list[tuple[Any, Any]]:
    return [(_near(line.start[0]), _near(line.end[0])) for line in lines]


def _positions(lines: tuple[UnwrittenLine, ...]) -> list[tuple[int, int] | None]:
    return [
        None
        if line.text_position is None
        else (line.text_position.region_index, line.text_position.offset)
        for line in lines
    ]


def _record(region: PageRegion, middles: list[int], text: str | None = None) -> AlignmentRecord:
    """What recognition observed of one line: the time step in which it read each character."""
    (left, top), (right, _), (_, bottom), _ = region.polygon
    width, height = int(right - left), int(bottom - top)
    text = text or region.text
    runs = tuple(
        CtcRun(middle - 2 - int(left), middle + 2 - int(left), 1, token, i, i + 1, 0.9, 0.9)
        for i, (middle, token) in enumerate(zip(middles, text, strict=True))
    )
    return AlignmentRecord(
        detector_slot=0,
        polygon=region.polygon,
        crop_width=width,
        crop_height=height,
        pre_rotation_width=width,
        pre_rotation_height=height,
        rotated_90=False,
        source_to_rect=((1.0, 0.0, -left), (0.0, 1.0, -top), (0.0, 0.0, 1.0)),
        blank_intervals=(),
        resize_content_width=width,
        normalized_width=width,
        # The batch is padded for a longer line: a step is one pixel all the same.
        batch_width=2 * width,
        time_steps=2 * width,
        text=text,
        confidence=0.9,
        runs=runs,
    )


def test_lines_between_and_after_texts_stand_after_the_text_on_their_left(page: Any) -> None:
    regions = [
        _write(page, 100, 200, text="before"),
        _write(page, 400, 500, text="after"),
        _write(page, 100, 500, 200, "the next line"),
    ]
    _rule(page, 220, 290)
    _rule(page, 310, 380)
    _rule(page, 520, 600)
    lines = find_unwritten_lines(page, regions)
    assert _spans(lines) == [(220, 290), (310, 380), (520, 600)]
    assert _positions(lines) == [(0, 6), (0, 6), (1, 5)]
    assert lines[0].start[1] == lines[0].end[1] == _near(FOOT + 2)


def test_a_line_before_the_first_text_of_its_row_stands_at_its_start(page: Any) -> None:
    regions = [_write(page, 100, 300, 60), _write(page, 200, 300)]
    _rule(page, 100, 180)
    assert _positions(find_unwritten_lines(page, regions)) == [(1, 0)]


def test_a_line_inside_a_box_stands_where_recognition_read_its_neighbours(page: Any) -> None:
    # The letters are not equally far apart, so shares of the box would name another place.
    left, right = _write(page, 100, 150), _write(page, 260, 500)
    _rule(page, 165, 245)
    polygon = (left.polygon[0], right.polygon[1], right.polygon[2], left.polygon[3])
    # The second character takes two UTF-16 units, but it is one.
    region = PageRegion("a𠮷cd" + "e" * 20, 0.9, polygon)
    middles = [*range(102, 150, 12), *range(262, 500, 12)]
    record = _record(region, middles, region.text)
    assert _positions(find_unwritten_lines(page, [region], [record])) == [(0, 4)]
    # The box without the space that recognition read before its text.
    record = _record(region, [99, *middles], " " + region.text)
    assert _positions(find_unwritten_lines(page, [region], [record])) == [(0, 4)]
    # Without the reading, the share of the box is all there is.
    assert _positions(find_unwritten_lines(page, [region])) == [(0, 6)]


@pytest.mark.parametrize("read", [True, False])
def test_a_row_of_lines_with_a_star_between_them(page: Any, read: bool) -> None:
    regions = [_write(page, 100, 200, text="before")]
    for left in (220, 310, 490):
        _rule(page, left, left + 70)
    # The star stands on its own line, which is therefore written on.
    _rule(page, 400, 470)
    page[FOOT - 18 : FOOT - 2, 427:443] = 0
    if read:
        star = ((425.0, 102.0), (445.0, 102.0), (445.0, 126.0), (425.0, 126.0))
        regions.append(PageRegion("★", 0.9, star))
    regions.append(_write(page, 580, 700, text="after"))
    lines = find_unwritten_lines(page, regions)
    assert _spans(lines) == [(220, 290), (310, 380), (490, 560)]
    assert _positions(lines) == [(0, 6), (0, 6), (1, 1) if read else (0, 6)]


def test_a_line_far_from_the_text_belongs_to_the_row_of_a_line_beside_it(page: Any) -> None:
    regions = [_write(page, 100, 200, text="Name")]
    _rule(page, 600, 700)
    assert find_unwritten_lines(page, regions) == ()
    for left in (220, 340, 460):
        _rule(page, left, left + 80)
    assert _spans(find_unwritten_lines(page, regions))[-1] == (600, 700)


def test_lines_that_are_written_on_or_part_of_something_are_not_reported(page: Any) -> None:
    regions = [_write(page, 100, 300), _write(page, 100, 300, 200), _write(page, 600, 700, 330)]
    _rule(page, 100, 300)  # an underlined word
    _rule(page, 100, 300, 188)  # a word struck out
    _rule(page, 330, 420, FOOT - 12)  # a dash
    _rule(page, 330, 345, 201)  # a hyphen
    page[196:204, 340:420] = 0  # a bar
    _box(page, 580, 296, 720, 340)  # a frame around a word
    for x in range(720, 860, 8):  # leaders
        _rule(page, x, x + 2, 201)
    assert find_unwritten_lines(page, regions) == ()


def test_the_rules_of_a_table_are_not_reported(page: Any) -> None:
    for y in (100, 150, 200, 250):
        _rule(page, 100, 700, y)
    for x in (100, 300, 500, 698):
        page[100:252, x : x + 2] = 0
    regions = [_write(page, x + 20, x + 100, y + 38) for x in (100, 300) for y in (100, 150)]
    assert find_unwritten_lines(page, regions) == ()


def test_the_separator_above_a_footnote_is_reported(page: Any) -> None:
    """It is an unwritten line beside text; that it is no blank only the host can tell."""
    regions = [_write(page, 100, 700, text="the last line"), _write(page, 100, 400, 190, "note")]
    _rule(page, 100, 300, FOOT + 6)
    assert _spans(find_unwritten_lines(page, regions)) == []  # part of the underlined text
    page[:] = 255
    regions = [_write(page, 400, 700, text="the last line"), _write(page, 100, 400, 190, "note")]
    _rule(page, 200, 380, FOOT + 3)
    lines = find_unwritten_lines(page, regions)
    assert _spans(lines) == [(200, 380)]
    assert _positions(lines) == [(0, 0)]


def test_a_piece_of_a_rule_that_goes_on_faintly_is_not_reported(page: Any) -> None:
    regions = [_write(page, 100, 200)]
    _rule(page, 220, 300)
    assert _spans(find_unwritten_lines(page, regions)) == [(220, 300)]
    _rule(page, 300, 700, ink=241)
    assert find_unwritten_lines(page, regions) == ()


def test_a_letter_that_touches_the_line_is_cut_off(page: Any) -> None:
    regions = [_write(page, 100, 200)]
    page[FOOT - 20 : FOOT, 205:221] = 0
    _rule(page, 203, 290)
    assert _spans(find_unwritten_lines(page, regions)) == [(221, 290)]


def test_a_line_broken_by_the_scan_is_one_line(page: Any) -> None:
    regions = [_write(page, 100, 200)]
    _rule(page, 220, 260)
    _rule(page, 261, 300)
    assert _spans(find_unwritten_lines(page, regions)) == [(220, 300)]


def test_noisy_paper_hides_no_line_and_makes_none(page: Any) -> None:
    regions = [_write(page, 100, 200), _write(page, 100, 500, 200)]
    _rule(page, 220, 300)
    noise = np.random.default_rng(678).normal(0, 8, page.shape)
    page = np.clip(page * 0.8 + 20 + noise, 0, 255).astype(np.uint8)
    assert _spans(find_unwritten_lines(page, regions)) == [(220, 300)]


@pytest.mark.parametrize("degrees", [-1.5, 1.5])
def test_a_page_scanned_askew_keeps_its_lines_and_their_places(page: Any, degrees: float) -> None:
    regions = [_write(page, 100, 400, text="before"), _write(page, 620, 800, text="after")]
    _rule(page, 420, 500)
    _rule(page, 520, 600)
    matrix = cv2.getRotationMatrix2D((450, 200), degrees, 1)
    tilted = cv2.warpAffine(page, matrix, (900, 400), borderValue=255)

    def moved(point: tuple[float, float]) -> tuple[float, float]:
        x, y = matrix @ (*point, 1)
        return float(x), float(y)

    regions = [
        PageRegion(region.text, 0.9, tuple(map(moved, region.polygon))) for region in regions
    ]
    lines = find_unwritten_lines(tilted, regions)
    assert _spans(lines) == [(moved((x, 125))[0], moved((x + 80, 125))[0]) for x in (420, 520)]
    assert _positions(lines) == [(0, 6), (0, 6)]
    rise = math.tan(math.radians(-degrees)) * 80
    assert lines[0].end[1] - lines[0].start[1] == pytest.approx(rise, abs=1)


def test_vertical_text_and_small_letters_are_not_judged(page: Any) -> None:
    _rule(page, 220, 300, 200)
    column = ((190.0, 40.0), (212.0, 40.0), (212.0, 202.0), (190.0, 202.0))
    small = ((100.0, 191.0), (210.0, 191.0), (210.0, 202.0), (100.0, 202.0))
    assert find_unwritten_lines(page, [PageRegion("縦書きの文", 0.9, column)]) == ()
    assert find_unwritten_lines(page, [PageRegion("small", 0.9, small)]) == ()
    # Beside a horizontal text that is judged, the vertical one is no text of the row.
    regions = [PageRegion("縦書きの文", 0.9, column), _write(page, 320, 420, 199)]
    assert _positions(find_unwritten_lines(page, regions)) == [(1, 0)]


def test_a_page_without_text_has_no_lines(page: Any) -> None:
    _rule(page, 220, 300)
    assert find_unwritten_lines(page, []) == ()


def test_more_lines_than_the_contract_takes_are_none_and_not_a_part(
    page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    regions = [_write(page, 100, 200)]
    _rule(page, 220, 290)
    _rule(page, 310, 380)
    monkeypatch.setattr(ocr_unwritten_lines, "MAX_UNWRITTEN_LINES", 2)
    assert len(find_unwritten_lines(page, regions)) == 2
    monkeypatch.setattr(ocr_unwritten_lines, "MAX_UNWRITTEN_LINES", 1)
    assert find_unwritten_lines(page, regions) == ()


def test_any_page_and_any_box_can_be_read() -> None:
    """What recognition may return for odd pictures does not stop the rule."""
    random = np.random.default_rng(678)
    for _ in range(60):
        height, width = (int(n) for n in random.integers(1, 260, 2))
        page = random.choice([0, 90, 255], (height, width)).astype(np.uint8)
        for y in random.integers(0, height, 6):
            page[y : y + 2] = 0 if y % 2 else 255
        regions = [
            PageRegion("ab", 0.5, tuple((float(x), float(y)) for x, y in corners))
            for corners in random.integers(0, (width + 1, height + 1), (12, 4, 2))
        ]
        regions.append(PageRegion("cut", 0.5, ((0.0, 0.0),) * 5))
        for line in find_unwritten_lines(page, regions):
            assert all(0 <= x <= width and 0 <= y <= height for x, y in (line.start, line.end))
            assert line.text_position is None or isinstance(line.text_position, TextPosition)


def test_a_row_is_the_same_from_either_side_and_judges_a_line_once_for_each_height() -> None:
    def rows(sign: int) -> tuple[int, int]:
        def stroke(left: int, right: int) -> Any:
            ends = sorted((sign * left, sign * right))
            return ocr_unwritten_lines._Stroke(ends[0], ends[1], 50, 50, 2)

        # From left to right: a line beside large text, three apart, one beside small text.
        large, small = stroke(0, 60), stroke(520, 560)
        apart = [stroke(170, 205), stroke(290, 332), stroke(420, 455), stroke(100, 135)]
        judged: list[tuple[Any, float]] = []

        def printed(line: Any, height: float) -> bool:
            judged.append((line, height))
            return line != apart[-1]

        by_place = sorted(apart, key=lambda line: line.left)
        found = ocr_unwritten_lines._with_their_rows({large: 30.0, small: 20.0}, by_place, printed)
        assert len(judged) == len(set(judged))
        return len(found), len(judged)

    assert rows(1) == rows(-1)
    assert rows(1)[0] == 5


def test_a_page_with_vertical_text_alone_has_no_lines(page: Any) -> None:
    corners = ((100.0, 100.0), (120.0, 100.0), (120.0, 132.0), (100.0, 132.0))
    _rule(page, 130, 200, 131)
    assert find_unwritten_lines(page, [PageRegion("縦書", 0.9, corners)]) == ()
