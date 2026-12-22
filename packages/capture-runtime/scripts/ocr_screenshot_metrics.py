"""Count first, then pool denominators across images. Undefined rates are null."""

import unicodedata
from collections import Counter, defaultdict
from itertools import pairwise

from ocr_screenshot_geometry import bounds, iou, match

# A recognised edge can sit a couple of pixels outside the painted graphic.
GRAPHIC_EDGE_SLOP = 2


def graphemes(text):
    text = unicodedata.normalize("NFC", text)
    try:
        from wcwidth import iter_graphemes
    except ImportError:
        # A dev-only installation lacks the OCR extra. Use the workspace Node ICU.
        import json
        import subprocess

        script = """const s = new Intl.Segmenter(undefined, {granularity:'grapheme'});
    process.stdout.write(JSON.stringify(Array.from(s.segment(require('fs').readFileSync(0,
    'utf8')), x=>x.segment)))"""
        return json.loads(subprocess.check_output(["node", "-e", script], input=text.encode()))
    return list(iter_graphemes(text))


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def distance(pattern, text, substring=False):
    """Myers bit-vector Levenshtein. A zero top row makes leading text free
    (Sellers). Keep the earliest end on equal minimum distances."""
    if not pattern:
        return (0, 0) if substring else (len(text), len(text))
    masks = defaultdict(int)
    for i, char in enumerate(pattern):
        masks[char] |= 1 << i
    last = 1 << (len(pattern) - 1)
    mask = (last << 1) - 1
    positive, negative = -1, 0
    score = len(pattern)
    best = (score, 0)
    for end, char in enumerate(text, 1):
        equal = masks[char]
        vertical = equal | negative
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        up = negative | ~(horizontal | positive)
        down = positive & horizontal
        score += bool(up & last) - bool(down & last)
        up = (up << 1) | int(not substring)
        down <<= 1
        positive = (down | ~(vertical | up)) & mask
        negative = up & vertical & mask
        if score < best[0]:
            best = score, end
    return best if substring else (score, len(text))


def spans(excerpts, transcript):
    """Find each excerpt on its own, at its earliest best match. Known limit:
    an excerpt that occurs twice in the manifest matches the same place twice.
    Both then count as found when the text was recognised once, and the pair
    counts as out of order."""
    text = compact(transcript)
    hits = []
    for raw in excerpts:
        span = compact(raw)
        if len(span) < 4:
            continue
        errors, end = distance(span, text, True)
        hits.append(dict(accuracy=1 - errors / len(span), end=end))
    pairs = [(a, b) for a, b in pairwise(hits) if min(a["accuracy"], b["accuracy"]) >= 0.8]
    return dict(
        scored=len(hits),
        skipped=len(excerpts) - len(hits),
        accuracy_sum=sum(h["accuracy"] for h in hits),
        found90=sum(h["accuracy"] >= 0.9 for h in hits),
        found80=sum(h["accuracy"] >= 0.8 for h in hits),
        concordant=sum(a["end"] < b["end"] for a, b in pairs),
        eligible=len(pairs),
    ), hits


def order(lines, pairs, matched):
    covered = [(matched[a], matched[b]) for a, b in pairs if a in matched and b in matched]
    messages = defaultdict(list)
    panels = []
    for i, pos in sorted(matched.items(), key=lambda p: p[1]):
        line = lines[i]
        panels.append(line["panel"])
        if line["role"] == "body":
            messages[line["panel"], line["message"]].append(pos)
    return dict(
        required=len(pairs),
        covered=len(covered),
        inverted=sum(a > b for a, b in covered),
        interruptions=sum(p[-1] - p[0] + 1 != len(p) for p in messages.values()),
        extra_panel_switches=sum(a != b for a, b in pairwise(panels))
        - max(0, len(set(panels)) - 1),
    )


def counted_indices(lines, include_ruby):
    """Omit ruby unless asked, and always omit monograms (avatar letters)."""
    skip = {"monogram"} if include_ruby else {"ruby", "monogram"}
    return [i for i, line in enumerate(lines) if line.get("role") not in skip]


def _role_hits(lines, detected, threshold, used, role):
    chosen = [line["box"] for line in lines if line.get("role") == role]
    if not chosen:
        return set()
    found = match(chosen, [box for _index, box in detected], threshold)
    return {detected[j][0] for j in found.values()} - used


def _absorbed(lines, detected, threshold, used, include_ruby):
    """Readings of text nobody needs: neither found nor extra, and not a graphic."""
    ruby = set() if include_ruby else _role_hits(lines, detected, threshold, used, "ruby")
    letters = [line for line in lines if line.get("role") == "monogram"]
    # One small letter: a box a few pixels larger already misses the overlap
    # threshold, so where the reading stands decides.
    on_letter = {index for index, box in detected if _in_boxes(_center(box), letters)}
    return ruby | (on_letter - used)


def _center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _in_boxes(center, items):
    x, y = center
    slop = GRAPHIC_EDGE_SLOP
    for item in items:
        left, top, right, bottom = item["box"]
        wide = left - slop <= x < right + slop
        high = top - slop <= y < bottom + slop
        if wide and high:
            return True
    return False


def _graphic_counts(boxes, regions, skip, graphics):
    """Unmatched lines whose centre sits in a graphic. They stay in ``extra``."""
    lines = characters = 0
    for index, box in enumerate(boxes):
        if box is None or index in skip or not _in_boxes(_center(box), graphics):
            continue
        lines += 1
        characters += len(graphemes(regions[index]["text"]))
    return lines, characters


def line_counts(truth, regions, threshold, *, include_ruby=False):
    lines = truth["lines"]
    boxes = [bounds(r["polygon"]) if r["polygon"] else None for r in regions]
    keep = counted_indices(lines, include_ruby)
    targets = [lines[i]["box"] for i in keep]
    # Keep the baseline tie-break even when replay swaps coincident detections.
    indices = sorted(
        (j for j, b in enumerate(boxes) if b is not None),
        key=lambda j: regions[j].get("source_index", j),
    )
    detected = [(j, boxes[j]) for j in indices]
    assignment = match(targets, [box for _index, box in detected], threshold)
    matched = {keep[i]: indices[j] for i, j in assignment.items()}
    used = set(matched.values())
    absorbed = _absorbed(lines, detected, threshold, used, include_ruby)
    counts = order(lines, truth["pairs"], matched)
    total = errors = 0
    for i, j in matched.items():
        expected = graphemes(lines[i]["text"])
        total += len(expected)
        errors += distance(expected, graphemes(regions[j]["text"]))[0]
    chosen = [lines[i] for i in keep]
    page = compact("".join(line["text"] for line in chosen))
    actual = compact("".join(r["text"] for r in regions))
    result = dict(
        counts,
        matched=len(matched),
        extra=len(boxes) - len(matched) - len(absorbed),
        missed=len(keep) - len(matched),
        iou_sum=sum(iou(lines[i]["box"], boxes[j]) for i, j in matched.items()),
        line_errors=errors,
        line_length=total,
        page_errors=distance(page, actual)[0],
        page_length=len(page),
    )
    if "graphics" in truth:
        graphic_lines, graphic_characters = _graphic_counts(
            boxes, regions, used | absorbed, truth["graphics"]
        )
        result["graphic_lines"] = graphic_lines
        result["graphic_characters"] = graphic_characters
        result["graphic_boxes"] = len(truth["graphics"])
    return result


def page_counts(expected_texts, images):
    page_errors = page_length = multiset_errors = 0
    for text, image in zip(expected_texts, images, strict=True):
        expected = graphemes(compact(text))
        actual = graphemes(compact("".join(r["text"] for r in image["regions"])))
        page_length += len(expected)
        page_errors += distance(expected, actual)[0]
        expected_counts = Counter(expected)
        actual_counts = Counter(actual)
        multiset_errors += sum((expected_counts - actual_counts).values()) + sum(
            (actual_counts - expected_counts).values()
        )
    return dict(
        page_errors=page_errors,
        page_length=page_length,
        multiset_errors=multiset_errors,
    )


def ratio(a, b):
    return a / b if b else None


def metrics(c):
    if "scored" in c:
        return dict(
            c,
            mean_accuracy=ratio(c["accuracy_sum"], c["scored"]),
            concordance=ratio(c["concordant"], c["eligible"]),
        )
    if "matched" not in c:
        return dict(
            c,
            page_cer=ratio(c["page_errors"], c["page_length"]),
            multiset_cer=ratio(c["multiset_errors"], c["page_length"]),
        )
    m = c["matched"]
    result = dict(
        c,
        precision=ratio(m, m + c["extra"]),
        recall=ratio(m, m + c["missed"]),
        f1=ratio(2 * m, 2 * m + c["extra"] + c["missed"]),
        mean_iou=ratio(c["iou_sum"], m),
        line_cer=ratio(c["line_errors"], c["line_length"]),
        page_cer=ratio(c["page_errors"], c["page_length"]),
        coverage=ratio(c["covered"], c["required"]),
        inversion_rate=ratio(c["inverted"], c["covered"]),
    )
    if "graphic_lines" in c:
        result["graphic_line_share"] = ratio(c["graphic_lines"], c["graphic_boxes"])
    return result
