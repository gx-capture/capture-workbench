"""Source-space geometry shared by scoring and overlap reconciliation."""

from fractions import Fraction
from statistics import median

from capture_runtime.ocr.domain.page.pane_order import (
    AnalysisBox,
    has_facing_prose,
    table_row_evidence,
)


def bounds(polygon):
    x, y = zip(*polygon, strict=True)
    return min(x), min(y), max(x), max(y)


def iou(a, b):
    def area(r):
        return max(0, r[2] - r[0]) * max(0, r[3] - r[1])

    common = area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))
    return common / (area(a) + area(b) - common) if common else 0


def match(truth, boxes, threshold):
    """Successive shortest augmenting paths. Forward costs are 1-IoU, reverse
    edges refund that cost. Stable index traversal breaks ties."""
    edges = [
        (i, j, 1 - Fraction(v))
        for i, a in enumerate(truth)
        for j, b in enumerate(boxes)
        if (v := iou(a, b)) >= threshold
    ]
    left = {}
    right = {}
    while True:
        dist = [float("inf") if i in left else 0 for i in range(len(truth))]
        costs = [float("inf")] * len(boxes)
        prev = {}
        # An augmenting path can alternate through every matched edge.
        # In the worst traversal order only one edge relaxes per pass.
        for _ in range(2 * len(left) + 1):
            changed = False
            for i, j, c in edges:
                if left.get(i) == j:
                    if costs[j] - c < dist[i]:
                        dist[i] = costs[j] - c
                        changed = True
                elif dist[i] + c < costs[j]:
                    costs[j] = dist[i] + c
                    prev[j] = i
                    changed = True
            if not changed:
                break
        end = min((j for j in prev if j not in right), key=lambda j: (costs[j], j), default=None)
        if end is None:
            return left
        while end is not None:
            i = prev[end]
            right[end] = i
            left[i], end = end, left.get(i)


def rows(boxes):
    def center(i):
        return (boxes[i][1] + boxes[i][3]) / 2

    tolerance = median(b[3] - b[1] for b in boxes) / 2
    groups = []
    for i in sorted(range(len(boxes)), key=center):
        if not groups or center(i) - center(groups[-1][0]) >= tolerance:
            groups.append([])
        groups[-1].append(i)
    return [sorted(g, key=lambda i: boxes[i][0]) for g in groups]


def column_split(boxes, groups, height):
    """Search gutters between adjacent boxes. A crossing box blocks its y interval."""
    gaps = {
        (boxes[a][2], boxes[b][0])
        for g in groups
        for a, b in zip(g, g[1:], strict=False)
        if boxes[a][2] < boxes[b][0]
    }
    for left, right in sorted(gaps, key=lambda p: (p[0] - p[1], p)):
        x = (left + right) / 2
        blocked = sorted((t, b) for a, t, z, b in boxes if a < x < z)
        start = 0
        for top, bottom in [*blocked, (height, height)]:
            if top - start >= height * 0.6:
                eligible = [g for g in groups if start <= boxes[g[0]][1] < top]
                if sum(boxes[g[0]][2] <= x <= boxes[g[-1]][0] for g in eligible) >= 3:
                    return x
            start = max(start, bottom)
    return None


# The measures of the pane rule, in line heights (the median box height), rows or shares.
GUTTER = 1.5  # Where two panes meet, each keeps its padding. Text closer than this shares a row.
RUNNING = 4  # A time, date, badge, read mark or short label is narrower. A line of text is wider.
FACING = 3  # Rows that must show running text on both sides. Fewer can be chance.
SPREAD = 0.25  # Share of the free stretch these rows must span. One card or header is shorter.
LEVEL = 0.25  # Cells of one grid row share their top and bottom this closely. Panes do by chance.


def facing(left, right, unit):
    """Count rows where a line of one side stands beside a line of the other,
    and measure the height they span. Two boxes are beside each other when
    they overlap over half the height of the shorter one. Each side counts its
    own rows, and the smaller count is the answer.

    A grid row does not count. Its cells (answer choices, form fields, table
    cells) are level with each other and more than GUTTER apart, and it holds
    a third cell besides the two that face each other. Such a row continues
    across the strip, so it says nothing about panes."""
    sides = [[b for b in side if b[2] - b[0] > RUNNING * unit] for side in (left, right)]

    def cells(a, b):
        level = abs(a[1] - b[1]) <= LEVEL * unit and abs(a[3] - b[3]) <= LEVEL * unit
        return level and max(a[0], b[0]) - min(a[2], b[2]) > GUTTER * unit

    def beside(a, b):
        if cells(a, b) and any(cells(a, c) and cells(b, c) for side in sides for c in side):
            return False
        return min(a[3], b[3]) - max(a[1], b[1]) > min(a[3] - a[1], b[3] - b[1]) / 2

    met = [
        [a for a in own if any(beside(a, b) for b in other)] for own, other in (sides, sides[::-1])
    ]
    if not all(met):
        return 0, 0
    spread = max(b[3] for side in met for b in side) - min(b[1] for side in met for b in side)
    return min(len(rows(side)) for side in met), spread


def free_run(blocked, top, bottom):
    """The longest stretch between top and bottom that no blocked interval touches."""
    start, run = top, (0, top, top)
    for t, b in [*sorted(blocked), (bottom, bottom)]:
        run = max(run, (t - start, start, t))
        start = max(start, b)
    return run


def pane_gutter(boxes, top, bottom):
    """Find where two panes meet. Return the right bank and the free stretch.

    Panes are read one after the other, and each scrolls on its own. Four
    layout facts tell their boundary from the gaps inside one flow of text:

    1. The window fixes the boundary, so an empty strip runs along it. Only
       bars of the whole window cross it (title, toolbar, input bar, task bar).
       The strip must be free over more than half the region's height. A
       shorter one is a local table, a card or a few short messages.
    2. The strip is wider than GUTTER line heights.
    3. Both panes carry lines of text at the same heights. In one conversation
       the sides take turns: a bubble has at most its time, read mark or
       avatar initials beside it. At least FACING rows must have running text
       on both sides of the strip. A grid row of three or more level cells
       does not count (see facing).
    4. Panes meet all along the boundary, so these rows lie apart. They must
       span more than SPREAD of the free stretch. The lines of one card, header
       or small table sit together, however long the empty strip beside them.
    5. The cells of a table row with lines of its column above and below count as
       one line, at least as wide as those, so the gaps between cells are no strip. Then
       at least one pair of long lines outside the table must face each other.
       This rule is the product's own code (table_row_evidence, has_facing_prose):
       comparing the two orders does not check it.

    The largest such strip (width times free height) wins.
    """
    unit = median(b[3] - b[1] for b in boxes)
    evidence, prose = table_row_evidence([AnalysisBox(i, *b) for i, b in enumerate(boxes)], unit)
    boxes = [(b.x0, b.y0, b.x1, b.y1) for b in evidence]
    best = (0,)
    for x in sorted({b[0] for b in boxes}):
        beside = [b for b in boxes if b[0] < x]
        for bank in sorted({b[2] for b in beside if b[2] < x}, reverse=True):
            length, start, end = free_run(
                [(b[1], b[3]) for b in beside if b[2] > bank], top, bottom
            )
            if length * 2 <= bottom - top:
                break
            if x - bank <= GUTTER * unit or (x - bank) * length <= best[0]:
                continue
            inside = [b for b in boxes if start < (b[1] + b[3]) / 2 < end]
            left = [b for b in inside if b[0] < x]
            count, spread = facing(left, [b for b in inside if b[0] >= x], unit)
            if (
                count >= FACING
                and spread > SPREAD * length
                and has_facing_prose(prose, x, start, end, unit)
            ):
                best = ((x - bank) * length, x, start, end)
    return best[1:] or None


def parallel_order(boxes, indices, top, bottom):
    """Read panes left to right, and keep the product's order inside each pane.

    The rows above and below the free stretch stay in place. The search then
    repeats inside each pane, so a third pane or a side panel is also found.

    Split: a list pane beside a conversation (bubbles or channel style), a
    side panel of text (thread, details), the message list and the reading
    pane of a mail client, a chat widget beside the text of its page, and the
    columns of a page.

    Left in product order: a bubble conversation, on a phone or inside a pane,
    and a channel-style conversation with avatar, name, time, full-width lines
    and indented replies. Each is one flow. A pane of short labels only (folder
    tree, icon captions) or a column of times stays mixed with its neighbour.
    A grid stays too when its rows hold three or more long cells (answer
    choices, a table), and so do three or more page columns whose lines are
    level row by row. A table or form with exactly two columns of long lines
    over more than half the height has the geometry of two page columns and is
    read column by column.
    """
    gutter = pane_gutter([boxes[i] for i in indices], top, bottom) if indices else None
    if gutter is None:
        return indices
    x, top, bottom = gutter
    before, left, right, after = parts = [], [], [], []
    for i in indices:
        y = (boxes[i][1] + boxes[i][3]) / 2
        parts[0 if y <= top else 3 if y >= bottom else 1 if boxes[i][0] < x else 2].append(i)
    return (
        before
        + parallel_order(boxes, left, top, bottom)
        + parallel_order(boxes, right, top, bottom)
        + after
    )


def replay(regions, height, ordering):
    if not regions:
        return []
    boxes = [bounds(r["polygon"]) for r in regions]
    if ordering == "order-parallel":
        # The text extent stands for the page: the runtime's reading order has no page size.
        extent = min(b[1] for b in boxes), max(b[3] for b in boxes)
        return [regions[i] for i in parallel_order(boxes, list(range(len(boxes))), *extent)]
    groups = rows(boxes)
    split = column_split(boxes, groups, height) if ordering == "order-columns" else None
    if split is None:
        return [regions[i] for g in groups for i in g]
    return [
        r
        for side in (False, True)
        for r in replay(
            [
                v
                for v, b in zip(regions, boxes, strict=True)
                if ((b[0] + b[2]) / 2 >= split) == side
            ],
            height,
            "order-rows",
        )
    ]
