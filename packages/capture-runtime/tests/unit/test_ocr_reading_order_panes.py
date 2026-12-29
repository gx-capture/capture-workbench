"""Horizontal pane layouts and parity with the screenshot replay."""

import sys
from pathlib import Path

import pytest

from capture_runtime.ocr.domain.page.models import PageRegion
from capture_runtime.ocr.domain.page.pane_order import pane_order
from capture_runtime.ocr.domain.page.reading_order import plan_reading_order

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_geometry as geometry
finally:
    sys.path.pop(0)


def line(x, y, width, height=10, text=None):
    return PageRegion(
        text or f"{x},{y}", 0.9, ((x, y), (x + width, y), (x + width, y + height), (x, y + height))
    )


def column(x, width, count=6, start=20):
    return [line(x, start + 20 * i, width) for i in range(count)]


def product(*columns):
    return sorted(sum(columns, []), key=lambda r: r.polygon[0][::-1])


def table(x, widths):
    return [
        line(x + offset, y, width)
        for y in (40, 60, 80, 100)
        for offset, width in zip((0, 90, 130), widths, strict=True)
    ]


def with_table(x, widths):
    return [line(x, 20, 180), *table(x, widths), line(x, 120, 180)]


conversation = [line(120 + 30 * (i % 2), 20 + i * 20, 90) for i in range(6)]
article = column(0, 180)
layouts = {
    "list and conversation": [column(0, 85), conversation],
    "conversation and side panel": [conversation, column(270, 80)],
    # Each pane scrolls on its own, so its rows are not level with its neighbours' rows.
    "three-pane mail": [column(0, 55), column(80, 90, start=24), column(200, 160, start=28)],
    "chat widget beside page": [article, column(220, 90, 4, 60)],
    "two-column page": [article, column(200, 180)],
    # Only two prose lines face the other column. The table rows carry the rest.
    "table on left": [with_table(0, (30, 20, 30)), column(200, 180)],
    "table on right": [article, with_table(200, (30, 20, 30))],
    # A wider last line still belongs to the column containing the table.
    "uneven prose widths": [
        [line(0, 20, 170), *table(0, (30, 20, 30)), line(0, 120, 180)],
        column(200, 180),
    ],
    # The space after the first cell is wider than the actual page gutter.
    "wide gap within table": [with_table(0, (45, 20, 50)), column(200, 180)],
}
single_flows = {
    "phone bubbles with times": product(
        [line(0 if i % 2 else 150, i * 20, 90) for i in range(6)], column(110, 25, start=0)
    ),
    "desktop bubbles": [line(300 * (i % 2), i * 20, 120) for i in range(8)],
    "channel with replies": product(
        column(0, 12),
        column(40, 35),
        column(100, 25),
        [line(40 + 40 * (i % 2), 30 + 20 * i, 160) for i in range(6)],
    ),
    "folder tree": product(column(0, 40), conversation),
    "single column": article,
    "table within prose": with_table(0, (45, 20, 50)),
    "table with a long final field": product(table(0, (30, 20, 30)), column(200, 180)),
    "long notes confined to table rows": product(
        with_table(0, (30, 20, 30)), column(200, 180, 4, 40)
    ),
    "table below a heading": product([line(0, 20, 180), *table(0, (30, 20, 30))], column(200, 180)),
    "short card": product(column(0, 180, 12), column(220, 90, 3)),
    "gap exactly 1.5 lines": product(article, column(195, 90)),
    "half-line overlap": product(article, column(210, 90, start=25)),
    "only two facing rows": product(article, [line(210, 20, 90), line(210, 120, 90)]),
    "half-height gutter": product(article, column(210, 90), [line(0, 130, 300, 110)]),
    "fragments on two rows": product(
        article, [line(x, y, 60) for y in (20, 120) for x in (210, 280)]
    ),
    # A question line, then four level choices. The last choice column is no pane.
    "rows of answer choices": product(
        [line(0, 20 + 60 * i, 150) for i in range(4)],
        [line(x, 45 + 60 * i, 50) for i in range(4) for x in (0, 80, 160, 240)],
    ),
    "three level columns": product(column(0, 55), column(80, 90), column(200, 160)),
}


@pytest.mark.parametrize("panes", layouts.values(), ids=layouts)
def test_reads_whole_panes_between_bars(panes):
    header, footer = line(0, 0, 400), line(0, 140, 400)
    regions = [header, *product(*panes), footer]
    raw = [(2, i + 5) for i in range(len(regions))]
    plan = plan_reading_order(regions, raw_source_slots=raw)
    expected = [header, *sum(panes, []), footer]
    assert plan.applied
    assert plan.diagnostics[-1] == f"pane_split:{len(panes) - 1}"
    assert sorted(plan.order) == list(range(len(regions)))
    assert plan.order == plan.source_slots == tuple(regions.index(r) for r in expected)
    assert plan.raw_source_slots == tuple(raw[i] for i in plan.order)
    assert plan.text == "\n".join(r.text for r in expected)


@pytest.mark.parametrize("regions", single_flows.values(), ids=single_flows)
def test_preserves_one_flow(regions):
    plan = plan_reading_order(regions)
    assert not plan.applied
    assert plan.order == tuple(range(len(regions)))
    assert plan.diagnostics == ("fewer_than_two_long_vertical_lines",)


cases = {**single_flows, **{name: product(*panes) for name, panes in layouts.items()}}


@pytest.mark.parametrize("regions", cases.values(), ids=cases)
def test_matches_parallel_replay(regions):
    boxes = [geometry.bounds(r.polygon) for r in regions]
    expected = geometry.parallel_order(
        boxes, list(range(len(boxes))), min(b[1] for b in boxes), max(b[3] for b in boxes)
    )
    assert plan_reading_order(regions).order == tuple(expected)


def test_horizontal_ruby_takes_priority_over_panes():
    regions = product(article, column(200, 180))
    regions[0] = line(0, 20, 180, text="本文")
    plan = plan_reading_order([line(0, 14, 18, 5, "ほん"), *regions])
    assert plan.horizontal_ruby_owners == ((0, 1),)
    assert plan.diagnostics[-1] == "horizontal_ruby"
    assert [i for i in plan.order if i] == list(range(1, 13))


def test_no_boxes_no_split() -> None:
    assert pane_order([], 0, 100) == ((), 0)
