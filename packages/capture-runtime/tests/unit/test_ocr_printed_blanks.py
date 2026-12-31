"""Printed blanks: the rule on drawn pages. No OCR models or system fonts."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_document_pages as document_pages
    import ocr_printed_blanks as rule
    import ocr_printed_blanks_eval as evaluation
    import ocr_printed_blanks_pages as pages
finally:
    sys.path.pop(0)

FOOT = 124


@pytest.fixture
def page():
    return np.full((400, 900), 255, np.uint8)


def near(value):
    return pytest.approx(value, abs=2)


def write(page, left, right, foot=FOOT, text=None):
    """Letters of 20 pixels as upright bars, and the box recognition returns for them."""
    for x in range(left, right - 6, 12):
        page[foot - 20 : foot, x : x + 5] = 0
    count = len(range(left, right - 6, 12))
    box = (
        (left - 2, foot - 22),
        (right + 2, foot - 22),
        (right + 2, foot + 2),
        (left - 2, foot + 2),
    )
    return rule.TextLine(text or "x" * count, box, 0.9)


def draw(page, left, right, y=FOOT + 1, ink=0):
    page[y : y + 2, left:right] = ink


def found(page, lines, read=None):
    blanks, stars = rule.printed_blanks(page, lines, read)
    return [(near(blank.left), near(blank.right)) for blank in blanks], stars


def test_a_line_with_nothing_on_it_is_a_blank_in_its_line_of_text(page):
    lines = [write(page, 100, 200, text="before"), write(page, 400, 500, text="after")]
    lines.append(write(page, 100, 500, 200, "next"))
    draw(page, 220, 290)
    draw(page, 310, 380)
    blanks, stars = rule.printed_blanks(page, lines)
    written = rule.with_blanks(lines, blanks, stars)
    assert [line.text for line in written] == ["before", "____ ____", "after", "next"]
    assert [written[i] for i in (0, 2, 3)] == lines
    (left, top), _, (right, bottom), _ = written[1].polygon
    assert (left, right) == (near(220), near(380))
    assert top < FOOT < bottom


def test_other_horizontal_lines_are_no_blanks(page):
    lines = [write(page, 100, 300), write(page, 100, 300, 200), write(page, 600, 700, 330)]
    draw(page, 100, 300)  # an underlined word
    draw(page, 330, 420, FOOT - 12)  # a dash
    draw(page, 330, 400, 201, ink=200)  # a rule that is paler than the text
    draw(page, 100, 500, 260)  # a separator
    for y in (290, 340, 390):  # a table with an empty cell
        draw(page, 420, 800, y)
    for x in (420, 560, 798):
        page[290:392, x : x + 2] = 0
    for x in range(720, 860, 8):  # leaders
        draw(page, x, x + 2, 200)
    assert found(page, lines) == ([], [])


def test_a_long_rule_is_not_measured_against_the_tilt_of_a_word_below_it(page):
    draw(page, 40, 860, FOOT - 30)
    word = write(page, 500, 560)
    (left, top), (right, _), (_, foot), _ = word.polygon
    tilted = ((left, top - 2), (right, top + 2), (right, foot + 2), (left, foot - 2))
    assert found(page, [rule.TextLine("word", tilted)])[0] == []


def test_a_piece_of_a_rule_that_goes_on_faintly_is_no_blank(page):
    lines = [write(page, 100, 200)]
    draw(page, 220, 300)
    assert found(page, lines)[0] == [(220, 300)]
    draw(page, 300, 700, ink=232)
    assert found(page, lines)[0] == []


def test_the_line_below_a_star_is_the_place_of_the_star(page):
    lines = [write(page, 100, 200, text="before")]
    draw(page, 220, 290)
    draw(page, 310, 380)
    page[FOOT - 18 : FOOT - 2, 337:353] = 0
    blanks, stars = rule.printed_blanks(page, lines)
    assert [blank.left for blank in blanks] == [near(220)]
    assert stars == []
    # Detection passed over the star; the sign is read on its own.
    crops = []

    def read(cuts):
        crops.extend(cuts)
        return ["★"] * len(cuts)

    blanks, stars = rule.printed_blanks(page, lines, read)
    assert len(crops) == 1
    assert [line.text for line in rule.with_blanks(lines, blanks, stars)] == ["before", "____ ★"]
    assert found(page, lines, lambda cuts: ["口"] * len(cuts))[1] == []


def test_a_blank_inside_a_box_goes_between_its_letters(page):
    left, right = write(page, 100, 200), write(page, 300, 400)
    draw(page, 215, 285)
    places = (*range(102, 200, 12), *range(302, 400, 12))
    box = (left.polygon[0], right.polygon[1], right.polygon[2], left.polygon[3])
    line = rule.TextLine("a" * 9 + "b" * 9, box, 0.9, places)
    blanks, _ = rule.printed_blanks(page, [line])
    assert rule.with_blanks([line], blanks)[0].text == "a" * 9 + " ____ " + "b" * 9
    # An underscore that recognition read itself is not written twice.
    line = rule.TextLine("a" * 9 + "_" + "b" * 9, box, 0.9, (*places[:9], 250, *places[9:]))
    assert rule.with_blanks([line], blanks)[0].text == line.text


def test_counts_need_the_whole_blank_and_leave_the_text_alone():
    marks = [dict(kind=kind, box=[220, 100, 290, 130]) for kind in ("blank", "form")]
    blank = rule.Stroke(220, 290, 125, 125, 2)
    assert evaluation.counted(marks[:1], [], [blank], []) == {"blank right": 1, "wrong": 0}
    short = rule.Stroke(220, 250, 125, 125, 2)
    assert evaluation.counted(marks[1:], [], [short], []) == {"form missed": 1, "wrong": 0}
    assert evaluation.counted([], [], [blank], [])["wrong"] == 1
    lines = [rule.TextLine("one two", ()), rule.TextLine("three", ())]
    added = [rule.TextLine("one ____ two", ()), rule.TextLine("____ ★", ()), lines[1]]
    assert evaluation.unchanged(lines, added)
    assert not evaluation.unchanged(lines, added[::-1])


def test_every_template_is_drawn_with_its_truth(tmp_path, monkeypatch):
    (tmp_path / "Fonts").mkdir()
    (tmp_path / "Fonts" / "any.ttf").touch()
    face = ImageFont.load_default(20)
    monkeypatch.setattr(document_pages.Fonts, "path", lambda self, char: self.paths[0])
    monkeypatch.setattr(document_pages.Fonts, "face", lambda self, path, size: face)
    monkeypatch.setattr(document_pages, "FONTS", dict.fromkeys(pages.BLANKS, ("any.ttf",)))
    monkeypatch.setattr(document_pages, "FALLBACK", ("any.ttf",))
    one = {name: (draw, langs[:1], 1) for name, (draw, langs, _) in pages.TEMPLATES.items()}
    monkeypatch.setattr(pages, "TEMPLATES", one)
    monkeypatch.setenv("WINDIR", str(tmp_path))
    assert pages.synthesize_blanks(tmp_path / "out", 1) == len(one)
    truths = [json.loads(path.read_text("utf8")) for path in (tmp_path / "out").glob("*.json")]
    kinds = {truth["template"]: {mark["kind"] for mark in truth["marks"]} for truth in truths}
    assert kinds == {
        "cloze": {"blank"},
        "order": {"blank", "star"},
        "broken-line": {"dotted", "dashed"},
        "form": {"form"},
        "table-cell": {"cell"},
        "traps": set(),
    }
