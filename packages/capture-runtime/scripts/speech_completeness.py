"""Measure what both transcription paths keep of long recordings with known words (#580).

``mix`` joins the parts of a dialogue (dialogue.txt and part-01-A.wav etc.) with random pauses.
``measure`` compares recognized text without speaker assignment, using either 120 s windows
or whole-file recognition. The windowed measurement reads the session's rows before publication.
PYTHONPATH chooses the runtime version, so the same recordings can be measured with an earlier
release.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import numpy as np
from speech_dialogue_mix import SAMPLE_RATE, read_pcm, trim_silence, write_pcm
from speech_dialogue_score import MISSING_RECALL, aligned_kept, normalize

from capture_runtime.speech.infrastructure.progressive_audio import ProgressiveAudioSession
from capture_runtime.speech.infrastructure.progressive_decoder import PyAVFileDecoder
from capture_runtime.speech.infrastructure.progressive_speech import (
    SpeechRecognitionWindowTranscriber,
)
from capture_runtime.speech.infrastructure.speech_recognition import TeaAsrAdapter

MAX_DURATION_MS = 3 * 60 * 60 * 1000
NOISE_LEVEL = 25
PATHS = ("windows", "whole")
REPEAT_LENGTH = 8
REPEAT_LOOKBACK = 80


def dialogue_texts(path: Path) -> list[str]:
    """The words of each turn. A line is ``speaker|words``."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [line.partition("|")[2] for line in lines if line.strip()]


def join_parts(
    parts: list[np.ndarray], pause_ms: tuple[int, int], *, seed: int, noise: bool
) -> np.ndarray:
    """The trimmed parts with a random pause before each one, silent or with room noise."""
    rng = np.random.default_rng(seed)
    pieces = []
    for part in parts:
        pieces.append(np.zeros(rng.integers(*pause_ms) * SAMPLE_RATE // 1000, dtype=np.int16))
        pieces.append(trim_silence(part)[0])
    audio = np.concatenate(pieces)
    if not noise:
        return audio
    noisy = audio + np.rint(rng.normal(0, NOISE_LEVEL, len(audio)))
    return np.clip(noisy, -32768, 32767).astype(np.int16)


def _repeated_characters(reference: str, recognized: str) -> int:
    """Count the union of excess eight-character runs repeated nearby.

    A repeat needs a non-overlapping copy in the previous 80 characters.
    Occurrences up to the reference count are allowed, even when adjacent.
    """
    allowance = Counter(
        reference[start : start + REPEAT_LENGTH]
        for start in range(len(reference) - REPEAT_LENGTH + 1)
    )
    seen: dict[str, list[int]] = defaultdict(list)
    covered_until = repeated = 0
    for start in range(len(recognized) - REPEAT_LENGTH + 1):
        end = start + REPEAT_LENGTH
        gram = recognized[start:end]
        positions = seen[gram]
        prior = bisect_right(positions, start - REPEAT_LENGTH)
        if (
            len(positions) >= allowance[gram]
            and prior
            and positions[prior - 1] >= start - REPEAT_LOOKBACK
        ):
            repeated += end - max(start, covered_until)
            covered_until = end
        positions.append(start)
    return repeated


def completeness(texts: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Kept characters, missing turns, extra characters, and nearby repetition."""
    recognized = normalize("".join(row["text"] for row in rows))
    kept = aligned_kept(texts, recognized)
    total = sum(map(len, kept))
    matched = sum(map(sum, kept))
    recalls = [sum(turn) / len(turn) if turn else 1.0 for turn in kept]
    return {
        "characters": total,
        "keptShare": round(matched / total, 4),
        "missingTurns": [
            number for number, recall in enumerate(recalls, 1) if recall < MISSING_RECALL
        ],
        "extraCharacters": len(recognized) - matched,
        "repeatedCharacters": _repeated_characters("".join(map(normalize, texts)), recognized),
        "rows": len(rows),
    }


class _Heard:
    """The adapter of a session, with a note of what it returned for each window."""

    def __init__(self, adapter: TeaAsrAdapter) -> None:
        self.adapter = adapter
        self.results: list[Any] = []

    def transcribe(self, *args: Any, **kwargs: Any) -> Any:
        self.results.append(self.adapter.transcribe(*args, **kwargs))
        return self.results[-1]


def _row(start_ms: int, end_ms: int, text: str) -> dict[str, Any]:
    return {"startMs": start_ms, "endMs": end_ms, "text": text}


def in_windows(adapter: TeaAsrAdapter, source: Path, temp_dir: Path) -> dict[str, Any]:
    heard = _Heard(adapter)
    session = ProgressiveAudioSession(
        transcriber=SpeechRecognitionWindowTranscriber(heard, temp_dir=temp_dir)  # type: ignore[arg-type]
    )
    windows = []
    decoder = PyAVFileDecoder(source, max_duration_ms=MAX_DURATION_MS, should_cancel=lambda: False)
    for window in decoder.windows():
        session.consume_window(window)
        result = heard.results[-1]
        windows.append(
            {
                "startMs": window.start_ms,
                "endMs": window.end_ms,
                "sentences": [
                    _row(window.start_ms + item.start_ms, window.start_ms + item.end_ms, item.text)
                    for item in result.segments
                ],
            }
        )
    session.finish()
    rows = []
    for segment in session._segments:
        # Up to 0.15.0, which this script also measures, a session kept the times in a locator.
        times = getattr(segment, "locator", segment)
        rows.append(_row(times.start_ms, times.end_ms, segment.text))
    return {"published": rows, "windows": windows, "results": heard.results}


def as_a_whole(adapter: TeaAsrAdapter, source: Path) -> dict[str, Any]:
    result = adapter.transcribe(source, should_cancel=lambda: False)
    rows = [_row(item.start_ms, item.end_ms, item.text) for item in result.segments]
    return {"published": rows, "results": [result]}


def adapter_options(args: argparse.Namespace) -> dict[str, Any]:
    """TEA-ASR-1.1's folder, from 0.15.0 the optional unit's (#274).

    Passed only when given, so the same command still measures an earlier release,
    whose speech recognition folder holds TEA-ASR-1.1 itself.
    """

    if args.high_accuracy_model_dir is None:
        return {}
    return {"high_accuracy_models_dir": args.high_accuracy_model_dir}


def measure(args: argparse.Namespace) -> dict[str, Any]:
    adapter = TeaAsrAdapter(
        args.model_dir,
        **adapter_options(args),
        model=args.model,
        prefer_gpu=True,
        allow_cpu_fallback=False,
        max_duration_ms=MAX_DURATION_MS,
        word_timestamps=True,
    )
    runs = []
    for recording in args.recording:
        texts = dialogue_texts(recording.with_suffix(".txt"))
        for path in args.path or PATHS:
            with tempfile.TemporaryDirectory(prefix="speech-completeness-") as temp:
                found = (
                    in_windows(adapter, recording, Path(temp))
                    if path == "windows"
                    else as_a_whole(adapter, recording)
                )
            results = found.pop("results")
            if {(item.device, item.model) for item in results} != {("cuda", args.model)}:
                raise ValueError("The recordings must be recognized on the GPU.")
            seconds = round(sum(item.elapsed_ms or 0 for item in results) / 1000, 1)
            scores = completeness(texts, found["published"])
            runs.append(
                {"recording": recording.stem, "path": path, "seconds": seconds, **scores, **found}
            )
    return {"model": args.model, "runs": runs}


def markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Completeness of long recordings, {report['model']}",
        "",
        "| Recording | Path | Kept characters | Missing turns | Extra characters | "
        "Repeated characters | Rows | Time |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |",
    ]
    for run in report["runs"]:
        missing = ", ".join(map(str, run["missingTurns"])) or "-"
        lines.append(
            f"| {run['recording']} | {run['path']} | {run['keptShare']:.1%} | {missing} | "
            f"{run['extraCharacters']} | {run['repeatedCharacters']} | {run['rows']} | "
            f"{run['seconds']} s |"
        )
    return "\n".join(lines) + "\n"


def _write_reports(outputs: tuple[tuple[Path, str], ...]) -> None:
    created: list[Path] = []
    try:
        with ExitStack() as stack:
            files = []
            for output, contents in outputs:
                stream = stack.enter_context(output.open("x", encoding="utf-8"))
                created.append(output)
                files.append((stream, contents))
            for stream, contents in files:
                stream.write(contents)
    except OSError:
        for output in created:
            output.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    mix = commands.add_parser("mix")
    mix.add_argument("--audio-dir", type=Path, required=True)
    mix.add_argument("--recording", type=Path, required=True, help="The WAV file to write.")
    mix.add_argument("--pause-ms", type=int, nargs=2, default=(150, 2600))
    mix.add_argument("--seed", type=int, default=1)
    mix.add_argument("--noise", action="store_true")
    run = commands.add_parser(
        "measure",
        description=(
            "Measure recognized text without speaker assignment. The windowed measurement "
            "reads the session's rows before publication."
        ),
    )
    run.add_argument(
        "--recording",
        type=Path,
        action="append",
        required=True,
        help="WAV with its .txt beside it.",
    )
    run.add_argument("--model-dir", type=Path, required=True)
    run.add_argument(
        "--high-accuracy-model-dir",
        type=Path,
        help=(
            "The installed speech-recognition-high-accuracy model folder; needed for "
            "tea-asr-1.1 from 0.15.0."
        ),
    )
    run.add_argument("--model", choices=("tea-asr-1.1", "tea-asr-1.1-mini"), default="tea-asr-1.1")
    run.add_argument("--path", choices=PATHS, action="append", help="Default: both.")
    run.add_argument("--output", type=Path, required=True, help="New JSON and sibling .md files.")
    args = parser.parse_args()
    if args.command == "mix":
        dialogue = args.audio_dir / "dialogue.txt"
        parts = [read_pcm(path) for path in sorted(args.audio_dir.glob("part-*.wav"))]
        if len(parts) != len(dialogue_texts(dialogue)):
            parser.error("dialogue.txt and the parts do not match.")
        audio = join_parts(parts, tuple(args.pause_ms), seed=args.seed, noise=args.noise)
        write_pcm(args.recording, audio)
        args.recording.with_suffix(".txt").write_bytes(dialogue.read_bytes())
        return 0
    output = args.output
    table_path = output.with_suffix(".md")
    if output == table_path or any(
        path.exists() or path.is_symlink() for path in (output, table_path)
    ):
        parser.error("Choose a new JSON output path with a new Markdown sibling.")
    report = measure(args)
    report_json = json.dumps(report, ensure_ascii=False, indent=1)
    table = markdown(report)
    try:
        _write_reports(((output, report_json), (table_path, table)))
    except FileExistsError:
        parser.error("Choose a new JSON output path with a new Markdown sibling.")
    print(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
