"""Real engine runner. Each entry changes only the indicated product input."""

import hashlib
import io
import json
import time
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import asdict, replace

import ocr_document_vlm as document
import ocr_screenshot_vlm as vlm
from ocr_screenshot_geometry import bounds, match
from PIL import Image, ImageOps, ImageStat

from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contract_set import load_contract_set
from capture_runtime.ocr.application.use_cases import OrderPageRegions
from capture_runtime.ocr.infrastructure.image_normalization import (
    normalize_image_content,
    normalize_image_png,
    ocr_image_scale,
)
from capture_runtime.ocr.infrastructure.ocr_alignment import AlignmentCollector
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.ocr.infrastructure.ocr_pipeline_session import _default_paddle_pipeline
from capture_runtime.ocr.infrastructure.ocr_preflight import (
    NativeOcrGpuCapabilityProbe,
    OcrComputePlan,
)
from capture_runtime.ocr.infrastructure.ocr_upright_page import UprightPage
from capture_runtime.ocr.infrastructure.ocr_vertical_routing import vertical_reader_directory

CANDIDATES = {
    "baseline": {},
    **{
        f"vlm-reread-low-{n}": dict(percent=n, margin=3, selection="lowest-confidence")
        for n in (5, 10, 20)
    },
    "vlm-reread-random-10": dict(percent=10, margin=3, selection="random", seed=578),
    "vlm-spotting": dict(spotting=True, coordinates="normalized"),
    "vlm-page": dict(document="page"),
    "vlm-blocks": dict(document="blocks"),
    "vlm-pipeline": dict(document="pipeline"),
    "as-given": {"orientation": "as-given"},
    "invert-dark": {"invert_below": 128},
    "contrast-stretch": {"percentiles": [1, 99]},
    "upscale-1.5x": {"scale": 1.5},
    "no-upscale": {"scale": 1.0},
    "tile-tall": {"height_ratio": 3, "overlap": 256},
    "det-thresh-0.25": {"text_det_thresh": 0.25},
    "det-box-thresh-0.5": {"text_det_box_thresh": 0.5},
    "det-unclip-1.6": {"text_det_unclip_ratio": 1.6},
    "det-unclip-1.4": {"text_det_unclip_ratio": 1.4},
    "det-limit-side-2560": {"text_det_limit_side_len": 2560},
    "vertical-reader": {"reader": "vertical"},
}


class AsGiven:
    """Stands in for the page orientation, for the candidate that never turns a page."""

    def upright(self, _pipeline, image_png):
        return UprightPage(image_png)


VERTICAL_READER_DIR_ERROR = "vertical-reader requires --vertical-model-dir"
LAYOUT_DIR_ERROR = "vlm-pipeline requires --layout-model-dir"
READER_IN_MODEL_DIR_ERROR = (
    "--model-dir contains the vertical reader, so every candidate would use it;"
    " compare vertical-reader from a model directory without it"
)


def model_only(params):
    """The vision model reads the page itself; no OCR engine starts."""
    return "spotting" in params or "document" in params


def true_blocks(args, case, params):
    """The drawn blocks of a synthetic document page, for the candidate that reads them."""
    if params.get("document") != "blocks":
        return None
    truth = json.loads((args.manifest.parent / case["truth"]).read_text(encoding="utf8"))
    return truth["blocks"]


def vertical_model_dir(args):
    directory = getattr(args, "vertical_model_dir", None)
    if directory is None:
        raise ValueError(VERTICAL_READER_DIR_ERROR)
    if vertical_reader_directory(args.model_dir) is not None:
        raise ValueError(READER_IN_MODEL_DIR_ERROR)
    return directory


def recorded_route(result):
    """The page route the product already computed, or nothing when it has none."""
    route = getattr(result, "page_route", None)
    if route is None:
        return None
    return {"reader": route.reader, "reason": route.reason}


def prove_page_device(result, device):
    if result.device != device:
        raise RuntimeError("Unexpected execution device")
    route = getattr(result, "page_route", None)
    if route is not None and route.reader == "vertical" and route.recognizer_device != device:
        raise RuntimeError("Unexpected execution device")


def engine(args, params, stack):
    cpu = args.device == "cpu"
    probe = (
        NativeOcrGpuCapabilityProbe(provider_resolver=lambda: ["CPUExecutionProvider"])
        if cpu
        else None
    )
    selection = OcrComputePlan(
        runtime_version=RUNTIME_VERSION,
        contract_set_sha256=load_contract_set().sha256,
        capability_probe=probe,
    ).select()
    if selection is None or (selection.execution_plan.mode.value == "gpu") == cpu:
        raise RuntimeError("Requested OCR device unavailable")

    def factory(**kwargs):
        pipeline = _default_paddle_pipeline(
            **(kwargs | {k: v for k, v in params.items() if k.startswith("text_det_")})
        )
        stack.callback(pipeline.close)
        return pipeline

    reader = {}
    if params.get("reader") == "vertical":
        reader["vertical_reader_dir"] = vertical_model_dir(args)
    adapter = OnnxOcrAdapter(
        args.model_dir.resolve(),
        execution_plan=selection.execution_plan,
        pipeline_factory=factory,
        alignment_collector_factory=AlignmentCollector,
        **reader,
    )
    if "orientation" in params:
        adapter._pipeline_session._page_orientation = AsGiven()
    return adapter


def encode(im):
    stream = io.BytesIO()
    im.save(stream, "PNG")
    return stream.getvalue()


def preprocess(im, params):
    if ("invert_below" in params or "percentiles" in params) and (
        "A" in im.getbands() or "transparency" in im.info
    ):
        with Image.open(io.BytesIO(normalize_image_png(im))) as opaque:
            im = opaque.copy()
    if (
        "invert_below" in params
        and ImageStat.Stat(im.convert("L")).median[0] < params["invert_below"]
    ):
        return ImageOps.invert(im.convert("RGB")), True
    if "percentiles" in params:
        return ImageOps.autocontrast(im.convert("RGB"), cutoff=params["percentiles"][0]), True
    return im, False


def extract(adapter, data, size, y0, scale, device):
    png = normalize_image_content(data, scale=scale, max_pixels=50_000_000)
    with Image.open(io.BytesIO(png)) as raster:
        sx, sy = size[0] / raster.width, size[1] / raster.height
    result = adapter.extract_png(png)
    prove_page_device(result, device)
    regions = [
        replace(r, polygon=tuple((x * sx, y * sy + y0) for x, y in r.polygon))
        for r in result.regions
    ]
    return regions, result


def seam_pairs(a, b, old, new, top, bottom):
    pairs = match([a[i] for i in old], [b[j] for j in new], 0.5)
    for u, v in pairs.items():
        yield old[u], new[v]

    # A cut detection may have a much taller counterpart outside the shared rows.
    left = [i for u, i in enumerate(old) if u not in pairs]
    right = [j for v, j in enumerate(new) if v not in pairs.values()]

    def clip(box):
        return box[0], max(top, box[1]), box[2], min(bottom, box[3])

    for u, v in match([clip(a[i]) for i in left], [clip(b[j]) for j in right], 0.5).items():
        yield left[u], right[v]


def merge(previous, current, top, bottom):
    a = [bounds(r.polygon) for r in previous]
    b = [bounds(r.polygon) for r in current]
    old = [i for i, v in enumerate(a) if v[3] > top]
    new = [i for i, v in enumerate(b) if v[1] < bottom]
    # A box cut by an internal seam is incomplete. Never trim outer page edges.
    drop_old = {i for i in old if a[i][3] >= bottom and a[i][1] > top}
    drop_new = {j for j in new if b[j][1] <= top and b[j][3] < bottom}
    for i, j in seam_pairs(a, b, old, new, top, bottom):
        old_key = (max(0, bottom - a[i][3]), a[i][3] - a[i][1])
        new_key = (max(0, b[j][1] - top), b[j][3] - b[j][1])
        if old_key >= new_key:
            drop_old.discard(i)
            drop_new.add(j)
        else:
            drop_new.discard(j)
            drop_old.add(i)
    return [r for i, r in enumerate(previous) if i not in drop_old] + [
        r for i, r in enumerate(current) if i not in drop_new
    ]


def tiled(adapter, im, params, device):
    h = im.width * params["height_ratio"]
    step = h - params["overlap"]
    if step <= 0:
        raise ValueError("Tile narrower than overlap permits")
    merged = []
    scale = ocr_image_scale(im.width, im.height, 2)
    for y in range(0, im.height, step):
        tile = im.crop((0, y, im.width, min(y + h, im.height)))
        current, _ = extract(adapter, encode(tile), tile.size, y, scale, device)
        merged = merge(merged, current, y, y + params["overlap"]) if y else current
        if y + h >= im.height:
            break
    merged.sort(key=lambda r: bounds(r.polygon)[1::-1])
    order = OrderPageRegions().execute(tuple(merged)).order
    return [merged[i] for i in order]


def recognize(adapter, data, params, device, url=vlm.DEFAULT_URL, blocks=None):
    # For the candidate that runs it, ``adapter`` is the published document pipeline.
    start = time.perf_counter()
    route, turn = None, 0
    with Image.open(io.BytesIO(data)) as raw:
        im, changed = preprocess(ImageOps.exif_transpose(raw), params)
        tiles = "height_ratio" in params and im.height > im.width * params["height_ratio"]
        if "spotting" in params:
            result = vlm.spotting(url, im, params["coordinates"])
            device = "vlm-server"
        elif "document" in params:
            image = im.convert("RGB")
            piped = params["document"] == "pipeline"
            result = adapter.read(image) if piped else document.read(url, image, blocks)
            device = "vlm-server"
        else:
            # A tile is not a page, so a tiled read keeps no page route.
            if tiles:
                regions = tiled(adapter, im, params, device)
            else:
                regions, page = extract(
                    adapter,
                    encode(im) if changed else data,
                    im.size,
                    0,
                    params.get("scale", 2),
                    device,
                )
                route, turn = recorded_route(page), getattr(page, "page_turn", 0)
            result = dict(regions=[asdict(r) for r in regions])
            if "selection" in params:
                result["replacements"] = vlm.reread(url, im, result["regions"], params)
    return dict(
        result,
        size=im.size,
        seconds=time.perf_counter() - start,
        device=device,
        preprocessed_or_tiled=changed
        or tiles
        or ("spotting" in params and result["spotting"]["sent_size"] != im.size),
        sha256=hashlib.sha256(data).hexdigest(),
        route=route,
        turn=turn,
    )


def run(args, cases):
    names = list(dict.fromkeys(args.candidate))
    if any(CANDIDATES[name].get("reader") == "vertical" for name in names):
        vertical_model_dir(args)
    args.out.mkdir(exist_ok=True, parents=True)
    for name in names:
        params = CANDIDATES[name]
        if params.get("document") == "pipeline":
            run_pipeline(args, cases, name)
            continue
        if model_only(params):
            run_cases(args, cases, name, None)
            continue
        if "selection" in params and getattr(args, "regions_from", None):
            reread_stored(args, cases, name)
            continue
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), ExitStack() as stack:
            adapter = engine(args, params, stack)
            try:
                run_cases(args, cases, name, adapter)
            finally:
                adapter.discard_open_evidence()


def run_pipeline(args, cases, name):
    """PaddleOCR prints block text and warnings; neither belongs in a log."""
    if args.layout_model_dir is None:
        raise ValueError(LAYOUT_DIR_ERROR)
    from ocr_document_pipeline import PipelineReader

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        run_cases(args, cases, name, PipelineReader(args.layout_model_dir, args.vlm_url))


class Execution:
    def __init__(self, adapter):
        self.adapter = adapter
        self.pending = False
        if hasattr(adapter, "read"):
            self.read = adapter.read

    def extract_png(self, png):
        result = self.adapter.extract_png(png)
        self.pending = result.execution_evidence_pending
        return result


def run_cases(args, cases, name, adapter):
    if not cases:
        return
    params = CANDIDATES[name]
    if "spotting" in params:
        params = dict(params, coordinates=args.vlm_coordinates)
    execution = Execution(adapter)

    def measure(case, path):
        data = (args.manifest.parent / path).read_bytes()
        url = getattr(args, "vlm_url", vlm.DEFAULT_URL)
        blocks = true_blocks(args, case, params)
        return recognize(execution, data, params, args.device, url, blocks)

    cold = measure(cases[0], cases[0]["images"][0])["seconds"]
    pending = []
    for case in cases:
        images = [measure(case, p) for p in case["images"]]
        result = dict(
            id=case["id"], candidate=name, parameters=params, images=images, cold_start_seconds=cold
        )
        pending.append((args.out / f"{case['id']}.{name}.json", result))
        if execution.pending and case is cases[-1]:
            if adapter.finish_without_recognition().device != args.device:
                raise RuntimeError("Unexpected execution device")
        elif execution.pending:
            continue
        for path, record in pending:
            path.write_text(json.dumps(record), encoding="utf8")
        pending.clear()


def reread_stored(args, cases, name):
    """Reread regions of stored baseline runs, so no OCR session shares the GPU with the server.

    The stored run is the product path's output for the same bytes; the image hash is checked.
    Seconds are the reread time only, added on top of the stored run's own time.
    """
    params = CANDIDATES[name]
    url = getattr(args, "vlm_url", vlm.DEFAULT_URL)
    for case in cases:
        stored = json.loads(
            (args.regions_from / f"{case['id']}.baseline.json").read_text(encoding="utf8")
        )
        if stored["id"] != case["id"] or len(stored["images"]) != len(case["images"]):
            raise ValueError("Stored run does not match the case")
        if any(base["device"] != args.device for base in stored["images"]):
            raise ValueError("Stored run used another device")
        images = []
        for path, base in zip(case["images"], stored["images"], strict=True):
            data = (args.manifest.parent / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != base["sha256"]:
                raise ValueError("Stored run is for other image bytes")
            start = time.perf_counter()
            with Image.open(io.BytesIO(data)) as raw:
                im = ImageOps.exif_transpose(raw).convert("RGB")
                regions = [dict(r) for r in base["regions"]]
                replacements = vlm.reread(url, im, regions, params)
            images.append(
                dict(
                    regions=regions,
                    replacements=replacements,
                    size=base["size"],
                    seconds=time.perf_counter() - start,
                    device=base["device"],
                    preprocessed_or_tiled=False,
                    sha256=base["sha256"],
                    route=base.get("route"),
                )
            )
        result = dict(id=case["id"], candidate=name, parameters=params, images=images)
        (args.out / f"{case['id']}.{name}.json").write_text(json.dumps(result), encoding="utf8")
