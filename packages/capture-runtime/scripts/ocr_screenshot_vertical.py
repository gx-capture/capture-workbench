"""Two-tier vertical pages, appended after the horizontal ones.

One truth line is one vertical run, top to bottom, with no gap inside it.
Neighbouring lines sit two em apart, and half-size ruby fits in the gap
between them, as in print. A page has an upper tier and a lower tier, separated by at least two
em. Reading order is the upper tier from right to left, then the lower tier,
and the generator stores that order in ``pairs``.

Each character is centred in one em cell. 「」 use their vertical forms. Japanese
、。 sit in the upper right of the cell, and Traditional Chinese 、。 sit
in the centre, using the ordinary glyphs. The stored box is the union of
each glyph's ``textbbox``: ``Page.line`` stores that ink box for a horizontal
run, so a vertical line does the same.

Ruby rule followed here. ``VerticalPageReader.read_array`` transcribes only
NDLOCR LINE elements. Ruby is the block ルビ (block_rubi), so the reader does
not return it, and the primary comparison excludes it. The reading-order
policy still keeps each ruby run as its own region, to the right of the body
it annotates, and separates the two with a blank line. The ground truth
therefore keeps them apart. The ``+ruby`` scores count the ruby lines.
"""

import hashlib
import json
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

TEMPLATES = ("vertical", "vertical-ruby")
PLAIN, WITH_RUBY = TEMPLATES

# Pitch is the distance between vertical lines, two em. The blank band between
# the tiers is three em: wider than the pitch, as print separates its tiers.
_EM = 36
_MARGIN = 72
_PITCH = 72
_RUBY_EM = 18
_TIER_GAP = 108
_PAGE_W = 1100
_BG = "#eef2f6"
_INK = "#172336"
_MARKS = "、。"
# Brackets turn in vertical text; the truth keeps the logical character.
_VERTICAL_FORM = {"「": "﹁", "」": "﹂"}

# Invented prose. Each tier is one paragraph; its last line may be shorter.
_JA = (
    (
        "午後の予定は、青い桟橋に",
        "集まることです。12時までに",
        "星図を用意し、小舟の準備が",
        "整ったか確かめてください。",
        "緑の旗が見えたら、静かに",
        "列を作って待ちます。風が",
        "強い日は、白い小屋で",
        "落ち合います。",
    ),
    (
        "夕方になると、灯台の下で",
        "簡単な打ち合わせをします。",
        "地図の3番の地点まで歩き、",
        "そこで赤い箱を受け取ります。",
        "「北の道」は工事中なので、",
        "川沿いの道を使ってください。",
        "遅れても18時までは",
        "待っています。",
    ),
)
_ZH = (
    (
        "下午的安排，是在藍色碼頭",
        "集合。請在12點前備好",
        "星圖，並確認小船已經",
        "準備完成。看見綠旗之後，",
        "請安靜地排好隊伍等候。",
        "風大的日子，改在白色",
        "小屋前面碰面。",
    ),
    (
        "傍晚時分，大家在燈塔下面",
        "做一次簡短的討論。請走到",
        "地圖上的3號地點，並在",
        "那裡收下紅色的箱子。",
        "「北面的路」正在施工，",
        "請改走河邊的那條小路。",
        "晚到也會等到18點。",
    ),
)
_JA_RUBY = (
    (
        ("桟橋の前で、午後の予定を", "さんばし"),
        ("確かめながら、12時までに", None),
        ("星図を広げて小舟を見ます。", "せいず"),
        ("緑の旗が並ぶ場所は、白い", "みどり"),
        ("小屋のすぐ近くです。風が", None),
        ("強いときは、列を短くして", None),
        ("静かに待ちます。", None),
    ),
    (
        ("灯台の下で、簡単な打合せ", "とうだい"),
        ("をします。地図の3番まで", None),
        ("歩き、赤い箱を受け取ります。", None),
        ("「北の道」は工事中です。", None),
        ("川沿いの道を使って、18時", None),
        ("までは同じ場所に集まって", None),
        ("待っています。", None),
    ),
)


def _row(item):
    return (item, None) if isinstance(item, str) else item


def _ink_box(boxes):
    """Union of glyph ink, the same ``textbbox`` a horizontal line stores."""
    return [
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    ]


def _place(measured, cell, upper_right):
    left, top, right, bottom = measured
    x0, y0, x1, y1 = cell
    ink_w, ink_h = right - left, bottom - top
    if upper_right:
        target_x, target_y = x1 - ink_w, y0
    else:
        target_x = x0 + (x1 - x0 - ink_w) / 2
        target_y = y0 + (y1 - y0 - ink_h) / 2
    return target_x - left, target_y - top


def _draw_line(draw, font, text, place):
    language, x, y, em = place
    boxes = []
    for index, char in enumerate(text):
        cell = (x, y + index * em, x + em, y + (index + 1) * em)
        glyph = _VERTICAL_FORM.get(char, char)
        measured = draw.textbbox((0, 0), glyph, font=font, anchor="lt")
        origin = _place(measured, cell, language == "ja" and char in _MARKS)
        draw.text(origin, glyph, font=font, fill=_INK, anchor="lt")
        boxes.append(draw.textbbox(origin, glyph, font=font, anchor="lt"))
    return _ink_box(boxes)


def _record(text, box, tier, role):
    return dict(text=text, box=box, message=tier, role=role, panel="main", side=None)


def _xs(count, width):
    right = width - _MARGIN - _EM
    return [right - index * _PITCH for index in range(count)]


def _ruby_x(body_x):
    return body_x + _EM + (_PITCH - _EM - _RUBY_EM) // 2


def _band(tier):
    return max(len(_row(item)[0]) for item in tier) * _EM


def _render(font_path, language, tiers):
    height = _MARGIN + _band(tiers[0]) + _TIER_GAP + _band(tiers[1]) + _MARGIN
    image = Image.new("RGB", (_PAGE_W, height), _BG)
    draw = ImageDraw.Draw(image)
    body_font = ImageFont.truetype(str(font_path), _EM)
    ruby_font = ImageFont.truetype(str(font_path), _RUBY_EM)
    lines = []
    top = _MARGIN
    for tier_index, tier in enumerate(tiers):
        xs = _xs(len(tier), _PAGE_W)
        for x, item in zip(xs, tier, strict=True):
            text, ruby = _row(item)
            box = _draw_line(draw, body_font, text, (language, x, top, _EM))
            lines.append(_record(text, box, tier_index, "body"))
            if not ruby:
                continue
            ruby_box = _draw_line(
                draw,
                ruby_font,
                ruby,
                (language, _ruby_x(x), top, _RUBY_EM),
            )
            lines.append(_record(ruby, ruby_box, tier_index, "ruby"))
        top += _band(tier) + _TIER_GAP
    return image, lines


def _write_page(out, seed, face, page):
    language, template, tiers = page
    font, digest = face
    image, lines = _render(font, language, tiers)
    body = [index for index, line in enumerate(lines) if line["role"] != "ruby"]
    key = f"{language}-{template}-light-1-0"
    path = Path(out) / f"{key}.png"
    image.save(path)
    meta = dict(template=template, language=language, theme="light", scale=1, writing="vertical")
    truth = dict(
        meta,
        seed=seed,
        font=font.name,
        font_sha256_prefix=digest,
        size=list(image.size),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        lines=lines,
        pairs=[list(pair) for pair in pairwise(body)],
    )
    path.with_suffix(".json").write_text(json.dumps(truth, ensure_ascii=False), encoding="utf8")
    return dict(meta, id=key, kind="lines", images=[path.name], truth=f"{key}.json")


def add_vertical_cases(out, seed, fonts, cases):
    """Append the three vertical cases. ``fonts`` maps a language to (path, digest)."""
    pages = (
        ("ja", PLAIN, _JA),
        ("zh-Hant", PLAIN, _ZH),
        ("ja", WITH_RUBY, _JA_RUBY),
    )
    for language, template, tiers in pages:
        if language not in fonts:
            continue
        cases.append(_write_page(out, seed, fonts[language], (language, template, tiers)))
