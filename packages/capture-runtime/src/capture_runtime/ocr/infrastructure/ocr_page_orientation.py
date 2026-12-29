"""Decide whether a page lies on its side or upside down.

Standard library only. A turn is the number of degrees a page is turned clockwise. The
orientation classifier proposes one, and the page's own text lines have to confirm it:
the classifier takes upright vertical writing for a page on its side, whatever its score.
In doubt the page stays as it is. The rule and its limits were measured in #666.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import mean

TURNS = (0, 90, 180, 270)
# The cropper lays a box this much taller than wide on its left side before it is read.
TALL_LINE_ASPECT = 1.5
# Long boxes that lie one way, for each that lies the other way. A page may hold a turned
# part, and then no turn is right for all of it.
ALIKE_LINES = 4
SAMPLED_LINES = 8
# How much better the lines have to read one way than upside down.
MINIMUM_SCORE_MARGIN = 0.2
# Characters of vertical writing, set upright side by side, read at least this well.
MINIMUM_VERTICAL_SCORE = 0.6
# What a strip read as a horizontal line is if its writing is vertical.
_VERTICAL_WRITING = {"h0": "v270", "h180": "v90", "h90": "v0", "h270": "v180"}


def page_orientation_declaration() -> dict[str, object]:
    """The rule as the OCR profile records it."""

    return {
        "classifierDevice": "cpu",
        "confirmation": {
            "alikeLines": ALIKE_LINES,
            "minimumScoreMargin": MINIMUM_SCORE_MARGIN,
            "minimumVerticalScore": MINIMUM_VERTICAL_SCORE,
            "sampledLines": SAMPLED_LINES,
            "tallLineAspect": TALL_LINE_ASPECT,
        },
    }


@dataclass(frozen=True, slots=True)
class LineEvidence:
    """How the long lines of a page lie, and how well the longest of them read each way.

    A line's scores are keyed by the turn the page would have, after ``h`` for horizontal
    or ``v`` for vertical writing. A line speaks only for the four of these eight cases
    that can give its box its shape.
    """

    tall: int
    wide: int
    lines: tuple[Mapping[str, float], ...] = ()

    @property
    def lie_alike(self) -> bool:
        """Short boxes have no direction to speak of, so a page needs a long one."""
        fewer, more = sorted((self.tall, self.wide))
        return more > 0 and more >= ALIKE_LINES * fewer


def classified_turn(scores: Mapping[str, float]) -> int:
    return int(max(scores, key=lambda label: scores[label]))


def reading_direction(polygon: Sequence[Sequence[float]]) -> tuple[int, float]:
    """Where on the page the strip of a line runs, in degrees clockwise from the right,
    and how long the line is for its height: 0 for a box without height or width.

    The detector may start a skewed box at another corner, so the order of the corners
    decides, not the shape of the box on the page.
    """

    corners = [(float(x), float(y)) for x, y in polygon]
    edges = [
        (end[0] - start[0], end[1] - start[1])
        for start, end in zip(corners, corners[1:] + corners[:1], strict=True)
    ]
    lengths = [math.hypot(*edge) for edge in edges]
    width, height = max(lengths[::2]), max(lengths[1::2])
    # A tall crop laid on its left side runs along the second edge.
    x, y = edges[1] if height >= TALL_LINE_ASPECT * width else edges[0]
    quarter = (0 if x > 0 else 2) if abs(x) >= abs(y) else (1 if y > 0 else 3)
    shorter, longer = sorted((width, height))
    return 90 * quarter, longer / shorter if shorter else 0.0


def strip_cases(direction: int) -> tuple[str, ...]:
    """The cases that the strip of a line in this direction speaks for: read as it is, read
    upside down, and the characters of both set upright, as vertical writing."""

    cases = ("h", direction), ("h", direction + 180), ("v", direction + 270), ("v", direction + 90)
    return tuple(f"{writing}{turn % 360}" for writing, turn in cases)


def turn_from_lines(evidence: LineEvidence) -> int:
    """The turn the lines agree on; none when they read no better one way than the other."""

    if not evidence.lie_alike:
        return 0
    shape = "h90" if evidence.tall > evidence.wide else "h0"
    group = [line for line in evidence.lines if shape in line]
    if not group:
        return 0
    marks = {case: mean(line[case] for line in group) for case in group[0]}
    best, other = sorted((case for case in marks if case[0] == "h"), key=lambda c: -marks[c])
    if marks[best] - marks[other] < MINIMUM_SCORE_MARGIN or best == "h0":
        return 0
    vertical = _VERTICAL_WRITING[best]
    return int((vertical if marks[vertical] >= MINIMUM_VERTICAL_SCORE else best)[1:])


def confirmed_turn(proposed: int, evidence: LineEvidence) -> int:
    """The classifier's turn when the lines give the same one, otherwise none."""

    return proposed if proposed and turn_from_lines(evidence) == proposed else 0


__all__ = [
    "SAMPLED_LINES",
    "TALL_LINE_ASPECT",
    "TURNS",
    "LineEvidence",
    "classified_turn",
    "confirmed_turn",
    "page_orientation_declaration",
    "reading_direction",
    "strip_cases",
    "turn_from_lines",
]
