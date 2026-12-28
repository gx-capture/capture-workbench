"""Decisions, wrong turns, reading errors and positions of the page orientation measurement.

A decision is the number of degrees the page is taken to be turned clockwise; the page is
turned back by it before it is read. A page delivered at one turn and turned back by a
decision is one of the four files of ``turn``, so each file is read once for all rules.
"""

import json
import re
from collections import Counter, defaultdict
from statistics import mean, median

from ocr_orientation_pages import TURNS, turn_box, turn_points
from ocr_screenshot_geometry import bounds, iou, match
from ocr_screenshot_metrics import page_counts, ratio

MARGIN = 0.2  # How much better the lines must read one way than upside down.
ALIKE = 4  # Boxes of the page's own shape, for each box of the other.
VERTICAL = 0.6  # The set-up characters of vertical writing read at least this well.
# Read as lines, and what the same strip is if its writing is vertical.
_WRITING = {"h0": "v270", "h180": "v90", "h90": "v0", "h270": "v180"}
_NUMBER = re.compile(r"\d[\d,.:/-]*")


def classified(row, least=0.0):
    label, score = max(row["scores"].items(), key=lambda item: item[1])
    return int(label) if score >= least else 0


def from_lines(row, sampled=None):
    """The turn the lines agree on, or none when they read no better one way than the other.

    Nearly all long boxes have to lie the same way: a page may hold a turned part, and then
    no turn is right for all of it.
    """
    if max(row["tall"], row["wide"]) < ALIKE * min(row["tall"], row["wide"]):
        return 0
    shape = "h90" if row["tall"] > row["wide"] else "h0"
    group = [line for line in row["lines"][:sampled] if shape in line]
    if not group:
        return 0
    marks = {name: mean(line[name][0] for line in group) for name in group[0]}
    best, other = sorted((n for n in marks if n[0] == "h"), key=lambda n: -marks[n])
    if marks[best] - marks[other] < MARGIN or best == "h0":
        return 0
    vertical = _WRITING[best]
    return int((vertical if marks[vertical] >= VERTICAL else best)[1:])


def agreed(row):
    """Turn only when the classifier asks for it and the lines confirm it."""
    label = classified(row)
    return label if label and from_lines(row) == label else 0


RULES = {
    "off": lambda row: 0,
    "classifier": classified,
    **{f"classifier-{t}": lambda row, t=t: classified(row, t) for t in (0.6, 0.7, 0.8, 0.9)},
    "lines-3": lambda row: from_lines(row, 3),
    "lines": from_lines,
    "classifier-and-lines": agreed,
    "turned-right": lambda row: row["turn"],
}


def rules_for(rows):
    """Rules that read the lines need rows that hold them."""
    return [name for name in RULES if "lines" not in name or all("lines" in r for r in rows)]


def decisions(rows, templates):
    """Pages and right decisions per rule, template and turn, and what upright pages became."""
    found = {}
    for name in rules_for(rows):
        counts = defaultdict(lambda: defaultdict(Counter))
        wrong = []
        for row in rows:
            decision = RULES[name](row)
            for group in ("all", templates[row["id"]]):
                counts[group][row["turn"]].update(pages=1, right=int(decision == row["turn"]))
            if row["turn"] == 0 and decision:
                wrong.append(f"{row['id']}:{decision}")
        found[name] = dict(groups=counts, wrongly_turned=wrong)
    return found


def numbers(text):
    return Counter(token.rstrip(",.:/-") for token in _NUMBER.findall(text))


def reading(case, regions):
    [text] = case["text"]
    counts = page_counts([text], [dict(regions=regions)])
    expected = numbers(text)
    # Text of one row may arrive in pieces, but a number is one piece.
    actual = numbers("\n".join(region["text"] for region in regions))
    counts.update(numbers=expected.total(), numbers_right=(expected & actual).total())
    return counts


def readings(rows, cases, runs):
    """Pooled reading errors per rule, for upright and for turned pages."""
    read = {}
    for case in cases:
        for turn in TURNS:
            path = runs / f"{case['id']}-t{turn}.baseline.json"
            if case["kind"] == "page" and path.exists():
                [image] = json.loads(path.read_text("utf8"))["images"]
                read[case["id"], turn] = reading(case, image["regions"])
    templates = {case["id"]: case["template"] for case in cases}
    rows = [row for row in rows if all((row["id"], turn) in read for turn in TURNS)]
    found = {}
    for name in rules_for(rows):
        totals = defaultdict(Counter)
        for row in rows:
            state = "turned" if row["turn"] else "upright"
            result = read[row["id"], (row["turn"] - RULES[name](row)) % 360]
            for group in (state, f"{state} {templates[row['id']]}", f"turn {row['turn']}"):
                totals[group].update(result, pages=1)
        found[name] = {
            group: dict(
                counts,
                cer=ratio(counts["page_errors"], counts["page_length"]),
                cer_without_order=ratio(counts["multiset_errors"], counts["page_length"]),
                numbers_share=ratio(counts["numbers_right"], counts["numbers"]),
            )
            for group, counts in totals.items()
        }
    return found


def positions(rows, truths):
    """Drawn lines found where the published switch says they are, and after turning back.

    The angle is the pipeline's own. Lines are drawn on the upright page and moved with it.
    """
    totals = defaultdict(Counter)
    for row in rows:
        truth = truths[row["id"]]
        targets = [turn_box(v["box"], truth["size"], row["turn"]) for v in truth["lines"]]
        width, height = row["size"]
        delivered = truth["size"] if row["turn"] % 180 == 0 else truth["size"][::-1]
        scale = delivered[0] / width
        read = (height, width) if row["angle"] in (90, 270) else (width, height)
        frames = dict(
            returned=row["polygons"],
            turned_back=[turn_points(p, read, row["angle"]) for p in row["polygons"]],
        )
        for frame, polygons in frames.items():
            boxes = [[v * scale for v in bounds(polygon)] for polygon in polygons]
            pairs = match(targets, boxes, 0.5)
            totals[f"turned by {row['angle']}, {frame}"].update(
                pages=1,
                lines=len(targets),
                found=len(pairs),
                iou=sum(iou(targets[i], boxes[j]) for i, j in pairs.items()),
                outside=sum(b[2] > delivered[0] + 2 or b[3] > delivered[1] + 2 for b in boxes),
            )
    return {
        name: dict(c, share=ratio(c["found"], c["lines"]), mean_iou=ratio(c["iou"], c["found"]))
        for name, c in totals.items()
    }


def text_of(case, truth):
    """Screens hold their text as lines; a page case already has it."""
    if case["kind"] != "lines":
        return case
    return dict(case, kind="page", text=["\n".join(line["text"] for line in truth["lines"])])


def load(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines()]


def report(args, cases):
    truths = {
        case["id"]: json.loads((args.manifest.parent / case["truth"]).read_text("utf8"))
        for case in cases
        if "truth" in case
    }
    templates = {case["id"]: case.get("template", "page") for case in cases}
    rows = [row for path in args.detections for row in load(path) if row["id"] in templates]
    result = dict(decisions=decisions(rows, templates))
    times = ("classify_ms", "detect_ms", "lines_ms")
    result["milliseconds"] = {
        name: median(found) for name in times if (found := [r[name] for r in rows if name in r])
    }
    if args.runs:
        paged = [text_of(case, truths.get(case["id"])) for case in cases]
        result["readings"] = readings(rows, paged, args.runs)
    if args.published:
        result["positions"] = positions(load(args.published), truths)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf8")
