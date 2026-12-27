"""Local screenshot evaluation. Keep manifests, images and runs private.
Manifest JSON: {"cases":[{"id":"sample","kind":"spans","images":["one.png",
"two.png"],"spans":["expected excerpt"],"language":"en","template":"pane-chat"}]}.
Whole-page cases use "kind":"page" with "text":["full text per image"] and
optional "writing":"handwritten". Use opaque unique IDs. Relative paths
resolve beside the manifest. For full truth see synthesize and
synthesize-documents. Required pairs
are zero-based line index pairs. Run a private manifest with this script
directly, not through Nx: Nx prints the forwarded arguments, and with them
the paths, to the terminal.
"""

import argparse
import json
import re
from pathlib import Path

from ocr_document_pages import synthesize_documents
from ocr_screenshot_metrics import compact
from ocr_screenshot_report import score_cases
from ocr_screenshot_runner import CANDIDATES, VERTICAL_READER_DIR_ERROR, run
from ocr_screenshot_synthesis import synthesize
from ocr_screenshot_vlm import DEFAULT_URL, endpoint


def validate_cases(cases):
    ids = set()
    for c in cases:
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]+", c["id"])
            or c["id"].lower() in ids
            or not c["images"]
        ):
            raise ValueError("Invalid case")
        ids.add(c["id"].lower())
        if c.get("kind") == "page":
            texts = c.get("text")
            if not isinstance(texts, list) or len(texts) != len(c["images"]):
                raise ValueError(f"Case {c['id']}: page cases require one text per image")
            if any(not isinstance(t, str) or not compact(t) for t in texts):
                raise ValueError(f"Case {c['id']}: page text must not be empty")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    synth = sub.add_parser("synthesize")
    synth.add_argument("--quick", action="store_true")
    synth.add_argument("--seed", type=int, default=578)
    pages = sub.add_parser("synthesize-documents")
    pages.add_argument("--quick", action="store_true")
    pages.add_argument("--seed", type=int, default=657)
    runner = sub.add_parser("run")
    runner.add_argument("--device", required=True, choices=["cpu", "directml"])
    runner.add_argument("--model-dir", type=Path, required=True)
    runner.add_argument("--candidate", choices=CANDIDATES, required=True, action="append")
    runner.add_argument(
        "--vertical-model-dir",
        type=Path,
        help="Directory of the vertical reader's models; required for that candidate",
    )
    runner.add_argument("--vlm-url", default=DEFAULT_URL)
    runner.add_argument(
        "--layout-model-dir",
        type=Path,
        help="Directory of the document pipeline's layout model; required for vlm-pipeline",
    )
    runner.add_argument(
        "--regions-from",
        type=Path,
        help="Reread candidates read regions from these stored baseline runs; no OCR runs",
    )
    runner.add_argument(
        "--vlm-coordinates",
        choices=["normalized", "pixels"],
        default="normalized",
        help="Spotting coordinates: 0-1000 or pixels of the sent image",
    )
    score = sub.add_parser("score")
    score.add_argument("--runs", type=Path, required=True)
    score.add_argument("--markdown", type=Path)
    score.add_argument(
        "--dictionary",
        type=Path,
        help="Characters of the text recognizer, one per line, to count the rare ones it knows",
    )
    score.add_argument("--baseline", default="baseline", choices=CANDIDATES)
    for p in (synth, pages, runner, score):
        p.add_argument("--out", type=Path, required=True)
    for p in (runner, score):
        p.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "synthesize":
        return synthesize(args.out, args.seed, args.quick)
    if args.command == "synthesize-documents":
        return synthesize_documents(args.out, args.seed, args.quick)
    if (
        args.command == "run"
        and "vertical-reader" in args.candidate
        and args.vertical_model_dir is None
    ):
        parser.error(VERTICAL_READER_DIR_ERROR)
    cases = json.loads(args.manifest.read_text(encoding="utf-8-sig"))["cases"]
    validate_cases(cases)
    if args.command == "run":
        endpoint(args.vlm_url)
        return run(args, cases)

    score_cases(args, cases)


if __name__ == "__main__":
    main()
