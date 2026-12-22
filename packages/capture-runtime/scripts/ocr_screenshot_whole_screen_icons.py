"""Pillow drawings for whole-screen graphics.

Each painter is an invention made of ellipses, lines and polygons. None is a
product mark, and none uses an emoji font.
"""


def _parts(box, pad=0):
    x0, y0, x1, y1 = box
    return (x0 + pad, y0 + pad, x1 - pad, y1 - pad, (x0 + x1) / 2, (y0 + y1) / 2)


def _line_icons():
    def gear(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 3)
        draw.ellipse((x0, y0, x1, y1), outline=color, width=2)
        draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), outline=color, width=2)
        draw.line((cx, y0, cx, y1), fill=color, width=2)
        draw.line((x0, cy, x1, cy), fill=color, width=2)

    def magnifier(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        draw.ellipse((x0, y0, cx + 2, cy + 2), outline=color, width=2)
        draw.line((cx, cy, x1, y1), fill=color, width=2)

    def bell(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        draw.polygon((cx, y0, x1, cy, x0, cy), outline=color)
        draw.line((x0, cy, x1, cy), fill=color, width=2)
        draw.ellipse((cx - 3, y1 - 6, cx + 3, y1), fill=color)

    def plane(draw, box, color):
        x0, y0, x1, y1, _cx, cy = _parts(box, 2)
        draw.polygon((x0, cy, x1, y0, x1, y1), fill=color)

    def clip(draw, box, color):
        x0, y0, x1, y1, cx, _cy = _parts(box, 2)
        draw.arc((x0, y0, cx, y1), 90, 270, fill=color, width=2)
        draw.arc((cx, y0 + 3, x1, y1 - 3), 270, 90, fill=color, width=2)

    def smiley(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        draw.ellipse((x0, y0, x1, y1), outline=color, width=2)
        draw.ellipse((cx - 5, cy - 3, cx - 2, cy), fill=color)
        draw.ellipse((cx + 2, cy - 3, cx + 5, cy), fill=color)
        draw.arc((x0 + 4, cy, x1 - 4, y1 - 3), 20, 160, fill=color, width=2)

    def arrow_left(draw, box, color):
        x0, _y0, x1, _y1, _cx, cy = _parts(box, 3)
        draw.line((x0, cy, x1, cy), fill=color, width=2)
        draw.polygon((x0, cy, x0 + 8, cy - 5, x0 + 8, cy + 5), fill=color)

    def arrow_right(draw, box, color):
        x0, _y0, x1, _y1, _cx, cy = _parts(box, 3)
        draw.line((x0, cy, x1, cy), fill=color, width=2)
        draw.polygon((x1, cy, x1 - 8, cy - 5, x1 - 8, cy + 5), fill=color)

    def grid(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 3)
        draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
        draw.line((cx, y0, cx, y1), fill=color, width=2)
        draw.line((x0, cy, x1, cy), fill=color, width=2)

    def signal(draw, box, color):
        x0, y0, x1, y1, _cx, _cy = _parts(box, 2)
        step = (x1 - x0) / 4
        for index in range(4):
            left = x0 + index * step
            top = y1 - (index + 1) * (y1 - y0) / 4
            draw.rectangle((left + 1, top, left + step - 1, y1), fill=color)

    return (gear, magnifier, bell, plane, clip, smiley, arrow_left, arrow_right, grid, signal)


def _fill_icons():
    def battery(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 3)
        draw.rectangle((x0, y0 + 4, x1 - 4, y1 - 4), outline=color, width=2)
        draw.rectangle((x1 - 4, cy - 3, x1, cy + 3), fill=color)
        draw.rectangle((x0 + 2, y0 + 6, cx, y1 - 6), fill=color)

    def folder(draw, box, color):
        x0, y0, x1, y1, _cx, _cy = _parts(box, 2)
        tab = x0 + (x1 - x0) * 0.42
        shape = (x0, y0 + 7, tab, y0 + 7, tab + 5, y0 + 13, x1, y0 + 13, x1, y1, x0, y1)
        draw.polygon(shape, fill=color)

    def swatch(draw, box, color):
        x0, y0, x1, y1, cx, _cy = _parts(box, 2)
        draw.rectangle((x0, y0, x1, y1), fill="#d27a3a", outline=color)
        draw.polygon((x0 + 5, y1 - 5, cx, y0 + 5, x1 - 5, y1 - 5), fill="#f2e4c8")

    def badge(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        draw.ellipse((x0, y0, x1, y1), fill="#3a7ca5", outline=color)
        draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill="#f4f1ea")

    def picture(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 1)
        draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
        draw.ellipse((x0 + 3, y0 + 3, cx, cy), fill="#7eb6d6")
        draw.polygon((cx + 2, y1 - 3, x1 - 3, y1 - 3, x1 - 3, cy), fill="#6a9a6e")

    def sheet(draw, box, color):
        x0, y0, x1, y1, _cx, cy = _parts(box, 2)
        fold = x0 + (x1 - x0) * 0.62
        shape = (x0, y0, fold, y0, x1, y0 + (x1 - fold), x1, y1, x0, y1)
        draw.polygon(shape, outline=color)
        draw.line((x0 + 3, cy, x1 - 3, cy), fill=color, width=2)

    def minimize(draw, box, color):
        x0, _y0, x1, _y1, _cx, cy = _parts(box, 4)
        draw.line((x0, cy, x1, cy), fill=color, width=2)

    def maximize(draw, box, color):
        draw.rectangle(_parts(box, 4)[:4], outline=color, width=2)

    def close(draw, box, color):
        x0, y0, x1, y1, _cx, _cy = _parts(box, 4)
        draw.line((x0, y0, x1, y1), fill=color, width=2)
        draw.line((x0, y1, x1, y0), fill=color, width=2)

    return (battery, folder, swatch, badge, picture, sheet, minimize, maximize, close)


def _glyph_icons():
    """Common controls whose strokes resemble a character, so they are read as one."""

    def menu(draw, box, color):
        x0, y0, x1, y1, _cx, cy = _parts(box, 5)
        for y in (y0, cy, y1):
            draw.line((x0, y, x1, y), fill=color, width=2)

    def more(draw, box, color):
        x0, _y0, x1, _y1, cx, cy = _parts(box, 5)
        for x in (x0 + 2, cx, x1 - 2):
            draw.ellipse((x - 2, cy - 2, x + 2, cy + 2), fill=color)

    def plus(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 4)
        draw.line((x0, cy, x1, cy), fill=color, width=2)
        draw.line((cx, y0, cx, y1), fill=color, width=2)

    def chevron(draw, box, color):
        x0, y0, x1, y1, _cx, cy = _parts(box, 5)
        draw.line((x0, y0, x1 - 2, cy), fill=color, width=2)
        draw.line((x1 - 2, cy, x0, y1), fill=color, width=2)

    def ticks(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        for shift in (0, (x1 - x0) * 0.3):
            draw.line((x0 + shift, cy, x0 + shift + 4, y1 - 2), fill=color, width=2)
            draw.line((x0 + shift + 4, y1 - 2, cx + shift, y0 + 2), fill=color, width=2)

    def info(draw, box, color):
        x0, y0, x1, y1, cx, cy = _parts(box, 2)
        draw.ellipse((x0, y0, x1, y1), outline=color, width=2)
        draw.ellipse((cx - 1.5, y0 + 5, cx + 1.5, y0 + 8), fill=color)
        draw.line((cx, cy - 1, cx, y1 - 5), fill=color, width=2)

    return (menu, more, plus, chevron, ticks, info)


def painters():
    """The icon table, keyed by the shape it draws."""
    return {fn.__name__: fn for fn in (*_line_icons(), *_fill_icons(), *_glyph_icons())}


PAINTERS = painters()
