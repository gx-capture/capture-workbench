"""Turned pages: the rule, the picture that is recognized, and positions on the page as given.

No OCR models. The adapter runs against pipeline and classifier doubles.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.ocr.domain import TextPosition
from capture_runtime.ocr.domain.page.reading_order import ArticlePlan, ReadingPlan
from capture_runtime.ocr.infrastructure import (
    ocr_pipeline_session,
    ocr_unwritten_lines,
    ocr_upright_page,
)
from capture_runtime.ocr.infrastructure.ocr_composite_regions import (
    CompositeChild,
    CompositeSplit,
)
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.ocr.infrastructure.ocr_page_orientation import (
    TURNS,
    LineEvidence,
    classified_turn,
    confirmed_turn,
    reading_direction,
    strip_cases,
    turn_from_lines,
)
from capture_runtime.ocr.infrastructure.ocr_page_result import (
    OcrLayoutEvidence,
    OcrRegion,
    OcrTextResult,
)
from capture_runtime.ocr.infrastructure.ocr_page_turning import (
    result_as_given,
    turn_box,
    turn_points,
)
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    OcrComputePlan,
    OcrGpuCapabilitySnapshot,
)
from capture_runtime.ocr.infrastructure.ocr_profile import (
    CANONICAL_PROFILE_PATH,
    canonical_json_bytes,
    load_profile_spec,
)
from capture_runtime.ocr.infrastructure.ocr_upright_page import (
    PageOrientation,
    UprightPage,
    line_evidence,
    upright_characters,
)
from capture_runtime.worker_probe import EngineRuntimeUnavailableError

# An uneven page, so that exchanged sides or a wrong origin show.
SIZE = (300, 200)


# The rule


@pytest.mark.parametrize(
    ("read_as", "turn"),
    [
        (dict(h0=0.99, h180=0.4, v270=0.4, v90=0.9), 0),
        (dict(h0=0.4, h180=0.99, v270=0.9, v90=0.4), 180),
        (dict(h90=0.99, h270=0.4, v0=0.4, v180=0.9), 90),
        (dict(h90=0.4, h270=0.99, v0=0.9, v180=0.4), 270),
        # Upright vertical writing reads as well as a page turned by 90 degrees.
        (dict(h90=0.99, h270=0.4, v0=0.6, v180=0.4), 0),
        (dict(h90=0.99, h270=0.4, v0=0.59, v180=0.4), 90),
        (dict(h0=0.4, h180=0.99, v270=0.4, v90=0.8), 90),
        # Lines that read nearly as well upside down say nothing.
        (dict(h0=0.5, h180=0.69, v270=0.3, v90=0.3), 0),
        (dict(h0=0.5, h180=0.71, v270=0.3, v90=0.3), 180),
    ],
)
def test_the_lines_tell_the_turn_or_nothing(read_as: dict[str, float], turn: int) -> None:
    tall, wide = (8, 2) if "h90" in read_as else (2, 8)
    evidence = LineEvidence(tall, wide, (read_as,))
    assert turn_from_lines(evidence) == turn
    for proposed in TURNS:
        # Neither the classifier nor the lines turn a page alone.
        assert confirmed_turn(proposed, evidence) == (turn if proposed == turn else 0)


@pytest.mark.parametrize(("tall", "wide", "turn"), [(8, 2, 90), (7, 2, 0), (2, 8, 0), (4, 4, 0)])
def test_nearly_all_long_lines_have_to_lie_the_same_way(tall: int, wide: int, turn: int) -> None:
    # The longest lines may belong to a part that lies on its side on an upright page.
    lines = (dict(h90=0.99, h270=0.4, v0=0.4, v180=0.4),)
    assert turn_from_lines(LineEvidence(tall, wide, lines)) == turn


def test_short_boxes_alone_turn_no_page() -> None:
    # As read from a page with one or two characters in each box.
    lines = (dict(h0=0.2, h180=0.9, v270=0.1, v90=0.1),) * 8
    assert turn_from_lines(LineEvidence(0, 0, lines)) == 0
    assert turn_from_lines(LineEvidence(0, 1, lines)) == 180


def test_only_lines_of_the_pages_own_shape_are_heard() -> None:
    turned = dict(h90=0.9, h270=0.4, v0=0.1, v180=0.1)
    other = dict(h0=0.99, h180=0.1, v90=0.1, v270=0.1)
    assert turn_from_lines(LineEvidence(8, 1, (other, turned, turned))) == 90
    assert turn_from_lines(LineEvidence(8, 1, (other,))) == 0
    assert turn_from_lines(LineEvidence(0, 0)) == 0


def test_the_classifier_proposes_its_best_label() -> None:
    assert classified_turn({"0": 0.2, "90": 0.1, "180": 0.3, "270": 0.4}) == 270


@pytest.mark.parametrize(
    ("start", "size", "direction"),
    [(0, (90, 9), 0), (2, (90, 9), 180), (0, (9, 60), 90), (1, (9, 60), 90), (3, (9, 60), 270)],
)
def test_the_strip_of_a_line_runs_as_its_corners_say(
    start: int, size: tuple[int, int], direction: int
) -> None:
    width, height = size
    corners = [[0, 0], [width, 0], [width, height], [0, height]]
    # The box of a skewed page may start at any corner, always clockwise.
    assert reading_direction(corners[start:] + corners[:start])[0] == direction


def test_vertical_writing_is_set_side_by_side() -> None:
    marks = [np.full((10, 10), value) for value in (1, 2, 3)]
    for mark in marks:
        mark[0, 0] = 9
    # The pipeline lays a tall crop on its left side before it reads it.
    assert (upright_characters(np.rot90(np.vstack(marks))) == np.hstack(marks)).all()


def test_a_profile_with_another_rule_is_refused(tmp_path: Path) -> None:
    profile = json.loads(CANONICAL_PROFILE_PATH.read_text(encoding="utf-8"))
    profile["pageOrientation"]["confirmation"]["alikeLines"] = 2
    path = tmp_path / "pipeline.json"
    path.write_bytes(canonical_json_bytes(profile))
    with pytest.raises(EngineRuntimeUnavailableError, match="page orientation"):
        load_profile_spec(path)


# Finding and reading the lines

WIDE = [[0, 0], [90, 0], [90, 9], [0, 9]]
TALL = [[0, 0], [9, 0], [9, 60], [0, 60]]


class _Owner:
    """The part of a PaddleX OCR pipeline that finds, cuts out and reads lines."""

    def __init__(self, polygons: list[Any], score: Callable[[Any], float] = lambda _: 0.5) -> None:
        self.found = [dict(dt_polys=polygons)]
        self.score = score
        self.detected: list[Any] = []
        self.read: list[Any] = []

    def get_text_det_params(self) -> dict[str, float]:
        return dict(thresh=0.3)

    def text_det_model(self, images: list[Any], **options: Any) -> Any:
        self.detected.append((images, options))
        return self.found

    def _crop_by_polys(self, _image: Any, polygons: list[Any]) -> list[Any]:
        # The mark is at the start of the line.
        crops = [np.zeros((9, 60, 3), np.uint8) for _ in polygons]
        for crop in crops:
            crop[0, 0] = 255
        return crops

    def text_rec_model(self, strips: list[Any]) -> list[dict[str, Any]]:
        self.read += strips
        return [dict(rec_score=self.score(strip), rec_text="ab") for strip in strips]


@pytest.fixture
def owned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_upright_page, "pipeline_owner", lambda pipeline: pipeline)


def test_a_line_speaks_for_the_turns_that_can_give_it_its_shape() -> None:
    owner = _Owner([TALL] * 4 + [WIDE])
    evidence = line_evidence(owner, ocr_upright_page.find_lines(owner, np.zeros((9, 9, 3))))
    assert (evidence.tall, evidence.wide) == (4, 1)
    # The longest line comes first, whatever its direction.
    assert [set(line) for line in evidence.lines] == [
        {"h0", "h180", "v90", "v270"},
        *[{"h90", "h270", "v0", "v180"}] * 4,
    ]
    assert strip_cases(0) == ("h0", "h180", "v270", "v90")
    assert len(owner.read) == 20


def test_at_most_eight_lines_are_read_and_none_when_they_lie_both_ways() -> None:
    owner = _Owner([TALL] * 20)
    image = np.zeros((9, 9, 3))
    evidence = line_evidence(owner, ocr_upright_page.find_lines(owner, image))
    assert (len(evidence.lines), len(owner.read)) == (8, 32)
    for polygons in ([TALL, WIDE], []):
        owner = _Owner(polygons)
        assert not line_evidence(owner, ocr_upright_page.find_lines(owner, image)).lines
        assert not owner.read


def test_a_box_without_height_or_width_is_left_out() -> None:
    flat = [[0, 5], [90, 5], [90, 5], [0, 5]]
    thin = [[5, 0], [5, 0], [5, 90], [5, 90]]
    owner = _Owner([flat, WIDE, thin])
    cut: list[Any] = []
    crop = owner._crop_by_polys
    owner._crop_by_polys = lambda image, polygons: (  # type: ignore[method-assign]
        cut.extend(polygons) or crop(image, polygons)
    )
    evidence = line_evidence(owner, ocr_upright_page.find_lines(owner, np.zeros((9, 9, 3))))
    assert (evidence.tall, evidence.wide, len(evidence.lines)) == (0, 1, 1)
    assert cut == [WIDE]


def _png(size: tuple[int, int] = SIZE) -> bytes:
    """A page with a mark in its upper left corner."""
    page = Image.new("RGB", size, "white")
    ImageDraw.Draw(page).rectangle((0, 0, 19, 9), fill="red")
    return _encoded(page)


def _encoded(page: Image.Image) -> bytes:
    stream = BytesIO()
    page.save(stream, "PNG")
    return stream.getvalue()


def _opened(png: bytes) -> Image.Image:
    with Image.open(BytesIO(png)) as page:
        return page.convert("RGB")


_TRANSPOSED = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


def _turned(png: bytes, turn: int) -> bytes:
    """The page after it is turned clockwise."""
    return _encoded(_opened(png).transpose(_TRANSPOSED[turn])) if turn else png


def _orientation(proposed: int) -> PageOrientation:
    orientation = PageOrientation.__new__(PageOrientation)
    label = dict(label_names=["0", str(proposed)], scores=[0.1, 0.9])
    orientation._classifier = SimpleNamespace(predict=lambda _image: [label])
    return orientation


def _well_read_upright(turn: int) -> Callable[[Any], float]:
    """Only the strip in which the page's writing stands upright reads well."""
    # The strip of a line on a page turned by 90 or 0 degrees starts with the mark.
    return lambda strip: 0.9 if strip.shape[1] == 60 and strip[0, 0].any() == (turn == 90) else 0.2


@pytest.mark.usefixtures("owned")
@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_confirmed_page_is_put_upright(turn: int) -> None:
    upright = _png()
    owner = _Owner([WIDE if turn == 180 else TALL] * 5, _well_read_upright(turn))
    page = _orientation(turn).upright(owner, _turned(upright, turn))
    assert (page.turn, page.found) == (turn, None)
    assert _opened(page.image_png).size == SIZE
    assert _opened(page.image_png).tobytes() == _opened(upright).tobytes()


@pytest.mark.usefixtures("owned")
def test_a_page_the_classifier_finds_upright_costs_no_reading() -> None:
    owner, png = _Owner([TALL] * 5), _png()
    page = _orientation(0).upright(owner, png)
    assert page == UprightPage(png)
    assert not owner.detected and not owner.read


@pytest.mark.usefixtures("owned")
def test_a_page_in_doubt_stays_and_its_lines_are_not_searched_twice() -> None:
    owner, png = _Owner([TALL] * 5), _png()
    page = _orientation(90).upright(owner, png)
    assert (page.image_png, page.turn) == (png, 0)
    [([image], options)] = owner.detected
    same, other = image.copy(), 255 - image
    with page.detection_reused(owner):
        assert owner.text_det_model([same], **options)[0] is owner.found[0]
        assert len(owner.detected) == 1
        # Another picture, other settings or several pictures reach the detector.
        for images, asked in (([other], options), ([same], {}), ([same, same], options)):
            owner.text_det_model(images, **asked)
        assert len(owner.detected) == 4
    owner.text_det_model([same], **options)
    assert len(owner.detected) == 5


def test_the_classifier_runs_on_the_cpu_and_is_the_models_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[dict[str, Any]] = []

    class Classifier:
        def __init__(self, **options: Any) -> None:
            created.append(options)

        def close(self) -> None:
            created.clear()

        def predict(self, _image: Any) -> list[dict[str, Any]]:
            return [dict(label_names=["90", "0"], scores=[np.float32(0.75), np.float32(0.25)])]

    module = SimpleNamespace(DocImgOrientationClassification=Classifier)
    monkeypatch.setattr(ocr_upright_page.importlib, "import_module", lambda _name: module)
    orientation = PageOrientation(tmp_path)
    assert orientation.scores(None) == {"90": 0.75, "0": 0.25}
    [options] = created
    assert options["engine_config"]["providers"] == ["CPUExecutionProvider"]
    # Without a profile nothing is left behind and the run's evidence sees no new session.
    assert "session_options" not in options["engine_config"]
    assert options["model_dir"] == str(tmp_path / "orientation")
    model = json.loads(CANONICAL_PROFILE_PATH.read_text("utf-8"))["models"]["orientation"]
    assert (options["model_name"], "orientation") == (model["modelName"], model["modelDir"])
    orientation.close()
    assert not created


# Positions on the page as given


@pytest.mark.parametrize("turn", TURNS)
def test_points_and_boxes_move_with_the_page(turn: int) -> None:
    box = (0, 0, 20, 10)
    turned = _opened(_turned(_png(), turn))
    ink = turned.convert("L").point(lambda value: 255 - value).getbbox()
    assert ink == turn_box(box, SIZE, turn)
    there = turn_points(((0, 0), (20, 10)), SIZE, turn)
    assert turn_points(there, turned.size, -turn % 360) == ((0, 0), (20, 10))
    # The upper left corner of a page turned clockwise by 90 degrees is its upper right.
    assert turn_points(((0, 0),), SIZE, 90) == ((200, 0),)


def test_only_quarter_turns_exist() -> None:
    with pytest.raises(ValueError, match="turn"):
        turn_points(((0, 0),), SIZE, 45)


def _rectangle(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return (x0, y0), (x1, y0), (x1, y1), (x0, y1)


@pytest.mark.parametrize(
    ("turn", "gaps"), [(90, ((120, 150),)), (180, ((120, 150),)), (270, ((50, 80),))]
)
def test_layout_evidence_lies_on_the_page_as_given(
    turn: int, gaps: tuple[tuple[float, float], ...]
) -> None:
    whole = OcrRegion("甲乙", 0.9, _rectangle(10, 20, 30, 180))
    halves = [
        CompositeChild("甲", (0, 1), _rectangle(10, 20, 30, 60), 0.9, 800),
        CompositeChild("乙", (1, 2), _rectangle(10, 60, 30, 180), 0.9, 2400),
    ]
    split = CompositeSplit(0, 1, (halves[0], halves[1]), 40.0, ((50, 80),), ((38, 42),))
    article = ArticlePlan((0, 1), (), (), (), (10, 20, 30, 180))
    plan = ReadingPlan((0, 1), frozenset(), "甲\n乙", 0.0, True, articles=(article,))
    regions = tuple(OcrRegion(half.text, 0.9, half.polygon) for half in halves)
    upright = OcrTextResult(
        text="甲\n乙",
        device="cpu",
        model="m",
        digest="d",
        regions=regions,
        raster_width=300,
        raster_height=200,
        layout_evidence=OcrLayoutEvidence(plan, (), (split,), (whole,), ((0, 0),)),
    )
    assert result_as_given(upright, 0) is upright

    given = result_as_given(upright, turn)

    def moved(polygon: Any) -> Any:
        return turn_points(polygon, SIZE, turn)

    assert (given.raster_width, given.raster_height) == (SIZE if turn == 180 else SIZE[::-1])
    assert given.page_turn == turn
    assert [region.polygon for region in given.regions] == [moved(r.polygon) for r in regions]
    evidence = given.layout_evidence
    assert evidence is not None
    assert evidence.parent_regions == (OcrRegion("甲乙", 0.9, moved(whole.polygon)),)
    assert evidence.reading_plan.articles[0].bbox == turn_box(article.bbox, SIZE, turn)
    [turned_split] = evidence.splits
    assert [c.polygon for c in turned_split.children] == [moved(half.polygon) for half in halves]
    assert turned_split.supporting_band_gaps == gaps
    # Measured in the line's own crop.
    assert (turned_split.crop_cut_x, turned_split.raster_intervals) == (40.0, ((38, 42),))
    # What does not lie on the page is the upright picture's.
    assert (given.text, evidence.reading_plan.order) == (upright.text, plan.order)


# The adapter


class _NoGpu:
    def probe(self) -> OcrGpuCapabilitySnapshot:
        return OcrGpuCapabilitySnapshot()


def _write_models(root: Path) -> None:
    profile = json.loads(CANONICAL_PROFILE_PATH.read_text(encoding="utf-8"))
    for artifact in profile["artifacts"]:
        path = root / artifact["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        data = artifact["path"].encode()
        path.write_bytes(data)
        artifact["bytes"] = len(data)
        artifact["sha256"] = hashlib.sha256(data).hexdigest()
        if artifact["path"] == profile["dictionary"]["path"]:
            profile["dictionary"]["sha256"] = artifact["sha256"]
    (root / "pipeline.json").write_bytes(canonical_json_bytes(profile))


class _Pipeline:
    """Reads two lines, only from the upright page."""

    def __init__(self, lines: dict[str, Any]) -> None:
        self.lines = lines
        self.pictures: list[bytes] = []

    def predict(self, path: str) -> list[dict[str, Any]]:
        self.pictures.append(Path(path).read_bytes())
        return [
            {
                "res": {
                    "rec_texts": list(self.lines),
                    "rec_scores": [0.97, 0.88][: len(self.lines)],
                    "rec_polys": [[list(p) for p in polygon] for polygon in self.lines.values()],
                }
            }
        ]


class _Orientations:
    """Stands in for the classifier: every page is turned by the same angle."""

    def __init__(self, turn: int) -> None:
        self.turn = turn
        self.loaded = 0
        self.closed = 0

    def __call__(self, _model_dir: Path) -> _Orientations:
        self.loaded += 1
        return self

    def close(self) -> None:
        self.closed += 1

    def upright(self, _pipeline: Any, image_png: bytes) -> UprightPage:
        return UprightPage(_turned(image_png, -self.turn % 360), self.turn)


class _NoRecords:
    records = None

    def __init__(self, _pipeline: Any) -> None:
        pass

    def __enter__(self) -> _NoRecords:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _adapter(root: Path, pipeline: _Pipeline, **options: Any) -> OnnxOcrAdapter:
    selection = OcrComputePlan(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256="a" * 64,
        worker_sha256="b" * 64,
        capability_probe=_NoGpu(),
    ).select()
    assert selection is not None
    if not root.exists():
        _write_models(root)
    return OnnxOcrAdapter(
        root,
        execution_plan=selection.execution_plan,
        pipeline_factory=lambda **_options: pipeline,
        provider_resolver=lambda: ["CPUExecutionProvider"],
        alignment_collector_factory=_NoRecords,
        **options,
    )


@pytest.mark.parametrize("turn", TURNS)
def test_the_adapter_reads_the_upright_page_and_answers_on_the_page_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, turn: int
) -> None:
    orientations = _Orientations(turn)
    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", orientations)
    lines = {
        "第一行的文字": ((20, 10), (220, 12), (220, 32), (20, 30)),
        "第二行": _rectangle(20, 60, 140, 80),
    }
    pipeline = _Pipeline(lines)
    adapter = _adapter(tmp_path / "ocr", pipeline)
    upright, given = _png(), _turned(_png(), turn)

    result = adapter.extract_png(given)

    assert _opened(pipeline.pictures[0]).tobytes() == _opened(upright).tobytes()
    if turn == 0:
        assert pipeline.pictures == [given]
    assert result.text == "第一行的文字\n第二行"
    assert (result.raster_width, result.raster_height) == _opened(given).size
    assert result.page_turn == turn
    assert result.region_confidences == (0.97, 0.88)
    assert [region.polygon for region in result.regions] == [
        turn_points(polygon, SIZE, turn) for polygon in lines.values()
    ]
    for region, polygon in zip(result.regions, lines.values(), strict=True):
        box = (min(p[0] for p in polygon), min(p[1] for p in polygon))
        box += (max(p[0] for p in polygon), max(p[1] for p in polygon))
        moved = turn_box(box, SIZE, turn)
        assert region.box == (moved[0], moved[1], moved[2] - moved[0], moved[3] - moved[1])
    assert result.layout_evidence is not None
    assert result.layout_evidence.parent_regions == result.regions


def _page_with_a_blank() -> bytes:
    """A word of upright bars, and a line with nothing on it."""
    image = Image.new("RGB", SIZE, "white")
    draw = ImageDraw.Draw(image)
    for x in range(20, 100, 12):
        draw.rectangle((x, 40, x + 4, 59), fill="black")
    draw.rectangle((120, 60, 189, 61), fill="black")
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.parametrize("turn", TURNS)
def test_the_unwritten_lines_of_a_turned_page_lie_on_the_page_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, turn: int
) -> None:
    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", _Orientations(turn))
    pipeline = _Pipeline({"彼は": _rectangle(18, 38, 102, 62)})
    adapter = _adapter(tmp_path / "ocr", pipeline)

    result = adapter.extract_png(_turned(_page_with_a_blank(), turn))

    [line] = result.unwritten_lines
    assert line.text_position == TextPosition(0, 2)
    # The end that comes first in reading direction stays the first.
    [start, end] = turn_points(((120, 61), (190, 61)), SIZE, turn)
    assert line.start == pytest.approx(start, abs=2)
    assert line.end == pytest.approx(end, abs=2)
    # The text and its boxes do not know of the line.
    word = Image.open(BytesIO(_page_with_a_blank())).crop((0, 0, 110, SIZE[1]))
    blank = Image.new("RGB", SIZE, "white")
    blank.paste(word)
    buffer = BytesIO()
    blank.save(buffer, "PNG")
    without = adapter.extract_png(_turned(buffer.getvalue(), turn))
    assert without.unwritten_lines == ()
    assert replace(result, unwritten_lines=()) == without


def test_an_error_while_looking_for_lines_ends_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty list would say that the page was judged."""

    def broken(*_args: object) -> None:
        raise MemoryError("no memory")

    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", _Orientations(0))
    monkeypatch.setattr(ocr_unwritten_lines, "find_unwritten_lines", broken)
    pipeline = _Pipeline({"彼は": _rectangle(18, 38, 102, 62)})
    with pytest.raises(MemoryError):
        _adapter(tmp_path / "ocr", pipeline).extract_png(_page_with_a_blank())


def test_the_vertical_reader_gets_the_upright_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", _Orientations(180))
    column = "これは縦書きの文章です"
    lines = {f"{column}{i}": _rectangle(250 - 40 * i, 10, 270 - 40 * i, 190) for i in range(5)}
    given: list[bytes] = []

    class Reader:
        def read_png(self, image_png: bytes) -> tuple[OcrRegion, ...]:
            given.append(image_png)
            return tuple(OcrRegion(f"{text}。", 0.99, box) for text, box in lines.items())

    pipeline = _Pipeline(lines)
    pipeline.predict = lambda path: [  # type: ignore[method-assign]
        {
            "res": {
                "rec_texts": list(lines),
                "rec_scores": [0.8] * 5,
                "rec_polys": [[list(p) for p in polygon] for polygon in lines.values()],
            }
        }
    ]
    adapter = _adapter(tmp_path / "ocr", pipeline, vertical_reader_factory=Reader)

    result = adapter.extract_png(_turned(_png(), 180))

    assert result.page_route is not None and result.page_route.reader == "vertical"
    assert [_opened(png).tobytes() for png in given] == [_opened(_png()).tobytes()]
    assert [region.polygon for region in result.regions] == [
        turn_points(polygon, SIZE, 180) for polygon in lines.values()
    ]
    # Its pages are not judged: the rule knows horizontal text only.
    assert result.unwritten_lines == ()


def test_the_classifier_is_loaded_once_and_kept_for_the_workers_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orientations = _Orientations(0)
    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", orientations)
    pipeline = _Pipeline({"一行": _rectangle(20, 10, 220, 30)})
    first = _adapter(tmp_path / "ocr", pipeline)
    for _ in range(2):
        first.extract_png(_png())
    session = first.reusable_session()
    assert session is not None
    second = _adapter(tmp_path / "ocr", pipeline, reusable_session=session)
    second.extract_png(_png())
    assert orientations.loaded == 1
    assert orientations.closed == 0
    # A released pipeline takes the classifier with it.
    second.close()
    assert orientations.closed == 1
    second.extract_png(_png())
    assert orientations.loaded == 2


def test_a_handed_on_classifier_is_closed_when_it_is_not_taken_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orientations = _Orientations(0)
    monkeypatch.setattr(ocr_pipeline_session, "PageOrientation", orientations)
    pipeline = _Pipeline({"一行": _rectangle(20, 10, 220, 30)})
    first = _adapter(tmp_path / "ocr", pipeline)
    first.extract_png(_png())
    session = first.reusable_session()
    assert session is not None
    # Released before its first page.
    _adapter(tmp_path / "ocr", pipeline, reusable_session=session).close()
    assert orientations.closed == 1
    # Rejected, because this run reads with another model directory.
    _adapter(tmp_path / "other", pipeline, reusable_session=session)
    assert orientations.closed == 2
