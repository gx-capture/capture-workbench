"""Seeded fictional pages. Coordinates are half-open source pixel bounds."""

import hashlib
import json
import os
import random
from itertools import pairwise, product
from pathlib import Path

from ocr_screenshot_vertical import add_vertical_cases
from ocr_screenshot_whole_screen import add_whole_screen_cases
from PIL import Image, ImageDraw, ImageFont

LANGUAGES = {
    "en": (
        ("arial.ttf", "segoeui.ttf"),
        "Mira|Nilo|Friday|Meet at the blue pier.|Bring the star map.|"
        "Is the boat ready?|Yes, at sunset.|Look for a green flag.|See you there!",
    ),
    "zh-Hant": (
        ("msjh.ttc",),
        "星禾|小霧|星期五|在藍色碼頭集合。|記得帶星圖。|小船準備好了嗎？|好，日落時出發。|找一面綠色的旗子。|到時候見！",
    ),
    "ja": (
        ("YuGothR.ttc", "meiryo.ttc"),
        "星野|そら|金曜日|青い桟橋で会おう。|星図を持ってきて。|船の準備はできた？|夕暮れに出発するよ。|緑の旗が目印です。|またあとで！",
    ),
}
PALETTES = {
    "light": ("#eef2f6", "#ffffff", "#acf2bd", "#172336"),
    "dark": ("#151923", "#343947", "#145641", "#ffffff"),
    "dim": ("#202331", "#313442", "#274238", "#838691"),
}


DESKTOP_LAYOUTS = ("pane-chat-desktop", "bubble-chat-desktop", "three-pane-mail")
# Page size per template. A bubble chat grows with its message count.
SIZES = {
    "bubble-chat": None,
    "pane-chat": (1400, 1000),
    "document": (1100, 1200),
    **dict.fromkeys(DESKTOP_LAYOUTS, (1500, 1100)),
    "channel-chat": (1500, 1100),
    "channel-chat-side-panel": (1500, 1100),
    "page-chat-widget": (1500, 1100),
    "phone-bubble-chat": (750, 1500),
}


class Page:
    def __init__(self, meta, font, words, size):
        self.s = meta["scale"]
        self.names = words[:2]
        self.date = words[2]
        self.body = words[3:]
        random.Random(meta["seed"]).shuffle(self.body)
        self.font = font
        bg, self.left, self.right, self.ink = PALETTES[meta["theme"]]
        self.image = Image.new("RGB", tuple(i * self.s for i in size), bg)
        self.draw = ImageDraw.Draw(self.image)
        self.lines = []
        self.panels = {}

    def rect(self, box, color):
        self.draw.rounded_rectangle(tuple(i * self.s for i in box), 10 * self.s, color)

    def line(self, x, y, text, msg, role="body", panel="main", side=None, size=28):
        font = ImageFont.truetype(str(self.font), size * self.s)
        pos = (x * self.s, y * self.s)
        self.draw.text(pos, text, font=font, fill=self.ink, anchor="lt")
        box = self.draw.textbbox(pos, text, font=font, anchor="lt")
        if role in ("body", "preview"):
            self.panels.setdefault(panel, []).append(len(self.lines))
        self.lines.append(dict(text=text, box=box, message=msg, role=role, panel=panel, side=side))

    def bubbles(self, count):
        self.line(320, 20, self.date, -1, "separator", size=20)
        for i in range(count):
            y = 100 + i * 158
            right = i % 2
            side = "right" if right else "left"
            x = 300 if right else 30
            if not right:
                self.line(x, y - 32, self.names[i // 2 % 2], i, "name", side=side, size=20)
            last = y + (0 if i % 3 == 1 else 42)
            self.rect((x, y, x + 420, last + 61), self.right if right else self.left)
            for j, top in enumerate(range(y, last + 1, 42)):
                self.line(x + 14, top + 13, self.body[(i + j) % 6], i, side=side)
            self.line(
                x - 76 if right else x + 431, last + 26, f"10:{i:02}", i, "time", side=side, size=20
            )
            if i % 4 == 0:
                self.rect((x + 375, y + 15, x + 400, y + 40), "#ffaa31")

    def panes(self):
        self.rect((0, 0, 400, 999), self.left)
        for i in range(6):
            y = 40 + i * 155
            self.line(27, y, self.names[i % 2], i, "name", "list")
            self.line(27, y + 48, self.body[i], i, "preview", "list", size=23)
        for i in range(6):
            y = 40 + i * 155
            self.line(460, y, self.names[i % 2], i, "name")
            self.line(610, y + 5, f"14:2{i}", i, "time", size=20)
            self.line(460, y + 45, self.body[i], i)
            self.line(460, y + 87, self.body[(i + 1) % 6], i)

    def desktop(self, template, rail):
        mail = template == "three-pane-mail"
        start = 220 if mail else 60 if rail else 0
        self.rect((-12, -12, 1512, 88), self.left)
        self.line(
            150,
            7,
            "Harbour     /     North Pier     /     Shared workspace     /     Messages",
            -1,
            "chrome",
            "window",
            size=23,
        )
        self.line(
            20,
            49,
            "New       Search       History       Contacts       Settings",
            -1,
            "chrome",
            "window",
            size=22,
        )
        if mail:
            for i, folder in enumerate(
                (
                    "Inbox",
                    "Starred",
                    "Drafts",
                    "Sent",
                    "Archive",
                    "Trash",
                    "Travel",
                    "Maps",
                    "Boats",
                    "Team",
                )
            ):
                self.line(18, 125 + i * 92, folder, i, panel="folders", size=23)
        elif rail:
            for y in range(112, 420, 66):
                self.rect((10, y, 48, y + 38), self.right)
        self.inbox(start)
        x = start + 452
        self.rect((x - 20, 92, 1515, 153), self.left)
        self.line(x, 109, self.names[0], -1, "chrome")
        self.line(x + 160, 114, "Files      Links      Photos", -1, "chrome", size=21)
        if mail:
            self.line(x, 185, self.body[0], 0, "subject")
            self.line(x, 245, self.names[1], 0, "name")
            self.line(1370, 246, "09:35", 0, "time", size=21)
            for i in range(12):
                self.line(
                    x, 314 + i * 54, self.body[i % 6] + " " + self.body[(i + 1) % 6], 0, size=25
                )
        else:
            self.thread(x, template == "bubble-chat-desktop")
        self.rect((x - 12, 1025, 1486, 1115), self.left)
        self.line(x + 12, 1049, "Reply..." if mail else "Write a message...", -1, "chrome", size=22)

    def inbox(self, x):
        self.rect((x, 92, x + 410, 1110), self.left)
        for i in range(9):
            y = 114 + i * 111
            self.draw.ellipse(tuple(v * self.s for v in (x + 12, y, x + 58, y + 46)), "#73a5bf")
            self.line(x + 72, y, self.names[i % 2], i, "name", "list", size=24)
            self.line(x + 326, y + 3, f"09:2{i}", i, "time", "list", size=19)
            self.line(x + 72, y + 37, self.body[i % 6], i, "preview", "list", size=22)
            if i % 3 == 1:
                self.rect((x + 354, y + 34, x + 390, y + 66), self.right)
                self.line(x + 365, y + 40, str(i), i, "badge", "list", size=18)
            elif i % 3 == 0:
                self.line(x + 72, y + 68, self.body[(i + 1) % 6], i, "preview", "list", size=20)

    def thread(self, x, bubbles):
        y = 172
        for i, count in enumerate((2, 1, 3, 2, 1, 2, 1)):
            if i in (0, 4):
                self.line((x + 1500) // 2 - 40, y, self.date, -1, "separator", size=19)
                y += 38
            right = bubbles and i % 2
            side = ("right" if right else "left") if bubbles else None
            left = 1140 if right else x + (54 if not bubbles and i in (2, 5) else 0)
            if not right:
                self.line(left, y, self.names[i % 2], i, "name", side=side, size=21)
            stamp = f"10:0{i}"
            if bubbles:
                y += 0 if right else 30
                self.rect(
                    (left - 10, y - 7, left + 332, y + count * 36),
                    self.right if right else self.left,
                )
                if right:
                    self.line(
                        left - 85, y + (count - 1) * 36 + 6, stamp, i, "time", side=side, size=18
                    )
            else:
                self.line(left + 133, y + 2, stamp, i, "time", size=18)
                y += 30
            for j in range(count):
                self.line(left, y, self.body[(i + j) % 6], i, side=side, size=25)
                y += 36
            if bubbles and not right:
                self.line(left + 344, y - 30, stamp, i, "time", side=side, size=18)
            y += 18

    def channel(self, panes):
        """Channel-style conversation: avatar initial, name and time, lines across the
        pane and indented replies. With panes it stands between a chat list and a
        thread panel. Without them it fills the window."""
        self.rect((-12, -12, 1512, 88), self.left)
        self.line(
            150, 30, "Harbour     /     North Pier     /     Messages", -1, "chrome", "window"
        )
        x, sentences = (500, 2) if panes else (40, 4)
        if panes:
            self.inbox(0)
        y = 120
        for i, replies in enumerate((0, 2, 0, 1, 0)):
            for j in range(replies + 1):
                left = x + 60 * bool(j)
                name = self.names[(i + j) % 2]
                self.line(left, y + 2, name[0], i * 3 + j, "avatar", size=20)
                self.line(left + 50, y, name, i * 3 + j, "name", size=21)
                self.line(left + 190, y + 2, f"11:{i}{j}", i * 3 + j, "time", size=18)
                for k in range(1 + (i + j) % 2):
                    y += 34
                    text = " ".join(self.body[(i + j + k + n) % 6] for n in range(sentences))
                    self.line(left + 50, y, text, i * 3 + j, size=24)
                y += 52
        self.line(x + 50, 1049, "Write a message...", -1, "chrome", size=22)
        if panes:
            self.rect((1120, 92, 1512, 1110), self.left)
            self.line(1150, 109, "Thread", -1, "chrome", "side")
            for i in range(14):
                self.line(1150, 180 + i * 62, self.body[i * 5 % 6], i // 2, panel="side", size=22)

    def width(self, text, size):
        font = ImageFont.truetype(str(self.font), size * self.s)
        box = self.draw.textbbox((0, 0), text, font=font, anchor="lt")
        return (box[2] - box[0]) // self.s

    def hugging_bubbles(self, left, right, y, turns):
        """Bubbles as wide as their text. The time stands beside the last line, towards
        the middle. Long messages wrap and cross the middle. Short ones leave it free."""
        for i, (own, count) in enumerate(turns):
            texts = [
                " ".join(self.body[(i + j + n) % 6] for n in range(2 if count > 1 else 1))
                for j in range(count)
            ]
            wide = max(self.width(t, 24) for t in texts)
            x = right - wide if own else left
            if not own:
                self.line(x, y, self.names[0], i, "name", side="left", size=19)
                y += 30
            side = "right" if own else "left"
            self.rect(
                (x - 12, y - 8, x + wide + 12, y + count * 36), self.right if own else self.left
            )
            for text in texts:
                self.line(x, y, text, i, side=side, size=24)
                y += 36
            self.line(
                x - 76 if own else x + wide + 22,
                y - 30,
                f"12:{i:02}",
                i,
                "time",
                side=side,
                size=18,
            )
            y += 16

    def phone(self):
        """Phone conversation between a top bar and an input bar."""
        self.rect((0, 0, 750, 112), self.left)
        self.line(24, 12, "9:41", -1, "chrome", "window", size=20)
        self.line(96, 58, self.names[0], -1, "chrome", "window", size=30)
        self.line(330, 132, self.date, -1, "separator", size=20)
        turns = ((0, 3), (1, 2), (0, 1), (1, 1), (0, 1), (0, 1), (1, 1), (0, 1), (1, 1), (0, 1))
        self.hugging_bubbles(30, 726, 180, turns + ((1, 1), (0, 1), (1, 1)))
        self.rect((0, 1400, 750, 1500), self.left)
        self.line(40, 1436, "Write a message...", -1, "chrome", size=24)
        self.line(650, 1436, "Send", -1, "chrome", size=24)

    def widget(self):
        """Web page with a chat widget over its lower right corner."""
        for i in range(16):
            text = " ".join(self.body[(i + n) % 6] for n in range(4 if i < 5 else 2))
            self.line(60, 60 + i * 62, text, i // 4, panel="page", size=26)
        self.rect((920, 400, 1480, 1085), self.left)
        self.line(945, 418, self.names[1], -1, "chrome", size=26)
        self.hugging_bubbles(945, 1455, 480, ((0, 1), (1, 1), (0, 2), (1, 1), (0, 1), (1, 2)))
        self.line(945, 1040, "Write a message...", -1, "chrome", size=22)

    def document(self, columns):
        for c in range(columns):
            for i in range(16):
                text = self.body[(i + c) % 6]
                if columns == 1:
                    text += " " + self.body[(i + 2) % 6]
                self.line(56 + c * 550, 60 + i * 68, text, c * 4 + i // 4, size=30)


def variants(quick):
    for theme, scale in product(
        ("light", "dark") if quick else PALETTES, (1,) if quick else (1, 2)
    ):
        yield "bubble-chat", theme, scale, 7
        yield "pane-chat", theme, scale, 0
        yield "document", theme, scale, 1
        # Every template after the three above, which vary by message or column count.
        for layout in list(SIZES)[3:]:
            yield layout, theme, scale, 0
        if not quick:
            yield "document", theme, scale, 2
            yield "bubble-chat", theme, scale, 39


def resolve_font(fonts, language):
    names = LANGUAGES[language][0]
    font = next((fonts / name for name in names if (fonts / name).is_file()), None)
    if font is None:
        print(f"Skipping {language}: font unavailable")
    return font


def synthesize(out, seed, quick):
    out.mkdir(parents=True, exist_ok=True)
    cases = []
    found = {}
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for language, (_, words) in LANGUAGES.items():
        font = resolve_font(fonts, language)
        if not font:
            continue
        digest = hashlib.sha256(font.read_bytes()).hexdigest()[:16]
        found[language] = (font, digest)
        for template, theme, scale, n in variants(quick):
            key = f"{language}-{template}-{theme}-{scale}-{n}"
            meta = dict(template=template, language=language, theme=theme, scale=scale)
            size = SIZES[template] or (750, 100 + n * 158)
            page = Page(dict(meta, seed=seed), font, words.split("|"), size)
            if template == "bubble-chat":
                page.bubbles(n)
            elif template == "pane-chat":
                page.panes()
            elif template == "document":
                page.document(n)
            elif template in DESKTOP_LAYOUTS:
                page.desktop(template, theme != "dark")
            elif template == "phone-bubble-chat":
                page.phone()
            elif template == "page-chat-widget":
                page.widget()
            else:
                page.channel(template == "channel-chat-side-panel")
            path = out / f"{key}.png"
            page.image.save(path)
            truth = dict(
                meta,
                seed=seed,
                font=font.name,
                font_sha256_prefix=digest,
                size=page.image.size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                lines=page.lines,
                pairs=[pair for ids in page.panels.values() for pair in pairwise(ids)],
            )
            path.with_suffix(".json").write_text(
                json.dumps(truth, ensure_ascii=False), encoding="utf8"
            )
            cases.append(dict(meta, id=key, kind="lines", images=[path.name], truth=f"{key}.json"))
    # Appended so the cases above keep their ids, seeds and images. Each
    # horizontal page owns Random(seed); that generator is not shared, and
    # these pages do not draw from it.
    add_vertical_cases(out, seed, found, cases)
    add_whole_screen_cases(out, seed, found, cases, quick)
    (out / "cases.json").write_text(json.dumps({"cases": cases}, indent=2), encoding="utf8")
