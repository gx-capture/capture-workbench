"""Measure whether the blanks a page prints can be kept. A local research tool: no product setting.

``synthesize`` draws invented pages with their truth. ``run`` recognizes pages with the product's
adapter, looks for blanks and counts them against the truth of a page, where one lies beside it.
The report holds counts and page names only, never text.
"""

import argparse
import json
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
from ocr_printed_blanks import MARKS, UNDERSCORES, TextLine, marks_of, printed_blanks, with_blanks
from ocr_printed_blanks_pages import synthesize_blanks

NEAR = 12


def character_places(record, text):
    """The middle of each character on the page, from the alignment of one recognized line."""
    full = "".join(run.token for run in record.runs)
    if record.rotated_90 or full.strip() != text:
        return ()
    (left, _), (right, _) = record.polygon[:2]
    unit = record.batch_width / record.time_steps / record.resize_content_width
    middles = [
        left + (right - left) * min(1, (run.start + run.end) / 2 * unit)
        for run in record.runs
        for _ in run.token
    ]
    start = len(full) - len(full.lstrip())
    return tuple(middles[start : start + len(text)])


def text_lines(regions, records):
    known = {(record.text.strip(), record.polygon): record for record in records}
    lines = []
    for region in regions:
        record = known.get((region.text, region.polygon))
        places = character_places(record, region.text) if record else ()
        lines.append(TextLine(region.text, region.polygon, region.confidence, places))
    return lines


def counted(marks, lines, blanks, stars):
    """Right, missed and wrong blanks per kind, and the stars that are in the text."""
    count, used = Counter(), set()
    places = marks_of([*lines, *stars])
    for mark in marks:
        left, top, right, bottom = mark["box"]
        if mark["kind"] == "star":
            read = any(
                left <= x <= right and top - NEAR <= box.bottom <= bottom + 2 * NEAR
                for x, box in places
            )
            count["star read" if read else "star missed"] += 1
            continue
        hits = [
            i
            for i, blank in enumerate(blanks)
            if left - NEAR <= blank.middle <= right + NEAR
            and top - NEAR <= blank.left_y <= bottom + NEAR
        ]
        used.update(hits)
        width = right - left
        whole = len(hits) == 1 and abs(blanks[hits[0]].length - width) <= 0.35 * width + 6
        count[f"{mark['kind']} {'right' if whole else 'missed'}"] += 1
    count["wrong"] += len(blanks) - len(used)
    return count


def unchanged(before, after):
    """Every recognized line is still there, in its place and order, with only signs added."""
    signs = str.maketrans("", "", f"{MARKS}{UNDERSCORES} ")
    old = [(line.text.translate(signs), line.polygon) for line in before]
    new = [(line.text.translate(signs), line.polygon) for line in after]
    return [line for line in old if line[0]] == [line for line in new if line[0]]


def measured(adapter, kept, png):
    from capture_runtime.ocr.infrastructure.ocr_alignment import pipeline_owner

    start = time.perf_counter()
    page = adapter.extract_png(png)
    seconds = time.perf_counter() - start
    gray = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    lines = text_lines(page.regions, kept[-1])
    if page.page_turn:
        # Recognized upright, but its positions come back on the page as given: left out here.
        return page.device, seconds, 0.0, lines, [], []
    recognizer = pipeline_owner(adapter._pipeline_session.pipeline).text_rec_model

    def read(cuts):
        # In one call: DirectML prepares every new input size once.
        found = recognizer([cv2.cvtColor(cut, cv2.COLOR_GRAY2BGR) for cut in cuts])
        return [result["rec_text"] for result in found]

    start = time.perf_counter()
    blanks, stars = printed_blanks(gray, lines, read)
    return page.device, seconds, time.perf_counter() - start, lines, blanks, stars


def run(args):
    import ocr_screenshot_runner as runner

    from capture_runtime.ocr.infrastructure.image_normalization import normalize_image_content

    total, pages, kept = Counter(wrong=0, changed=0), {}, []
    with ExitStack() as stack:
        engine = SimpleNamespace(device=args.device, model_dir=args.model_dir)
        adapter = runner.engine(engine, {}, stack)
        recognize = adapter._recognize

        def recognized(pipeline, png):
            page = recognize(pipeline, png)
            kept[:] = [page[2]]
            return page

        adapter._recognize = recognized
        for path in sorted(args.pages.glob("*.png")):
            png = normalize_image_content(path.read_bytes(), scale=2, max_pixels=50_000_000)
            device, seconds, added, lines, blanks, stars = measured(adapter, kept, png)
            truth = path.with_suffix(".json")
            marks = json.loads(truth.read_text("utf8"))["marks"] if truth.is_file() else []
            count = counted(marks, lines, blanks, stars)
            count["changed"] += not unchanged(lines, with_blanks(lines, blanks, stars))
            total.update(count)
            pages[path.stem] = dict(count, device=device, seconds=seconds, added_seconds=added)
        adapter.discard_open_evidence()
    added = sorted(page["added_seconds"] for page in pages.values())
    summary = dict(
        pages=len(pages),
        device=sorted({page["device"] for page in pages.values()}),
        median_added_seconds=added[len(added) // 2],
        longest_added_seconds=added[-1],
        **{key: total[key] for key in sorted(total)},
    )
    args.out.write_text(json.dumps(dict(summary=summary, pages=pages), indent=2), "utf8")
    print(json.dumps(summary, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    draw = commands.add_parser("synthesize")
    draw.add_argument("--seed", type=int, default=676)
    draw.add_argument("--out", type=Path, required=True)
    read = commands.add_parser("run")
    read.add_argument("--pages", type=Path, required=True)
    read.add_argument("--model-dir", type=Path, required=True)
    read.add_argument("--device", choices=["cpu", "directml"], required=True)
    read.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "synthesize":
        print(synthesize_blanks(args.out, args.seed), "pages")
    else:
        run(args)


if __name__ == "__main__":
    main()
