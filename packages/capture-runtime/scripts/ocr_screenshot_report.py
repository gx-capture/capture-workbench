"""Whitelist report dimensions. Never serialize input records into a report."""

import json
from collections import Counter, defaultdict
from math import ceil
from statistics import median

import ocr_document_score as documents
from ocr_document_pages import CONDITIONS
from ocr_document_pages import TEMPLATES as DOCUMENT_TEMPLATES
from ocr_screenshot_geometry import replay
from ocr_screenshot_metrics import line_counts, metrics, page_counts, spans
from ocr_screenshot_runner import CANDIDATES, model_only
from ocr_screenshot_synthesis import SIZES
from ocr_screenshot_vertical import TEMPLATES as VERTICAL_TEMPLATES
from ocr_screenshot_whole_screen import TEMPLATES as WHOLE_SCREEN_TEMPLATES

DIMENSIONS = {
    "language": ("zh-Hant", "en", "ja"),
    "template": (*SIZES, *VERTICAL_TEMPLATES, *WHOLE_SCREEN_TEMPLATES, *DOCUMENT_TEMPLATES),
    "condition": tuple(CONDITIONS),
    "theme": ("light", "dark", "dim"),
    "scale": (1, 2),
    # Vertical and handwritten cases only. Horizontal printed cases have no
    # writing field, so these groups keep regressions in those scripts visible.
    "writing": ("vertical", "handwritten"),
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def groups(case):
    yield "all"
    for key, values in DIMENSIONS.items():
        if case.get(key) in values:
            yield f"{key}={case[key]}"


def evaluate(case, truth, images, dictionary=None):
    counts, hits = score_text(case, truth, images)
    if case["kind"] == "page" and truth is not None:
        counts.update(documents.document_counts(case, truth, images[0], dictionary))
    for values in counts.values():
        if "replacements" in images[0]:
            values["replaced"] = sum(len(im["replacements"]) for im in images)
            values["changed"] = sum(
                r["candidate"] != r["original"] for im in images for r in im["replacements"]
            )
        if "spotting" in images[0]:
            values["unboxed"] = sum(not r["polygon"] for im in images for r in im["regions"])
            values["parse_failures"] = sum(im["spotting"]["parse_failed"] is True for im in images)
    return counts, hits


def score_text(case, truth, images):
    if case["kind"] == "spans":
        text = "".join(r["text"] for im in images for r in im["regions"])
        counts, hits = spans(case["spans"], text)
        return {"spans": counts}, hits
    if case["kind"] == "page":
        return {"page": page_counts(case["text"], images)}, []
    if len(images) != 1 or images[0]["sha256"] != truth["sha256"]:
        raise ValueError("Truth mismatch")
    regions = images[0]["regions"]
    counts = {str(t): line_counts(truth, regions, t) for t in (0.5, 0.3)}
    if any(line.get("role") == "ruby" for line in truth["lines"]):
        for threshold in (0.5, 0.3):
            counts[f"{threshold}+ruby"] = line_counts(truth, regions, threshold, include_ruby=True)
    return counts, []


def read_by_vertical_reader(case, name, images):
    """A vertical case whose recorded route says the vertical reader read it."""
    if case.get("writing") != "vertical" or name not in CANDIDATES:
        return False
    return any(
        isinstance(image.get("route"), dict) and image["route"].get("reader") == "vertical"
        for image in images
    )


def measured(name, counts):
    return documents.rates(name, counts) if name in documents.RATES else metrics(counts)


def rank(row):
    if "spans" in row:
        value = row["spans"]["mean_accuracy"]
        return None if value is None else (value, row["spans"]["concordance"] or 0)
    if "page" in row:
        value = row["page"]["page_cer"]
        return None if value is None else -value
    m = row["0.5"]
    return (1 if m["f1"] is None else m["f1"], -(m["page_cer"] or 0))


def comparison(base, row):
    a, b = rank(base), rank(row)
    diff = Counter(wins=0, ties=0, losses=0, right_to_wrong=0, wrong_to_right=0)
    if a is None or b is None:
        return diff
    diff["wins" if b > a else "losses" if b < a else "ties"] += 1
    for old, new in zip(base["hits"], row["hits"], strict=True):
        diff["right_to_wrong"] += old["accuracy"] >= 0.9 > new["accuracy"]
        diff["wrong_to_right"] += old["accuracy"] < 0.9 <= new["accuracy"]
    return diff


def observations(args, case):
    key = case["id"]
    reference = None
    product_devices = None
    for name in dict.fromkeys([args.baseline, *CANDIDATES]):
        path = args.runs / f"{key}.{name}.json"
        if not path.exists() and name != args.baseline:
            continue
        record = read(path)
        images = record["images"]
        identity = [v["sha256"] for v in images]
        if not model_only(CANDIDATES[name]):
            devices = [v["device"] for v in images]
            if product_devices is not None and devices != product_devices:
                raise ValueError("Unpaired inputs")
            product_devices = devices
        if record["id"] != key or record["candidate"] != name or len(images) != len(case["images"]):
            raise ValueError("Invalid run")
        if reference is not None and reference != identity:
            raise ValueError("Unpaired inputs")
        reference = identity
        for im in images:
            for index, region in enumerate(im["regions"]):
                region["source_index"] = index
        cold = record.get("cold_start_seconds")
        yield name, images, float(cold) if cold is not None else None
        if name == args.baseline and not model_only(CANDIDATES[name]):
            for alt in ("order-rows", "order-columns", "order-parallel"):
                yield (
                    alt,
                    [dict(im, regions=replay(im["regions"], im["size"][1], alt)) for im in images],
                    None,
                )


def build_report(args, cases):
    totals = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    dictionary = getattr(args, "dictionary", None)
    if dictionary is not None:
        dictionary = set(dictionary.read_text(encoding="utf8").splitlines())
    paired = defaultdict(lambda: defaultdict(Counter))
    times = defaultdict(list)
    cold_starts = {}
    devices = defaultdict(set)
    details = {}
    reads = Counter()
    vertical_cases = sum(case.get("writing") == "vertical" for case in cases)
    for case in cases:
        truth = read(args.manifest.parent / case["truth"]) if "truth" in case else None
        rows = details[case["id"]] = {}
        for name, images, cold in observations(args, case):
            if read_by_vertical_reader(case, name, images):
                reads[name] += 1
            counts, hits = evaluate(case, truth, images, dictionary)
            row = rows[name] = {k: measured(k, v) for k, v in counts.items()}
            row["hits"] = hits
            if name in CANDIDATES:
                cold_starts.setdefault(name, cold)
                times[name].extend(i["seconds"] for i in images)
                devices[name].update(i["device"] for i in images)
            if name != args.baseline:
                row["paired"] = comparison(rows[args.baseline], row)
            for group in groups(case):
                for k, v in counts.items():
                    totals[name][group][k].update(v)
                if "paired" in row:
                    paired[name][group].update(row["paired"])
    if any(rows.keys() != totals.keys() for rows in details.values()):
        raise ValueError("Incomplete candidate runs")
    # Pairing holds within a case. Across cases one candidate must also keep one device.
    if any(len(used) > 1 for used in devices.values()):
        raise ValueError("Mixed devices")
    summary = {
        n: {g: {k: measured(k, v) for k, v in data.items()} for g, data in by_group.items()}
        for n, by_group in totals.items()
    }
    timing = {
        n: dict(
            images=len(t),
            cold_start_seconds=cold_starts[n],
            median=median(t),
            p95=sorted(t)[ceil(0.95 * len(t)) - 1],
        )
        for n, t in times.items()
    }
    return dict(
        baseline=args.baseline,
        cases=details,
        summary=summary,
        paired=paired,
        seconds=timing,
        vertical_reader=dict(cases=vertical_cases, read={name: reads[name] for name in times}),
    )


def markdown(report):
    lines = [
        "# OCR evaluation",
        "",
        "| Candidate | Group | Truth / IoU | F1 | Page CER | Multiset CER | Coverage | Inverted |"
        " Interruptions | Extra switches | Span accuracy | Concordance |"
        " Replaced | Unboxed | Parse failures |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, groups_data in report["summary"].items():
        for group, data in groups_data.items():
            for k, m in data.items():
                if k in documents.RATES:
                    continue
                values = [
                    m.get(f)
                    for f in (
                        "f1",
                        "page_cer",
                        "multiset_cer",
                        "coverage",
                        "inversion_rate",
                        "interruptions",
                        "extra_panel_switches",
                        "mean_accuracy",
                        "concordance",
                        "replaced",
                        "unboxed",
                        "parse_failures",
                    )
                ]
                lines.append(
                    f"| {name} | {group} | {k} | "
                    + " | ".join("—" if v is None else f"{v:.4g}" for v in values)
                    + " |"
                )
    lines.extend(
        [
            "",
            f"## Paired against {report['baseline']}",
            "",
            "| Candidate | Group | Wins | Ties | Losses | Right to wrong | Wrong to right |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for name, comparisons in report["paired"].items():
        for group, c in comparisons.items():
            lines.append(
                f"| {name} | {group} | {c['wins']} | {c['ties']} | {c['losses']} | "
                f"{c['right_to_wrong']} | {c['wrong_to_right']} |"
            )
    lines.extend(
        [
            "",
            "## Seconds per image",
            "",
            "| Candidate | Images | cold_start_seconds | Median | p95 |",
            "|---|---|---|---|---|",
        ]
    )
    for name, t in report["seconds"].items():
        cold = t["cold_start_seconds"]
        display = "—" if cold is None else f"{cold:.4f}"
        lines.append(f"| {name} | {t['images']} | {display} | {t['median']:.4f} | {t['p95']:.4f} |")
    block = report["vertical_reader"]
    lines.extend(
        [
            "",
            "## Vertical reader",
            "",
            f"Vertical cases: {block['cases']}",
            "",
            "| Candidate | Read by the vertical reader |",
            "|---|---|",
        ]
    )
    lines.extend(f"| {name} | {count} |" for name, count in block["read"].items())
    lines.extend(graphic_section(report))
    lines.extend(documents.section(report))
    return "\n".join(lines) + "\n"


def _graphic_cells(name, label, block):
    rows = []
    for key, counts in block.items():
        if not isinstance(counts, dict) or "graphic_lines" not in counts:
            continue
        share = counts["graphic_line_share"]
        shown = "n/a" if share is None else f"{share:.4g}"
        rows.append(
            f"| {name} | {label} | {key} | {counts['graphic_lines']} | "
            f"{counts['graphic_characters']} | {shown} |"
        )
    return rows


def graphic_section(report):
    """Per case and per summary group. Pages without graphics add no row."""
    lines = [
        "",
        "## Lines from graphics",
        "",
        "| Candidate | Case or group | Truth / IoU | Graphic lines | Graphic characters |"
        " Share of graphics |",
        "|---|---|---|---|---|---|",
    ]
    body = []
    for case_id, candidates in report["cases"].items():
        for name, row in candidates.items():
            body.extend(_graphic_cells(name, case_id, row))
    for name, groups_data in report["summary"].items():
        for group, data in groups_data.items():
            body.extend(_graphic_cells(name, group, data))
    if not body:
        body.append("| — | — | — | n/a | n/a | n/a |")
    return lines + body


def score_cases(args, cases):
    report = build_report(args, cases)
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    if args.markdown:
        args.markdown.write_text(markdown(report), encoding="utf8")
