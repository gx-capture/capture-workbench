"""Decisions, wrong turns, reading errors and positions of the page orientation measurement.

A decision is the number of degrees the page is taken to be turned clockwise; the page is
turned back by it before it is read. A page delivered at one turn and turned back by a
decision is one of the four files of ``turn``, so each file is read once for all rules.
"""

import json
import re
from collections import Counter, defaultdict
from statistics import median

from ocr_screenshot_geometry import bounds, iou, match
from ocr_screenshot_metrics import page_counts, ratio

from capture_runtime.ocr.infrastructure.ocr_page_orientation import (
    TURNS,
    LineEvidence,
    classified_turn,
    confirmed_turn,
    turn_from_lines,
)
from capture_runtime.ocr.infrastructure.ocr_page_turning import turn_box, turn_points

_NUMBER = re.compile(r"\d[\d,.:/-]*")


def classified(row, least=0.0):
    turn = classified_turn(row["scores"])
    return turn if row["scores"][str(turn)] >= least else 0


def evidence(row, sampled=None):
    return LineEvidence(row["tall"], row["wide"], tuple(row["lines"][:sampled]))


def from_lines(row, sampled=None):
    return turn_from_lines(evidence(row, sampled))


def agreed(row):
    """The product's rule: turn only when the classifier asks for it and the lines confirm it."""
    return confirmed_turn(classified(row), evidence(row))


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
            path = runs / f"{case['id']}-t{turn}.as-given.json"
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
        found[name] = {group: shares(counts) for group, counts in totals.items()}
    return found


def shares(counts):
    return dict(
        counts,
        cer=ratio(counts["page_errors"], counts["page_length"]),
        cer_without_order=ratio(counts["multiset_errors"], counts["page_length"]),
        numbers_share=ratio(counts["numbers_right"], counts["numbers"]),
    )


def delivered(cases, runs, truths):
    """What the product returned for the pages as given: turns, errors and positions there."""
    totals = defaultdict(Counter)
    devices, seconds = Counter(), defaultdict(list)
    for case in cases:
        for turn in TURNS:
            path = runs / f"{case['id']}-t{turn}.baseline.json"
            if not path.exists():
                continue
            [image] = json.loads(path.read_text("utf8"))["images"]
            devices[image["device"]] += 1
            seconds[f"turn {turn}"].append(image["seconds"])
            counts = Counter(pages=1, right=int(image["turn"] == turn))
            counts["other_turn"] = int(image["turn"] not in (0, turn))
            if case["kind"] == "page":
                counts.update(reading(case, image["regions"]))
            if case["id"] in truths:
                truth = truths[case["id"]]
                targets = [turn_box(v["box"], truth["size"], turn) for v in truth["lines"]]
                boxes = [bounds(region["polygon"]) for region in image["regions"]]
                pairs = match(targets, boxes, 0.5)
                counts.update(lines=len(targets), found=len(pairs))
                counts["iou"] = sum(iou(targets[i], boxes[j]) for i, j in pairs.items())
            put = "upright" if image["turn"] == turn else "left turned"
            for group in (f"turn {turn}", f"turn {turn}, {put}"):
                totals[group].update(counts)
    groups = {
        name: dict(
            shares(c),
            lines_found=ratio(c["found"], c["lines"]),
            mean_iou=ratio(c["iou"], c["found"]),
        )
        for name, c in totals.items()
    }
    times = {name: median(values) for name, values in seconds.items()}
    return dict(groups=groups, devices=devices, median_seconds=times)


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
    paged = [text_of(case, truths.get(case["id"])) for case in cases]
    if args.runs:
        result["readings"] = readings(rows, paged, args.runs)
    if args.product:
        result["product"] = delivered(paged, args.product, truths)
    if args.published:
        result["positions"] = positions(load(args.published), truths)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf8")
