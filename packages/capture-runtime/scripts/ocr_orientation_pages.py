"""Upright pages to measure page orientation detection, and the same pages turned.

Text, tables, vertical text, text in two directions, nearly empty pages, pictures and
stamps in Traditional Chinese, Japanese and English. Chat and mail screens come from
``synthesize``, more documents from ``synthesize-documents``. A turn is the number of
degrees a page is turned clockwise, which is also the detector's label.
"""

import json
import math
import os
import random
from pathlib import Path

import ocr_document_pages as pages
import ocr_orientation_content as content
from ocr_screenshot_vertical import draw_line
from PIL import Image, ImageDraw

TURNS = (0, 90, 180, 270)
_TRANSPOSE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}
_PORTRAIT, _LANDSCAPE = (2480, 3508), (3508, 2480)
_MARGIN = 220
_SKEW = (2, 5)


def turn_image(image, turn):
    return image.transpose(_TRANSPOSE[turn]) if turn else image


def turn_points(points, size, turn):
    """Where points of an image of this size lie after the image is turned clockwise."""
    width, height = size
    moved = {
        0: lambda x, y: (x, y),
        90: lambda x, y: (height - y, x),
        180: lambda x, y: (width - x, height - y),
        270: lambda x, y: (y, width - x),
    }[turn]
    return [moved(x, y) for x, y in points]


def turn_box(box, size, turn):
    (a, b), (c, d) = turn_points([box[:2], box[2:]], size, turn)
    return [min(a, c), min(b, d), max(a, c), max(b, d)]


def paragraph(language, rng, count):
    return "".join(rng.sample(content.SENTENCES[language], count)).strip()


def numbers(language, rng):
    return content.NUMBERS[language].format(
        a=rng.randint(1000, 99999),
        y=rng.randint(2001, 2026),
        m=rng.randint(1, 12),
        d=rng.randint(1, 28),
        n=rng.randint(1200, 980000),
    )


def text_page(language, fonts, rng, size=_PORTRAIT):
    page = pages.Page(size, fonts)
    width = size[0] - 2 * _MARGIN
    page.paragraph(_MARGIN, 220, rng.choice(content.TITLES[language]), width, 76)
    y = page.paragraph(_MARGIN, 400, numbers(language, rng), width, 46) + 40
    for _ in range(rng.randint(3, 6) if size == _PORTRAIT else 3):
        y = page.paragraph(_MARGIN, y, paragraph(language, rng, rng.randint(2, 5)), width) + 40
    return page


def landscape_page(language, fonts, rng):
    return text_page(language, fonts, rng, _LANDSCAPE)


def columns(page, area, text, language, size):
    """Vertical lines from right to left in one tier. One truth line per column."""
    left, top, right, bottom = area
    count = (bottom - top) // size
    font = page.fonts.face(page.fonts.paths[0], size)
    lines = []
    x = right - size
    for start in range(0, len(text), count):
        if x < left:
            break
        part = text[start : start + count]
        lines.append(
            dict(text=part, box=draw_line(page.draw, font, part, (language, x, top, size)))
        )
        x -= round(size * 1.9)
    page.blocks.append(dict(kind="text", lines=lines, box=pages.union(v["box"] for v in lines)))


def vertical_page(language, fonts, rng, tiers=1):
    page = pages.Page(_PORTRAIT, fonts)
    size = rng.choice((50, 58, 66))
    step = (3508 - 2 * _MARGIN) // tiers
    for tier in range(tiers):
        text = paragraph(language, rng, 12 if tiers == 1 else 7) * rng.randint(1, 2)
        top = _MARGIN + tier * step
        area = _MARGIN, top, 2480 - _MARGIN, top + step - (120 if tiers > 1 else 0)
        columns(page, area, text, language, size)
    return page


def vertical_tiers_page(language, fonts, rng):
    return vertical_page(language, fonts, rng, 2)


def two_directions_page(language, fonts, rng):
    """A horizontal head and number line above vertical text."""
    page = pages.Page(_PORTRAIT, fonts)
    width = 2480 - 2 * _MARGIN
    page.paragraph(_MARGIN, 200, rng.choice(content.TITLES[language]), width, 76)
    top = page.paragraph(_MARGIN, 360, numbers(language, rng), width, 46) + 120
    text = paragraph(language, rng, 10)
    columns(page, (_MARGIN, top, 2480 - _MARGIN, rng.choice((2000, 3200))), text, language, 58)
    return page


def margin_note_page(language, fonts, rng):
    """Horizontal text with one line written sideways up the left margin."""
    page = text_page(language, fonts, rng)
    text = rng.choice(content.SENTENCES[language]).strip()
    note = pages.Page((fonts.width(text, 46) + 20, 80), fonts)
    note.write(10, 10, text, 46)
    left, top = 90, 900
    page.image.paste(turn_image(note.image, 270), (left, top))
    box = left, top, left + 80, top + note.image.width
    page.blocks.append(dict(kind="text", lines=[dict(text=text, box=box)], box=box))
    return page


def sparse_page(language, fonts, rng):
    page = pages.Page(_PORTRAIT, fonts)
    x, y = rng.randint(300, 1500), rng.randint(300, 3000)
    size = rng.choice((50, 80, 110))
    for i, text in enumerate(rng.choice(content.SPARSE[language])):
        page.paragraph(x, y + i * size * 2, text, 1800, size)
    return page


def picture_page(_language, fonts, rng):
    """A photograph-like scene: sky, ridges, a round light and dark uprights. No text."""
    page = pages.Page(rng.choice((_PORTRAIT, _LANDSCAPE)), fonts)
    width, height = page.image.size
    scene = Image.linear_gradient("L").resize((width, height))
    light, dark = ([rng.randint(*limits) for _ in range(3)] for limits in ((150, 250), (10, 120)))
    page.image.paste(Image.new("RGB", (width, height), tuple(light)))
    page.image.paste(Image.new("RGB", (width, height), tuple(dark)), mask=scene)
    x, y, r = rng.randint(300, width - 300), rng.randint(300, height // 2), rng.randint(80, 260)
    page.draw.ellipse((x - r, y - r, x + r, y + r), fill="#f6e7a8")
    for layer in range(3):
        base = height * (5 + layer) // 9
        ridge = [(i * width // 8, base - rng.randint(0, height // 6)) for i in range(9)]
        shade = tuple(v // (layer + 2) for v in light)
        page.draw.polygon([(0, height), *ridge, (width, height)], fill=shade)
    for _ in range(rng.randint(2, 9)):
        x, tall = rng.randint(0, width - 90), rng.randint(200, 900)
        page.draw.rectangle((x, height - tall, x + rng.randint(20, 90), height), fill="#20242a")
    return page


def stamp_page(_language, fonts, rng):
    """A red seal alone on the page, slightly turned as by hand."""
    page = pages.Page(_PORTRAIT, fonts)
    text, side = rng.choice(content.STAMPS), 620
    seal = Image.new("RGB", (side, side), "white")
    draw = ImageDraw.Draw(seal)
    shape = draw.ellipse if rng.random() < 0.5 else draw.rectangle
    shape((60, 160, 560, 460), outline="#c0281e", width=9)
    size = min(100, 420 // len(text) if not text.isascii() else 72)
    x = (side - fonts.width(text, size)) // 2
    for face, part in fonts.runs(text, size):
        draw.text((x, 310), part, font=face, fill="#c0281e", anchor="lm")
        x += math.ceil(face.getlength(part))
    seal = seal.rotate(rng.uniform(-8, 8), Image.Resampling.BICUBIC, fillcolor="white")
    left, top = rng.randint(200, 1600), rng.randint(300, 2600)
    page.image.paste(seal, (left, top))
    box = left + 60, top + 160, left + 560, top + 460
    page.blocks.append(dict(kind="text", lines=[dict(text=text, box=box)], box=box))
    return page


def table_page(template):
    return lambda language, fonts, rng: pages.table_page(template, language, fonts, rng)


_ALL, _CJK = ("zh-Hant", "ja", "en"), ("zh-Hant", "ja")
# Template: (drawing, languages, pages per language)
DRAWN = {
    "text": (text_page, _ALL, 6),
    "text-landscape": (landscape_page, _ALL, 3),
    "text-skewed": (text_page, _ALL, 4),
    **{name: (table_page(name), _ALL, 1) for name in pages.TABLE_TEMPLATES},
    "vertical-page": (vertical_page, _CJK, 8),
    "vertical-page-tiers": (vertical_tiers_page, _CJK, 3),
    "two-directions": (two_directions_page, _CJK, 4),
    "margin-note": (margin_note_page, _ALL, 3),
    "sparse": (sparse_page, _ALL, 5),
    "picture": (picture_page, ("none",), 8),
    "stamp": (stamp_page, ("none",), 6),
}


def drawn(folder, seed):
    """Yield (key, language, template, condition, image, place, blocks) of every page."""
    count = 0
    for template, (draw, languages, copies) in DRAWN.items():
        for language in languages:
            for number in range(1, copies + 1):
                key = f"{language}-{template}-{seed}-{number}"
                rng = random.Random(key)
                own = pages.FONTS.get(language, pages.FONTS["zh-Hant"])
                fonts = pages.Fonts(folder, (own[count % len(own)], *pages.FALLBACK))
                page = draw(language, fonts, rng)
                condition = list(pages.CONDITIONS)[(count + seed) % 3]
                tilt = (0.4, 0.9)
                if template == "text-skewed":
                    condition, tilt = "scan-200", _SKEW
                image, place = pages.deliver(page.image, condition, rng, tilt)
                yield key, language, template, condition, image, place, page.blocks
                count += 1


def synthesize_orientation(out, seed):
    out.mkdir(parents=True, exist_ok=True)
    folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    cases = []
    for key, language, template, condition, image, place, blocks in drawn(folder, seed):
        image.save(out / f"{key}.png")
        lines = [
            dict(text=line["text"], box=place(line["box"]))
            for block in blocks
            if block["kind"] == "text"
            for line in block["lines"]
        ]
        truth = json.dumps(dict(size=image.size, lines=lines), ensure_ascii=False)
        (out / f"{key}.json").write_text(truth, "utf8")
        text = "\n".join(pages.block_text(block) for block in blocks)
        cases.append(
            dict(
                id=key,
                # A picture has no text to compare.
                **(dict(kind="page", text=[text]) if text else dict(kind="spans", spans=[])),
                language=language,
                template=template,
                condition=condition,
                images=[f"{key}.png"],
                truth=f"{key}.json",
            )
        )
    (out / "cases.json").write_text(json.dumps(dict(cases=cases), indent=2), "utf8")


def turned_cases(manifest, cases, out):
    """Every page at every turn, as files that ``run`` reads. The truth stays with the page."""
    out.mkdir(parents=True, exist_ok=True)
    turned = []
    for case in cases:
        with Image.open(manifest.parent / case["images"][0]) as raw:
            image = raw.convert("RGB")
        for turn in TURNS:
            key = f"{case['id']}-t{turn}"
            turn_image(image, turn).save(out / f"{key}.png")
            turned.append(
                dict(
                    id=key,
                    kind="spans",
                    spans=[],
                    images=[f"{key}.png"],
                    page=case["id"],
                    turn=turn,
                )
            )
    (out / "cases.json").write_text(json.dumps(dict(cases=turned), indent=2), "utf8")
