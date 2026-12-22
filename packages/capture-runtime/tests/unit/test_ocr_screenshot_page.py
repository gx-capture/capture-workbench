"""Hermetic unit tests for whole-page OCR evaluation (`kind="page"`)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_screenshot_eval as cli
    import ocr_screenshot_metrics as metrics
finally:
    sys.path.pop(0)


def _box(x, y):
    return ((x, y), (x + 20, y), (x + 20, y + 10), (x, y + 10))


def _image_record(regions, *, sha="sha0", seconds=1.0, device="cpu"):
    return dict(
        seconds=seconds,
        size=[200, 200],
        device=device,
        sha256=sha,
        regions=[dict(text=text, polygon=_box(x, y)) for text, x, y in regions],
    )


def test_perfect_page_ignores_spaces_and_newlines():
    counts = metrics.page_counts(
        ["Hello\nworld  !"],
        [_image_record([("Hello", 0, 0), ("world!", 0, 20)])],
    )
    scored = metrics.metrics(counts)
    assert scored == dict(
        page_errors=0,
        page_length=11,
        multiset_errors=0,
        page_cer=0.0,
        multiset_cer=0.0,
    )
    for absent in ("matched", "extra", "missed", "f1", "line_cer", "coverage", "inversion_rate"):
        assert absent not in scored


def test_wrong_missing_and_extra_characters():
    # Expected "abcde" (len 5), actual "axcey": b->x (wrong), d (missing), y (extra).
    counts = metrics.page_counts(["abcde"], [_image_record([("axcey", 0, 0)])])
    scored = metrics.metrics(counts)
    assert scored["page_length"] == 5
    assert scored["page_errors"] == 3
    assert scored["page_cer"] == pytest.approx(3 / 5)
    assert scored["multiset_errors"] == 4
    assert scored["multiset_cer"] == pytest.approx(4 / 5)


def test_reordered_characters_have_zero_multiset_cer():
    counts = metrics.page_counts(["abcd"], [_image_record([("cdab", 0, 0)])])
    scored = metrics.metrics(counts)
    assert scored["page_length"] == 4
    assert scored["page_errors"] > 0
    assert scored["page_cer"] > 0
    assert scored["multiset_errors"] == 0
    assert scored["multiset_cer"] == 0.0


def test_two_images_pooled_in_one_case():
    counts = metrics.page_counts(
        ["ab", "cdef"],
        [
            _image_record([("ax", 0, 0)], sha="s1"),
            _image_record([("cdef", 0, 0)], sha="s2"),
        ],
    )
    scored = metrics.metrics(counts)
    assert scored["page_length"] == 6
    assert scored["page_errors"] == 1
    assert scored["page_cer"] == pytest.approx(1 / 6)
    assert scored["multiset_errors"] == 2
    assert scored["multiset_cer"] == pytest.approx(2 / 6)


@pytest.mark.parametrize(
    "case",
    [
        dict(id="mismatch", kind="page", images=["a.png", "b.png"], text=["only one"]),
        dict(id="missing_text", kind="page", images=["a.png"]),
        dict(id="empty_text", kind="page", images=["a.png"], text=[""]),
        dict(id="blank_text", kind="page", images=["a.png"], text=["  \n\t "]),
    ],
)
def test_page_manifest_validation_errors(tmp_path, monkeypatch, case):
    manifest = tmp_path / "cases.json"
    manifest.write_text(json.dumps(dict(cases=[case])), encoding="utf8")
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
            str(tmp_path / "out.json"),
        ],
    )
    with pytest.raises(ValueError):
        cli.main()


def test_grouping_comparison_replay_and_privacy(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "cases.json"
    cases = [
        dict(
            id="hw1",
            kind="page",
            images=["private-hw1.png"],
            text=["secret-handwritten-alpha"],
            language="zh-Hant",
            writing="handwritten",
        ),
        dict(
            id="hw2",
            kind="page",
            images=["private-hw2.png"],
            text=["secret-handwritten-beta"],
            language="zh-Hant",
            writing="handwritten",
        ),
        dict(
            id="hw3",
            kind="page",
            images=["private-hw3.png"],
            text=["secret-handwritten-gamma"],
            language="zh-Hant",
            writing="handwritten",
        ),
    ]
    manifest.write_text(json.dumps(dict(cases=cases)), encoding="utf8")

    # Baseline vs candidate:
    # hw1: baseline has 2 errors ("secret-handwritten-alpxx"), candidate is perfect (win)
    # hw2: both perfect (tie)
    # hw3: baseline is perfect, candidate has 1 error ("secret-handwritten-gammy") (loss)
    # For hw1, baseline has two regions in reversed vertical order so order-rows fixes it.
    runs = {
        ("hw1", "baseline"): [
            _image_record([("handwritten-alpxx", 0, 40), ("secret-", 0, 0)], sha="h1")
        ],
        ("hw1", "invert-dark"): [_image_record([("secret-handwritten-alpha", 0, 0)], sha="h1")],
        ("hw2", "baseline"): [_image_record([("secret-handwritten-beta", 0, 0)], sha="h2")],
        ("hw2", "invert-dark"): [_image_record([("secret-handwritten-beta", 0, 0)], sha="h2")],
        ("hw3", "baseline"): [_image_record([("secret-handwritten-gamma", 0, 0)], sha="h3")],
        ("hw3", "invert-dark"): [_image_record([("secret-handwritten-gammy", 0, 0)], sha="h3")],
    }
    for (cid, name), images in runs.items():
        (tmp_path / f"{cid}.{name}.json").write_text(
            json.dumps(dict(id=cid, candidate=name, images=images)),
            encoding="utf8",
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

    json_text = out.read_text(encoding="utf8")
    md_text = md.read_text(encoding="utf8")
    combined = json_text + md_text + capsys.readouterr().out
    for forbidden in (
        "secret-handwritten-alpha",
        "secret-handwritten-beta",
        "secret-handwritten-gamma",
        "handwritten-alpxx",
        "secret-handwritten-gammy",
        "private-hw1.png",
        "private-hw2.png",
        "private-hw3.png",
        str(tmp_path),
    ):
        assert forbidden not in combined

    data = json.loads(json_text)
    assert "writing=handwritten" in data["summary"]["baseline"]
    assert "page" in data["summary"]["baseline"]["writing=handwritten"]
    paired = data["paired"]["invert-dark"]["writing=handwritten"]
    assert (paired["wins"], paired["ties"], paired["losses"]) == (1, 1, 1)

    # Replayed reading orders keep working for page cases, and order-rows improves hw1.
    assert "order-rows" in data["cases"]["hw1"]
    assert "order-columns" in data["cases"]["hw1"]
    assert "order-parallel" in data["cases"]["hw1"]
    assert (
        data["cases"]["hw1"]["order-rows"]["page"]["page_cer"]
        < data["cases"]["hw1"]["baseline"]["page"]["page_cer"]
    )
    assert data["cases"]["hw1"]["order-rows"]["page"]["multiset_cer"] == pytest.approx(
        data["cases"]["hw1"]["baseline"]["page"]["multiset_cer"]
    )

    # Markdown shows dashes for absent detection/order/span fields.
    page_rows = [line for line in md_text.splitlines() if "| page |" in line]
    assert page_rows
    for row in page_rows:
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        # F1 is index 3, Coverage..Concordance are indices 6..11 -> all "—"
        assert cells[3] == "—"
        assert cells[6:12] == ["—"] * 6
        assert cells[4] != "—"
        assert cells[5] != "—"
