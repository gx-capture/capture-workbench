"""Compare expected-term prompts on synthetic Taiwanese Mandarin speech.

The harness wraps the recognizer processor returned by TeaAsrAdapter._resident.
The wrapper forwards apply_transcription_request(audio=..., language=...) as-is for
the baseline and adds prompt= for the other conditions. Transformers' Qwen3-ASR
processor encodes that argument as the system message. Model loading, decoding,
generation and alignment still run through the adapter.

With --token-scores, the loaded model's generate is wrapped too. It asks for
token scores and keeps the probability of each chosen token for the generations
whose text the adapter keeps. See TokenScoreRecorder in speech_token_confidence.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import re
import traceback
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from statistics import median
from typing import Any

import speech_token_confidence as token_confidence

from capture_runtime.speech.application.use_cases import expected_terms_prompt
from capture_runtime.speech.infrastructure.speech_recognition import TeaAsrAdapter

PROMPT_SIZES = (12, 50, 200)
PROMPT_SEED = 544
KINDS = ("positive", "negative")
REPORT_FILES = ("speech-benchmark.json", "speech-benchmark.md", "speech-benchmark-error.log")


def normalize(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", text).casefold()
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def term_pattern(terms: Sequence[str]) -> re.Pattern[str]:
    normalized = set(map(normalize, terms)) - {""}
    # At the same offset, give the longest term the span. Never count overlapping spans.
    alternatives = sorted(normalized, key=lambda term: (-len(term), term))
    return re.compile("|".join(map(re.escape, alternatives)) or r"(?!)")


def build_term_lists(
    expected_terms: Sequence[str], distractors: Sequence[str]
) -> dict[int, list[str]]:
    if len(expected_terms) != PROMPT_SIZES[0]:
        raise ValueError("The smallest condition requires exactly 12 expected terms.")
    normalized = list(map(normalize, [*expected_terms, *distractors]))
    if "" in normalized or len(normalized) != len(set(normalized)):
        raise ValueError("Terms must be nonempty and unique after normalization.")
    if len(normalized) < PROMPT_SIZES[-1]:
        raise ValueError("The largest condition requires at least 200 distinct terms.")

    rng = random.Random(PROMPT_SEED)
    shuffled = list(distractors)
    rng.shuffle(shuffled)
    conditions = {}
    for size in PROMPT_SIZES:
        terms = [*expected_terms, *shuffled[: size - len(expected_terms)]]
        rng.shuffle(terms)
        conditions[size] = terms
    return conditions


def outside_term_edits(reference: str, hypothesis: str, term_positions: set[int]) -> int:
    """Count the edits of a character alignment that fall outside the reference terms.

    A substitution or deletion counts when its reference character is outside every
    term span. An insertion counts unless a term character is next to it. Whatever the
    recognizer wrote in place of a term is so charged to the term, and getting a term
    right or wrong does not move this count.
    """
    rows, columns = len(reference) + 1, len(hypothesis) + 1
    cost = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        cost[row][0] = row
    for column in range(columns):
        cost[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            cost[row][column] = min(
                cost[row - 1][column - 1] + (reference[row - 1] != hypothesis[column - 1]),
                cost[row - 1][column] + 1,
                cost[row][column - 1] + 1,
            )
    edits, row, column = 0, len(reference), len(hypothesis)
    while row or column:
        if (
            row
            and column
            and cost[row][column]
            == cost[row - 1][column - 1] + (reference[row - 1] != hypothesis[column - 1])
        ):
            edits += reference[row - 1] != hypothesis[column - 1] and row - 1 not in term_positions
            row, column = row - 1, column - 1
        elif row and cost[row][column] == cost[row - 1][column] + 1:
            edits += row - 1 not in term_positions
            row -= 1
        else:
            edits += row - 1 not in term_positions and row not in term_positions
            column -= 1
    return edits


def reference_term_positions(reference: str, pattern: re.Pattern[str]) -> set[int]:
    """Character indexes of term matches in the normalized reference."""
    normalized = normalize(reference)
    return {
        position
        for match in pattern.finditer(normalized)
        for position in range(match.start(), match.end())
    }


def score_clip(reference: str, hypothesis: str, pattern: re.Pattern[str]) -> dict[str, Any]:
    ref, hyp = normalize(reference), normalize(hypothesis)
    spans = [match.span() for match in pattern.finditer(ref)]
    reference_terms = Counter(ref[start:end] for start, end in spans)
    hypothesis_terms = Counter(pattern.findall(hyp))
    insertions = {
        term: count for term, count in hypothesis_terms.items() if term not in reference_terms
    }
    # A term the clip contains, written more often than it was spoken.
    repeats = {
        term: hypothesis_terms[term] - count
        for term, count in reference_terms.items()
        if hypothesis_terms[term] > count
    }
    term_positions = reference_term_positions(reference, pattern)
    outside_edits = outside_term_edits(ref, hyp, term_positions)
    return {
        "referenceTermOccurrences": reference_terms.total(),
        "recalledTermOccurrences": (reference_terms & hypothesis_terms).total(),
        "falseInsertionsByTerm": insertions,
        "extraRepeatsByTerm": repeats,
        "outsideTermEdits": outside_edits,
        "outsideTermReferenceCharacters": len(ref) - len(term_positions),
        # The rest of the alignment's edits: what the recognizer wrote for the terms.
        "termEdits": outside_term_edits(ref, hyp, set()) - outside_edits,
        "termReferenceCharacters": len(term_positions),
    }


class PromptProcessor:
    def __init__(
        self,
        processor: Any,
        get_prompt: Callable[[], str | None],
        token_scores: token_confidence.TokenScoreRecorder | None = None,
    ) -> None:
        self.processor = processor
        self.get_prompt = get_prompt
        self.token_scores = token_scores

    def apply_transcription_request(self, *, audio: Any, language: str) -> Any:
        prompt = self.get_prompt()
        if prompt is None:
            return self.processor.apply_transcription_request(audio=audio, language=language)
        return self.processor.apply_transcription_request(
            audio=audio, language=language, prompt=prompt
        )

    def decode(self, *args: Any, **kwargs: Any) -> Any:
        result = self.processor.decode(*args, **kwargs)
        if self.token_scores is not None and kwargs.get("return_format") == "parsed":
            generated = args[0] if args else kwargs.get("sequences")
            self.token_scores.record_decode(generated, self.processor.tokenizer, result)
        return result


class PromptedSpeechAdapter(TeaAsrAdapter):
    prompt: str | None = None
    token_scores: token_confidence.TokenScoreRecorder | None = None
    _recognizer_loaded = False

    def _resident(
        self,
        role: str,
        key: tuple[str, str, str],
        load: Callable[[], tuple[Any, Any]],
        device: str,
        torch: Any,
    ) -> tuple[Any, Any]:
        if role != "recognizer":
            return super()._resident(role, key, load, device, torch)

        def load_with_prompt() -> tuple[Any, Any]:
            if self._recognizer_loaded:
                raise RuntimeError("Recognizer was evicted during the benchmark.")
            processor, model = load()
            self._recognizer_loaded = True
            recorder = getattr(self, "token_scores", None)
            if recorder is not None:
                model = token_confidence.ScoredModel(model, recorder)
            return PromptProcessor(processor, lambda: self.prompt, recorder), model

        return super()._resident(role, key, load_with_prompt, device, torch)


def load_inputs(args: argparse.Namespace) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    manifest_bytes = args.manifest.read_bytes()
    manifest = json.loads(manifest_bytes)
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    index = json.loads((args.audio_dir / "audio-index.json").read_text(encoding="utf-8-sig"))
    if index["manifestSha256"] != digest:
        raise ValueError("Audio index was generated from a different manifest.")

    expected = {clip["id"]: clip for clip in manifest["clips"]}
    voices = {row["id"]: row["voice"] for row in index["clips"]}
    if not voices or len(voices) != len(index["clips"]) or voices.keys() - expected.keys():
        raise ValueError("Audio index must contain unique IDs from the manifest.")
    if not args.allow_subset and voices.keys() != expected.keys():
        raise ValueError("Generate all clips or pass --allow-subset for a smoke run.")

    clips = []
    for clip_id, clip in expected.items():
        if not re.fullmatch(r"[a-z0-9-]+", clip_id) or clip["kind"] not in {"positive", "negative"}:
            raise ValueError("Manifest has an invalid clip ID or kind.")
        if clip_id in voices:
            audio_path = args.audio_dir / f"{clip_id}.wav"
            if not audio_path.is_file():
                raise ValueError(f"Audio is missing for clip {clip_id}.")
            clips.append({**clip, "voice": voices[clip_id]})
    return manifest, clips, digest


def occurrences(rows: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts = [sum(row[field].values()) for row in rows]
    return {
        "occurrences": sum(counts),
        "affectedClips": sum(count > 0 for count in counts),
        "clips": len(counts),
    }


def outside_term_cer(rows: list[dict[str, Any]]) -> float | None:
    characters = sum(row["outsideTermReferenceCharacters"] for row in rows)
    return sum(row["outsideTermEdits"] for row in rows) / characters if characters else None


def term_span_cer(rows: list[dict[str, Any]]) -> float | None:
    characters = sum(row["termReferenceCharacters"] for row in rows)
    return sum(row["termEdits"] for row in rows) / characters if characters else None


def aggregate(rows: list[dict[str, Any]], prompt_length: int) -> dict[str, Any]:
    reference_terms = sum(row["referenceTermOccurrences"] for row in rows)
    recalled_terms = sum(row["recalledTermOccurrences"] for row in rows)
    times = [row["recognitionMs"] for row in rows]
    by_kind = {kind: [row for row in rows if row["kind"] == kind] for kind in KINDS}
    return {
        "promptCharacters": prompt_length,
        "referenceTermOccurrences": reference_terms,
        "recalledTermOccurrences": recalled_terms,
        "termRecall": recalled_terms / reference_terms if reference_terms else None,
        "falseInsertions": {
            kind: occurrences(kind_rows, "falseInsertionsByTerm")
            for kind, kind_rows in by_kind.items()
        },
        "extraRepeats": occurrences(rows, "extraRepeatsByTerm"),
        "outsideTermEdits": sum(row["outsideTermEdits"] for row in rows),
        "outsideTermReferenceCharacters": sum(
            row["outsideTermReferenceCharacters"] for row in rows
        ),
        "outsideTermCer": outside_term_cer(rows),
        "outsideTermCerByKind": {
            kind: outside_term_cer(kind_rows) for kind, kind_rows in by_kind.items()
        },
        "termSpanCer": term_span_cer(rows),
        "clipsWithWarning": sum(bool(row["warning"]) for row in rows),
        "recognitionMedianMs": median(times),
        "recognitionTotalMs": sum(times),
    }


def measured_clip(
    adapter: PromptedSpeechAdapter,
    clip: dict[str, Any],
    audio_path: Path,
    pattern: re.Pattern[str],
    recorder: token_confidence.TokenScoreRecorder | None,
    expected: tuple[str, str],
) -> tuple[dict[str, Any], str, str]:
    if recorder is not None:
        recorder.begin()
    result = adapter.transcribe(audio_path, should_cancel=lambda: False)
    if (result.device, result.model) != expected:
        raise RuntimeError("Adapter did not report the requested device and model.")
    if result.stage_ms is None:
        raise RuntimeError("Adapter did not report recognition timing.")
    hypothesis = "".join(segment.text for segment in result.segments)
    row: dict[str, Any] = {
        **clip,
        "hypothesis": hypothesis,
        **score_clip(clip["text"], hypothesis, pattern),
        "recognitionMs": result.stage_ms["transcription"],
        "warning": result.warning,
    }
    if recorder is not None:
        row["tokenConfidence"] = token_confidence.clip_token_confidence(
            clip["text"],
            hypothesis,
            reference_term_positions(clip["text"], pattern),
            recorder.take(),
            result.duration_ms,
            normalize,
        )
    return row, result.device, result.model


def condition_report(
    rows: list[dict[str, Any]],
    prompt: str | None,
    term_lists: dict[int, list[str]],
    size: int,
    token_scores: bool,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "promptTerms": term_lists.get(size, []),
        "aggregate": aggregate(rows, len(prompt or "")),
        "clips": rows,
    }
    if token_scores:
        body["tokenConfidence"] = token_confidence.summarize_token_confidence(
            [row["tokenConfidence"] for row in rows]
        )
    return body


def measure(args: argparse.Namespace) -> dict[str, Any]:
    import torch
    import transformers

    manifest, clips, digest = load_inputs(args)
    expected, distractors = manifest["expectedTerms"], manifest["distractors"]
    term_lists = build_term_lists(expected, distractors)
    pattern = term_pattern([*expected, *distractors])
    lead_in = args.prompt_lead_in
    prompts = {
        0: None,
        **{
            size: expected_terms_prompt(terms, lead_in=lead_in)
            for size, terms in term_lists.items()
        },
    }
    rows: dict[int, list[dict[str, Any]]] = {size: [] for size in prompts}
    recorder = token_confidence.TokenScoreRecorder() if args.token_scores else None
    adapter = PromptedSpeechAdapter(
        args.model_dir,
        model=args.model,
        # A cpu pack ships only the mini checkpoint; the cpu content probes for just that.
        content="cpu" if args.device == "cpu" else None,
        prefer_gpu=args.device == "cuda",
        allow_cpu_fallback=False,
        max_duration_ms=30_000,
    )
    # Set before the first transcribe: the recognizer is wrapped when it is loaded.
    adapter.token_scores = recorder
    # One untimed run first, so no condition absorbs model loading or device warm-up.
    adapter.prompt = None
    if recorder is not None:
        recorder.begin()
    adapter.transcribe(args.audio_dir / f"{clips[0]['id']}.wav", should_cancel=lambda: False)
    if recorder is not None:
        recorder.take()
    device = model = None
    conditions = list(prompts)
    for index, clip in enumerate(clips):
        audio_path = args.audio_dir / f"{clip['id']}.wav"
        offset = index % len(conditions)
        for size in conditions[offset:] + conditions[:offset]:
            adapter.prompt = prompts[size]
            row, device, model = measured_clip(
                adapter, clip, audio_path, pattern, recorder, (args.device, args.model)
            )
            rows[size].append(row)

    report = {
        "manifestSha256": digest,
        "clipCount": len(clips),
        "manifestClipCount": len(manifest["clips"]),
        "model": model,
        "device": device,
        "torchVersion": torch.__version__,
        "transformersVersion": transformers.__version__,
        "gpuName": torch.cuda.get_device_name() if device == "cuda" else None,
        "promptSeed": PROMPT_SEED,
        "promptLeadIn": lead_in,
        "conditions": {
            size: condition_report(rows[size], prompt, term_lists, size, args.token_scores)
            for size, prompt in prompts.items()
        },
    }
    if args.token_scores:
        report["tokenScores"] = True
        report["tokenScoreMethod"] = token_confidence.TOKEN_SCORE_METHOD
    return report


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.2%}"


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Expected-terms speech benchmark",
        "",
        f"{report['model']} on {report['device']}, "
        f"{report['clipCount']} of {report['manifestClipCount']} clips.",
        f"Prompt lead-in: {report['promptLeadIn'] or 'none'}.",
        "",
        "| Terms | Prompt chars | Recall | Positive insertions | Negative insertions | "
        "Extra repeats | Positive outside-term CER | Negative CER | Term-span CER | "
        "Warnings | Median ms | Total ms |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for size, condition in report["conditions"].items():
        stats = condition["aggregate"]
        positive = stats["falseInsertions"]["positive"]["occurrences"]
        negative = stats["falseInsertions"]["negative"]["occurrences"]
        cer = stats["outsideTermCerByKind"]
        lines.append(
            f"| {size} | {stats['promptCharacters']} | {percent(stats['termRecall'])} | "
            f"{positive} | {negative} | {stats['extraRepeats']['occurrences']} | "
            f"{percent(cer['positive'])} | {percent(cer['negative'])} | "
            f"{percent(stats['termSpanCer'])} | {stats['clipsWithWarning']} | "
            f"{stats['recognitionMedianMs']:g} | {stats['recognitionTotalMs']} |"
        )
    section = token_confidence.confidence_markdown(report)
    if section:
        lines.extend(["", section])
    return "\n".join(lines) + "\n"


def write_once(path: Path, text: str) -> None:
    """Create evidence once; never silently overwrite an earlier run."""
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--audio-dir", required=True, type=Path)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--model", required=True, choices=("tea-asr-1.1", "tea-asr-1.1-mini"))
    parser.add_argument("--device", required=True, choices=("cuda", "cpu"))
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--allow-subset", action="store_true")
    parser.add_argument(
        "--prompt-lead-in",
        default="",
        help="Text placed before the term list in every prompted condition.",
    )
    parser.add_argument(
        "--token-scores",
        action="store_true",
        help="Record greedy token probabilities and report how they rank recognition errors.",
    )
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if any((args.output_dir / name).exists() for name in REPORT_FILES):
        parser.exit(1, "The output directory already holds a report. Choose a new one.\n")
    logs = io.StringIO()
    try:
        with redirect_stdout(logs), redirect_stderr(logs):
            report = measure(args)
    except Exception:
        logs.write(traceback.format_exc())
        write_once(args.output_dir / "speech-benchmark-error.log", logs.getvalue())
        parser.exit(1, "See speech-benchmark-error.log in the output directory.\n")
    write_once(
        args.output_dir / "speech-benchmark.json",
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
    )
    write_once(args.output_dir / "speech-benchmark.md", markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
