"""Whole-screen pages appended after the horizontal and vertical ones.

Every painted string is a truth line. The letter on an avatar is a
``monogram`` — channel pages already use ``avatar`` for initials that stay in
the score — and is left out of the counts the way ruby is. Graphic boxes are
half-open source pixels and do not cover a truth line, except that letter.
Layouts are written in units of a screen at 100 %; a page enlarges them the
way its device does, so text and graphics have the size a real one shows.
Each page owns ``Random(seed)``.
"""

import hashlib
import json
import random
from itertools import pairwise
from pathlib import Path

from ocr_screenshot_whole_screen_icons import PAINTERS
from PIL import Image, ImageDraw, ImageFont

TEMPLATES = ("whole-screen-wide", "whole-screen-desktop", "whole-screen-phone")
_WIDE, _DESKTOP, _PHONE = (2560, 1600), (1920, 1080), (1170, 2532)
# Pixels per layout unit: a desktop at 150 %, one at 100 %, and a phone.
_UNIT = {_WIDE: 1.5, _DESKTOP: 1, _PHONE: 2.25}
# Both themes on every layout, and all three chat languages, capped at twelve.
# Quick keeps one wide page and one phone page, neither English, so a run that
# only found the English font adds none.
_PAGES = (
    ("ja", "whole-screen-wide", "light", _WIDE, True),
    ("zh-Hant", "whole-screen-wide", "dark", _WIDE, False),
    ("en", "whole-screen-wide", "light", _WIDE, False),
    ("en", "whole-screen-wide", "dark", _WIDE, False),
    ("zh-Hant", "whole-screen-desktop", "light", _DESKTOP, False),
    ("ja", "whole-screen-desktop", "dark", _DESKTOP, False),
    ("en", "whole-screen-desktop", "light", _DESKTOP, False),
    ("ja", "whole-screen-desktop", "light", _DESKTOP, False),
    ("zh-Hant", "whole-screen-phone", "dark", _PHONE, True),
    ("en", "whole-screen-phone", "light", _PHONE, False),
    ("ja", "whole-screen-phone", "dark", _PHONE, False),
    ("zh-Hant", "whole-screen-phone", "light", _PHONE, False),
)
_AVATARS = ("#5b8fa8", "#c47b4a", "#6a9a6e", "#8d6eaf")
_TOOLS = tuple(
    PAINTERS[name]
    for name in (
        "menu",
        "arrow_left",
        "arrow_right",
        "magnifier",
        "folder",
        "bell",
        "plus",
        "info",
        "gear",
        "more",
    )
)
_APPS = tuple(
    PAINTERS[name]
    for name in ("grid", "folder", "magnifier", "bell", "gear", "smiley", "plane", "sheet")
)
_BUTTONS = tuple(PAINTERS[name] for name in ("minimize", "maximize", "close"))


class Pen:
    """The Pillow shapes used here, in layout units. ``xy`` is a flat sequence."""

    def __init__(self, draw, unit):
        self.draw, self.unit = draw, unit

    def _shape(self, name, xy, *angles, width=1, **colors):
        points = [value * self.unit for value in xy]
        getattr(self.draw, name)(points, *angles, width=round(width * self.unit), **colors)

    def rectangle(self, xy, **style):
        self._shape("rectangle", xy, **style)

    def rounded_rectangle(self, xy, radius, **style):
        self._shape("rounded_rectangle", xy, radius * self.unit, **style)

    def ellipse(self, xy, **style):
        self._shape("ellipse", xy, **style)

    def line(self, xy, **style):
        self._shape("line", xy, **style)

    def polygon(self, xy, **style):
        self._shape("polygon", xy, **style)

    def arc(self, xy, start, end, **style):
        self._shape("arc", xy, start, end, **style)


class Screen:
    def __init__(self, size, theme, font_path, copy):
        import ocr_screenshot_synthesis as synthesis

        words, seed = copy
        bg, panel, bubble, ink = synthesis.PALETTES[theme]
        self.bg, self.panel, self.bubble, self.ink = bg, panel, bubble, ink
        self.image, self.unit = Image.new("RGB", size, bg), _UNIT[size]
        self.canvas = ImageDraw.Draw(self.image)
        self.draw = Pen(self.canvas, self.unit)
        self.font_path = font_path
        self.names, self.date, self.body = words[:2], words[2], words[3:]
        random.Random(seed).shuffle(self.body)
        self.lines, self.graphics, self.panels = [], [], {}

    def wash(self, box, color):
        self.draw.rectangle(tuple(box), fill=color)

    def chip(self, box, color):
        self.draw.rounded_rectangle(tuple(box), 8, fill=color)

    def _graphic(self, kind, box):
        self.graphics.append(dict(kind=kind, box=[round(v * self.unit) for v in box]))

    def mark(self, kind, box, painter):
        painter(self.draw, box, self.ink)
        self._graphic(kind, box)

    def avatar(self, box, color, letter, place):
        self.draw.ellipse(box, fill=color)
        self._graphic("avatar", box)
        if letter:
            self._letter(box, letter, place)

    def _face(self, size):
        return ImageFont.truetype(str(self.font_path), round(size * self.unit))

    def _letter(self, box, letter, place):
        panel, message = place
        size = 16
        ink = self.canvas.textbbox((0, 0), letter, font=self._face(size), anchor="lt")
        x = (box[0] + box[2] - (ink[0] + ink[2]) / self.unit) / 2
        y = (box[1] + box[3] - (ink[1] + ink[3]) / self.unit) / 2
        self.text((x, y, size), letter, ("monogram", panel, message, None))

    def text(self, place, content, mark):
        x, y, size = place
        role, panel, message, side = mark
        font = self._face(size)
        pos = (round(x * self.unit), round(y * self.unit))
        self.canvas.text(pos, content, font=font, fill=self.ink, anchor="lt")
        box = self.canvas.textbbox(pos, content, font=font, anchor="lt")
        if role in ("body", "preview"):
            self.panels.setdefault(panel, []).append(len(self.lines))
        self.lines.append(
            dict(text=content, box=box, message=message, role=role, panel=panel, side=side)
        )

    def icons(self, origin, painters, step):
        x, y, size = origin
        for painter in painters:
            self.mark("icon", (x, y, x + size, y + size), painter)
            x += step


def _frames(size):
    width, height = size
    x0, y0, x1, y1 = 12, 12, width - 144, height - 76
    title, tool, field = y0 + 44, y0 + 96, y1 - 72
    side = x0 + 440
    return dict(
        window=(x0, y0, x1, y1),
        title=(x0, y0, x1, title),
        tool=(x0, title, x1, tool),
        field=(x0, field, x1, y1),
        side=(x0, tool, side, field),
        chat=(side, tool, x1, field),
        task=(0, height - 64, width, height),
        strip=(x1 + 8, 12, width - 8, height - 76),
    )


def _title(screen, area):
    x0, y0, x1, y1 = area
    mid = y0 + (y1 - y0 - 24) // 2
    screen.mark("icon", (x0 + 14, mid, x0 + 38, mid + 24), PAINTERS["folder"])
    screen.text((x0 + 50, mid + 2, 18), screen.body[0], ("chrome", "window", -1, None))
    left = x1 - 40
    for painter in reversed(_BUTTONS):
        screen.mark("button", (left, mid, left + 24, mid + 24), painter)
        left -= 32


def _list(screen, area):
    x0, y0, x1, y1 = area
    count = min(8, (y1 - y0) // 84)
    if not count:
        return
    step = (y1 - y0) // count
    for index in range(count):
        top = y0 + index * step
        letter = None if index % 2 else screen.names[index % 2][:1]
        screen.avatar(
            (x0 + 12, top + 12, x0 + 52, top + 52),
            _AVATARS[index % 4],
            letter,
            ("list", index),
        )
        screen.text((x0 + 64, top + 12, 18), screen.names[index % 2], ("name", "list", index, None))
        screen.text((x1 - 72, top + 14, 15), f"09:2{index}", ("time", "list", index, None))
        screen.text(
            (x0 + 64, top + 44, 16),
            screen.body[index % 6],
            ("preview", "list", index, None),
        )
        screen.mark("icon", (x1 - 44, top + 42, x1 - 22, top + 64), PAINTERS["chevron"])


def _left(screen, origin, spec):
    x, y = origin
    index, with_avatar, with_extras = spec
    if with_avatar:
        screen.avatar(
            (x, y, x + 40, y + 40),
            _AVATARS[index % 4],
            screen.names[index % 2][:1],
            ("main", index),
        )
        screen.text((x + 52, y + 8, 16), screen.names[index % 2], ("name", "main", index, "left"))
        y += 48
    screen.chip((x + 4, y - 6, x + 340, y + 28), screen.panel)
    screen.text((x + 12, y, 18), screen.body[index % 6], ("body", "main", index, "left"))
    screen.text((x + 400, y + 2, 14), f"10:{index:02}", ("time", "main", index, "left"))
    y += 40
    if not with_extras:
        return y + 8
    screen.mark("icon", (x + 8, y, x + 36, y + 28), PAINTERS["sheet"])
    screen.mark("picture", (x + 48, y, x + 124, y + 52), PAINTERS["picture"])
    y += 64
    screen.mark("icon", (x + 8, y, x + 32, y + 24), PAINTERS["smiley"])
    screen.mark("icon", (x + 40, y, x + 64, y + 24), PAINTERS["badge"])
    return y + 40


def _right(screen, origin, index):
    right, y = origin
    screen.chip((right - 340, y - 6, right - 4, y + 28), screen.bubble)
    screen.text((right - 328, y, 18), screen.body[index % 6], ("body", "main", index, "right"))
    screen.text((right - 400, y + 2, 14), f"10:{index:02}", ("time", "main", index, "right"))
    screen.mark("icon", (right - 428, y, right - 408, y + 20), PAINTERS["ticks"])
    return y + 48


def _thread(screen, area):
    x0, y0, x1, y1 = area
    y = y0 + 16
    screen.text(((x0 + x1) // 2 - 36, y, 15), screen.date, ("separator", "main", -1, None))
    y += 36
    index = 0
    # A message with a picture and reactions is the tallest one.
    while y + 200 < y1:
        if index % 2:
            y = _right(screen, (x1 - 16, y), index)
        else:
            y = _left(screen, (x0 + 16, y), (index, True, index % 4 == 2))
        index += 1


def _input(screen, area):
    x0, y0, x1, y1 = area
    screen.chip((x0 + 14, y0 + 14, x1 - 14, y1 - 14), screen.bg)
    mid = y0 + (y1 - y0 - 28) // 2
    screen.mark("icon", (x0 + 28, mid, x0 + 56, mid + 28), PAINTERS["smiley"])
    screen.mark("icon", (x0 + 64, mid, x0 + 92, mid + 28), PAINTERS["clip"])
    screen.text((x0 + 108, mid + 4, 16), screen.body[5], ("chrome", "window", -1, None))
    screen.mark("icon", (x1 - 56, mid, x1 - 28, mid + 28), PAINTERS["plane"])


def _task(screen, area):
    x0, y0, x1, y1 = area
    screen.wash(area, screen.panel)
    mid = y0 + (y1 - y0 - 32) // 2
    screen.icons((x0 + 16, mid, 32), _APPS, 42)
    date_x = x1 - 112
    screen.text((date_x, mid + 8, 15), screen.date, ("chrome", "task", -1, None))
    screen.text((date_x - 76, mid + 6, 16), "09:41", ("time", "task", -1, None))
    screen.icons(
        (date_x - 176, mid + 5, 22),
        (PAINTERS["signal"], PAINTERS["battery"], PAINTERS["bell"]),
        30,
    )


def _desk(screen, area):
    x0, y0, x1, _y1 = area
    captions = (screen.names[0], screen.names[1], screen.date, screen.names[0])
    shapes = ("folder", "picture", "swatch", "badge")
    kinds = ("icon", "picture", "icon", "icon")
    size, x = 48, x0 + (x1 - x0 - 48) // 2
    rows = zip(shapes, kinds, captions, strict=True)
    for index, (shape, kind, caption) in enumerate(rows):
        top = y0 + 16 + index * 108
        screen.mark(kind, (x, top, x + size, top + size), PAINTERS[shape])
        screen.text((x - 4, top + size + 6, 13), caption, ("chrome", "desktop", -1, None))


def _desktop(screen, size):
    frames = _frames(size)
    screen.wash(frames["window"], screen.panel)
    screen.wash(frames["chat"], screen.bg)
    _title(screen, frames["title"])
    screen.icons((frames["tool"][0] + 16, frames["tool"][1] + 10, 32), _TOOLS, 40)
    _list(screen, frames["side"])
    _thread(screen, frames["chat"])
    _input(screen, frames["field"])
    _task(screen, frames["task"])
    _desk(screen, frames["strip"])


def _phone(screen, size):
    width, height = size
    status = (0, 0, width, 54)
    header = (0, 54, width, 150)
    field = (0, height - 92, width, height)
    for bar in (status, header, field):
        screen.wash(bar, screen.panel)
    screen.text((24, 16, 18), "09:41", ("time", "window", -1, None))
    screen.icons(
        (width - 130, 16, 22),
        (PAINTERS["signal"], PAINTERS["battery"], PAINTERS["bell"]),
        30,
    )
    _x0, y0, x1, y1 = header
    mid = (y0 + y1) // 2
    screen.mark("icon", (16, mid - 16, 48, mid + 16), PAINTERS["arrow_left"])
    screen.avatar((64, mid - 24, 112, mid + 24), _AVATARS[0], screen.names[0][:1], ("window", -1))
    screen.text((128, mid - 14, 26), screen.names[0], ("chrome", "window", -1, None))
    screen.mark("icon", (x1 - 104, mid - 16, x1 - 72, mid + 16), PAINTERS["magnifier"])
    screen.mark("icon", (x1 - 60, mid - 16, x1 - 28, mid + 16), PAINTERS["more"])
    _thread(screen, (0, 150, width, height - 92))
    _input(screen, field)


def _words(language):
    import ocr_screenshot_synthesis as synthesis

    return synthesis.LANGUAGES[language][1].split("|")


def _write(out, seed, face, spec):
    language, template, theme, size = spec
    font, digest = face
    screen = Screen(size, theme, font, (_words(language), seed))
    layout = _phone if template == "whole-screen-phone" else _desktop
    layout(screen, [side / screen.unit for side in size])
    key = f"{language}-{template}-{theme}-1-0"
    path = Path(out) / f"{key}.png"
    screen.image.save(path)
    meta = dict(template=template, language=language, theme=theme, scale=1)
    truth = dict(
        meta,
        seed=seed,
        font=font.name,
        font_sha256_prefix=digest,
        size=list(screen.image.size),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        lines=screen.lines,
        pairs=[list(pair) for ids in screen.panels.values() for pair in pairwise(ids)],
        graphics=screen.graphics,
    )
    path.with_suffix(".json").write_text(json.dumps(truth, ensure_ascii=False), encoding="utf8")
    return dict(meta, id=key, kind="lines", images=[path.name], truth=f"{key}.json")


def add_whole_screen_cases(out, seed, fonts, cases, quick):
    """Append the whole-screen pages. ``fonts`` maps a language to (path, digest)."""
    for language, template, theme, size, in_quick in _PAGES:
        if (quick and not in_quick) or language not in fonts:
            continue
        cases.append(_write(out, seed, fonts[language], (language, template, theme, size)))
