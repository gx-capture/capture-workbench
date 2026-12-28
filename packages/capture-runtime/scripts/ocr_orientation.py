"""Page orientation: what the document orientation classifier says, and whether the lines agree.

    synthesize   upright pages (``ocr_orientation_pages``)
    turn         the pages of a manifest at every turn, as files for ``ocr_screenshot_eval run``
    detect       classifier scores and the evidence of the text lines, per page and turn
    published    the pipeline with PaddleOCR's own switch: text, positions and the angle it used
    report       decisions, wrong turns, errors and positions (``ocr_orientation_report``)

``detect`` turns the pages in memory and appends one JSON line per page and turn. With
``--seconds`` it stops after that time and exits with 3; the same command goes on.
Logs and results hold case ids, never text or paths.
"""

import argparse
import io
import json
import time
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path

import numpy as np
from ocr_orientation_pages import TURNS, synthesize_orientation, turn_image, turned_cases
from ocr_orientation_report import report
from ocr_screenshot_runner import encode, engine
from PIL import Image

from capture_runtime.ocr.infrastructure.image_normalization import (
    bounded_scaled_dimensions,
    ocr_image_scale,
)
from capture_runtime.ocr.infrastructure.ocr_alignment import _operations

MODEL_NAME = "PP-LCNet_x1_0_doc_ori"
UNFINISHED = 3
SAMPLED_LINES = 8
TALL = 1.5  # PaddleOCR turns a crop this much taller than wide before it reads it.


def classifier(model_dir, device, dml_device_id=None):
    from paddleocr import DocImgOrientationClassification

    providers, options = ["CPUExecutionProvider"], [{}]
    if device == "directml":
        providers.insert(0, "DmlExecutionProvider")
        options.insert(0, {"device_id": dml_device_id})
    # The product's session settings.
    config = dict(
        providers=providers,
        provider_options=options,
        enable_mem_pattern=False,
        execution_mode="sequential",
    )
    return DocImgOrientationClassification(
        model_name=MODEL_NAME,
        model_dir=str(model_dir),
        engine="onnxruntime",
        engine_config=config,
        topk=len(TURNS),
    )


def label_scores(model, image):
    [result] = model.predict(image)
    pairs = zip(result["label_names"], result["scores"], strict=True)
    return {name: round(float(score), 4) for name, score in pairs}


def side_lengths(polygon):
    corners = np.asarray(polygon, dtype=float)
    across = np.linalg.norm(corners - np.roll(corners, -1, axis=0), axis=1)
    return max(across[0], across[2]), max(across[1], across[3])


def upright_cells(strip):
    """A line of vertical writing lies on its side in a strip. Set its characters side by side."""
    height, width = strip.shape[:2]
    count = max(1, round(width / height))
    cells = np.array_split(strip, count, axis=1)
    size = min(cell.shape[1] for cell in cells)
    return np.hstack([np.rot90(cell[:, :size], -1) for cell in cells])


def find_lines(owner, image):
    return list(owner.text_det_model([image], **owner.get_text_det_params()))


def line_evidence(owner, image):
    """Read a sample of the longest lines each way a turned page could hold them.

    Keys are the turn of the page and whether its writing is horizontal or vertical.
    A wide box cannot come from horizontal writing on a page turned by 90 degrees, so
    each box speaks for four of the eight cases.
    """
    [found], detect_ms = timed(find_lines, owner, image)
    polygons = found["dt_polys"]
    if not len(polygons):
        return dict(boxes=0, tall=0, lines=[], detect_ms=detect_ms)
    sides = [side_lengths(polygon) for polygon in polygons]
    tall = [h >= TALL * w for w, h in sides]
    longest = sorted(range(len(sides)), key=lambda i: -max(sides[i]) / min(sides[i]))
    chosen = longest[:SAMPLED_LINES]
    strips, names = [], []
    for i, crop in zip(
        chosen, owner._crop_by_polys(image, [polygons[i] for i in chosen]), strict=True
    ):
        # The cropper has laid a tall crop on its left side, as the product reads it.
        back = np.rot90(crop, 2)
        strips += [crop, back, upright_cells(crop), upright_cells(back)]
        names.append(("h90", "h270", "v0", "v180") if tall[i] else ("h0", "h180", "v270", "v90"))
    read = [
        (round(float(result["rec_score"]), 4), len(result["rec_text"].strip()))
        for result in owner.text_rec_model([np.ascontiguousarray(strip) for strip in strips])
    ]
    lines = [dict(zip(name, read[4 * i : 4 * i + 4], strict=True)) for i, name in enumerate(names)]
    return dict(boxes=len(sides), tall=int(sum(tall)), lines=lines, detect_ms=detect_ms)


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
    return _operations(adapter._pipeline_session.pipeline)[0], adapter.device_id


def timed(function, *values):
    start = time.perf_counter()
    return function(*values), round((time.perf_counter() - start) * 1000, 1)


def detect(args, cases):
    todo = remaining(args.out, cases, args.turns)
    if not todo:
        return 0
    start, page, opened = time.perf_counter(), None, None
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        owner = device_id = None
        if args.model_dir:
            owner, device_id = warm_owner(args, stack, open_page(args, cases[0]))
        model = classifier(args.orientation_model_dir, args.device, device_id)
        label_scores(model, raster(open_page(args, cases[0]), 1))
        with args.out.open("a", encoding="utf8", newline="\n") as out:
            for case, turn in todo:
                if args.seconds and time.perf_counter() - start > args.seconds:
                    return UNFINISHED
                if opened != case["id"]:
                    page, opened = open_page(args, case), case["id"]
                image = raster(turn_image(page, turn), args.scale)
                scores, classify_ms = timed(label_scores, model, image)
                row = dict(id=case["id"], turn=turn, scores=scores, classify_ms=classify_ms)
                if owner is not None:
                    evidence, lines_ms = timed(line_evidence, owner, image)
                    row.update(evidence, lines_ms=lines_ms)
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
        doc_orientation_classify_model_name=MODEL_NAME,
        doc_orientation_classify_model_dir=str(args.orientation_model_dir),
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
        p.add_argument("--orientation-model-dir", type=Path, required=True)
        p.add_argument("--device", choices=["cpu", "directml"], required=True)
        p.add_argument("--scale", type=float, default=2, help="1 for pages rendered by the product")
        p.add_argument("--turns", type=int, nargs="+", choices=TURNS, default=TURNS)
        p.add_argument("--seconds", type=float)
        p.add_argument(
            "--model-dir", type=Path, required=p is measure[1], help="Also reads lines with it"
        )
    summary = sub.add_parser("report")
    summary.add_argument("--detections", type=Path, required=True, nargs="+")
    summary.add_argument("--runs", type=Path, help="Baseline runs of the turned pages")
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
