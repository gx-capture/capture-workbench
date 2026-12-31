"""Find the blanks a page prints: a horizontal line with nothing written on it, in a line of text.

A measurement tool. It reads the picture of a page and the text lines that recognition
returned for it, and changes neither the lines it was given nor their order.
"""

from dataclasses import dataclass, replace

import cv2
import numpy as np

# Every length is a multiple of the height of the text box beside the line, so that
# neither the scale of the page nor its type size changes the rule.
MINIMUM_LENGTH = 1.3
MINIMUM_TEXT = 12
MAXIMUM_THICKNESS = 0.2
MAXIMUM_SLOPE = 0.09
AT_FOOT = (-0.25, 0.2)
# How far a blank stands from the text beside it, and from the next blank of its row. The line
# below a star between them does not count.
REACH, ROW_REACH = 2.5, 5.0
CLEAR_HEIGHT = 0.65
# A blank is printed like the text beside it and ends where it ends. The rule of a table
# or a screen is paler than the text, or goes on where the ink is faint.
MINIMUM_CONTRAST, MINIMUM_ROW_CONTRAST = 0.42, 0.3
MAXIMUM_REST = 0.4
ONE_LETTER = 1.3
MINIMUM_PAPER = 160
# How much darker than its surroundings ink is, and the palest trace of it, in grey levels.
INK, PALE = 14, 6
MARK_REACH = 0.7
MARKS = "★☆"
# As recognition itself writes the few blanks that it reads.
BLANK = "____"
UNDERSCORES = "_＿"


@dataclass(frozen=True)
class TextLine:
    """One recognized line; ``places`` holds the middle of each character, where known."""

    text: str
    polygon: tuple
    confidence: float | None = None
    places: tuple = ()


@dataclass(frozen=True)
class Stroke:
    """A thin horizontal line of the picture that touches nothing else."""

    left: float
    right: float
    left_y: float
    right_y: float
    thickness: float

    @property
    def length(self):
        return self.right - self.left

    @property
    def middle(self):
        return (self.left + self.right) / 2

    def y(self, x):
        share = (min(max(x, self.left), self.right) - self.left) / max(self.length, 1)
        return self.left_y + share * (self.right_y - self.left_y)


@dataclass(frozen=True)
class Box:
    """The box of a horizontal text line; its top and bottom edges may slope."""

    left: float
    right: float
    top: float
    bottom: float
    slope: float

    @classmethod
    def of(cls, polygon):
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = polygon
        top, bottom = (y0 + y1) / 2, (y2 + y3) / 2
        # The tilt of a box of one or two characters says nothing.
        slope = (y1 - y0) / (x1 - x0) if x1 - x0 > 2 * abs(bottom - top) else 0.0
        return cls(min(x0, x3), max(x1, x2), top, bottom, slope)

    @property
    def middle(self):
        return (self.left + self.right) / 2

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def readable(self):
        """A line that runs from left to right."""
        wide = self.right - self.left >= 0.6 * self.height
        return wide and self.height >= MINIMUM_TEXT and abs(self.slope) < 0.12

    def bottom_at(self, x):
        return self.bottom + self.slope * (x - self.middle)


def ink_of(gray, darker):
    """What is darker than its surroundings."""
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, darker
    )


def grain_of(gray):
    """The noise of the paper, as a standard deviation; a drawn page has none."""
    part = gray[::3, ::3].astype(np.int16)
    return 1.4826 * float(np.median(np.abs(np.diff(part, axis=1)))) / 2**0.5


def strokes_of(ink, height):
    """Thin horizontal strokes; ``height`` is the usual height of a text box on the page."""
    run = np.ones((1, max(9, round(0.5 * height))), np.uint8)
    flat = cv2.morphologyEx(ink, cv2.MORPH_OPEN, run)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(flat, connectivity=8)
    found = []
    for label in np.flatnonzero(
        (stats[:, 2] >= 0.3 * height)
        & (stats[:, 3] <= 0.25 * height + MAXIMUM_SLOPE * stats[:, 2])
        & (stats[:, 2] >= 3 * stats[:, 3])
    ):
        if label == 0:
            continue
        x, y, w, h, area = stats[label]
        mask = labels[y : y + h, x : x + w] == label
        end = max(1, min(w // 4, 12))
        rows = np.arange(h)
        first, last = mask[:, :end].sum(1), mask[:, -end:].sum(1)
        found.append(
            Stroke(
                float(x),
                float(x + w),
                float(y + (rows * first).sum() / max(first.sum(), 1)),
                float(y + (rows * last).sum() / max(last.sum(), 1)),
                float(area / w),
            )
        )
    return sorted(found, key=lambda s: s.left)


def joined(strokes, height):
    """Pieces of one printed line, broken by the scan or by the gaps of a typeface."""
    result, ending = [], {}
    for stroke in strokes:
        level = int(stroke.left_y)
        near = sorted({i for y in range(level - 3, level + 4) for i in ending.get(y, ())})
        for i in near:
            before = result[i]
            gap = stroke.left - before.right
            if -2 <= gap <= max(2, 0.08 * height) and abs(stroke.left_y - before.right_y) <= 2:
                thickness = max(before.thickness, stroke.thickness)
                stroke = replace(
                    stroke, left=before.left, left_y=before.left_y, thickness=thickness
                )
                result[i] = stroke
                break
        else:
            i = len(result)
            result.append(stroke)
        ending.setdefault(int(stroke.right_y), []).append(i)
    return result


def clear_part(ink, stroke, height):
    """The line without the letter that touches one of its ends; nothing if it is written on."""
    left, right = int(stroke.left), int(stroke.right)
    low = int(min(stroke.left_y, stroke.right_y) - max(2, stroke.thickness)) - 1
    high = max(0, int(low - CLEAR_HEIGHT * height))
    if low <= high:
        return None
    zone = ink[high:low, left:right].any(0)
    trim = int(min(0.2 * height, stroke.length / 6))
    written = np.flatnonzero(zone[trim : len(zone) - trim]) + trim
    if len(written) <= 0.03 * len(zone) + 1:
        return stroke
    # A letter at the end stands from there on; a word in the middle has the line around it.
    at_left = np.flatnonzero(zone[: written[-1] + 1])
    at_right = len(zone) - 1 - np.flatnonzero(zone[written[0] :])[::-1] - written[0]
    space = 0.2 * height
    if written[-1] < ONE_LETTER * height and np.diff(at_left, prepend=0).max() <= space:
        left += int(written[-1]) + 1
    elif at_right[-1] < ONE_LETTER * height and np.diff(at_right, prepend=0).max() <= space:
        right = left + int(written[0])
    else:
        return None
    return replace(
        stroke,
        left=float(left),
        right=float(right),
        left_y=stroke.y(left),
        right_y=stroke.y(right),
    )


def clear_below(ink, stroke, height):
    """Nothing hangs from the line, as the sides of a frame or the next cells of a table do."""
    top = int(max(stroke.left_y, stroke.right_y) + max(2, stroke.thickness)) + 2
    zone = ink[top : top + max(2, int(0.2 * height)), int(stroke.left) : int(stroke.right)].any(0)
    return np.count_nonzero(zone) <= 0.03 * len(zone) + 1


def in_size(stroke, height):
    return stroke.length >= MINIMUM_LENGTH * height and stroke.thickness <= max(
        3.0, MAXIMUM_THICKNESS * height
    )


def filled(written, left, right, y, height):
    """How much of a gap the lines with something on them take up, as the one below a star."""
    return sum(
        w.length
        for w in written
        if left <= w.middle <= right and abs(w.y(w.middle) - y) <= 0.15 * height
    )


def below(stroke, box):
    """How far the line lies below the foot of the text, where the two are nearest."""
    x = min(max(box.middle, stroke.left), stroke.right)
    return stroke.y(x) - box.bottom_at(x)


def beside(stroke, box, written=()):
    """The stroke continues this text line, or lies at the foot of its box."""
    left, right = (box.right, stroke.left) if box.right <= stroke.left else (stroke.right, box.left)
    y, h = stroke.y(box.middle), box.height
    if not (in_size(stroke, h) and AT_FOOT[0] * h <= below(stroke, box) <= AT_FOOT[1] * h):
        return False
    return right - left - filled(written, left, right, y, h) <= REACH * h


def inside(stroke, box):
    bottom = box.bottom_at(stroke.middle)
    return (
        box.left < stroke.middle < box.right
        and bottom - box.height < stroke.y(stroke.middle) < bottom
    )


def continues(stroke, other, height, written):
    """Two strokes of one row of blanks."""
    left, right = (other, stroke) if other.left < stroke.left else (stroke, other)
    if abs(left.right_y - right.left_y) > 0.15 * height:
        return False
    gap = right.left - left.right
    return gap - filled(written, left.right, right.left, left.right_y, height) <= ROW_REACH * height


def rows_of(strokes, written, boxes, printed):
    """Each stroke that belongs to a line of text, with the height of that text.

    ``written`` are the lines with something on them; ``printed`` says whether a stroke beside
    text of a height looks like a blank.
    """
    rows, waiting = {}, []
    for stroke in strokes:
        if not all(beside(stroke, b) for b in boxes if inside(stroke, b)):
            continue
        mates = [b.height for b in boxes if beside(stroke, b, written)]
        if not mates:
            waiting.append(stroke)
        elif printed(stroke, min(mates)):
            rows[stroke] = min(mates)
    # A blank far from the text stands in a row with one that is beside it.
    grown = True
    while grown:
        grown = False
        for stroke in waiting:
            heights = [
                h
                for other, h in rows.items()
                if in_size(stroke, h) and continues(stroke, other, h, written)
            ]
            if stroke not in rows and heights and printed(stroke, min(heights)):
                rows[stroke] = min(heights)
                grown = True
    return rows


def contrast_of(gray, stroke):
    """The line against the paper on both sides of it: its two darkest rows together, its
    darkest row alone, and that paper."""
    xs = np.linspace(stroke.left + 1, stroke.right - 2, min(200, int(stroke.length))).astype(int)
    ys = np.array([stroke.y(x) for x in xs])
    half = max(1, round(stroke.thickness / 2))

    def rows(offsets):
        at = np.clip((ys + np.array(offsets)[:, None] + 0.5).astype(int), 0, len(gray) - 1)
        return gray[at, xs].astype(int)

    paper = np.minimum(
        rows([-half - 2, -half - 3, -half - 4]).max(0), rows([half + 2, half + 3, half + 4]).max(0)
    )
    # A thin line may lie across two rows of the picture, each of them half as dark.
    dark = np.maximum(paper - rows([-2, -1, 0, 1, 2]), 0)
    line = np.minimum((dark[:-1] + dark[1:]).max(0), paper)
    return tuple(float(np.median(v)) for v in (line, dark.max(0), paper))


def text_contrast(gray, stroke, height, boxes):
    """The contrast of the text whose line the stroke belongs to, the strongest nearby."""
    near = [
        b
        for b in boxes
        if abs(below(stroke, b)) <= height
        and max(stroke.left - b.right, b.left - stroke.right) <= 3 * ROW_REACH * height
    ]
    found = [0.0]
    for b in near:
        crop = gray[int(max(0, b.top)) : int(b.bottom) + 1, int(max(0, b.left)) : int(b.right) + 1]
        if crop.size:
            found.append(float(np.percentile(crop, 90) - np.percentile(crop, 3)))
    return max(found)


def stands_alone(faint, stroke, height):
    """Also the faintest ink around the line ends with it: it is no piece of a longer rule."""
    labels, stats = faint
    top = int(min(stroke.left_y, stroke.right_y)) - 1
    bottom = int(max(stroke.left_y, stroke.right_y)) + 2
    found = labels[max(0, top) : bottom, int(stroke.left) : int(stroke.right)]
    ids, counts = np.unique(found[found > 0], return_counts=True)
    if not len(ids):
        return True
    x, _, w, h, _ = stats[ids[counts.argmax()]]
    before, after = stroke.left - x, x + w - stroke.right
    tall = h - abs(stroke.right_y - stroke.left_y) - stroke.thickness
    # The letter before or after the blank may touch it.
    if max(before, after) > MAXIMUM_REST * height:
        limit = ONE_LETTER * height
        return min(before, after) <= MAXIMUM_REST * height and max(before, after, tall) <= limit
    return tall <= MAXIMUM_REST * height


def marks_of(lines):
    """Where a star stands: it marks a place of its own, and its line is no blank."""
    found = []
    for line in lines:
        box = Box.of(line.polygon)
        for i, character in enumerate(line.text):
            if character in MARKS and box.height > 0:
                x = line.places[i] if line.places else None
                if len(line.text) == 1 or x is None:
                    x = box.left + (i + 0.5) * (box.right - box.left) / len(line.text)
                found.append((x, box))
    return found


def beside_mark(stroke, marks):
    return any(
        max(stroke.left - x, x - stroke.right) <= MARK_REACH * box.height
        and abs(stroke.y(x) - box.bottom_at(x)) <= 0.4 * box.height
        for x, box in marks
    )


def on_line(line, x, y):
    xs, ys = zip(*line.polygon, strict=True)
    return min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys)


def unread_signs(ink, rows, lines):
    """Single signs in a row of blanks that recognition returned no line for, as (l, t, r, b)."""
    found = set()
    for stroke, h in rows.items():
        left, right = int(max(0, stroke.left - ROW_REACH * h)), int(stroke.right + ROW_REACH * h)
        y = int(min(stroke.left_y, stroke.right_y) - max(2, stroke.thickness))
        top = max(0, int(y - 1.1 * h))
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink[top:y, left:right], connectivity=8)
        for x, dy, w, high, area in stats[1:]:
            sign = (left + int(x), top + int(dy), left + int(x + w), top + int(dy + high))
            middle = (sign[0] + sign[2]) / 2
            if (
                0.4 * h <= w <= 1.1 * h
                and 0.4 * h <= high <= 1.05 * h
                and area >= 0.15 * w * high
                and not any(on_line(line, middle, (sign[1] + sign[3]) / 2) for line in lines)
            ):
                found.add(sign)
    return sorted(found)


def missed_marks(gray, ink, rows, lines, read):
    """Stars that the text detection passed over, read on their own by ``read``."""
    cuts = []
    for left, top, right, bottom in unread_signs(ink, rows, lines):
        space = max(2, (bottom - top) // 6)
        cuts.append((max(0, left - space), max(0, top - space), right + space, bottom + space))
    texts = read([gray[y0:y1, x0:x1] for x0, y0, x1, y1 in cuts]) if cuts else []
    found = []
    for (x0, y0, x1, y1), text in zip(cuts, texts, strict=True):
        text = text.strip()
        if text in tuple(MARKS) and not any(
            line.polygon[0][0] < x1 and line.polygon[1][0] > x0 and abs(line.polygon[2][1] - y1) < 5
            for line in found
        ):
            found.append(TextLine(text, ((x0, y0), (x1, y0), (x1, y1), (x0, y1))))
    return found


def printed_blanks(gray, lines, read=None):
    """The blank lines of a page from top to bottom, and the stars found between them.

    ``read`` recognizes a list of cut-outs; without it no missed star is looked for.
    """
    boxes = [b for b in (Box.of(line.polygon) for line in lines) if b.readable]
    if not boxes:
        return [], []
    grain = grain_of(gray)
    ink = ink_of(gray, max(INK, 4.5 * grain))
    height = float(np.median([b.height for b in boxes]))
    strokes = strokes_of(ink, height)
    parts = [clear_part(ink, s, height) for s in strokes]
    clear = [part for part in parts if part]
    written = [s for s, part in zip(strokes, parts, strict=True) if not part]
    faint = []

    def printed(stroke, h):
        line, row, paper = contrast_of(gray, stroke)
        if paper < MINIMUM_PAPER or not clear_below(ink, stroke, h):
            return False
        text = text_contrast(gray, stroke, h, boxes)
        if line < MINIMUM_CONTRAST * text or row < MINIMUM_ROW_CONTRAST * text:
            return False
        if not faint:
            pale = ink_of(gray, max(PALE, 3.5 * grain))
            faint.append(cv2.connectedComponentsWithStats(pale, connectivity=8)[1:3])
        return stands_alone(faint[0], stroke, h)

    shortest = MINIMUM_LENGTH * min(b.height for b in boxes)
    long = [stroke for stroke in joined(clear, height) if stroke.length >= shortest]
    found = rows_of(long, written, boxes, printed)
    stars = missed_marks(gray, ink, found, lines, read) if read else []
    marks = marks_of([*lines, *stars])
    blanks = [s for s in found if not beside_mark(s, marks)]
    return sorted(blanks, key=lambda s: (s.left_y, s.left)), stars


@dataclass(frozen=True)
class Sign:
    """What is written into the text: a blank, or a star that recognition had missed."""

    text: str
    stroke: Stroke


def with_blanks(lines, blanks, stars=()):
    """The recognized lines with the blanks and missed stars written in; the rest stays.

    A blank inside a box goes into the text of that line. Blanks outside every box become
    a line of their own, put after the text on their left or before the text on their right.
    """
    signs = [Sign(BLANK, s) for s in blanks]
    for star in stars:
        (left, _), (right, _), (_, foot), _ = star.polygon
        signs.append(Sign(star.text, Stroke(left, right, foot, foot, 1)))
    boxes = [Box.of(line.polygon) for line in lines]
    inside_lines, outside = {}, []
    for sign in signs:
        if any(kept(line, b, sign) for line, b in zip(lines, boxes, strict=True)):
            continue
        holder = next((i for i, b in enumerate(boxes) if b.readable and holds(b, sign)), None)
        if holder is None:
            outside.append(sign)
        else:
            inside_lines.setdefault(holder, []).append(sign)
    after = [[line] for line in lines]
    for i, found in inside_lines.items():
        after[i] = [replace(lines[i], text=text_with(lines[i], boxes[i], found), places=())]
    before = {}
    for row in sign_rows(outside, boxes):
        side, i = neighbour(row, boxes)
        line = sign_line(row, boxes[i].height)
        if side == "left":
            after[i].append(line)
        else:
            before.setdefault(i, []).append(line)
    return [line for i, group in enumerate(after) for line in (*before.get(i, ()), *group)]


def holds(box, sign):
    middle = sign.stroke.middle
    return (
        box.left <= middle <= box.right
        and abs(sign.stroke.y(middle) - box.bottom_at(middle)) <= 0.3 * box.height
    )


def kept(line, box, sign):
    """Recognition read this blank itself, as an underscore at the end or start of a line."""
    if sign.text != BLANK or not line.text or not near_row(box, sign.stroke):
        return False
    after = line.text[-1] in UNDERSCORES and sign.stroke.left - box.right <= 0.8 * box.height
    ahead = line.text[0] in UNDERSCORES and box.left - sign.stroke.right <= 0.8 * box.height
    middle = sign.stroke.middle
    return (after and middle > box.right) or (ahead and middle < box.left)


def text_with(line, box, signs):
    count = max(1, len(line.text))
    places = line.places or [
        box.left + (i + 0.5) * (box.right - box.left) / count for i in range(len(line.text))
    ]
    text = line.text
    for sign in sorted(signs, key=lambda s: -s.stroke.left):
        at = sum(x < sign.stroke.middle for x in places)
        # Recognition reads some underscores itself.
        if set(UNDERSCORES) & set(line.text[max(0, at - 2) : at + 2]):
            continue
        first = "" if at == 0 or text[at - 1].isspace() else " "
        last = "" if at == len(text) or text[at].isspace() else " "
        text = f"{text[:at]}{first}{sign.text}{last}{text[at:]}"
    return text


def sign_rows(signs, boxes):
    """Signs that follow each other with no text between them."""
    rows = []
    for sign in sorted(signs, key=lambda s: s.stroke.left):
        size = min((b.height for b in boxes if near_row(b, sign.stroke)), default=0)
        for row in rows:
            last = row[-1].stroke
            if (
                abs(last.right_y - sign.stroke.left_y) <= 0.35 * size
                and sign.stroke.left - last.right <= ROW_REACH * size
                and not any(between(b, last, sign.stroke) for b in boxes)
            ):
                row.append(sign)
                break
        else:
            rows.append([sign])
    return rows


def between(box, left, right):
    middle = (box.left + box.right) / 2
    level = box.top < right.left_y <= box.bottom + 0.35 * box.height
    return left.right <= middle <= right.left and level


def near_row(box, stroke):
    return box.readable and abs(below(stroke, box)) <= 0.45 * box.height


def neighbour(row, boxes):
    """The text line beside the row of signs: the one on its left, or else on its right."""
    first, last = row[0].stroke, row[-1].stroke
    left = [i for i, b in enumerate(boxes) if near_row(b, first) and b.left < first.left]
    if left:
        return "left", max(left, key=lambda i: boxes[i].right)
    right = [i for i, b in enumerate(boxes) if near_row(b, last) and b.right > last.right]
    if right:
        return "right", min(right, key=lambda i: boxes[i].left)
    return "left", min(range(len(boxes)), key=lambda i: abs(boxes[i].bottom - first.left_y))


def sign_line(row, height):
    first, last = row[0].stroke, row[-1].stroke
    drop = 0.1 * height
    polygon = (
        (first.left, first.left_y - height + drop),
        (last.right, last.right_y - height + drop),
        (last.right, last.right_y + drop),
        (first.left, first.left_y + drop),
    )
    return TextLine(" ".join(sign.text for sign in row), polygon)
