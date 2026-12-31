"""Put a page upright before recognition, when the classifier and its lines agree on a turn.

PaddleOCR's own orientation switches stay off: they follow the classifier alone and return
positions on the turned picture. The classifier runs on the CPU for every device choice
(7 ms a page, the same answers), so it adds no DirectML session to the execution evidence.
The lines are found and read by the pipeline's own models.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from capture_runtime.ocr.infrastructure.ocr_alignment import pipeline_owner
from capture_runtime.ocr.infrastructure.ocr_page_orientation import (
    SAMPLED_LINES,
    TALL_LINE_ASPECT,
    TURNS,
    LineEvidence,
    classified_turn,
    confirmed_turn,
    reading_direction,
    strip_cases,
)

CLASSIFIER_MODEL = "PP-LCNet_x1_0_doc_ori"
CLASSIFIER_DIRECTORY = "orientation"


@dataclass(frozen=True, slots=True)
class FoundLines:
    """The text boxes of one picture, as the pipeline's detector returned them."""

    image: Any
    options: Mapping[str, Any]
    result: Any

    @contextmanager
    def reused_by(self, pipeline: Any) -> Iterator[None]:
        """Answer the pipeline's detection of the same picture with what was found before."""

        np: Any = importlib.import_module("numpy")
        owner = pipeline_owner(pipeline)
        detector = owner.text_det_model

        def find(images: Sequence[Any], **options: Any) -> Any:
            same = len(images) == 1 and options == self.options
            if same and np.array_equal(images[0], self.image):
                return [self.result]
            return detector(images, **options)

        owner.text_det_model = find
        try:
            yield
        finally:
            owner.text_det_model = detector


@dataclass(frozen=True, slots=True)
class UprightPage:
    """The picture to recognize, and how far the page as given is turned from it."""

    image_png: bytes
    turn: int = 0
    # Only of a page that stays as given: the boxes found while its turn was in doubt.
    found: FoundLines | None = None
    # The picture in grey levels, where it was decoded already: that takes 0.2 s on a large scan.
    levels: Any = field(default=None, compare=False, repr=False)

    def detection_reused(self, pipeline: Any) -> AbstractContextManager[None]:
        return nullcontext() if self.found is None else self.found.reused_by(pipeline)

    def gray(self) -> Any:
        """The picture in grey levels, to look for lines that recognition does not return."""

        return self.levels if self.levels is not None else _gray(_decoded(self.image_png))


def _decoded(image_png: bytes) -> Any:
    """The picture as the pipeline reads the page's file."""

    cv2: Any = importlib.import_module("cv2")
    np: Any = importlib.import_module("numpy")
    return cv2.imdecode(np.frombuffer(image_png, np.uint8), cv2.IMREAD_COLOR)


def _gray(image: Any) -> Any:
    cv2: Any = importlib.import_module("cv2")
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def find_lines(owner: Any, image: Any) -> FoundLines:
    options = owner.get_text_det_params()
    [result] = owner.text_det_model([image], **options)
    return FoundLines(image, options, result)


def upright_characters(strip: Any) -> Any:
    """A line of vertical writing lies on its side in a strip. Set its characters side by side."""

    np: Any = importlib.import_module("numpy")
    height, width = strip.shape[:2]
    cells = np.array_split(strip, max(1, round(width / height)), axis=1)
    size = min(cell.shape[1] for cell in cells)
    return np.hstack([np.rot90(cell[:, :size], -1) for cell in cells])


def line_evidence(owner: Any, found: FoundLines) -> LineEvidence:
    """Read the lines that are longest for their height each way a turned page could hold them."""

    np: Any = importlib.import_module("numpy")
    polygons = found.result["dt_polys"]
    lines = [reading_direction(polygon) for polygon in polygons]
    readable = [i for i, (_, length) in enumerate(lines) if length]
    on_side = [direction in (90, 270) for direction, length in lines if length >= TALL_LINE_ASPECT]
    evidence = LineEvidence(tall=sum(on_side), wide=len(on_side) - sum(on_side))
    if not evidence.lie_alike:
        return evidence
    chosen = sorted(readable, key=lambda i: -lines[i][1])[:SAMPLED_LINES]
    strips: list[Any] = []
    for crop in owner._crop_by_polys(found.image, [polygons[i] for i in chosen]):
        back = np.rot90(crop, 2)
        strips += [crop, back, upright_characters(crop), upright_characters(back)]
    scores = [
        round(float(read["rec_score"]), 4)
        for read in owner.text_rec_model([np.ascontiguousarray(strip) for strip in strips])
    ]
    read_lines = tuple(
        dict(zip(strip_cases(lines[i][0]), scores[4 * at : 4 * at + 4], strict=True))
        for at, i in enumerate(chosen)
    )
    return replace(evidence, lines=read_lines)


class PageOrientation:
    """The orientation classifier of an OCR adapter, and the decision it leads to."""

    def __init__(self, model_dir: Path) -> None:
        paddleocr: Any = importlib.import_module("paddleocr")
        self._classifier = paddleocr.DocImgOrientationClassification(
            model_name=CLASSIFIER_MODEL,
            model_dir=str(model_dir / CLASSIFIER_DIRECTORY),
            engine="onnxruntime",
            engine_config={
                "providers": ["CPUExecutionProvider"],
                "provider_options": [{}],
                "enable_mem_pattern": False,
                "execution_mode": "sequential",
            },
            topk=len(TURNS),
        )

    def scores(self, image: Any) -> dict[str, float]:
        """The score of each turn, for a picture in the pipeline's channel order."""

        [result] = self._classifier.predict(image)
        pairs = zip(result["label_names"], result["scores"], strict=True)
        return {str(name): round(float(score), 4) for name, score in pairs}

    def close(self) -> None:
        self._classifier.close()

    def upright(self, pipeline: Any, image_png: bytes) -> UprightPage:
        cv2: Any = importlib.import_module("cv2")
        np: Any = importlib.import_module("numpy")
        image = _decoded(image_png)
        proposed = classified_turn(self.scores(image))
        if not proposed:
            return UprightPage(image_png, levels=_gray(image))
        owner = pipeline_owner(pipeline)
        found = find_lines(owner, image)
        turn = confirmed_turn(proposed, line_evidence(owner, found))
        if not turn:
            return UprightPage(image_png, found=found, levels=_gray(image))
        upright = np.ascontiguousarray(np.rot90(image, turn // 90))
        encoded, png = cv2.imencode(".png", upright)
        if not encoded:
            raise RuntimeError("The upright picture of a page could not be encoded.")
        return UprightPage(png.tobytes(), turn, levels=_gray(upright))


__all__ = [
    "PageOrientation",
    "UprightPage",
    "find_lines",
    "line_evidence",
    "upright_characters",
]
