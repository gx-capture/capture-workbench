"""What the common page measures do not show on document pages: rare characters
found, lines left out or added, table structure, and answers without an end."""

from collections import Counter

from ocr_document_content import rare
from ocr_document_tables import table_cells, table_counts
from ocr_screenshot_metrics import compact, distance, ratio

# A line counts as present when at least half of it can be found.
PRESENT = 0.5
SHORTEST_LINE = 4
# A shorter cell, such as a row number, also stands inside other text.
SHORTEST_CELL = 3

# The shares of each measure: name, counted part, counted whole.
RATES = {
    "rare": (("found", "rare_found", "rare"), ("known", "rare_known", "rare")),
    "lines": (
        ("left_out", "lines_left_out", "lines"),
        ("added", "lines_added", "read_lines"),
    ),
    "table": (
        ("cell_texts_right", "cell_texts_found", "cell_texts"),
        ("structured", "structured_tables", "tables"),
        ("rows_right", "right_row_counts", "tables"),
        ("columns_right", "right_column_counts", "tables"),
        ("structure_right", "right_structures", "tables"),
        ("cells_placed", "placed_cells", "cells"),
        ("merged_placed", "placed_merged_cells", "merged_cells"),
        ("cells_right", "right_cells", "cells"),
    ),
    "answers": (
        ("endless", "endless_answers", "answers"),
        ("failed", "failed_pages", "pages"),
    ),
}


def rare_counts(expected, actual, language, dictionary):
    """Each rare character of the page, counted as often as it stands there."""
    want = Counter(compact("".join(rare(expected, language))))
    have = Counter(compact(actual))
    counts = dict(rare=want.total(), rare_found=(want & have).total())
    if dictionary is not None:
        counts["rare_known"] = sum(n for char, n in want.items() if char in dictionary)
    return counts


def _absent(lines, text):
    """How many lines have some length, and how many of them the text holds nowhere."""
    text = compact(text)
    long = [line for line in map(compact, lines) if len(line) >= SHORTEST_LINE]
    missing = sum(1 - distance(v, text, True)[0] / len(v) < PRESENT for v in long)
    return len(long), missing


def line_presence(expected, actual):
    lines, left_out = _absent(expected.splitlines(), actual)
    # A paragraph read as one line can hide an invented sentence, so sentences count.
    read, added = _absent(actual.replace("。", "\n").splitlines(), expected)
    return dict(lines=lines, lines_left_out=left_out, read_lines=read, lines_added=added)


def cell_texts(cells, actual):
    """Cells whose whole text stands in the output, wherever that is."""
    want = Counter(compact(cell["text"]) for cell in cells)
    want = {text: n for text, n in want.items() if len(text) >= SHORTEST_CELL}
    read = "\n".join(map(compact, actual.splitlines()))
    return dict(
        cell_texts=sum(want.values()),
        cell_texts_found=sum(min(n, read.count(text)) for text, n in want.items()),
    )


def document_counts(case, truth, image, dictionary=None):
    """Counts by measure. The caller pools them over pages; ``rates`` divides."""
    if image["sha256"] != truth["sha256"]:
        raise ValueError("Truth mismatch")
    expected = case["text"][0]
    actual = "\n".join(region["text"] for region in image["regions"])
    counts = dict(
        rare=rare_counts(expected, actual, case["language"], dictionary),
        lines=line_presence(expected, actual),
    )
    answers = image.get("answers", [])
    if answers:
        endless = sum(answer["truncated"] for answer in answers)
        counts["answers"] = dict(
            answers=len(answers), endless_answers=endless, pages=1, failed_pages=int(endless > 0)
        )
    tables = [block["cells"] for block in truth["blocks"] if block["kind"] == "table"]
    if len(tables) > 1:
        raise ValueError("A page with more than one table cannot be scored")
    for cells in tables:
        read = [table_cells(a["answer"]) for a in answers if not a["truncated"]]
        counts["table"] = dict(
            table_counts(cells, next(filter(None, read), None)), **cell_texts(cells, actual)
        )
    return counts


def rates(measure, counts):
    """Pooled counts with their shares. A share without a whole is null."""
    shares = {
        name: ratio(counts.get(part, 0), counts[whole])
        for name, part, whole in RATES[measure]
        if whole in counts and (part in counts or measure == "table")
    }
    return dict(counts, **shares)


def section(report):
    """The measures of this module per candidate and group, as Markdown tables."""
    lines = ["", "## Document pages"]
    for measure, columns in RATES.items():
        names = [name for name, _, _ in columns]
        rows = [
            f"| {candidate} | {group} | "
            + " | ".join(
                "—" if data[measure].get(name) is None else f"{data[measure][name]:.4g}"
                for name in names
            )
            + " |"
            for candidate, groups in report["summary"].items()
            for group, data in groups.items()
            if measure in data
        ]
        if rows:
            lines += ["", f"### {measure}", "", f"| Candidate | Group | {' | '.join(names)} |"]
            lines += ["|" + "---|" * (len(names) + 2), *rows]
    return lines if len(lines) > 2 else []
