"""Hermetic screenshot evaluation checks. No OCR models or system fonts required."""

import io
import json
import sys
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from capture_runtime.ocr.domain.page.models import PageRegion

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_eval as cli
    import ocr_screenshot_geometry as geometry
    import ocr_screenshot_metrics as metrics
    import ocr_screenshot_report as report
    import ocr_screenshot_runner as runner
    import ocr_screenshot_synthesis as synthesis
finally:
    sys.path.pop(0)


def region(x, y, label="hidden"):
    return PageRegion(label, 0.9, ((x, y), (x + 20, y), (x + 20, y + 10), (x, y + 10)))


def test_geometry():
    a = (0, 0, 10, 10)
    b = (4, 0, 14, 10)
    assert geometry.iou(a, b) == pytest.approx(6 / 14)
    assert geometry.match([a, b], [(1, 0, 11, 10), (-2, 0, 8, 10)], 0.5) == {0: 1, 1: 0}
    assert geometry.match([a, b], [b, a], 0.3) == {0: 1, 1: 0}
    assert geometry.match([a], [a, a], 0.5) == {0: 0}
    assert geometry.match([a, b], [], 0.5) == {}


def test_matching_reassigns_two_prior_matches():
    def boxes(xs):
        return [(x, 0, x + 10, 10) for x in xs]

    result = geometry.match(boxes([4, 9, 12, 13]), boxes([1, 5, 2, 7]), 0.3)
    assert result == {0: 2, 1: 1, 2: 3}


def test_empty_page_merged_line_and_clipped_seam():
    blank = metrics.metrics(metrics.line_counts({"lines": [], "pairs": []}, [], 0.5))
    assert blank["extra"] == blank["missed"] == 0
    assert blank["extra_panel_switches"] == 0
    assert blank["mean_iou"] is blank["inversion_rate"] is None
    assert len(geometry.match([(0, 0, 10, 10), (0, 10, 10, 20)], [(0, 0, 10, 20)], 0.5)) == 1
    complete = region(10, 80)
    assert runner.merge([region(0, 90)], [region(45, 50), complete], 50, 100) == [complete]


def test_replay_preserves_tied_assignment():
    truth = dict(
        lines=[dict(text="A", role="body", message=0, panel="x", box=[0, 0, 20, 10])], pairs=[]
    )
    regions = [
        dict(text=t, polygon=region(0, 0).polygon, source_index=i) for i, t in enumerate("AB")
    ]
    assert metrics.line_counts(truth, regions[::-1], 0.5)["line_errors"] == 0


def test_order_examples():
    lines = [
        dict(panel="main", message=m, role=r)
        for m, r in [(1, "body"), (1, "body"), (1, "time"), (2, "body")]
    ]
    pairs = [(0, 1), (1, 3)]
    result = metrics.order(lines, pairs, {0: 0, 2: 1, 1: 2, 3: 3})
    assert (result["covered"], result["inverted"], result["interruptions"]) == (2, 0, 1)
    missing = metrics.order(lines, pairs, {0: 0, 2: 1, 3: 2})
    assert (missing["covered"], missing["required"]) == (0, 2)
    assert metrics.ratio(missing["inverted"], missing["covered"]) is None
    assert metrics.order(lines, pairs, {0: 3, 1: 2, 3: 0})["inverted"] == 2


def test_graphemes_and_geometry_only():
    truth = dict(
        lines=[dict(text="e\u0301👨‍👩‍👧", role="body", message=0, panel="x", box=[0, 0, 20, 10])],
        pairs=[],
    )
    result = metrics.line_counts(
        truth,
        [dict(text=t, polygon=region(x, 0).polygon) for x, t in [(0, "é!"), (99, "é👨‍👩‍👧")]],
        0.5,
    )
    assert result["extra"] == 1
    assert metrics.metrics(result)["line_cer"] == 0.5
    assert metrics.compact("Ａ\n ！") == "A!"


def test_spans():
    assert metrics.distance("abcde", "zzabxdezz", True) == (1, 7)
    assert metrics.distance("abcde", "zzabcdeabcde", True) == (0, 7)
    result, hits = metrics.spans(["x", "Ａ Bcd", "efghi"], "efgxi ABcd")
    assert result["skipped"] == 1 and result["found80"] == 2 and result["found90"] == 1
    assert metrics.metrics(result)["concordance"] == 0
    assert hits[1]["accuracy"] == 0.8


def test_replay():
    regions = [dict(polygon=region(x, y).polygon) for y in (5, 30, 60) for x in (0, 60)]
    assert geometry.replay(regions, 100, "order-columns") == regions[::2] + regions[1::2]
    assert geometry.replay(regions[::-1], 100, "order-rows") == regions
    assert geometry.replay(regions[:4], 100, "order-columns") == regions[:4]


def text_line(x, y, width=60):
    """A box one line high (10). Running text is wider than 40, a short label is not."""
    return dict(polygon=((x, y), (x + width, y), (x + width, y + 10), (x, y + 10)))


def product_order(regions):
    return sorted(regions, key=lambda r: r["polygon"][0][::-1])


@pytest.mark.parametrize("pitch", [25, 31], ids=["aligned-columns", "independent-panes"])
def test_parallel_reads_panes_one_after_the_other(pitch):
    left = [text_line(0, y) for y in range(5, 200, 25)]
    right = [text_line(90, y) for y in range(8, 200, pitch)]
    product = product_order(left + right)
    assert product != left + right
    assert geometry.replay(product, 210, "order-parallel") == left + right


def test_parallel_keeps_bars_and_finds_every_pane():
    # The toolbar label lies inside the strip between the first two panes without
    # crossing it. A pane of few lines still counts when three rows face each other.
    bars = [text_line(0, y, 300) for y in (2, 290)]
    label = text_line(70, 16, 15)
    panes = [
        [text_line(x, y) for y in range(top, 280, pitch)]
        for x, top, pitch in ((0, 40, 22), (100, 43, 31), (200, 44, 62))
    ]
    product = product_order([*bars, label, *sum(panes, [])])
    expected = [bars[0], label, *sum(panes, []), bars[1]]
    assert geometry.replay(product, 300, "order-parallel") == expected


def test_parallel_keeps_alternating_bubbles_with_timestamps():
    # A free strip runs down the middle and every row has text on both sides, yet
    # a bubble only ever faces the time of the other side. The centered separator
    # leaves a gap on either side.
    regions = [text_line(60, 0, 30)]
    for i in range(8):
        own = i % 2
        body = text_line(100 if own else 0, 20 + i * 15)
        time = text_line(40 if own else 130, 21 + i * 15, 20)
        regions.extend([time, body] if own else [body, time])
    assert geometry.replay(regions, 150, "order-columns") != regions
    assert geometry.replay(regions, 150, "order-parallel") == regions


@pytest.mark.parametrize(
    "right",
    [
        [text_line(90, y, 30) for y in range(8, 400, 25)],
        [text_line(72, y) for y in range(8, 400, 25)],
        [text_line(90, y) for y in (8, 208)],
        [text_line(90, y) for y in (8, 33, 58)],
        [text_line(90, y) for y in range(12, 400, 25)],
        [text_line(90, y) for y in range(8, 400, 25)] + [text_line(30, 194, 100)],
        [text_line(x, y) for y in range(5, 400, 25) for x in (90, 170)],
    ],
    ids=[
        "short-labels",
        "narrow-gap",
        "two-facing-rows",
        "facing-rows-close-together",
        "rows-that-barely-touch",
        "crossed-mid-height",
        "rows-of-level-cells",
    ],
)
def test_parallel_keeps_one_flow_in_product_order(right):
    product = product_order([text_line(0, y) for y in range(5, 400, 25)] + right)
    assert geometry.replay(product, 410, "order-parallel") == product


def test_parallel_counts_facing_rows_not_boxes():
    # Twelve cells on two rows face each other across the strip. The lines between take turns.
    cells = [text_line(x, y, 45) for y in (5, 180) for x in (0, 50, 100, 200, 250, 300)]
    turns = [text_line(x, y) for x, top in ((0, 30), (200, 42)) for y in range(top, 170, 25)]
    product = product_order(cells + turns)
    assert geometry.replay(product, 210, "order-parallel") == product


def test_parallel_preserves_product_order_without_a_gutter():
    regions = [dict(polygon=region(10, y).polygon) for y in (30, 5, 60)]
    assert geometry.replay(regions, 100, "order-parallel") == regions


class Fake:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.sizes = []

    def extract_png(self, png):
        with Image.open(io.BytesIO(png)) as im:
            self.sizes.append(im.size)
        return SimpleNamespace(device="cpu", regions=next(self.pages))


def test_tiles():
    # 600px tiles, second starts at 344. Duplicate at source y=530.
    fake = Fake([region(40, 1060, "near")], [region(40, 372, "far"), region(40, 612, "other")])
    data = runner.encode(Image.new("RGB", (200, 700)))
    result = runner.recognize(fake, data, runner.CANDIDATES["tile-tall"], "cpu")
    assert result["preprocessed_or_tiled"]
    assert [(r["text"], r["polygon"][0]) for r in result["regions"]] == [
        ("far", (20, 530)),
        ("other", (20, 650)),
    ]
    with pytest.raises(RuntimeError):
        runner.recognize(Fake([]), data, {}, "directml")


def test_tile_source_order_and_whole_image_scale():
    fake = Fake([region(0, 550, "lower")], [region(0, 100, "upper")], [], [])
    im = Image.new("RGB", (200, 1300))
    regions = runner.tiled(fake, im, runner.CANDIDATES["tile-tall"], "cpu")
    assert [r.text for r in regions] == ["upper", "lower"]
    assert fake.sizes == [(200, 600)] * 3 + [(200, 268)]


def test_tile_order_when_current_duplicate_wins():
    fake = Fake(
        [region(0, 1060), region(0, 1120, "lower")],
        [region(0, 372, "upper")],
    )
    im = Image.new("RGB", (200, 700))
    regions = runner.tiled(fake, im, runner.CANDIDATES["tile-tall"], "cpu")
    assert [r.text for r in regions] == ["upper", "lower"]


def test_seam_keeps_taller_fragment_or_complete_box():
    old = PageRegion("old", 0.9, ((0, 0), (20, 0), (20, 100), (0, 100)))
    new = PageRegion("new", 0.9, ((0, 80), (20, 80), (20, 220), (0, 220)))
    assert runner.merge([old], [new], 80, 100) == [new]
    assert runner.merge([old], [], 80, 100) == [old]
    shorter = PageRegion("short", 0.9, ((0, 80), (20, 80), (20, 130), (0, 130)))
    assert runner.merge([old], [shorter], 80, 100) == [old]
    complete = region(0, 85)
    assert runner.merge([old], [complete], 80, 100) == [complete]
    assert runner.merge([region(0, 90)], [complete], 80, 100) == [complete]


def test_transparent_background():
    im = Image.new("RGBA", (10, 10))
    im.putpixel((0, 0), (0, 0, 0, 255))
    assert not runner.preprocess(im, runner.CANDIDATES["invert-dark"])[1]
    stretched, _ = runner.preprocess(im, runner.CANDIDATES["contrast-stretch"])
    assert stretched.getpixel((1, 1)) == (255, 255, 255)


def test_preprocessing():
    im = Image.new("RGB", (10, 10), "#303030")
    im.paste("#606060", (0, 0, 5, 10))
    inverse = runner.CANDIDATES["invert-dark"]
    light, changed = runner.preprocess(im, inverse)
    assert changed and light.getpixel((0, 0)) == (159,) * 3
    assert not runner.preprocess(light, inverse)[1]
    assert (
        runner.preprocess(im, runner.CANDIDATES["contrast-stretch"])[0].getextrema()
        == ((0, 255),) * 3
    )
    fake = Fake([], [], [])
    for name in ("baseline", "upscale-1.5x", "no-upscale"):
        runner.recognize(fake, runner.encode(im), runner.CANDIDATES[name], "cpu")
    assert fake.sizes == [(20, 20), (15, 15), (10, 10)]


def test_odd_raster_dimensions():
    fake = Fake([region(1, 1)])
    data = runner.encode(Image.new("RGB", (101, 103)))
    result = runner.recognize(fake, data, runner.CANDIDATES["upscale-1.5x"], "cpu")
    assert result["regions"][0]["polygon"][0] == pytest.approx((101 / 152, 103 / 154))


def test_private_report(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "cases.json"
    case = dict(
        id="safe",
        kind="spans",
        template="pane-chat",
        language="ja",
        images=["private.png", "secret.png"],
        spans=["sensitive", "excerpt"],
    )
    manifest.write_text(json.dumps(dict(cases=[case])))
    for name, words in [
        ("baseline", ["sensitive", "hidden"]),
        ("invert-dark", ["hidden", "excerpt"]),
    ]:
        images = [
            dict(
                seconds=i + 1,
                size=[100, 100],
                device="cpu",
                sha256=str(i),
                regions=[dict(text=t, polygon=region(0, 0).polygon)],
            )
            for i, t in enumerate(words)
        ]
        (tmp_path / f"safe.{name}.json").write_text(
            json.dumps(dict(id="safe", candidate=name, images=images))
        )
    out = tmp_path / "report.json"
    md = tmp_path / "report.md"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval",
            "score",
            "--manifest",
            str(manifest),
            "--runs",
            str(tmp_path),
            "--out",
            str(out),
            "--markdown",
            str(md),
        ],
    )
    cli.main()
    body = out.read_text(encoding="utf8") + md.read_text(encoding="utf8") + capsys.readouterr().out
    assert all(
        s not in body
        for s in ("sensitive", "excerpt", "hidden", "private.png", "secret.png", str(tmp_path))
    )
    report = json.loads(out.read_bytes())
    diff = report["paired"]["invert-dark"]["language=ja"]
    assert diff["right_to_wrong"] == diff["wrong_to_right"] == 1
    assert report["seconds"]["baseline"]["median"] == 1.5


@pytest.mark.parametrize("device", ["cpu", "directml"])
def test_blank_run_timing_and_proof(tmp_path, monkeypatch, device):
    args = SimpleNamespace(
        manifest=tmp_path / "cases.json",
        out=tmp_path,
        runs=tmp_path,
        device="directml",
        baseline="baseline",
    )
    (tmp_path / "a.png").write_bytes(runner.encode(Image.new("RGB", (10, 10))))
    cases = [dict(id=k, images=["a.png"], kind="spans", spans=["abcd"]) for k in "ab"]
    ticks = iter([0, 20, 20, 21, 21, 24])
    monkeypatch.setattr(runner, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    calls = []

    class Blank:
        def extract_png(self, png):
            calls.append("extract")
            return SimpleNamespace(device="directml", regions=[], execution_evidence_pending=True)

        def finish_without_recognition(self):
            calls.append("finish")
            return SimpleNamespace(device=device)

    if device == "cpu":
        with pytest.raises(RuntimeError, match="device"):
            runner.run_cases(args, cases, "baseline", Blank())
        assert not list(tmp_path.glob("*.json"))
        return
    runner.run_cases(args, cases, "baseline", Blank())
    assert calls == ["extract"] * 3 + ["finish"]
    result = report.build_report(args, cases)
    assert result["seconds"]["baseline"] == dict(images=2, median=2, p95=3, cold_start_seconds=20)
    assert "20.0000" in report.markdown(result)
    record = report.read(tmp_path / "b.baseline.json")
    other = dict(record, images=[dict(im, device="cpu") for im in record["images"]])
    (tmp_path / "b.baseline.json").write_text(json.dumps(other))
    with pytest.raises(ValueError, match="Mixed devices"):
        report.build_report(args, cases)
    (tmp_path / "b.baseline.json").write_text(json.dumps(record))
    record["candidate"] = "invert-dark"
    (tmp_path / "b.invert-dark.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="Incomplete"):
        report.build_report(args, cases)


def test_span_rank():
    def rank(accuracy, order):
        return report.rank(dict(spans=dict(mean_accuracy=accuracy, concordance=order)))

    assert rank(1, 1) > rank(1, 0) > rank(0.8, 1)


def test_document_reading_flow(monkeypatch):
    monkeypatch.setattr(synthesis.ImageFont, "truetype", lambda *_: None)
    page = synthesis.Page(
        dict(scale=1, seed=1, theme="light"),
        "",
        synthesis.LANGUAGES["en"][1].split("|"),
        (1100, 1200),
    )
    monkeypatch.setattr(page.draw, "text", lambda *a, **kw: None)
    monkeypatch.setattr(page.draw, "textbbox", lambda *a, **kw: (0, 0, 1, 1))
    page.document(2)
    assert list(page.panels.values()) == [list(range(32))]
    assert page.lines[0]["message"] != page.lines[16]["message"]


@pytest.mark.parametrize(
    ("layout", "panes"),
    [
        ("pane-chat-desktop", (["window"], ["list"], ["main"])),
        ("bubble-chat-desktop", (["window"], ["list"], ["main"])),
        # The folder names are short labels. They stay mixed with the message list.
        ("three-pane-mail", (["window"], ["folders", "list"], ["main"])),
        ("channel-chat-side-panel", (["window"], ["list"], ["main"], ["side"])),
        ("page-chat-widget", (["page"], ["main"])),
        ("channel-chat", (["window", "main"],)),
        ("phone-bubble-chat", (["window", "main"],)),
    ],
)
def test_window_truth_and_replay(layout, panes, monkeypatch, tmp_path):
    # Deterministic glyph metrics keep layout tests independent of installed fonts.
    font = tmp_path / "Fonts" / "arial.ttf"
    font.parent.mkdir()
    font.write_bytes(b"fixture")
    monkeypatch.setenv("WINDIR", str(tmp_path))
    monkeypatch.setattr(synthesis, "variants", lambda quick: [(layout, "light", 1, 0)])
    monkeypatch.setattr(synthesis.ImageFont, "truetype", lambda _, size: size)
    monkeypatch.setattr(synthesis.ImageDraw.ImageDraw, "text", lambda *a, **kw: None)

    def bbox(self, pos, text, font, anchor):
        x, y = pos
        return x, y, x + len(text) * font // 2, y + font

    monkeypatch.setattr(synthesis.ImageDraw.ImageDraw, "textbbox", bbox)
    synthesis.synthesize(tmp_path, 578, True)
    (case,) = report.read(tmp_path / "cases.json")["cases"]
    assert f"template={layout}" in report.groups(case)
    truth = report.read(tmp_path / case["truth"])
    w, h = truth["size"]
    panels = {}
    regions = []
    for i, line in enumerate(truth["lines"]):
        x, y, r, b = line["box"]
        assert 0 <= x < r <= w and 0 <= y < b <= h
        if line["role"] in ("body", "preview"):
            assert line["message"] >= 0
            panels.setdefault(line["panel"], []).append(i)
        regions.append(dict(polygon=((x, y), (r, y), (r, b), (x, b)), index=i))
    assert set(panels) == {name for pane in panes for name in pane} - {"window"}
    assert truth["pairs"] == [list(pair) for ids in panels.values() for pair in pairwise(ids)]
    messages = [truth["lines"][i]["message"] for i in panels["main"]]
    assert messages == sorted(messages)
    product = sorted(regions, key=lambda r: r["polygon"][0][1])
    ordered = geometry.replay(product, h, "order-parallel")
    # In a right bubble the timestamp may be a few pixels lower than the body.
    # Split panes while preserving the original sequence within each one.
    assert ordered == sorted(
        product,
        key=lambda r: next(
            i for i, pane in enumerate(panes) if truth["lines"][r["index"]]["panel"] in pane
        ),
    )
