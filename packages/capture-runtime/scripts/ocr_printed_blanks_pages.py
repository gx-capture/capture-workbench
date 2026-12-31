"""Invented pages with printed blanks, and with every other horizontal line that is no blank.

The text is a small markup: ``[4]`` is a blank four characters wide, ``[*3]`` a line that
carries a star, ``{word}`` an underlined word and ``~word~`` a struck-out one. The truth lists each
blank and each star with its box; a line that is not listed is not a blank.
"""

import hashlib
import json
import os
import random
import re
from pathlib import Path

import ocr_document_pages as pages

_SIZE, _PAGE, _MARGIN = 50, (2480, 3508), 200
_PART = re.compile(r"\[\*?[\d.]+\]|\{[^}]+\}|~[^~]+~|[\x21-\x5a\x5c\x5e-\x7a]+ ?|.")

BLANKS = {
    "en": (
        "She missed the last bus, so she had to [4] the rest of the way.",
        "[5] the rain stopped, the children ran back into the yard.",
        "The two clocks disagree; one of them must be [3].",
        "Please [2.5] your voice in the reading room and close the [3] behind you.",
        "The bridge was built in [3] and repaired forty years later by the [6].",
        "Nobody knew [4] of the three keys opened the garden gate.",
        "This glass is [3]; if you drop it, it will break into many pieces.",
        "After a long winter the village was glad to see the first [4]",
    ),
    "ja": (
        "駅の近くに新しい[3]ができたので、週末に行ってみるつもりだ。",
        "[4]雨が降っても、試合は予定どおり行われるそうです。",
        "この薬は食後に[2]飲んでください。",
        "祖父は毎朝[3]から、庭の花に水を[2]。",
        "会議の資料は[5]までに、受付へ出してください。",
        "図書館では大きな声で[3]いけません。",
        "橋を渡ると、左に見える建物が[4]",
    ),
    "zh-Hant": (
        "請將申請書於[3]日以前送交北埠行管理處。",
        "水的沸點是攝氏[2]度，冰點是攝氏[2]度。",
        "[4]是連接兩岸最早的橋樑，全長[3]公尺。",
        "這本書的作者是[4]，出版於民國[2]年。",
        "春天到了，院子裡的花都[3]",
        "他把鑰匙放在[4]裡，忘了告訴別人。",
    ),
}
ORDER = (
    ("弟は宿題を", "机の前に座ったまま眠ってしまった。"),
    ("海沿いの道は", "、午後から通れなくなった。"),
    ("祖母の畑では", "野菜を近所の人に配っている。"),
    ("この椅子は", "三十年も使われてきた。"),
    ("", "と聞いて、町の人はみな駅に集まった。"),
    ("時計の音が", "。"),
)
CHOICES = ("1 ところ", "2 ながら", "3 ものの", "4 ばかり")
UNDERLINED = {
    "en": (
        "The {harbour} was quiet, and the boats lay still until morning.",
        "{Bring} your own cup to the meeting on the second floor.",
        "The old map shows a path that no longer {exists}",
        "Read the notice on the ~first~ second page - it is short - and sign it.",
    ),
    "ja": (
        "彼は{潔い}態度で自分の誤りを認めた。",
        "{頻繁に}連絡を取り合っている友人がいる。",
        "その話を聞いて、みんなが{唖然とした}",
        "コーヒーとケーキ——それが午後の楽しみだ。ルールは一つ、二つ、三つ……。",
        "データの一部は、サーバーから~削除~移動された。",
    ),
    "zh-Hant": (
        "本辦法自{公布日}施行，修正時亦同。",
        "{申請人}應於期限內補正，逾期不受理。",
        "請於表格中勾選□同意□不同意，並註明{理由}",
        "一、二、三——每一項都要逐一核對，不得遺漏……。",
    ),
}
FORM = {
    "en": ("Name:", "Date:", "Address:", "Telephone:", "Signature:"),
    "ja": ("氏名：", "日付：", "住所：", "電話番号：", "署名："),
    "zh-Hant": ("姓名：", "日期：", "地址：", "電話：", "簽名："),
}
WORDS = {
    "en": ("Item", "Count", "Total", "Lamp", "Paper", "Contents", "Opening hours"),
    "ja": ("品名", "数量", "合計", "電球", "用紙", "目次", "開館時間"),
    "zh-Hant": ("品名", "數量", "合計", "燈泡", "紙張", "目錄", "開放時間"),
}


class LinedPage(pages.Page):
    """A page that remembers its blanks and stars."""

    def __init__(self, fonts, rng):
        super().__init__(_PAGE, fonts)
        self.rng, self.marks = rng, []
        self.drop, self.thick = rng.randint(5, 13), rng.randint(3, 6)
        # Half of the pages type their blanks as underscores, as a word processor's user does.
        self.typed = rng.random() < 0.5
        self.y = 200

    def rule(self, left, right, y, thick=None):
        self.draw.rectangle((left, y, right, y + (thick or self.thick) - 1), fill="black")

    def mark(self, kind, box):
        self.marks.append(dict(kind=kind, box=[round(v) for v in box]))

    def blank(self, x, width, kind="blank"):
        base = self.y + round(_SIZE * 0.88)
        if kind in ("dotted", "dashed"):
            step, on = (14, 5) if kind == "dotted" else (44, 28)
            for at in range(round(x), round(x + width), step):
                self.rule(at, at + on - 1, base + self.drop)
        elif self.typed and kind == "blank":
            face = self.fonts.face(self.fonts.paths[0], _SIZE)
            count = max(2, round(width / face.getlength("_")))
            width = face.getlength("_" * count)
            self.draw.text((x, base), "_" * count, font=face, fill="black", anchor="ls")
        else:
            self.rule(x, x + width, base + self.drop)
        self.mark(kind, (x, base - _SIZE * 0.8, x + width, base + self.drop + 8))
        return x + width

    def star(self, x, width):
        base = self.y + round(_SIZE * 0.88)
        sign = self.fonts.width("★", _SIZE)
        self.write(x + (width - sign) / 2, self.y, "★")
        self.rule(x, x + width, base + self.drop)
        self.mark("star", (x, base - _SIZE * 0.8, x + width, base + self.drop + 8))
        return x + width

    def line(self, text, x=_MARGIN, kind="blank", leading=1.9):
        """Write the markup, broken at the right margin."""
        left = x
        for part in _PART.findall(text):
            wide = (
                float(part.strip("[*]")) * _SIZE
                if part[0] == "["
                else self.fonts.width(part.strip("{}~"), _SIZE)
            )
            if x + wide > _PAGE[0] - _MARGIN:
                x, self.y = left, self.y + round(_SIZE * leading)
            base = self.y + round(_SIZE * 0.88)
            if part.startswith("[*"):
                x = self.star(x, wide)
            elif part[0] == "[":
                x = self.blank(x, wide, kind)
            else:
                self.write(x, self.y, part.strip("{}~"))
                if part[0] == "{":
                    self.rule(x, x + wide, base + self.drop)
                elif part[0] == "~":
                    self.rule(x, x + wide, base - _SIZE * 0.35)
                x += wide
        self.y += round(_SIZE * leading)


def cloze_page(language, page, rng):
    for number, text in enumerate(rng.sample(BLANKS[language], len(BLANKS[language])), 1):
        page.line(f"{number}. {text}", leading=rng.choice((1.5, 1.9, 2.4)))


def order_page(_language, page, rng):
    for number, (before, after) in enumerate(ORDER, 36):
        places = ["[2]", "[2]", "[2]", "[*2.6]"]
        rng.shuffle(places)
        gap = "\u3000" if rng.random() < 0.5 else " "
        page.line(f"{number} {before}{gap}{gap.join(places)}{gap}{after}")
        page.line("\u3000\u3000\u3000".join(CHOICES))


def broken_page(language, page, _rng):
    for kind in ("dotted", "dashed"):
        for text in BLANKS[language][:4]:
            page.line(text, kind=kind)


def form_page(language, page, rng):
    for label in FORM[language]:
        page.line(f"{label}[{rng.choice((6, 9, 14, 22))}]", kind="form", leading=2.2)
    a, b, *_ = FORM[language]
    page.line(f"{a}[7]\u3000{b}[5]", kind="form", leading=2.2)
    words = WORDS[language]
    cells = pages.grid([[words[0], words[1]], [words[3], " "], [words[4], " "], [" ", " "]])
    page.y = page.table(_MARGIN, page.y + 60, (500, 500), cells) + 80


def cell_page(language, page, rng):
    """Blanks inside the cells of a ruled table."""
    words, top = WORDS[language], page.y
    for row in range(5):
        for column in range(2):
            x, page.y = _MARGIN + 30 + column * 950, top + row * 130 + 36
            text = f"{words[3 + row % 2]} [{rng.choice((2, 3, 5))}]" if column else words[row % 3]
            page.line(text, x, kind="cell")
    for row in range(6):
        page.rule(_MARGIN, _MARGIN + 1900, top + row * 130, 3)
    for x in (0, 950, 1900):
        page.draw.rectangle((_MARGIN + x, top, _MARGIN + x + 2, top + 5 * 130), fill="black")


def trap_page(language, page, rng):
    """No blank at all."""
    words = WORDS[language]
    page.line(f"{{{words[6]}}}")
    page.rule(_MARGIN, _PAGE[0] - _MARGIN, page.y, 4)
    page.y += 60
    for text in UNDERLINED[language]:
        page.line(text)
    # A contents list with leaders, a number in a frame, an empty frame and an empty box.
    for number in (3, 12):
        end = page.write(_MARGIN, page.y, words[number % 5])[2]
        page.write(end + 10, page.y, "." * rng.randint(30, 60))
        page.write(2100, page.y, str(number))
        page.y += 90
    for at, text in ((0, "36"), (300, ""), (700, "")):
        wide = 120 if at < 700 else 1100
        box = (_MARGIN + at, page.y - 6, _MARGIN + at + wide, page.y + 66)
        page.draw.rectangle(box, outline="black", width=3)
        page.write(_MARGIN + at + 25, page.y, text or " ")
    page.y += 130
    # A table with horizontal rules only, one cell empty, and a ruled one with empty cells.
    head, rows = page.y, 4
    for row in range(rows):
        page.write(_MARGIN, page.y + 14, words[row % 5])
        if row != 2:
            page.write(_MARGIN + 700, page.y + 14, str(rng.randint(10, 900)))
        page.y += 84
    for y in (head - 10, head + 84, page.y + 10):
        page.rule(_MARGIN, _MARGIN + 1100, y, rng.randint(2, 5))
    cells = pages.grid(
        [[words[0], words[1], words[2]], [words[3], " ", "12"], [words[4], "8", " "]]
    )
    page.y = page.table(_MARGIN, page.y + 70, (420, 420, 420), cells) + 70
    page.rule(_MARGIN, _MARGIN + 600, page.y, 3)
    page.y += 30
    page.line("* " + UNDERLINED[language][0].replace("{", "").replace("}", ""))
    middle = _PAGE[0] // 2
    page.write(middle - 90, 3330, "— 8 —")


TEMPLATES = {
    "cloze": (cloze_page, ("en", "ja", "zh-Hant"), 3),
    "order": (order_page, ("ja",), 6),
    "broken-line": (broken_page, ("en", "ja", "zh-Hant"), 1),
    "form": (form_page, ("en", "ja", "zh-Hant"), 2),
    "table-cell": (cell_page, ("en", "ja", "zh-Hant"), 2),
    "traps": (trap_page, ("en", "ja", "zh-Hant"), 6),
}


def synthesize_blanks(out, seed):
    out.mkdir(parents=True, exist_ok=True)
    folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    count = 0
    for template, (draw, languages, copies) in TEMPLATES.items():
        for language in languages:
            for number in range(copies):
                key = f"{template}-{language}-{seed}-{number}"
                rng = random.Random(key)
                own = pages.FONTS[language]
                fonts = pages.Fonts(folder, (own[count % len(own)], *pages.FALLBACK))
                page = LinedPage(fonts, rng)
                draw(language, page, rng)
                condition = list(pages.CONDITIONS)[number % 3]
                image, place = pages.deliver(page.image, condition, rng, (0.2, 1.5))
                image.save(out / f"{key}.png")
                truth = dict(
                    template=template,
                    condition=condition,
                    typed=page.typed,
                    marks=[dict(kind=m["kind"], box=place(m["box"])) for m in page.marks],
                    sha256=hashlib.sha256((out / f"{key}.png").read_bytes()).hexdigest(),
                )
                (out / f"{key}.json").write_text(json.dumps(truth), "utf8")
                count += 1
    return count
