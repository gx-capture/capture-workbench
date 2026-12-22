"""Whole-screen pages and lines read from graphics. No OCR models or system fonts."""

import json
import re
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_geometry as geometry
    import ocr_screenshot_metrics as metrics
    import ocr_screenshot_report as report
    import ocr_screenshot_synthesis as synthesis
    import ocr_screenshot_vertical as vertical
    import ocr_screenshot_whole_screen as whole_screen
finally:
    sys.path.pop(0)

_QUICK = (
    "ja-whole-screen-wide-light-1-0",
    "zh-Hant-whole-screen-phone-dark-1-0",
)
_ALL = (
    "ja-whole-screen-wide-light-1-0",
    "zh-Hant-whole-screen-wide-dark-1-0",
    "en-whole-screen-wide-light-1-0",
    "en-whole-screen-wide-dark-1-0",
    "zh-Hant-whole-screen-desktop-light-1-0",
    "ja-whole-screen-desktop-dark-1-0",
    "en-whole-screen-desktop-light-1-0",
    "ja-whole-screen-desktop-light-1-0",
    "zh-Hant-whole-screen-phone-dark-1-0",
    "en-whole-screen-phone-light-1-0",
    "ja-whole-screen-phone-dark-1-0",
    "zh-Hant-whole-screen-phone-light-1-0",
)
_SIZES = {
    "whole-screen-wide": [2560, 1600],
    "whole-screen-desktop": [1920, 1080],
    "whole-screen-phone": [1170, 2532],
}
_TIME = re.compile(r"09:41|09:2\d|10:[01]\d")
_ROLES = ("chrome", "name", "time", "body", "separator", "monogram")
_ICON = [0, 0, 40, 40]
_AVATAR = [0, 80, 48, 128]
_PICTURE = [200, 200, 280, 260]
_TEXT = [64, 8, 180, 36]
_LETTER = [12, 96, 28, 112]
_EMPTY = [320, 300, 360, 324]
_COVER = [0, 4, 120, 40]
_ON_ICON = [4, 4, 28, 28]
_ON_ICON_TOO = [10, 12, 30, 28]


def _fonts(root, names, monkeypatch):
    directory = root / "Fonts"
    directory.mkdir()
    for name in names:
        (directory / name).write_bytes(b"fixture-" + name.encode())
    monkeypatch.setenv("WINDIR", str(root))

    def truetype(_path, size):
        return size

    def text(self, *_args, **_kwargs):
        return None

    def textbbox(self, pos, glyph, font, anchor):
        x, y = pos
        return x, y, x + len(glyph) * font // 2, y + font

    for module in (synthesis, vertical, whole_screen):
        monkeypatch.setattr(module.ImageFont, "truetype", truetype)
        monkeypatch.setattr(module.ImageDraw.ImageDraw, "text", text)
        monkeypatch.setattr(module.ImageDraw.ImageDraw, "textbbox", textbbox)


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _cases(root):
    return report.read(root / "cases.json")["cases"]


def _screen_cases(cases):
    return [case for case in cases if case["template"] in whole_screen.TEMPLATES]


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _contains(outer, inner):
    across = outer[0] <= inner[0] and inner[2] <= outer[2]
    down = outer[1] <= inner[1] and inner[3] <= outer[3]
    return across and down


def _disjoint(items):
    boxes = [item["box"] for item in items]
    return all(not _overlaps(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1 :])


def _polygon(box):
    x, y, right, bottom = box
    return ((x, y), (right, y), (right, bottom), (x, bottom))


def _region(text, box):
    return dict(text=text, polygon=_polygon(box))


def _line(text, box, role):
    return dict(text=text, box=box, message=0, role=role, panel="main", side=None)


def _fixture(graphics=True):
    truth = dict(
        lines=[_line("Meet", _TEXT, "body"), _line("M", _LETTER, "monogram")],
        pairs=[],
    )
    if graphics:
        truth["graphics"] = [
            dict(kind="icon", box=_ICON),
            dict(kind="avatar", box=_AVATAR),
            dict(kind="picture", box=_PICTURE),
        ]
    return truth


def _check_page(root, case):
    truth = report.read(root / case["truth"])
    phone = case["template"] == "whole-screen-phone"
    lines, graphics, size = truth["lines"], truth["graphics"], truth["size"]
    kinds = Counter(item["kind"] for item in graphics)
    roles = Counter(line["role"] for line in lines)
    assert truth["size"] == _SIZES[case["template"]]
    assert truth["seed"] == 578 and truth["scale"] == 1 and "writing" not in truth
    assert set(kinds) <= {"icon", "avatar", "button", "picture"}
    assert kinds["icon"] >= 1 and kinds["avatar"] >= 1 and kinds["picture"] >= 1
    assert kinds["button"] == (0 if phone else 3)
    if phone:
        assert "preview" not in roles
    else:
        assert roles["preview"] >= 1 and kinds["icon"] >= 10
    assert all(roles[role] >= 1 for role in _ROLES)
    words = synthesis.LANGUAGES[truth["language"]][1].split("|")
    allowed, initials = set(words), {words[0][:1], words[1][:1]}
    for line in lines:
        box = line["box"]
        assert all(isinstance(value, int) for value in box)
        assert 0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1]
        if line["role"] == "time":
            assert _TIME.fullmatch(line["text"])
        elif line["role"] == "monogram":
            assert line["text"] in initials
        else:
            assert line["text"] in allowed
    for item in graphics:
        box = item["box"]
        assert item["kind"] in {"icon", "avatar", "button", "picture"}
        assert all(isinstance(value, int) for value in box)
        assert 0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1]
    assert _disjoint(graphics) and _disjoint(lines)
    for item in graphics:
        for line in lines:
            if not _overlaps(item["box"], line["box"]):
                continue
            assert line["role"] == "monogram" and item["kind"] == "avatar"
            assert _contains(item["box"], line["box"])
    for line in lines:
        if line["role"] != "monogram":
            continue
        hosts = [
            item
            for item in graphics
            if item["kind"] == "avatar" and _contains(item["box"], line["box"])
        ]
        assert len(hosts) == 1
    panels = {}
    for index, line in enumerate(lines):
        if line["role"] in ("body", "preview"):
            panels.setdefault(line["panel"], []).append(index)
    assert truth["pairs"] == [list(pair) for ids in panels.values() for pair in pairwise(ids)]
    bodies = [line for line in lines if line["role"] == "body"]
    assert [line["message"] for line in bodies] == list(range(len(bodies)))
    assert len(bodies) >= 6
    # Text as small as on a desktop would not be a phone's: a line is its font's height here.
    assert {line["box"][3] - line["box"][1] for line in bodies} == {
        round(18 * {2560: 1.5, 1920: 1, 1170: 2.25}[size[0]])
    }
    present = {line["panel"] for line in lines}
    expected = {"window", "main"} if phone else {"window", "list", "main", "task", "desktop"}
    assert present == expected


def test_pages_are_deterministic(tmp_path, monkeypatch):
    _fonts(tmp_path, ("arial.ttf", "msjh.ttc", "YuGothR.ttc"), monkeypatch)
    synthesis.synthesize(tmp_path / "a", 578, True)
    synthesis.synthesize(tmp_path / "b", 578, True)
    synthesis.synthesize(tmp_path / "c", 579, True)
    assert _snapshot(tmp_path / "a") == _snapshot(tmp_path / "b")
    name = "ja-whole-screen-wide-light-1-0.json"
    assert (tmp_path / "a" / name).read_bytes() != (tmp_path / "c" / name).read_bytes()


def test_ids_stay_within_the_cap_and_keep_both_themes(tmp_path, monkeypatch):
    _fonts(tmp_path, ("arial.ttf", "msjh.ttc", "YuGothR.ttc"), monkeypatch)
    synthesis.synthesize(tmp_path / "quick", 578, True)
    synthesis.synthesize(tmp_path / "full", 578, False)
    quick = _screen_cases(_cases(tmp_path / "quick"))
    full = _screen_cases(_cases(tmp_path / "full"))
    assert [case["id"] for case in quick] == list(_QUICK)
    assert [case["id"] for case in full] == list(_ALL)
    assert len(quick) <= 2 and len(full) <= 12
    assert {case["id"] for case in quick} <= {case["id"] for case in full}
    assert set(whole_screen.TEMPLATES).isdisjoint(synthesis.SIZES)
    assert set(whole_screen.TEMPLATES).isdisjoint(vertical.TEMPLATES)
    by_template = {}
    for case in full:
        by_template.setdefault(case["template"], []).append(case)
        assert f"template={case['template']}" in list(report.groups(case))
        assert case["scale"] == 1 and "writing" not in case
    assert set(by_template) == set(whole_screen.TEMPLATES)
    for group in by_template.values():
        assert {case["theme"] for case in group} == {"light", "dark"}
        assert {case["language"] for case in group} == {"en", "zh-Hant", "ja"}


def test_an_english_font_adds_no_whole_screen_page(tmp_path, monkeypatch, capsys):
    _fonts(tmp_path, ("arial.ttf",), monkeypatch)
    synthesis.synthesize(tmp_path, 578, True)
    ids = [case["id"] for case in _cases(tmp_path)]
    assert all("whole-screen" not in case_id for case_id in ids)
    output = capsys.readouterr().out
    assert output.count("Skipping ja: font unavailable") == 1
    assert output.count("Skipping zh-Hant: font unavailable") == 1


@pytest.mark.parametrize("quick", [True, False])
def test_existing_cases_keep_their_bytes(tmp_path, monkeypatch, quick):
    _fonts(tmp_path, ("arial.ttf", "msjh.ttc", "YuGothR.ttc"), monkeypatch)
    synthesis.synthesize(tmp_path / "with", 578, quick)
    monkeypatch.setattr(synthesis, "add_whole_screen_cases", lambda *_args: None)
    synthesis.synthesize(tmp_path / "without", 578, quick)
    old = _cases(tmp_path / "without")
    new = _cases(tmp_path / "with")
    assert [case["id"] for case in new][: len(old)] == [case["id"] for case in old]
    assert [case["id"] for case in new][len(old) :] == list(_QUICK if quick else _ALL)
    for case in old:
        assert "graphics" not in report.read(tmp_path / "without" / case["truth"])
        for leaf in (case["images"][0], case["truth"]):
            with_new = (tmp_path / "with" / leaf).read_bytes()
            without = (tmp_path / "without" / leaf).read_bytes()
            assert with_new == without


def test_graphic_boxes_stay_inside_and_off_the_text(tmp_path, monkeypatch):
    _fonts(tmp_path, ("arial.ttf", "msjh.ttc", "YuGothR.ttc"), monkeypatch)
    synthesis.synthesize(tmp_path, 578, False)
    screens = _screen_cases(_cases(tmp_path))
    assert len(screens) == 12
    for case in screens:
        _check_page(tmp_path, case)


def test_graphic_lines_are_unmatched_centres_in_a_graphic():
    truth = _fixture()
    regions = [
        _region("no", _ON_ICON),
        _region("Meet", _TEXT),
        _region("M", _LETTER),
        _region("zz", _EMPTY),
        _region("both", _COVER),
    ]
    assert geometry.iou(_COVER, _TEXT) < 0.3
    assert geometry.iou(_COVER, _ICON) > 0
    for threshold in (0.5, 0.3):
        counts = metrics.line_counts(truth, regions, threshold)
        assert counts["matched"] == 1 and counts["missed"] == 0 and counts["extra"] == 3
        assert counts["graphic_lines"] == 1 and counts["graphic_characters"] == 2
        assert counts["graphic_boxes"] == 3 and counts["graphic_lines"] <= counts["extra"]
        assert metrics.metrics(counts)["graphic_line_share"] == 1 / 3
    without_letter = [regions[0], regions[1], regions[3], regions[4]]
    quiet = metrics.line_counts(truth, without_letter, 0.5)
    assert quiet["missed"] == 0 and quiet["extra"] == 3 and quiet["graphic_lines"] == 1
    kept = metrics.line_counts(truth, regions, 0.5, include_ruby=True)
    assert kept["matched"] == 1 and kept["extra"] == 3 and kept["graphic_lines"] == 1
    bare = _fixture(False)
    plain = metrics.line_counts(bare, regions, 0.5)
    assert "graphic_lines" not in plain
    assert "graphic_line_share" not in metrics.metrics(plain)


def test_a_loosely_boxed_avatar_letter_is_no_graphic_line():
    loose = [4, 88, 36, 120]
    assert geometry.iou(loose, _LETTER) < 0.3
    for threshold in (0.5, 0.3):
        counts = metrics.line_counts(_fixture(), [_region("M", loose)], threshold)
        assert counts["extra"] == 0 and counts["graphic_lines"] == 0


def test_a_matched_line_inside_a_graphic_is_not_a_graphic_line():
    text = [10, 10, 50, 30]
    truth = dict(
        lines=[_line("Meet", text, "body")],
        pairs=[],
        graphics=[dict(kind="icon", box=[0, 0, 80, 40])],
    )
    counts = metrics.line_counts(truth, [_region("Meet", text)], 0.5)
    assert counts["matched"] == 1 and counts["extra"] == 0 and counts["graphic_lines"] == 0


def test_the_graphic_edge_allows_two_pixels():
    slop = metrics.GRAPHIC_EDGE_SLOP
    icon = [0, 0, 40, 40]
    truth = dict(
        lines=[_line("Meet", [400, 400, 480, 430], "body")],
        pairs=[],
        graphics=[dict(kind="icon", box=icon)],
    )
    inside = [40 + slop - 6, 10, 40 + slop + 4, 30]
    outside = [40 + slop - 5, 10, 40 + slop + 5, 30]
    counts = metrics.line_counts(truth, [_region("a", inside), _region("b", outside)], 0.5)
    assert counts["extra"] == 2
    assert counts["graphic_lines"] == 1 and counts["graphic_characters"] == 1


def _write_run(root, case_id, name, regions, sha):
    record = dict(
        id=case_id,
        candidate=name,
        images=[dict(sha256=sha, seconds=1, device="cpu", size=[400, 400], regions=regions)],
    )
    (root / f"{case_id}.{name}.json").write_text(json.dumps(record), encoding="utf8")


def _args(root):
    return SimpleNamespace(manifest=root / "cases.json", runs=root, baseline="baseline")


def _screen_truth():
    truth = _fixture()
    truth["sha256"] = "screen"
    return truth


def test_the_report_counts_graphic_lines_and_does_not_rank_by_them(tmp_path):
    screen = dict(
        id="screen",
        kind="lines",
        template="whole-screen-desktop",
        language="en",
        theme="light",
        scale=1,
        images=["screen.png"],
        truth="screen.json",
    )
    plain = dict(
        id="plain",
        kind="lines",
        template="document",
        language="en",
        theme="light",
        scale=1,
        images=["plain.png"],
        truth="plain.json",
    )
    document = dict(lines=[_line("Note", [0, 0, 40, 20], "body")], pairs=[], sha256="plain")
    (tmp_path / "screen.json").write_text(json.dumps(_screen_truth()), encoding="utf8")
    (tmp_path / "plain.json").write_text(json.dumps(document), encoding="utf8")
    base = [
        _region("no", _ON_ICON),
        _region("Meet", _TEXT),
        _region("M", _LETTER),
        _region("zz", _EMPTY),
        _region("both", _COVER),
    ]
    other = [_region("no", _ON_ICON), _region("ok", _ON_ICON_TOO), *base[1:]]
    note = [_region("Note", [0, 0, 40, 20])]
    for name, screen_regions in (("baseline", base), ("invert-dark", other)):
        _write_run(tmp_path, "screen", name, screen_regions, "screen")
        _write_run(tmp_path, "plain", name, note, "plain")
    result = report.build_report(_args(tmp_path), [plain, screen])
    row = result["cases"]["screen"]["baseline"]["0.5"]
    invert = result["cases"]["screen"]["invert-dark"]["0.5"]
    assert row["graphic_lines"] == 1 and row["graphic_characters"] == 2
    assert row["graphic_line_share"] == 1 / 3
    assert invert["graphic_lines"] == 2 and invert["graphic_characters"] == 4
    assert "graphic_lines" not in result["cases"]["plain"]["baseline"]["0.5"]
    summary = result["summary"]["baseline"]
    assert summary["all"]["0.5"]["graphic_lines"] == 1
    assert summary["template=whole-screen-desktop"]["0.5"]["graphic_line_share"] == 1 / 3
    assert "graphic_lines" not in summary["template=document"]["0.5"]
    assert report.rank(result["cases"]["screen"]["baseline"]) > report.rank(
        result["cases"]["screen"]["invert-dark"]
    )
    cloned = {**row, "graphic_lines": 99, "graphic_line_share": 1}
    assert report.rank({"0.5": row}) == report.rank({"0.5": cloned})
    graphic = report.markdown(result).split("## Lines from graphics", 1)[1]
    assert "| baseline | screen | 0.5 | 1 | 2 | 0.3333 |" in graphic
    assert "| invert-dark | screen | 0.5 | 2 | 4 | 0.6667 |" in graphic
    assert "plain" not in graphic and "n/a" not in graphic
    assert result["paired"]["invert-dark"]["template=document"]["ties"] == 1


def test_a_report_without_graphics_is_not_applicable(tmp_path):
    case = dict(
        id="plain",
        kind="lines",
        template="document",
        language="en",
        theme="light",
        scale=1,
        images=["plain.png"],
        truth="plain.json",
    )
    truth = dict(lines=[_line("Note", [0, 0, 40, 20], "body")], pairs=[], sha256="plain")
    (tmp_path / "plain.json").write_text(json.dumps(truth), encoding="utf8")
    _write_run(tmp_path, "plain", "baseline", [_region("Note", [0, 0, 40, 20])], "plain")
    result = report.build_report(_args(tmp_path), [case])
    assert "graphic_lines" not in result["cases"]["plain"]["baseline"]["0.5"]
    assert "| — | — | — | n/a | n/a | n/a |" in report.markdown(result)
