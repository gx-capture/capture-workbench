"""Decode spotting responses without guessing the coordinate space from their values."""

import json
import re

LOCATION = re.compile(r"<\|LOC_(\d+)\|>")


def polygon(coords, source, extent):
    if not isinstance(coords, list):
        raise ValueError
    if len(coords) == 4 and all(isinstance(p, list) and len(p) == 2 for p in coords):
        coords = [v for pair in coords for v in pair]
    if len(coords) == 4:
        x, y, right, bottom = coords
        coords = [x, y, right, y, right, bottom, x, bottom]
    if len(coords) != 8:
        raise ValueError
    points = []
    for x, y in zip(coords[::2], coords[1::2], strict=True):
        if type(x) not in (int, float) or type(y) not in (int, float):
            raise ValueError
        if not (0 <= x <= extent[0] and 0 <= y <= extent[1]):
            raise ValueError
        points.append((x / extent[0] * source[0], y / extent[1] * source[1]))
    return points


def entries(answer):
    # A plain chat line can start with a bracketed time.
    items = None
    if answer.startswith(("[", "{")) and not LOCATION.search(answer):
        try:
            items = json.loads(answer)
        except json.JSONDecodeError:
            items = None
    if items is not None:
        if not isinstance(items, list):
            raise ValueError
        for item in items:
            if not isinstance(item, dict):
                raise ValueError
            yield item["text"], item.get("bbox", item.get("poly"))
        return
    for line in answer.splitlines():
        if not line.strip():
            continue
        # One odd line (a lone symbol, a stray token) must not discard the whole page.
        text = re.sub(r"<\|[^|>]*\|>", "", LOCATION.sub("", line)).strip()
        if not text:
            continue
        yield text, [int(v) for v in LOCATION.findall(line)] or None


def parse_spotting(answer, source, sent, space="normalized"):
    """Return regions and failure flag. An explicit empty JSON list is a valid blank page."""
    extent = {"normalized": (1000, 1000), "pixels": sent}[space]
    regions = []
    if not isinstance(answer, str) or not answer.strip():
        return [], True
    try:
        answer = answer.strip()
        if answer.startswith("```"):
            answer = answer.split("\n", 1)[1].removesuffix("```").strip()
        if not answer:
            return [], True
        for text, coords in entries(answer):
            if not isinstance(text, str) or not text.strip():
                raise ValueError
            try:
                box = polygon(coords, source, extent) if coords is not None else []
            except ValueError:
                box = []  # malformed location: keep the text, count it as unboxed
            regions.append(dict(text=text, polygon=box, confidence=None))
    except (ValueError, KeyError, IndexError, RecursionError, OverflowError):
        return [], True
    if not regions and answer != "[]":
        return [], True  # nothing readable in a non-empty answer
    return regions, False
