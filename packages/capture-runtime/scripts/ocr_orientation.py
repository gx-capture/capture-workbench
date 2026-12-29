"""Page orientation: what the document orientation classifier says, and whether the lines agree.

    synthesize   upright pages (``ocr_orientation_pages``)
    turn         the pages of a manifest at every turn, as files for ``ocr_screenshot_eval run``
    detect       classifier scores and the evidence of the text lines, per page and turn
    published    the pipeline with PaddleOCR's own switch: text, positions and the angle it used
                 (what the product returns is read by ``ocr_screenshot_eval run``)
    report       decisions, wrong turns, errors and positions (``ocr_orientation_report``)

The classifier, the reading of the lines and the rule are the product's own.
``detect`` turns the pages in memory and appends one JSON line per page and turn. With
``--seconds`` it stops after that time and exits with 3; the same command goes on.
Logs and results hold case ids, never text or paths.
"""

import argparse
import io
import json
import time
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import asdict
from pathlib import Path

import numpy as np
from ocr_orientation_pages import synthesize_orientation, turn_image, turned_cases
from ocr_orientation_report import report
from ocr_screenshot_runner import encode, engine
from PIL import Image

from capture_runtime.ocr.infrastructure.image_normalization import (
    bounded_scaled_dimensions,
    ocr_image_scale,
)
from capture_runtime.ocr.infrastructure.ocr_alignment import pipeline_owner
from capture_runtime.ocr.infrastructure.ocr_page_orientation import TURNS
from capture_runtime.ocr.infrastructure.ocr_upright_page import (
    CLASSIFIER_DIRECTORY,
    CLASSIFIER_MODEL,
    PageOrientation,
    find_lines,
    line_evidence,
)

UNFINISHED = 3


def raster(image, scale):
    """The page as the product hands it to its pipeline, in the pipeline's channel order."""
    factor = ocr_image_scale(*image.size, scale)
    if factor != 1:
        size = bounded_scaled_dimensions(*image.size, factor, 50_000_000)
        image = image.resize(size, Image.Resampling.LANCZOS)
    return np.asarray(image)[:, :, ::-1].copy()


def remaining(out, cases, turns):
    done = set()
    if out.exists():
        rows = [json.loads(line) for line in out.read_text("utf8").splitlines()]
        done = {(row["id"], row["turn"]) for row in rows}
    return [(case, turn) for case in cases for turn in turns if (case["id"], turn) not in done]


def open_page(args, case):
    with Image.open(args.manifest.parent / case["images"][0]) as raw:
        return raw.convert("RGB")


def warm_owner(args, stack, sample):
    """The product's pipeline after one page, on which the adapter proved its device."""
    adapter = engine(args, {}, stack)
    stack.callback(adapter.discard_open_evidence)
    result = adapter.extract_png(encode(sample))
    if result.device != args.device or result.execution_evidence_pending:
        raise RuntimeError("Unexpected execution device, or a first page without text")
    return pipeline_owner(adapter._pipeline_session.pipeline), adapter.device_id


def timed(function, *values):
    start = time.perf_counter()
    return function(*values), round((time.perf_counter() - start) * 1000, 1)


def read_lines(owner, image):
    """What the product reads only when the classifier asks for a turn."""
    found, detect_ms = timed(find_lines, owner, image)
    evidence, lines_ms = timed(line_evidence, owner, found)
    return dict(asdict(evidence), detect_ms=detect_ms, lines_ms=round(detect_ms + lines_ms, 1))


def detect(args, cases):
    todo = remaining(args.out, cases, args.turns)
    if not todo:
        return 0
    start, page, opened = time.perf_counter(), None, None
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        owner = None
        if not args.scores_only:
            owner, _ = warm_owner(args, stack, open_page(args, cases[0]))
        model = PageOrientation(args.model_dir)
        model.scores(raster(open_page(args, cases[0]), 1))
        with args.out.open("a", encoding="utf8", newline="\n") as out:
            for case, turn in todo:
                if args.seconds and time.perf_counter() - start > args.seconds:
                    return UNFINISHED
                if opened != case["id"]:
                    page, opened = open_page(args, case), case["id"]
                image = raster(turn_image(page, turn), args.scale)
                scores, classify_ms = timed(model.scores, image)
                row = dict(id=case["id"], turn=turn, scores=scores, classify_ms=classify_ms)
                if owner is not None:
                    row.update(read_lines(owner, image))
                out.write(json.dumps(row) + "\n")
                out.flush()
    return 0


def published(args, cases):
    """PaddleOCR's own page orientation switch. Positions are kept as it returns them."""
    from capture_runtime.ocr.infrastructure.ocr_pipeline_session import _default_paddle_pipeline
    from capture_runtime.ocr.infrastructure.ocr_profile import load_profile_spec

    todo = remaining(args.out, cases, args.turns)
    if not todo:
        return 0
    with ExitStack() as stack:
        _, device_id = warm_owner(args, stack, open_page(args, cases[0]))
    use_dml = args.device == "directml"
    kwargs = load_profile_spec(args.model_dir / "pipeline.json").paddle_kwargs(
        model_dir=args.model_dir.resolve(),
        device_id=device_id,
        use_dml=use_dml,
        profile_file_prefix="unused" if use_dml else None,
    )
    kwargs["engine_config"].pop("session_options", None)  # No execution profile files.
    kwargs.update(
        use_doc_orientation_classify=True,
        doc_orientation_classify_model_name=CLASSIFIER_MODEL,
        doc_orientation_classify_model_dir=str(args.model_dir / CLASSIFIER_DIRECTORY),
    )
    pipeline = _default_paddle_pipeline(**kwargs)
    start = time.perf_counter()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        pipeline.predict(raster(open_page(args, cases[0]), args.scale))
        with args.out.open("a", encoding="utf8", newline="\n") as out:
            for case, turn in todo:
                if args.seconds and time.perf_counter() - start > args.seconds:
                    return UNFINISHED
                image = raster(turn_image(open_page(args, case), turn), args.scale)
                [result], milliseconds = timed(pipeline.predict, image)
                row = dict(
                    id=case["id"],
                    turn=turn,
                    angle=int(result["doc_preprocessor_res"]["angle"]),
                    size=[image.shape[1], image.shape[0]],
                    ms=milliseconds,
                    texts=list(result["rec_texts"]),
                    polygons=[np.asarray(p).tolist() for p in result["rec_polys"]],
                )
                out.write(json.dumps(row) + "\n")
                out.flush()
    finally:
        pipeline.close()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    synth = sub.add_parser("synthesize")
    synth.add_argument("--seed", type=int, default=666)
    turn = sub.add_parser("turn")
    measure = [sub.add_parser(name) for name in ("detect", "published")]
    for p in measure:
        p.add_argument("--model-dir", type=Path, required=True)
        p.add_argument("--device", choices=["cpu", "directml"], required=True)
        p.add_argument("--scale", type=float, default=2, help="1 for pages rendered by the product")
        p.add_argument("--turns", type=int, nargs="+", choices=TURNS, default=TURNS)
        p.add_argument("--seconds", type=float)
    measure[0].add_argument("--scores-only", action="store_true", help="Reads no lines")
    summary = sub.add_parser("report")
    summary.add_argument("--detections", type=Path, required=True, nargs="+")
    summary.add_argument("--runs", type=Path, help="as-given runs of the turned pages")
    summary.add_argument("--product", type=Path, help="Baseline runs of the turned pages")
    summary.add_argument("--published", type=Path, help="Rows of the published switch")
    for p in (turn, *measure, summary):
        p.add_argument("--manifest", type=Path, required=True)
    for p in (synth, turn, *measure, summary):
        p.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "synthesize":
        return synthesize_orientation(args.out, args.seed)
    cases = json.loads(args.manifest.read_text(encoding="utf-8-sig"))["cases"]
    if args.command == "turn":
        return turned_cases(args.manifest, cases, args.out)
    if args.command == "report":
        return report(args, cases)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return detect(args, cases) if args.command == "detect" else published(args, cases)


if __name__ == "__main__":
    raise SystemExit(main())
