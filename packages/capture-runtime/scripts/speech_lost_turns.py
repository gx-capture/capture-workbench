"""Trace dialogue turns from greedy generation to the adapter's returned sentences.

Pass --audio-dir with dialogue.txt and part-01-A.wav etc., --model-dir and
--output (a directory). Repeat --variant to combine controls. --recording
adds a finished mix of the same turns. Isolation uses the original parts once.
Quiet speech is not raised here, so only the silence differs between the variants.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
from speech_dialogue_benchmark import (
    MAX_DURATION_MS,
    BoundaryDecoder,
    build_adapter,
    expect_speech,
    write_once,
)
from speech_dialogue_mix import SAMPLE_RATE, place_utterances, trim_silence
from speech_dialogue_score import MISSING_RECALL, aligned_recalls, normalize

from capture_runtime.speech.infrastructure import speech_recognition as speech

PAUSES_MS = (200, 500, 1000, 1500, 2000, 3000, 5000)
VARIANTS = ("as-is", "exact-silence", "chunk-per-turn", "repeat")
STAGES = ("raw", "parsed", "aligned", "mapped", "final")


def mix(parts: list[np.ndarray], pause_ms: int, noisy: bool) -> np.ndarray:
    spans = place_utterances([len(part) for part in parts], [0] + [pause_ms] * (len(parts) - 1))
    audio = np.zeros(spans[-1]["endSample"], dtype=np.float32)
    rng = np.random.default_rng(570)
    level = np.sqrt(np.mean(np.concatenate(parts) ** 2)) * 10 ** (-50 / 20)
    previous = 0
    for span, part in zip(spans, parts, strict=True):
        start, end = span["startSample"], span["endSample"]
        if noisy and start > previous:
            noise = rng.standard_normal(start - previous)
            audio[previous:start] = noise * (level / np.sqrt(np.mean(noise**2)))
        audio[start:end] = part
        previous = end
    return audio


def verdicts(texts: list[str], hypothesis: str) -> list[dict[str, Any]]:
    return [
        {"turn": index, "characterRecall": recall, "missing": recall < MISSING_RECALL}
        for index, recall in enumerate(aligned_recalls(texts, hypothesis), 1)
    ]


def stage(texts: list[str], chunks: list[dict[str, Any]], key: str) -> dict[str, Any]:
    text = "".join(chunk[key] for chunk in chunks)
    # End markers can displace a match in the scorer's edit alignment.
    if key == "raw":
        spoken = "".join(chunk["rawWithoutSpecialTokens"] for chunk in chunks)
        return {"text": text, "scoredText": spoken, "turns": verdicts(texts, spoken)}
    return {"text": text, "turns": verdicts(texts, text)}


class Trace:
    """Wrap only the recognizer pair returned by the adapter's model cache."""

    def __init__(self, adapter: Any, audio: np.ndarray) -> None:
        self.resident = adapter._resident
        self.audio = audio
        self.cursor = 0
        self.chunks: list[dict[str, Any]] = []
        self.alignments: list[tuple[list[str], list[str]]] = []
        self.map_pieces = speech._aligned_pieces

    def models(self, role: str, *args: Any) -> tuple[Any, Any]:
        if role != "recognizer":
            # The cache may need to evict the recognizer to fit the aligner.
            self.processor = self.model = None
            return self.resident(role, *args)
        self.processor, self.model = self.resident(role, *args)
        return self, self

    def apply_transcription_request(self, **kwargs: Any) -> Any:
        # Only the last chunk can be padded. A discarded parent consumes no samples.
        self.end = min(len(self.audio), self.cursor + len(kwargs["audio"]))
        return self.processor.apply_transcription_request(**kwargs)

    def generate(self, **kwargs: Any) -> Any:
        loop = kwargs["stopping_criteria"][-1]
        output = self.model.generate(**kwargs)
        ids = output[0, kwargs["input_ids"].shape[1] :].tolist()
        self.chunks.append(
            {
                "start": self.cursor,
                "end": self.end,
                "raw": self.processor.tokenizer.decode(ids, skip_special_tokens=False),
                "rawWithoutSpecialTokens": self.processor.tokenizer.decode(
                    ids, skip_special_tokens=True
                ),
                "loopStopped": loop.stopped,
                "limitReached": len(ids) >= kwargs["max_new_tokens"],
            }
        )
        return output

    def decode(self, generated: Any, **kwargs: Any) -> Any:
        decoded = self.processor.decode(generated, **kwargs)
        self.chunks[-1]["parsed"] = decoded[0]["transcription"]
        self.cursor = self.end
        return decoded

    def aligned(self, text: str, tokens: list[str]) -> list[str]:
        pieces = self.map_pieces(text, tokens)
        self.alignments.append((tokens, pieces))
        return pieces

    def finish(self, result: Any) -> None:
        # Timestamp ties at cuts cannot identify which chunk produced a sentence.
        alignments = iter(self.alignments)
        segments = iter(result.segments)
        for chunk in self.chunks:
            if "parsed" not in chunk:
                continue
            tokens, pieces = next(alignments) if chunk["parsed"].strip() else ([], [])
            chunk["aligned"] = "".join(tokens)
            chunk["mapped"] = "".join(pieces)
            sentences = []
            remaining = len(pieces)
            while remaining:
                segment = next(segments)
                if not 0 < len(segment.words) <= remaining:
                    raise ValueError("Sentence crosses a chunk boundary.")
                remaining -= len(segment.words)
                sentences.append(segment.text)
            chunk["final"] = "".join(sentences)
        if self.cursor != len(self.audio) or next(segments, None) or next(alignments, None):
            raise ValueError("Incomplete recognition trace.")


def measure(
    adapter: Any, args: argparse.Namespace, audio: np.ndarray, texts: list[str], variant: str
) -> dict[str, Any]:
    timeline = (
        speech.SpeechTimeline(audio)
        if variant == "exact-silence"
        else speech.shorten_digital_pauses(audio)
    )
    trace = Trace(adapter, timeline.samples)
    with (
        patch.object(adapter, "_decoder", lambda *_a, **_kw: audio),
        patch.object(speech, "shorten_digital_pauses", lambda _audio: timeline),
        patch.object(speech, "raise_quiet_speech", lambda samples: samples),
        patch.object(adapter, "_resident", trace.models),
        patch.object(speech, "_aligned_pieces", trace.aligned),
    ):
        result = adapter.transcribe(args.audio_dir, should_cancel=lambda: False)
    expect_speech(result.device, result.model, args)
    if not timeline.silent:
        trace.finish(result)
    points = [(0, 0)]
    for cut in timeline.cuts:
        points.extend([(cut, timeline.original(cut, end=True)), (cut, timeline.original(cut))])
    points.append((len(timeline.samples), len(audio)))
    chunks = []
    for item in trace.chunks:
        chunks.append(
            {
                "startMs": timeline.milliseconds(item["start"]),
                "endMs": timeline.milliseconds(item["end"], end=True),
                "loopStopped": item["loopStopped"],
                "limitReached": item["limitReached"],
                "retried": "parsed" not in item,
                **{key: stage(texts, [item], key) if key in item else None for key in STAGES},
            }
        )
    kept = [item for item in trace.chunks if "parsed" in item]
    stages = {key: stage(texts, kept, key) for key in STAGES}
    return {
        "variant": variant,
        "missingTurns": sum(turn["missing"] for turn in stages["final"]["turns"]),
        "model": result.model,
        "device": result.device,
        "digest": result.digest,
        "warning": result.warning,
        "timeMapSamples": points,
        "startMs": 0,
        "endMs": result.duration_ms,
        "chunks": chunks,
        **stages,
    }


def read_audio(path: Path) -> np.ndarray:
    return speech.decode_audio(path, max_duration_ms=MAX_DURATION_MS, should_cancel=lambda: False)


def run(args: argparse.Namespace) -> dict[str, Any]:
    lines = (args.audio_dir / "dialogue.txt").read_text(encoding="utf-8-sig").splitlines()
    texts, parts = [], []
    for index, line in enumerate(lines, 1):
        speaker, _, text = line.partition("|")
        if not speaker.isalnum() or not normalize(text):
            raise ValueError(f"Expected speaker|words on line {index}.")
        samples = read_audio(args.audio_dir / f"part-{index:02d}-{speaker}.wav")
        trimmed, _, _ = trim_silence((samples * 32768).astype(np.int16))
        if not len(trimmed):
            raise ValueError(f"Turn {index} has no speech.")
        parts.append(trimmed.astype(np.float32) / 32768)
        texts.append(text)
    if not parts:
        raise ValueError("No turns in dialogue.txt.")
    adapter = build_adapter(args, BoundaryDecoder())
    adapter.word_timestamps = True
    runs = []
    for variant in dict.fromkeys(args.variant or ["as-is"]):
        if variant == "chunk-per-turn":
            for index, (part, text) in enumerate(zip(parts, texts, strict=True), 1):
                row = measure(adapter, args, part, [text], variant)
                runs.append({"mix": f"turn {index}", "referenceTurn": index, "run": 1, **row})
            continue
        mixes = (
            (f"{gap} ms {'noise' if noisy else 'silence'}", mix(parts, gap, noisy))
            for gap in PAUSES_MS
            for noisy in (False, True)
        )
        recordings = ((path.name, read_audio(path)) for path in args.recording)
        for group in (mixes, recordings):
            for name, audio in group:
                for number in range(3 if variant == "repeat" else 1):
                    row = measure(adapter, args, audio, texts, variant)
                    runs.append({"mix": name, "run": number + 1, **row})
    return {"reference": texts, "sampleRate": SAMPLE_RATE, "runs": runs}


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Missing dialogue turns",
        "",
        f"Cells list turns below {MISSING_RECALL:.0%} character recall. A dash means none.",
        "Whole mixes use retained attempts. Chunk scores include turns outside the chunk.",
        "Isolated runs score one local turn. Times refer to the original input.",
        "",
        "| Variant | Runs | Missing turns |",
        "| --- | ---: | ---: |",
    ]
    totals: dict[str, list[int]] = {}
    for run in report["runs"]:
        totals.setdefault(run["variant"], []).append(run["missingTurns"])
    for variant, counts in totals.items():
        lines.append(f"| {variant} | {len(counts)} | {sum(counts)} |")
    lines.extend(
        [
            "",
            "| Mix | Variant | Run | Range (ms) | Raw | Parsed | Aligner | Mapped | "
            "Final | Missing |",
            "| --- | --- | ---: | --- | --- | --- | --- | --- | --- | ---: |",
        ]
    )
    for run in report["runs"]:
        for row in [run, *run["chunks"]]:
            cells = []
            for key in STAGES:
                if row[key] is None:
                    cells.append("discarded")
                    continue
                missing = [str(t["turn"]) for t in row[key]["turns"] if t["missing"]]
                cells.append(", ".join(missing) or "-")
            label = "whole" if row is run else "chunk"
            name = run["mix"].replace("|", "\\|")
            lines.append(
                f"| {name} | {run['variant']} | {run['run']} | "
                f"{label} {row['startMs']}–{row['endMs']} | "
                + " | ".join(cells)
                + f" | {row.get('missingTurns', '')} |"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audio-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument(
        "--model", choices=("tea-asr-1.1", "tea-asr-1.1-mini"), default="tea-asr-1.1"
    )
    parser.set_defaults(device="cuda")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--variant", choices=VARIANTS, action="append")
    parser.add_argument("--recording", type=Path, action="append", default=[])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    data = args.output / "speech-lost-turns.json"
    table = data.with_suffix(".md")
    if data.exists() or table.exists():
        parser.error("Choose an output directory without an existing report.")
    report = run(args)
    write_once(data, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    write_once(table, markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
