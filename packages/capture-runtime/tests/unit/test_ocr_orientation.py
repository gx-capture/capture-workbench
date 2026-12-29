"""Page orientation measurement. No OCR models or system fonts."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageFont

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


def test_the_report_follows_the_products_rule():
    # Every line reads well only on a page turned by 90 degrees.
    line = dict(h90=0.99, h270=0.4, v0=0.4, v180=0.4)
    row = dict(tall=8, wide=2, lines=[line], scores={"0": 0.3, "90": 0.7})
    assert (report.classified(row), report.from_lines(row), report.agreed(row)) == (90, 90, 90)
    assert report.classified(row, 0.8) == 0
    assert report.agreed(dict(row, scores={"0": 0.7, "90": 0.3})) == 0
    assert report.agreed(dict(row, tall=5, wide=5)) == 0


def test_detection_goes_on_where_it_stopped(tmp_path, monkeypatch):
    Image.new("RGB", (30, 40), "white").save(tmp_path / "a.png")
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[dict(id="a", images=["a.png"])])))
    shapes = []

    def scores(image):
        shapes.append(image.shape)
        return {"0": 0.9, "90": 0.1}

    monkeypatch.setattr(cli, "PageOrientation", lambda _: SimpleNamespace(scores=scores))
    out = tmp_path / "rows.jsonl"
    command = ["orientation", "detect", "--manifest", str(tmp_path / "cases.json")]
    command += ["--model-dir", "x", "--scores-only", "--device", "cpu", "--out", str(out)]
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


# The line of the measured page, on the page at each turn.
_CORNERS = {
    0: [[50, 60], [250, 60], [250, 90], [50, 90]],
    90: [[340, 50], [340, 250], [310, 250], [310, 50]],
    180: [[250, 340], [50, 340], [50, 310], [250, 310]],
    270: [[60, 250], [60, 50], [90, 50], [90, 250]],
}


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
        (runs / f"{entry['id']}.as-given.json").write_text(json.dumps(record), "utf8")
        # The product leaves one page as it lies, and answers on the page as given.
        left = entry["turn"] == 180
        region = dict(polygon=_CORNERS[entry["turn"]], text="x" if left else "號 1,234")
        image = dict(turn=0 if left else entry["turn"], device="cpu", seconds=1, regions=[region])
        (runs / f"{entry['id']}.baseline.json").write_text(json.dumps(dict(images=[image])), "utf8")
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
    command += ["--product", str(measured / "runs")]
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
    product = result["product"]
    assert (product["devices"], product["median_seconds"]["turn 90"]) == ({"cpu": 4}, 1)
    groups = product["groups"]
    assert {name: (group["right"], group["numbers_share"]) for name, group in groups.items()} == {
        **{f"turn {turn}": (1, 1) for turn in (0, 90, 270)},
        **{f"turn {turn}, upright": (1, 1) for turn in (0, 90, 270)},
        "turn 180": (0, 0),
        "turn 180, left turned": (0, 0),
    }
    assert all(group["lines_found"] == group["mean_iou"] == 1 for group in groups.values())
