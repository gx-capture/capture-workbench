"""Document pages of the common evaluation. No OCR models, model server or system fonts."""

import json
import random
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import ocr_document_content as content
    import ocr_document_pages as pages
    import ocr_document_pipeline as pipeline
    import ocr_document_score as score
    import ocr_document_vlm as document
    import ocr_screenshot_eval as cli
    import ocr_screenshot_runner as runner
    from ocr_document_tables import table_cells, table_counts
finally:
    sys.path.pop(0)

OTSL = (
    "<fcel>類<fcel>甲<lcel><nl><ucel><fcel>數量<fcel>金額<nl>"
    "<fcel>土木<fcel>12<fcel>3,400<nl><fcel>合計<lcel><fcel>3,400<nl>"
)
CELLS = [
    dict(row=0, column=0, rows=2, columns=1, text="類"),
    dict(row=0, column=1, rows=1, columns=2, text="甲"),
    dict(row=1, column=1, rows=1, columns=1, text="數量"),
    dict(row=1, column=2, rows=1, columns=1, text="金額"),
    dict(row=2, column=0, rows=1, columns=1, text="土木"),
    dict(row=2, column=1, rows=1, columns=1, text="12"),
    dict(row=2, column=2, rows=1, columns=1, text="3,400"),
    dict(row=3, column=0, rows=1, columns=2, text="合計"),
    dict(row=3, column=2, rows=1, columns=1, text="3,400"),
]


class Face:
    """A font of square characters. ``lacks`` get the missing-glyph box, ``blank`` nothing."""

    lacks, blank = "", ""

    def __init__(self, path, size):
        self.name, self.size = Path(path).name, size

    def getlength(self, text):
        return len(text) * self.size

    def getmask(self, char):
        kind = f"{self.name}:{char}"
        if char in self.lacks and self.name == "first.ttc" or char == "\U0010fffe":
            kind = "missing"
        empty = char in self.blank and self.name == "first.ttc"
        return SimpleNamespace(
            getbbox=lambda: None if empty else (0, 0, 9, 9),
            size=(9, 9),
            __bytes__=None,
            __iter__=None,
            data=kind,
        )


@pytest.fixture
def fonts(tmp_path, monkeypatch):
    folder = tmp_path / "Fonts"
    folder.mkdir()
    for name in ("first.ttc", "second.ttc"):
        (folder / name).write_bytes(b"fixture")

    def textbbox(self, pos, text, font, anchor):
        x, y = pos
        return x, y - font.size, x + font.getlength(text), y

    monkeypatch.setattr(pages.ImageFont, "truetype", Face)
    monkeypatch.setattr(pages, "bytes", lambda mask: mask.data, raising=False)
    monkeypatch.setattr(pages.ImageDraw.ImageDraw, "text", lambda *_, **__: None)
    monkeypatch.setattr(pages.ImageDraw.ImageDraw, "textbbox", textbbox)
    return folder


def test_a_character_is_drawn_by_a_font_that_has_it(fonts, monkeypatch):
    monkeypatch.setattr(Face, "lacks", "峯")
    monkeypatch.setattr(Face, "blank", "羣")
    both = pages.Fonts(fonts, ("first.ttc", "absent.ttc", "second.ttc"))
    runs = [(face.name, text) for face, text in both.runs("山峯羣山", 50)]
    assert runs == [("first.ttc", "山"), ("second.ttc", "峯羣"), ("first.ttc", "山")]
    # A missing-glyph box is no case.
    with pytest.raises(ValueError, match="U\\+5CEF"):
        pages.Fonts(fonts, ("first.ttc",)).runs("山峯", 50)


def test_rare_means_outside_the_first_level_of_the_standard():
    assert content.rare("王堃喆，ABC、𠊎", "zh-Hant") == ["堃", "喆", "𠊎"]
    assert content.rare("髙橋は俤", "ja") == ["髙", "俤"]
    assert {len(level) for level in content.FIRST_LEVEL.values()} == {5401, 2965}


def test_sampled_rows_hold_distinct_drawable_characters():
    # The fonts change from page to page, and with them the characters a page can show.
    drawable = [lambda char: ord(char) % 2, lambda char: ord(char) % 2 == 0]
    sampled = list(content.sampled_pages("zh-Hant", "extension-a", 1, drawable))
    odd, even = (content.rare("".join(rows), "zh-Hant") for rows in sampled)
    assert [len(rows) for rows in sampled] == [content.SAMPLED_ROWS] * 2
    assert len(set(odd + even)) == 2 * content.SAMPLED_ROWS * 3
    assert all(ord(char) % 2 for char in odd) and not any(ord(char) % 2 for char in even)
    with pytest.raises(ValueError, match="too few"):
        list(content.sampled_pages("zh-Hant", "extension-a", 1, [lambda char: None]))


def test_sampled_characters_are_checked_with_the_fonts_of_their_page(fonts, monkeypatch):
    lacking = "".join(content.RANGES["extension-a"][::2])
    monkeypatch.setattr(Face, "lacks", lacking)
    monkeypatch.setattr(pages, "_FONTS", {"zh-Hant": ("second.ttc", "first.ttc")})
    monkeypatch.setattr(pages, "_FALLBACK", ())
    monkeypatch.setattr(pages, "TABLE_TEMPLATES", ())
    monkeypatch.setattr(content, "WRITTEN", {})
    monkeypatch.setattr(content, "SAMPLED", (("zh-Hant", "extension-a", 2),))
    # Drawing refuses a character that the page's fonts lack.
    drawn = [
        {char for block in page.blocks for line in block["lines"] for char in line["text"]}
        for *_, page in pages.drawn_pages(fonts, 1, False)
    ]
    assert [bool(chars & set(lacking)) for chars in drawn] == [True, False]


def test_quick_set_covers_every_template_with_consistent_truth(fonts, tmp_path, monkeypatch):
    names = ("first.ttc", "second.ttc")
    monkeypatch.setattr(pages, "_FONTS", dict.fromkeys(("zh-Hant", "ja"), names))
    monkeypatch.setattr(pages, "_FALLBACK", ())
    monkeypatch.setenv("WINDIR", str(tmp_path))
    monkeypatch.setattr(pages, "_HALF_PAGE", (2480, 1748))
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["eval", "synthesize-documents", "--quick", "--out", str(out)])
    cli.main()
    cases = json.loads((out / "cases.json").read_text("utf8"))["cases"]
    cli.validate_cases(cases)
    assert {case["template"] for case in cases} == set(pages.TEMPLATES)
    for case in cases:
        truth = json.loads((out / case["truth"]).read_text("utf8"))
        width, height = truth["size"]
        for block in truth["blocks"]:
            left, top, right, bottom = block["box"]
            assert 0 <= left < right <= width and 0 <= top < bottom <= height
            if block["kind"] == "table":
                # Every grid position belongs to exactly one cell.
                taken = Counter(
                    (cell["row"] + r, cell["column"] + c)
                    for cell in block["cells"]
                    for r in range(cell["rows"])
                    for c in range(cell["columns"])
                )
                rows, columns = (max(axis) + 1 for axis in zip(*taken, strict=True))
                assert set(taken.values()) == {1} and len(taken) == rows * columns
        text = "\n".join(
            block.get("text") or "\n".join(cell["text"] for cell in block["cells"])
            for block in truth["blocks"]
        )
        assert case["text"] == [text]


@pytest.mark.parametrize("condition", pages.CONDITIONS)
def test_truth_boxes_follow_the_skew_of_the_scan(condition):
    drawn = Image.new("RGB", (900, 600), "white")
    box = (600, 60, 840, 120)
    ImageDraw.Draw(drawn).rectangle((600, 60, 839, 119), fill="black")
    image, place = pages.deliver(drawn, condition, random.Random(3))
    dpi, _ = pages.CONDITIONS[condition]
    assert image.size == (900 * dpi // 300, 600 * dpi // 300)
    ink = image.convert("L").point(lambda v: 255 * (v < 110)).getbbox()
    assert all(abs(a - b) <= 2 for a, b in zip(ink, place(box), strict=True))
    again, _ = pages.deliver(drawn, condition, random.Random(3))
    assert again.tobytes() == image.tobytes()


def test_table_answers_become_cells_with_spans():
    assert table_cells(OTSL) == CELLS
    tabbed = "表題\n品名\t數量\n水泥\t12\n附註"
    assert [(c["row"], c["column"], c["text"]) for c in table_cells(tabbed)] == [
        (0, 0, "品名"),
        (0, 1, "數量"),
        (1, 0, "水泥"),
        (1, 1, "12"),
    ]
    assert table_cells("沒有表格") is None


def test_table_counts_separate_place_and_text():
    right = table_counts(CELLS, table_cells(OTSL))
    assert right["right_structures"] == right["structured_tables"] == 1
    assert right["right_cells"] == right["cells"] == 9
    assert right["placed_merged_cells"] == right["merged_cells"] == 3
    # A lost merge moves nothing else, and a wrong number keeps its place.
    wrong = table_counts(
        CELLS, table_cells(OTSL.replace("甲<lcel>", "甲<ecel>").replace("12", "72"))
    )
    assert (wrong["right_row_counts"], wrong["right_column_counts"]) == (1, 1)
    assert wrong["right_structures"] == 0 and wrong["placed_merged_cells"] == 2
    assert (wrong["placed_cells"], wrong["right_cells"]) == (8, 7)
    assert "structured_tables" not in table_counts(CELLS, None)


def test_blocks_are_read_one_by_one_and_an_endless_answer_has_no_text(monkeypatch):
    sent = []
    answers = iter([("第一段", "stop"), (OTSL, "stop"), ("重複" * 9, "length")])

    def request(url, image, prompt, max_tokens):
        sent.append((prompt, image.size, max_tokens))
        text, reason = next(answers)
        return text, dict(finish_reason=reason, seconds=1)

    monkeypatch.setattr(document.vlm, "request", request)
    blocks = [
        dict(kind="text", box=[4, 20, 90, 40]),
        dict(kind="table", box=[10, 50, 90, 80]),
        dict(kind="text", box=[10, 85, 95, 99]),
    ]
    result = document.read("url", Image.new("RGB", (100, 100)), blocks)
    assert sent == [
        ("OCR:", (98, 36), 4096),
        ("Table Recognition:", (96, 46), 4096),
        ("OCR:", (98, 23), 4096),
    ]
    assert [r["text"] for r in result["regions"]] == ["第一段"] + [c["text"] for c in CELLS]
    assert [a["truncated"] for a in result["answers"]] == [False, False, True]


def _record(tmp_path, case, name, **image):
    image = dict(dict(seconds=1, size=[10, 10], sha256="same"), **image)
    record = dict(id=case["id"], candidate=name, images=[image])
    (tmp_path / f"{case['id']}.{name}.json").write_text(json.dumps(record), "utf8")


def _region(text, y=0):
    return dict(text=text, polygon=[(0, y), (9, y), (9, y + 5), (0, y + 5)])


def test_score_reports_rare_characters_lines_and_tables_without_the_text(tmp_path, monkeypatch):
    prose = "原告王堃喆均到庭陳述。"
    truth = dict(
        sha256="same", blocks=[dict(kind="text", text=prose), dict(kind="table", cells=CELLS)]
    )
    (tmp_path / "truth.json").write_text(json.dumps(truth), "utf8")
    case = dict(
        id="a",
        kind="page",
        language="zh-Hant",
        template="table-merged",
        condition="scan-150",
        images=["page.png"],
        truth="truth.json",
        text=["\n".join([prose, *(cell["text"] for cell in CELLS)])],
    )
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[case])), "utf8")
    (tmp_path / "dictionary.txt").write_text("堃\n王\n", "utf8")
    regions = [
        _region("原告王堃吉均到庭陳述。"),
        _region("3,400", 9),
        _region("毫無關係的句子", 18),
    ]
    _record(tmp_path, case, "baseline", device="cpu", regions=regions)
    answers = [
        dict(answer=prose, truncated=False),
        dict(answer=OTSL, truncated=False),
        dict(answer="x", truncated=True),
    ]
    lines = [_region(text) for text in (prose, *(cell["text"] for cell in CELLS))]
    _record(tmp_path, case, "vlm-blocks", device="vlm-server", regions=lines, answers=answers)
    argv = ["eval", "score", "--manifest", str(tmp_path / "cases.json"), "--runs", str(tmp_path)]
    argv += ["--out", str(tmp_path / "r.json"), "--markdown", str(tmp_path / "r.md")]
    monkeypatch.setattr(sys, "argv", [*argv, "--dictionary", str(tmp_path / "dictionary.txt")])
    cli.main()

    summary = json.loads((tmp_path / "r.json").read_text("utf8"))["summary"]
    base, model = (summary[name]["condition=scan-150"] for name in ("baseline", "vlm-blocks"))
    assert (base["rare"]["found"], base["rare"]["known"], model["rare"]["found"]) == (0.5, 0.5, 1)
    assert (base["lines"]["left_out"], model["lines"]["left_out"]) == (0, 0)
    assert base["lines"]["added"] == pytest.approx(1 / 3) and model["lines"]["added"] == 0
    assert (base["table"]["structured"], model["table"]["structure_right"]) == (0, 1)
    assert (base["table"]["cell_texts_right"], model["table"]["cells_right"]) == (0.5, 1)
    assert "answers" not in base and model["answers"]["endless"] == pytest.approx(1 / 3)
    assert model["answers"]["failed"] == 1
    report = (tmp_path / "r.md").read_text("utf8")
    assert "### table" in report and "| vlm-blocks | template=table-merged |" in report
    for private in ("堃", "陳述", "土木", "page.png"):
        assert private not in report + (tmp_path / "r.json").read_text("utf8")


def test_a_page_with_two_tables_is_refused():
    table = dict(kind="table", cells=CELLS)
    case = dict(text=["x"], language="zh-Hant")
    image = dict(sha256="same", regions=[], answers=[dict(answer=OTSL, truncated=False)])
    counts = score.document_counts(case, dict(sha256="same", blocks=[table]), image)
    assert counts["table"]["tables"] == 1
    with pytest.raises(ValueError, match="more than one table"):
        score.document_counts(case, dict(sha256="same", blocks=[table, table]), image)


def test_lines_left_out_are_counted_from_the_page():
    counts = score.line_presence("第一行的文字\n另有附件三張\n短", "第一行的文宇")
    assert counts == dict(lines=2, lines_left_out=1, read_lines=1, lines_added=0)


def test_only_the_block_candidate_gets_the_true_blocks(tmp_path, monkeypatch):
    Image.new("RGB", (20, 20), "white").save(tmp_path / "page.png")
    (tmp_path / "truth.json").write_text(json.dumps(dict(blocks=["drawn"])), "utf8")
    case = dict(id="a", kind="page", images=["page.png"], truth="truth.json", text=["x"])
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[case])), "utf8")
    given = []

    def read(url, image, blocks):
        given.append(blocks)
        return dict(regions=[], answers=[])

    monkeypatch.setattr(runner.document, "read", read)
    monkeypatch.setattr(runner, "engine", lambda *_: pytest.fail("OCR must not run"))
    argv = ["eval", "run", "--device", "cpu", "--model-dir", str(tmp_path), "--out", str(tmp_path)]
    argv += ["--manifest", str(tmp_path / "cases.json")]
    monkeypatch.setattr(
        sys, "argv", [*argv, "--candidate", "vlm-page", "--candidate", "vlm-blocks"]
    )
    cli.main()
    assert given == [None, None, ["drawn"], ["drawn"]]  # the first page also warms up
    saved = json.loads((tmp_path / "a.vlm-page.json").read_text("utf8"))["images"][0]
    assert saved["device"] == "vlm-server"


class PublishedPipeline:
    """Asks for the text blocks first, as PaddleOCR groups them, then for the table."""

    def __init__(self, layout_dir, recognizer):
        self.recognizer = recognizer

    def predict(self, page, use_queues):
        assert not use_queues
        asked = [dict(image=page, query=query) for query in ("OCR:", "Table Recognition:")]
        (text, _) = (item["result"] for item in self.recognizer.predict(asked, max_pixels=1))
        block = SimpleNamespace
        return [
            dict(
                parsing_res_list=[
                    block(label="table", content="<table>", bbox=[1, 2, 30, 40]),
                    block(label="text", content=text, bbox=[1, 50, 30, 60]),
                    block(label="image", content="", bbox=[1, 70, 30, 80]),
                ]
            )
        ]


@pytest.mark.parametrize("cut", ["OCR:", "Table Recognition:"])
def test_a_cut_answer_drops_its_block_and_fails_the_page_in_every_way(monkeypatch, cut):
    answers = {"OCR:": "第一段", "Table Recognition:": OTSL}

    def request(url, image, prompt, max_tokens):
        return answers[prompt], dict(finish_reason="length" if prompt == cut else "stop")

    monkeypatch.setattr(document.vlm, "request", request)
    monkeypatch.setattr(pipeline, "published_pipeline", PublishedPipeline)
    image = Image.new("RGB", (40, 90))
    blocks = [dict(kind="table", box=[1, 2, 30, 40]), dict(kind="text", box=[1, 50, 30, 60])]
    kept = ["第一段"] if cut != "OCR:" else [cell["text"] for cell in CELLS]
    expected = [
        (document.read("url", image, blocks), kept),
        (pipeline.PipelineReader("layout", "url").read(image), kept),
    ]
    if cut == "OCR:":
        # The whole page is one block, so nothing is left of it.
        expected.append((document.read("url", image, None), []))
    truth = dict(sha256="same", blocks=[dict(kind="table", cells=CELLS)])
    case = dict(text=["第一段"], language="zh-Hant")
    for result, texts in expected:
        assert [region["text"] for region in result["regions"]] == texts
        counts = score.document_counts(case, truth, dict(result, sha256="same"))
        assert (counts["answers"]["endless_answers"], counts["answers"]["failed_pages"]) == (1, 1)
        assert counts["table"].get("right_cells", 0) == (9 if len(texts) == 9 else 0)


def test_published_pipeline_keeps_block_order_and_raw_table_answers(tmp_path, monkeypatch):
    answers = {"OCR:": ("第一行\n第二行", "stop"), "Table Recognition:": (OTSL, "stop")}
    sent = []

    def request(url, image, prompt, max_tokens):
        sent.append((url, prompt, image.getpixel((0, 0))))
        text, reason = answers[prompt]
        return text, dict(finish_reason=reason)

    monkeypatch.setattr(pipeline.vlm, "request", request)
    monkeypatch.setattr(pipeline, "published_pipeline", PublishedPipeline)
    Image.new("RGB", (40, 90), (250, 120, 10)).save(tmp_path / "page.png")
    case = dict(id="a", kind="page", images=["page.png"], text=["x"])
    (tmp_path / "cases.json").write_text(json.dumps(dict(cases=[case])), "utf8")
    argv = ["eval", "run", "--device", "cpu", "--model-dir", str(tmp_path), "--out", str(tmp_path)]
    argv += ["--manifest", str(tmp_path / "cases.json"), "--candidate", "vlm-pipeline"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(ValueError, match="--layout-model-dir"):
        cli.main()
    monkeypatch.setattr(sys, "argv", [*argv, "--layout-model-dir", str(tmp_path)])
    cli.main()

    # The pipeline's blue-green-red array reaches the model in the page's own colours.
    assert sent[:2] == [(cli.DEFAULT_URL, prompt, (250, 120, 10)) for prompt in answers]
    saved = json.loads((tmp_path / "a.vlm-pipeline.json").read_text("utf8"))["images"][0]
    cells = [cell["text"] for cell in CELLS]
    assert [region["text"] for region in saved["regions"]] == [*cells, "第一行", "第二行"]
    assert saved["regions"][0]["polygon"] == [[1, 2], [30, 2], [30, 40], [1, 40]]
    assert saved["blocks"] == ["table", "text", "image"] and saved["device"] == "vlm-server"
    assert [(a["kind"], a["truncated"]) for a in saved["answers"]] == [
        ("text", False),
        ("table", False),
    ]
