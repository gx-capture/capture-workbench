"""Vertical cases of the screenshot evaluation. No OCR models or system fonts."""

import json
import sys
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_eval as cli
    import ocr_screenshot_metrics as metrics
    import ocr_screenshot_report as report
    import ocr_screenshot_runner as runner
    import ocr_screenshot_synthesis as synthesis
    import ocr_screenshot_vertical as vertical
finally:
    sys.path.pop(0)

_IDS = (
    "ja-vertical-light-1-0",
    "zh-Hant-vertical-light-1-0",
    "ja-vertical-ruby-light-1-0",
)


def _horizontal_ids():
    return [
        f"{language}-{template}-{theme}-{scale}-{n}"
        for language in synthesis.LANGUAGES
        for template, theme, scale, n in synthesis.variants(True)
    ]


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

    for module in (synthesis, vertical):
        monkeypatch.setattr(module.ImageFont, "truetype", truetype)
        monkeypatch.setattr(module.ImageDraw.ImageDraw, "text", text)
        monkeypatch.setattr(module.ImageDraw.ImageDraw, "textbbox", textbbox)


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _tiers(bodies):
    ranked = sorted(bodies, key=lambda line: line["box"][1])
    split = max(
        range(1, len(ranked)),
        key=lambda index: ranked[index]["box"][1] - ranked[index - 1]["box"][1],
    )
    return ranked[:split], ranked[split:]


def _order(lines, tier):
    chosen = {id(line) for line in tier}
    indexes = [index for index, line in enumerate(lines) if id(line) in chosen]
    return sorted(indexes, key=lambda index: lines[index]["box"][0], reverse=True)


def _region(text, box):
    x, y, right, bottom = box
    return dict(text=text, polygon=((x, y), (right, y), (right, bottom), (x, bottom)))


def _counts(truth, indexes):
    regions = [_region(truth["lines"][i]["text"], truth["lines"][i]["box"]) for i in indexes]
    return metrics.line_counts(truth, regions, 0.5)


def _kana_share(text):
    chars = [char for char in text if not char.isspace()]
    kana = [char for char in chars if "\u3041" <= char <= "\u3096" or "\u30a1" <= char <= "\u30fa"]
    return len(kana) / len(chars)


def _assert_page(truth, ruby):
    lines, size = truth["lines"], truth["size"]
    bodies = [line for line in lines if line["role"] == "body"]
    rubies = [line for line in lines if line["role"] == "ruby"]
    assert truth["writing"] == "vertical" and truth["seed"] == 578
    for line in lines:
        x, y, right, bottom = line["box"]
        assert 0 <= x < right <= size[0] and 0 <= y < bottom <= size[1]
        assert line["panel"] == "main" and line["side"] is None
    upper, lower = _tiers(bodies)
    assert {line["message"] for line in upper} == {0}
    assert {line["message"] for line in lower} == {1}
    steps = [(line["box"][3] - line["box"][1]) / len(line["text"]) for line in bodies]
    assert max(steps) - min(steps) < 0.5
    gap = min(line["box"][1] for line in lower) - max(line["box"][3] for line in upper)
    assert gap >= 2 * min(steps)
    for tier in (upper, lower):
        assert 6 <= len(tier) <= 8
        assert 10 <= max(len(line["text"]) for line in tier) <= 16
        boxes = [line["box"] for line in tier]
        assert all(not _overlaps(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1 :])
        gaps = [right - left for left, right in pairwise(sorted(box[0] for box in boxes))]
        low, high = min(gaps) / min(steps), max(gaps) / min(steps)
        assert high - low < 0.05
        assert 1.7 <= low <= high <= 2.05
        assert all(box[3] - box[1] >= 2 * (box[2] - box[0]) for box in boxes)
    order = _order(lines, upper) + _order(lines, lower)
    assert truth["pairs"] == [list(pair) for pair in pairwise(order)]
    ruby_ids = {index for index, line in enumerate(lines) if line["role"] == "ruby"}
    assert all(a not in ruby_ids and b not in ruby_ids for a, b in truth["pairs"])
    if ruby:
        assert rubies
        for item in rubies:
            assert all(not _overlaps(item["box"], body["box"]) for body in bodies)
    else:
        assert not rubies
    text = "".join(line["text"] for line in bodies)
    comma = "，" if truth["language"] == "zh-Hant" else "、"
    assert set(comma + "。「」") <= set(text) and any(char.isdigit() for char in text)
    if truth["language"] == "zh-Hant":
        assert _kana_share(text) == 0
    else:
        assert _kana_share(text) > 0.2
    perfect = _counts(truth, order)
    assert perfect["inverted"] == perfect["missed"] == perfect["extra"] == 0
    assert perfect["page_errors"] == perfect["line_errors"] == 0
    mirrored = list(reversed(_order(lines, upper))) + list(reversed(_order(lines, lower)))
    assert _counts(truth, mirrored)["inverted"] > 0


def test_vertical_pages_keep_existing_cases_and_score_order(tmp_path, monkeypatch):
    _fonts(tmp_path, ("arial.ttf", "msjh.ttc", "YuGothR.ttc"), monkeypatch)
    synthesis.synthesize(tmp_path, 578, True)
    cases = report.read(tmp_path / "cases.json")["cases"]
    ids = [case["id"] for case in cases]
    assert ids[: len(_horizontal_ids()) + len(_IDS)] == [*_horizontal_ids(), *_IDS]
    document = next(case for case in cases if case["id"] == "en-document-light-1-1")
    assert "writing" not in document
    document_truth = report.read(tmp_path / document["truth"])
    assert len(document_truth["lines"]) == 16 and "writing" not in document_truth
    templates = {template for template, *_rest in synthesis.variants(False)}
    assert templates.isdisjoint(vertical.TEMPLATES)
    for case in cases:
        if case["id"] not in _IDS:
            continue
        assert case["writing"] == "vertical" and case["theme"] == "light" and case["scale"] == 1
        truth = report.read(tmp_path / case["truth"])
        ruby = "ruby" in case["template"]
        _assert_page(truth, ruby)
        regions = [_region(line["text"], line["box"]) for line in truth["lines"]]
        counted = metrics.line_counts(truth, regions, 0.5, include_ruby=True)
        primary = metrics.line_counts(truth, regions, 0.5)
        keys, _hits = report.score_text(
            dict(kind="lines"), truth, [dict(sha256=truth["sha256"], regions=regions)]
        )
        if ruby:
            assert set(keys) == {"0.5", "0.3", "0.5+ruby", "0.3+ruby"}
            assert counted["page_errors"] == 0 and primary["extra"] == 0
            assert primary["page_errors"] > 0
        else:
            assert set(keys) == {"0.5", "0.3"}


def test_a_missing_font_skips_that_language_once(tmp_path, monkeypatch, capsys):
    _fonts(tmp_path, ("arial.ttf",), monkeypatch)
    synthesis.synthesize(tmp_path, 578, True)
    cases = report.read(tmp_path / "cases.json")["cases"]
    assert [case["id"] for case in cases] == [
        case_id for case_id in _horizontal_ids() if case_id.startswith("en-")
    ]
    output = capsys.readouterr().out
    assert output.count("Skipping ja: font unavailable") == 1
    assert output.count("Skipping zh-Hant: font unavailable") == 1
    assert "Skipping en" not in output


def test_the_run_records_the_route_and_the_report_counts_it(tmp_path):
    image = runner.encode(Image.new("RGB", (8, 8)))

    class Page:
        def __init__(self, reader, reason):
            self.route = SimpleNamespace(reader=reader, reason=reason, recognizer_device="cpu")

        def extract_png(self, _png):
            return SimpleNamespace(device="cpu", regions=[], page_route=self.route)

    vertical_read = runner.recognize(Page("vertical", "vertical_dominant"), image, {}, "cpu")
    regular = runner.recognize(Page("regular", "no_kana"), image, {}, "cpu")
    assert vertical_read["route"] == {"reader": "vertical", "reason": "vertical_dominant"}
    assert regular["route"] == {"reader": "regular", "reason": "no_kana"}

    class Bare:
        def extract_png(self, _png):
            return SimpleNamespace(device="cpu", regions=[])

    assert runner.recognize(Bare(), image, {}, "cpu")["route"] is None
    runs = tmp_path / "runs"
    runs.mkdir()
    specs = (
        ("ja-page", "vertical", vertical_read["route"], "あい"),
        ("zh-page", "vertical", regular["route"], "在藍"),
        ("en-page", None, None, "pier"),
    )
    cases = []
    for case_id, writing, route, text in specs:
        box = [0, 0, 10, 40]
        truth = dict(
            lines=[
                dict(text=text, box=box, message=0, role="body", panel="main", side=None),
            ],
            pairs=[],
            sha256="d",
        )
        (tmp_path / f"{case_id}.json").write_text(json.dumps(truth), encoding="utf8")
        record = dict(
            id=case_id,
            candidate="baseline",
            images=[
                dict(
                    regions=[_region(text, box)],
                    sha256="d",
                    device="cpu",
                    seconds=1,
                    size=[10, 40],
                    route=route,
                )
            ],
        )
        (runs / f"{case_id}.baseline.json").write_text(json.dumps(record), encoding="utf8")
        case = dict(
            id=case_id,
            kind="lines",
            images=[f"{case_id}.png"],
            truth=f"{case_id}.json",
            template="vertical" if writing else "document",
            language="ja",
            theme="light",
            scale=1,
        )
        if writing:
            case["writing"] = writing
        cases.append(case)
    built = report.build_report(
        SimpleNamespace(manifest=tmp_path / "cases.json", runs=runs, baseline="baseline"), cases
    )
    assert built["vertical_reader"] == dict(cases=2, read={"baseline": 1})
    assert built["summary"]["baseline"]["writing=vertical"]["0.5"]["matched"] == 2
    section = report.markdown(built).split("## Vertical reader", 1)[1]
    assert "Vertical cases: 2" in section and "| baseline | 1 |" in section


def test_vertical_reader_without_a_directory_is_an_argument_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval",
            "run",
            "--device",
            "cpu",
            "--model-dir",
            str(tmp_path),
            "--candidate",
            "vertical-reader",
            "--out",
            str(tmp_path / "out"),
            "--manifest",
            str(tmp_path / "missing.json"),
        ],
    )
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 2
    assert runner.VERTICAL_READER_DIR_ERROR in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
    args = SimpleNamespace(
        out=tmp_path / "runs",
        candidate=["baseline", "vertical-reader"],
        device="cpu",
        vertical_model_dir=None,
    )
    with pytest.raises(ValueError, match=runner.VERTICAL_READER_DIR_ERROR):
        runner.run(args, [])
    assert not args.out.exists()


def test_a_model_directory_with_the_reader_cannot_be_the_comparison(tmp_path):
    (tmp_path / "vertical").mkdir()
    args = SimpleNamespace(
        out=tmp_path / "runs",
        candidate=["baseline", "vertical-reader"],
        device="cpu",
        model_dir=tmp_path,
        vertical_model_dir=tmp_path / "vertical",
    )
    with pytest.raises(ValueError, match="every candidate would use it"):
        runner.run(args, [])
    assert not args.out.exists()


def test_an_unrelated_candidate_accepts_a_missing_reader_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval",
            "run",
            "--device",
            "cpu",
            "--model-dir",
            str(tmp_path),
            "--candidate",
            "baseline",
            "--vertical-model-dir",
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
            "--manifest",
            str(tmp_path / "missing.json"),
        ],
    )
    with pytest.raises(FileNotFoundError):
        cli.main()


def test_page_device_follows_the_result_and_the_recognizer():
    route = SimpleNamespace(reader="vertical", recognizer_device="cpu")
    runner.prove_page_device(SimpleNamespace(device="cpu", page_route=route), "cpu")
    runner.prove_page_device(SimpleNamespace(device="cpu"), "cpu")
    regular = SimpleNamespace(reader="regular", recognizer_device=None)
    runner.prove_page_device(SimpleNamespace(device="cpu", page_route=regular), "cpu")
    with pytest.raises(RuntimeError, match="Unexpected execution device"):
        runner.prove_page_device(SimpleNamespace(device="cpu"), "directml")
    mismatched = SimpleNamespace(reader="vertical", recognizer_device="directml")
    with pytest.raises(RuntimeError, match="Unexpected execution device"):
        runner.prove_page_device(SimpleNamespace(device="cpu", page_route=mismatched), "cpu")
