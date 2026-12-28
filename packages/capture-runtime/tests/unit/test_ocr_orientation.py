"""Page orientation measurement. No OCR models or system fonts."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_document_pages as document_pages
    import ocr_orientation as cli
    import ocr_orientation_pages as pages
    import ocr_orientation_report as report
    import ocr_screenshot_eval as evaluation
finally:
    sys.path.pop(0)


def read(path):
    return json.loads(path.read_text("utf8"))


@pytest.mark.parametrize("turn", pages.TURNS)
def test_boxes_and_points_move_with_the_page(turn):
    page = Image.new("L", (300, 200), "white")
    box = (20, 30, 120, 60)
    ImageDraw.Draw(page).rectangle((20, 30, 119, 59), fill="black")
    turned = pages.turn_image(page, turn)
    moved = pages.turn_box(box, page.size, turn)
    assert turned.point(lambda v: 255 - v).getbbox() == tuple(moved)
    # The top left corner of a page turned clockwise by 90 degrees is at the top right.
    assert pages.turn_points([(0, 0)], (300, 200), 90) == [(200, 0)]
    back = pages.turn_points([moved[:2], moved[2:]], turned.size, (360 - turn) % 360)
    assert sorted(back) == sorted(
        pages.turn_points([moved[2:], moved[:2]], turned.size, -turn % 360)
    )
    assert pages.turn_box(moved, turned.size, -turn % 360) == list(box)


def test_vertical_writing_is_set_side_by_side():
    marks = [np.full((10, 10), value) for value in (1, 2, 3)]
    for mark in marks:
        mark[0, 0] = 9
    column = np.vstack(marks)
    # The product lays a tall crop on its left side before it reads it.
    assert (cli.upright_cells(np.rot90(column)) == np.hstack(marks)).all()


@pytest.mark.parametrize(
    ("read_as", "turn"),
    [
        (dict(h0=0.99, h180=0.4, v270=0.4, v90=0.9), 0),
        (dict(h0=0.4, h180=0.99, v270=0.9, v90=0.4), 180),
        (dict(h90=0.99, h270=0.4, v0=0.4, v180=0.9), 90),
        (dict(h90=0.4, h270=0.99, v0=0.9, v180=0.4), 270),
        # Upright vertical writing reads as well as a page turned by 90 degrees.
        (dict(h90=0.99, h270=0.4, v0=0.8, v180=0.4), 0),
        (dict(h0=0.4, h180=0.99, v270=0.4, v90=0.8), 90),
        # Lines that read equally well both ways say nothing.
        (dict(h0=0.5, h180=0.6, v270=0.3, v90=0.3), 0),
    ],
)
def test_lines_tell_the_turn_or_nothing(read_as, turn):
    row = dict(lines=[{name: (score, 9) for name, score in read_as.items()}])
    row["tall"], row["wide"] = (8, 2) if "h90" in read_as else (2, 8)
    assert report.from_lines(row) == turn
    row["scores"] = {"0": 0.1, "90": 0.7, "180": 0.1, "270": 0.1}
    assert report.agreed(row) == (90 if turn == 90 else 0)
    assert report.from_lines(dict(lines=[], tall=0, wide=0)) == 0
    # The longest lines may belong to a part that lies on its side on an upright page.
    assert report.from_lines(dict(row, tall=5, wide=5)) == 0


@pytest.mark.parametrize(
    ("start", "size", "direction"),
    [(0, (90, 9), 0), (2, (90, 9), 180), (0, (9, 60), 90), (1, (9, 60), 90), (3, (9, 60), 270)],
)
def test_the_strip_of_a_line_runs_as_its_corners_say(start, size, direction):
    width, height = size
    corners = [[0, 0], [width, 0], [width, height], [0, height]]
    # A box of a skewed page may start at any corner, always clockwise.
    polygon = corners[start:] + corners[:start]
    assert cli.reading_direction(polygon)[0] == direction


def test_a_box_speaks_for_the_turns_that_can_give_it_its_shape():
    wide, tall = [[0, 0], [90, 0], [90, 9], [0, 9]], [[0, 0], [9, 0], [9, 60], [0, 60]]
    owner = SimpleNamespace(
        get_text_det_params=dict,
        text_det_model=lambda images: [dict(dt_polys=[tall, wide])],
        _crop_by_polys=lambda image, polygons: [np.zeros((9, 60, 3), np.uint8) for _ in polygons],
        text_rec_model=lambda strips: [dict(rec_score=0.5, rec_text="ab ") for _ in strips],
    )
    evidence = cli.line_evidence(owner, np.zeros((100, 100, 3), np.uint8))
    assert (evidence["boxes"], evidence["tall"], evidence["wide"]) == (2, 1, 1)
    assert [set(line) for line in evidence["lines"]] == [
        {"h0", "h180", "v90", "v270"},
        {"h90", "h270", "v0", "v180"},
    ]
    json.dumps(evidence)
    owner.text_det_model = lambda images: [dict(dt_polys=[])]
    assert cli.line_evidence(owner, np.zeros((9, 9, 3), np.uint8))["lines"] == []


def test_detection_goes_on_where_it_stopped(tmp_path, monkeypatch):
    Image.new("RGB", (30, 40), "white").save(tmp_path / "a.png")
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[dict(id="a", images=["a.png"])])))
    shapes = []

    def scores(_model, image):
        shapes.append(image.shape)
        return {"0": 0.9, "90": 0.1}

    monkeypatch.setattr(cli, "classifier", lambda *_: None)
    monkeypatch.setattr(cli, "label_scores", scores)
    out = tmp_path / "rows.jsonl"
    command = ["orientation", "detect", "--manifest", str(tmp_path / "cases.json")]
    command += ["--orientation-model-dir", "x", "--device", "cpu", "--out", str(out)]
    monkeypatch.setattr(sys, "argv", [*command, "--seconds", "-1"])
    assert cli.main() == cli.UNFINISHED
    monkeypatch.setattr(sys, "argv", [*command, "--turns", "90"])
    assert cli.main() == 0
    monkeypatch.setattr(sys, "argv", command)
    assert cli.main() == 0
    rows = [json.loads(line) for line in out.read_text("utf8").splitlines()]
    assert [row["turn"] for row in rows] == [90, 0, 180, 270]
    # A small page is enlarged as the product enlarges it. The first is a warm-up.
    assert (60, 80, 3) in shapes and (80, 60, 3) in shapes


def test_every_template_has_truth_inside_its_page(tmp_path, monkeypatch):
    folder = tmp_path / "Fonts"
    folder.mkdir()
    (folder / "any.ttf").write_bytes(b"fixture")
    face = ImageFont.load_default(20)
    monkeypatch.setattr(document_pages.Fonts, "path", lambda self, char: self.paths[0])
    monkeypatch.setattr(document_pages.Fonts, "face", lambda self, path, size: face)
    monkeypatch.setattr(document_pages, "FONTS", {"zh-Hant": ("any.ttf",)})
    monkeypatch.setattr(document_pages, "FALLBACK", ("any.ttf",))
    monkeypatch.setattr(
        pages,
        "DRAWN",
        {name: (draw, langs[:1], 1) for name, (draw, langs, _) in pages.DRAWN.items()},
    )
    monkeypatch.setenv("WINDIR", str(tmp_path))
    pages.synthesize_orientation(tmp_path / "out", 1)
    cases = read(tmp_path / "out" / "cases.json")["cases"]
    evaluation.validate_cases(cases)
    assert [case["template"] for case in cases] == list(pages.DRAWN)
    for case in cases:
        truth = read(tmp_path / "out" / case["truth"])
        width, height = truth["size"]
        assert bool(truth["lines"]) == (case["template"] != "picture")
        for line in truth["lines"]:
            left, top, right, bottom = line["box"]
            assert 0 <= left < right <= width and 0 <= top < bottom <= height


@pytest.fixture
def measured(tmp_path):
    """One page of two lines, read right only when it is upright."""
    size, box = (300, 400), [50, 60, 250, 90]
    Image.new("RGB", size, "white").save(tmp_path / "p.png")
    truth = dict(size=size, lines=[dict(text="號 1,234", box=box)])
    (tmp_path / "p.json").write_text(json.dumps(truth), "utf8")
    case = dict(id="p", kind="page", template="text", images=["p.png"], truth="p.json")
    case["text"] = ["號 1,234"]
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[case])), "utf8")
    pages.turned_cases(tmp_path / "cases.json", [case], tmp_path / "turned")
    turned = read(tmp_path / "turned" / "cases.json")["cases"]
    runs = tmp_path / "runs"
    runs.mkdir()
    for entry in turned:
        with Image.open(tmp_path / "turned" / entry["images"][0]) as image:
            assert image.size == (size if entry["turn"] % 180 == 0 else size[::-1])
        text = "號 1,234" if entry["turn"] == 0 else "x"
        record = dict(images=[dict(regions=[dict(text=text)])])
        (runs / f"{entry['id']}.baseline.json").write_text(json.dumps(record), "utf8")
    # The classifier takes the upright page for turned by 90 degrees; otherwise it is right.
    rows = [
        dict(id="p", turn=turn, classify_ms=5, scores={str(turn or 90): 0.7, "0": 0.3})
        for turn in pages.TURNS
    ]
    (tmp_path / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), "utf8")
    # The published switch turned the page back and answers in the frame of the upright page.
    corners = [[50, 60], [250, 60], [250, 90], [50, 90]]
    row = dict(id="p", turn=90, angle=90, size=[400, 300], polygons=[corners])
    (tmp_path / "published.jsonl").write_text(json.dumps(row) + "\n", "utf8")
    return tmp_path


def test_report_reads_each_page_as_the_rule_would_have_turned_it(measured, monkeypatch):
    command = ["orientation", "report", "--manifest", str(measured / "cases.json")]
    command += ["--detections", str(measured / "rows.jsonl"), "--runs", str(measured / "runs")]
    command += ["--published", str(measured / "published.jsonl")]
    monkeypatch.setattr(sys, "argv", [*command, "--out", str(measured / "report.json")])
    cli.main()
    result = read(measured / "report.json")
    decided = result["decisions"]
    assert decided["classifier"]["wrongly_turned"] == ["p:90"]
    assert decided["classifier-0.8"]["wrongly_turned"] == []
    assert decided["classifier"]["groups"]["all"]["180"] == dict(pages=1, right=1)
    assert "lines" not in decided
    shares = {
        rule: tuple(
            result["readings"][rule][state]["numbers_share"] for state in ("upright", "turned")
        )
        for rule in ("off", "classifier", "turned-right")
    }
    assert shares == {"off": (1, 0), "classifier": (0, 1), "turned-right": (1, 1)}
    found = {name: value["share"] for name, value in result["positions"].items()}
    assert found == {"turned by 90, returned": 0, "turned by 90, turned_back": 1}
