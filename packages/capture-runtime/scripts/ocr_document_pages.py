"""Printed document pages: rare characters, and tables between or beside text.

A page is drawn at 300 dpi and then delivered three ways: clean at 200 dpi, and
like an office scan at 200 and 150 dpi (skew, blur, paper tone, noise, JPEG).
The truth lists the page's blocks in reading order. A text block holds one
paragraph, a table block its cells with row, column and spans. Boxes are
half-open pixels of the delivered image.
"""

import hashlib
import io
import json
import math
import os
import random
import re
from functools import cache
from pathlib import Path

import ocr_document_content as content
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

DRAWN_DPI = 300
# Name: (dpi, scanned)
CONDITIONS = {"clean-200": (200, False), "scan-200": (200, True), "scan-150": (150, True)}
RARE_TEMPLATES = (
    *(group for _, group in content.WRITTEN),
    *(name for _, name, _ in content.SAMPLED),
)
TABLE_TEMPLATES = (
    "table-ruled",
    "table-borderless",
    "table-merged",
    "table-form",
    "table-full-page",
    "table-two-columns",
)
TEMPLATES = (*RARE_TEMPLATES, *TABLE_TEMPLATES)
_HALF_PAGE, _FULL_PAGE = (2480, 1748), (2480, 3508)
_MARGIN = 200
_SIZE = 50  # 12 pt at 300 dpi
_PAD = 14
# The page font changes from page to page; the rest draw what it lacks, as an office
# program does. The entries of one tuple are tried in order.
FALLBACK = ("mingliu.ttc", "msjh.ttc", "mingliub.ttc", "simsunb.ttf", "msgothic.ttc")
FONTS = {
    "zh-Hant": ("kaiu.ttf", "mingliu.ttc", "msjh.ttc"),
    "ja": ("YuGothR.ttc", "msgothic.ttc", "meiryo.ttc"),
    "en": ("times.ttf", "arial.ttf", "calibri.ttf"),
}
_UNASSIGNED = "\U0010fffe"


class Fonts:
    """One page font with fallbacks. A character no font draws is refused."""

    def __init__(self, folder, names):
        self.paths = [folder / name for name in names if (folder / name).is_file()]
        if not self.paths:
            raise ValueError("No page font is installed")

    @cache  # noqa: B019 - lives as long as the page set
    def face(self, path, size):
        return ImageFont.truetype(str(path), size)

    @cache  # noqa: B019
    def path(self, char):
        """The first font with a glyph: neither blank nor the font's missing-glyph box."""
        for path in self.paths:
            face = self.face(path, 64)
            glyph, missing = face.getmask(char), face.getmask(_UNASSIGNED)
            if char.isspace() or (
                glyph.getbbox() and (glyph.size, bytes(glyph)) != (missing.size, bytes(missing))
            ):
                return path
        return None

    def runs(self, text, size):
        """The text cut where the font changes."""
        found = []
        for char in text:
            path = self.path(char)
            if path is None:
                raise ValueError(f"No installed font draws U+{ord(char):04X}")
            if found and found[-1][0] == path:
                found[-1][1] += char
            else:
                found.append([path, char])
        return [(self.face(path, size), part) for path, part in found]

    def width(self, text, size):
        return math.ceil(sum(face.getlength(part) for face, part in self.runs(text, size)))

    def wrap(self, text, size, width):
        """Break between ideographs, but keep a number or Latin word whole."""
        lines, line = [], ""
        for token in re.findall(r"[\x21-\x7e×²]+|.", text):
            if line and self.width(line + token, size) > width:
                lines.append(line.rstrip())
                line = token.lstrip()
            else:
                line += token
        return [*lines, line]


class Page:
    def __init__(self, size, fonts):
        self.image = Image.new("RGB", size, "white")
        self.draw = ImageDraw.Draw(self.image)
        self.fonts = fonts
        self.blocks = []

    def write(self, x, y, text, size=_SIZE):
        """Draw one line on a common baseline. The box is its ink."""
        base, left = y + round(size * 0.88), x
        boxes = []
        for face, part in self.fonts.runs(text, size):
            self.draw.text((left, base), part, font=face, fill="black", anchor="ls")
            boxes.append(self.draw.textbbox((left, base), part, font=face, anchor="ls"))
            left += face.getlength(part)
        return union(boxes)

    def paragraph(self, x, y, text, width, size=_SIZE):
        """One text block. Returns the y below it."""
        lines = []
        for line in self.fonts.wrap(text, size, width):
            lines.append(dict(text=line, box=self.write(x, y, line, size)))
            y += round(size * 1.6)
        self.blocks.append(dict(kind="text", lines=lines, box=union(v["box"] for v in lines)))
        return y

    def table(self, x, y, widths, cells, ruled=True, size=44):
        """Cells are (row, column, row span, column span, text). Returns the y below."""
        lefts = [x + sum(widths[:i]) for i in range(len(widths) + 1)]
        step = round(size * 1.35)
        wrapped = [
            self.fonts.wrap(text, size, lefts[c + across] - lefts[c] - 2 * _PAD)
            for _, c, _, across, text in cells
        ]
        rows = max(r + down for r, _, down, _, _ in cells)
        heights = [step + 2 * _PAD] * rows
        for (r, _, down, _, _), lines in zip(cells, wrapped, strict=True):
            if down == 1:
                heights[r] = max(heights[r], len(lines) * step + 2 * _PAD)
        tops = [y + sum(heights[:i]) for i in range(rows + 1)]
        truth = []
        for (r, c, down, across, text), lines in zip(cells, wrapped, strict=True):
            box = (lefts[c], tops[r], lefts[c + across], tops[r + down])
            if ruled:
                self.draw.rectangle(box, outline="black", width=3)
            top = (box[1] + box[3] - len(lines) * step) // 2
            for i, line in enumerate(lines):
                number = across == 1 and re.fullmatch(r"[\d,.]+", line)
                left = box[2] - _PAD - self.fonts.width(line, size) if number else box[0] + _PAD
                self.write(left, top + i * step, line, size)
            truth.append(dict(row=r, column=c, rows=down, columns=across, text=text))
        if not ruled:
            for line in (tops[0], tops[1], tops[-1]):
                self.draw.line((lefts[0], line, lefts[-1], line), fill="black", width=3)
        box = (lefts[0], tops[0], lefts[-1] + 1, tops[-1] + 1)
        self.blocks.append(dict(kind="table", cells=truth, box=box))
        return tops[-1]


def union(boxes):
    left, top, right, bottom = zip(*boxes, strict=True)
    return min(left), min(top), max(right), max(bottom)


def rare_page(fonts, lines):
    page = Page(_HALF_PAGE, fonts)
    for i, line in enumerate(lines):
        page.paragraph(_MARGIN, 120 + i * 108, line, _HALF_PAGE[0] - 2 * _MARGIN, 54)
    return page


def items(words, rng, rows):
    """Item rows with a number, a quantity, a unit price and their product."""
    for number in range(1, rows + 1):
        name, model, unit = rng.choice(words["items"])
        count, price = rng.randint(2, 480), rng.randint(15, 9800)
        yield (str(number), name, model, str(count), unit, f"{price:,}", f"{count * price:,}")


def grid(rows):
    return [(r, c, 1, 1, text) for r, row in enumerate(rows) for c, text in enumerate(row)]


ITEM_WIDTHS = (130, 440, 380, 200, 200, 280, 370)


def item_table(page, y, words, rng, rows, ruled):
    cells = grid([words["head"], *items(words, rng, rows)])
    return page.table(_MARGIN, y, ITEM_WIDTHS, cells, ruled)


def merged_table(page, y, words, rng):
    """A two-level head, a first column over several rows, and a total row."""
    kind, item, first, second, total, count, amount = words["spans"]
    cells = [(0, 0, 2, 1, kind), (0, 1, 2, 1, item), (0, 2, 1, 2, first), (0, 4, 1, 2, second)]
    cells += [(1, c, 1, 1, count if c % 2 == 0 else amount) for c in range(2, 6)]
    row = 2
    for group in words["groups"]:
        size = rng.randint(2, 4)
        cells.append((row, 0, size, 1, group))
        for name, *_ in rng.sample(words["items"], size):
            numbers = [rng.randint(*limits) for limits in ((2, 480), (900, 98000)) * 2]
            cells += [(row, c, 1, 1, f"{v:,}") for c, v in enumerate(numbers, 2)]
            cells.append((row, 1, 1, 1, name))
            row += 1
    cells += [(row, 0, 1, 2, total), (row, 2, 1, 2, "318,450"), (row, 4, 1, 2, "287,906")]
    return page.table(_MARGIN, y, (320, 480, 280, 360, 280, 360), sorted(cells))


def form_table(page, y, words):
    """Label and value pairs. A single value runs across the rest of the row."""
    cells = []
    for r, (label, value, *rest) in enumerate(words["form"]):
        cells += [(r, 0, 1, 1, label), (r, 1, 1, 1 if rest else 3, value)]
        cells += [(r, c, 1, 1, text) for c, text in enumerate(rest, 2)]
    return page.table(_MARGIN, y, (320, 740, 320, 700), cells)


def two_columns(page, words, rng):
    """A paragraph, a small table and a paragraph on the left, text on the right."""
    width = 980
    y = page.paragraph(_MARGIN, 380, words["before"], width) + 40
    head = [words["head"][i] for i in (1, 3, 6)]
    rows = [[row[1], row[3], row[6]] for row in items(words, rng, 9)]
    y = page.table(_MARGIN, y, (460, 200, 320), grid([head, *rows])) + 60
    page.paragraph(_MARGIN, y, words["after"], width)
    y = 380
    for text in (words["side"], *words["beside"]):
        y = page.paragraph(_MARGIN + width + 120, y, text, width) + 40


def table_page(template, language, fonts, rng):
    words = content.TABLE_WORDS[language]
    page = Page(_FULL_PAGE, fonts)
    width = _FULL_PAGE[0] - 2 * _MARGIN
    page.paragraph(_MARGIN, 200, rng.choice(words["titles"]), width, 72)
    if template == "table-two-columns":
        two_columns(page, words, rng)
        return page
    if template == "table-full-page":
        item_table(page, 360, words, rng, 34, True)
        return page
    y = page.paragraph(_MARGIN, 380, words["before"], width) + 50
    if template == "table-merged":
        y = merged_table(page, y, words, rng)
    elif template == "table-form":
        y = form_table(page, y, words)
    else:
        y = item_table(page, y, words, rng, rng.randint(9, 14), template == "table-ruled")
    y = page.paragraph(_MARGIN, y + 60, words["after"], width) + 40
    page.paragraph(_MARGIN, y, words["side"], width)
    return page


def noise(size, rng, sigma):
    """Seeded: Pillow's own noise effect is not."""
    small = Image.frombytes("L", size, rng.randbytes(size[0] * size[1]))
    return small.filter(ImageFilter.GaussianBlur(0.6)).point(
        lambda v: max(0, min(255, round(128 + (v - 128) * sigma / 40)))
    )


def deliver(image, condition, rng, tilt=(0.4, 0.9)):
    """Return the delivered image and the function that moves a drawn box onto it."""
    dpi, scanned = CONDITIONS[condition]
    scale = dpi / DRAWN_DPI
    size = tuple(round(v * scale) for v in image.size)
    angle = rng.choice((-1, 1)) * rng.uniform(*tilt) if scanned else 0
    if scanned:
        image = image.rotate(angle, Image.Resampling.BICUBIC, fillcolor="white")
    image = image.resize(size, Image.Resampling.LANCZOS)
    if scanned:
        image = image.convert("L").filter(ImageFilter.GaussianBlur(0.7 * dpi / 200))
        image = image.point(lambda v: round(48 + v * 194 / 255))
        image = ImageChops.add(image, noise(size, rng, 6), offset=-128).convert("RGB")
        stream = io.BytesIO()
        image.save(stream, "JPEG", quality=60)
        image = Image.open(stream).convert("RGB")
    turn = math.radians(angle)
    middle = size[0] / 2, size[1] / 2

    def place(box):
        corners = [(x * scale, y * scale) for x in (box[0], box[2]) for y in (box[1], box[3])]
        turned = [
            (
                middle[0] + (x - middle[0]) * math.cos(turn) + (y - middle[1]) * math.sin(turn),
                middle[1] - (x - middle[0]) * math.sin(turn) + (y - middle[1]) * math.cos(turn),
            )
            for x, y in corners
        ]
        xs, ys = zip(*turned, strict=True)
        return [
            max(0, math.floor(min(xs))),
            max(0, math.floor(min(ys))),
            min(size[0], math.ceil(max(xs))),
            min(size[1], math.ceil(max(ys))),
        ]

    return image, place


def block_text(block):
    parts = block["lines"] if block["kind"] == "text" else block["cells"]
    return "\n".join(part["text"] for part in parts)


def drawn_pages(folder, seed, quick):
    """Yield (language, template, number, page)."""

    def fonts(language, number):
        own = FONTS[language]
        return Fonts(folder, (own[number % len(own)], *FALLBACK))

    count = 0
    for (language, group), lines in content.WRITTEN.items():
        yield language, group, 1, rare_page(fonts(language, count), lines)
        count += 1
    for language, name, pages in content.SAMPLED:
        faces = [fonts(language, count + i) for i in range(pages)]
        samples = content.sampled_pages(language, name, seed, [face.path for face in faces])
        for number, (face, lines) in enumerate(zip(faces, samples, strict=True), 1):
            yield language, name, number, rare_page(face, lines)
            count += 1
    for language, copies in (("zh-Hant", 1 if quick else 3), ("ja", 1)):
        for template in TABLE_TEMPLATES:
            for number in range(1, copies + 1):
                rng = random.Random(f"{seed}-{language}-{template}-{number}")
                page = table_page(template, language, fonts(language, count), rng)
                yield language, template, number, page
                count += 1


def synthesize_documents(out, seed, quick=False):
    out.mkdir(parents=True, exist_ok=True)
    folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    conditions = list(CONDITIONS)[:1] if quick else list(CONDITIONS)
    cases = []
    for language, template, number, page in drawn_pages(folder, seed, quick):
        for condition in conditions:
            key = f"{language}-{template}-{number}-{condition}"
            image, place = deliver(page.image, condition, random.Random(f"{seed}-{key}"))
            path = out / f"{key}.png"
            image.save(path)
            blocks = [
                dict(block, box=place(block["box"]))
                if block["kind"] == "table"
                else dict(kind="text", box=place(block["box"]), text=block_text(block))
                for block in page.blocks
            ]
            truth = dict(
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                size=image.size,
                blocks=blocks,
            )
            (out / f"{key}.json").write_text(json.dumps(truth, ensure_ascii=False), "utf8")
            cases.append(
                dict(
                    id=key,
                    kind="page",
                    language=language,
                    template=template,
                    condition=condition,
                    images=[path.name],
                    truth=f"{key}.json",
                    text=["\n".join(block_text(block) for block in page.blocks)],
                )
            )
    (out / "cases.json").write_text(json.dumps(dict(cases=cases), indent=2), "utf8")
