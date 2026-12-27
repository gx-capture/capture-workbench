"""Tables in the model's answers, compared cell by cell with the drawn table.

``Table Recognition:`` answers in OTSL: every grid position is one token, a cell
or the continuation of its left or upper neighbour. ``OCR:`` on a page writes a
table as lines with tab stops, which hold rows and columns but no merged cells.
"""

import re

from ocr_screenshot_metrics import compact

_TOKEN = re.compile(r"<(fcel|ecel|lcel|ucel|xcel|nl)>")
TABLE_MARK = re.compile(rf"{_TOKEN.pattern}|\t")


def _otsl_rows(answer):
    parts = _TOKEN.split(answer)
    rows = [[]]
    for token, text in zip(parts[1::2], parts[2::2], strict=True):
        if token == "nl":
            rows.append([])
        else:
            rows[-1].append((token, text.strip()))
    return [row for row in rows if row]


def _tabbed_rows(answer):
    """The longest run of lines with tab stops."""
    runs = [[]]
    for line in answer.splitlines():
        if "\t" in line:
            runs[-1].append([("fcel", text.strip()) for text in line.split("\t")])
        elif runs[-1]:
            runs.append([])
    return max(runs, key=len)


def _reach(grid, row, column, step, tokens):
    """How far a cell's continuation tokens run down or across."""
    count = 1
    while True:
        r, c = row + step[0] * count, column + step[1] * count
        if r >= len(grid) or c >= len(grid[r]) or grid[r][c][0] not in tokens:
            return count
        count += 1


def table_cells(answer):
    """Cells with row, column, spans and text, or None when the answer has no table."""
    grid = _otsl_rows(answer) if _TOKEN.search(answer) else _tabbed_rows(answer)
    if not grid:
        return None
    return [
        dict(
            row=r,
            column=c,
            rows=_reach(grid, r, c, (1, 0), ("ucel", "xcel")),
            columns=_reach(grid, r, c, (0, 1), ("lcel", "xcel")),
            text=text,
        )
        for r, row in enumerate(grid)
        for c, (token, text) in enumerate(row)
        if token in ("fcel", "ecel")
    ]


def _extent(cells, start, span):
    return max(cell[start] + cell[span] for cell in cells)


def table_counts(truth, cells):
    """Compare one drawn table with one read table; ``cells`` is None without structure."""
    merged = [c for c in truth if c["rows"] * c["columns"] > 1]
    counts = dict(tables=1, cells=len(truth), merged_cells=len(merged))
    if not cells:
        return counts

    def key(cell):
        return cell["row"], cell["column"], cell["rows"], cell["columns"]

    found = {key(cell): compact(cell["text"]) for cell in cells}
    placed = [cell for cell in truth if key(cell) in found]
    return dict(
        counts,
        structured_tables=1,
        right_row_counts=int(_extent(truth, "row", "rows") == _extent(cells, "row", "rows")),
        right_column_counts=int(
            _extent(truth, "column", "columns") == _extent(cells, "column", "columns")
        ),
        right_structures=int({key(cell) for cell in truth} == set(found)),
        placed_cells=len(placed),
        placed_merged_cells=sum(cell in placed for cell in merged),
        right_cells=sum(found[key(cell)] == compact(cell["text"]) for cell in placed),
    )
