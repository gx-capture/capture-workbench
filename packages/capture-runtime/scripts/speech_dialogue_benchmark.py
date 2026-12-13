"""Measure short-turn loss on synthetic two-speaker dialogue.

Condition A transcribes the whole mix with word timestamps and builds the
speaker rows a capture builds from that transcript and the diarization worker's
result (`speech_dialogue_diarize.py`, run beforehand in the diarization
environment). Condition B feeds the production 120 s windows through
ProgressiveAudioSession. Condition C transcribes each trimmed utterance alone.
Condition D builds A's rows from the same words with the reference turns in
place of the diarizer. Production code is only called, not copied. Reports are
written once.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
import traceback
from collections.abc import Callable, Sequence
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from speech_dialogue_score import (
    assign_row_words,
    compare_conditions,
    exclusive_reference_spans,
    row_statistics,
    score_paired,
    score_timeline,
    summarize,
    turn_causes,
)
from speech_dialogue_score import (
    word_speaker_accuracy as score_word_speakers,
)

from capture_runtime._worker_payloads import WorkerRunResult, WorkerSegment, WorkerWord
from capture_runtime.capture.infrastructure.capture_extraction import _speaker_capture_segments
from capture_runtime.contracts import TimeLocator
from capture_runtime.diarization.domain.turn.models import (
    DiarizationResult,
    SpeakerTurn,
    assign_speakers,
)
from capture_runtime.diarization.infrastructure.speaker_worker_result import (
    parse_diarization_result,
)
from capture_runtime.speech.infrastructure import speech_recognition
from capture_runtime.speech.infrastructure.progressive_audio import ProgressiveAudioSession
from capture_runtime.speech.infrastructure.progressive_decoder import PyAVFileDecoder
from capture_runtime.speech.infrastructure.progressive_speech import (
    SpeechRecognitionWindowTranscriber,
)
from capture_runtime.speech.infrastructure.speech_recognition import (
    SpeechTimeline,
    TeaAsrAdapter,
    _split_audio,
    decode_audio,
    shorten_digital_pauses,
)

CONDITIONS = ("A", "B", "C", "D")
MAX_DURATION_MS = 30 * 60 * 1000
REPORT_FILES = ("speech-dialogue.json", "speech-dialogue.md", "speech-dialogue-error.log")
CONDITION_NOTES = {
    "A": "Whole-file recognition, the diarization worker's turns, and speaker rows.",
    "B": "120 s windows with 30 s overlap and midpoint stitching, no speakers.",
    "C": "Each trimmed utterance recognized alone.",
    "D": "Condition A words assigned to reference turns.",
}


class BoundaryDecoder:
    """Decode like production and record the quiet-point chunk cuts."""

    def __init__(self, exact_silence: bool = False) -> None:
        self.exact_silence = exact_silence
        self.capture = False
        self.boundaries_ms: list[int] = []

    def __call__(
        self, source: Path, *, max_duration_ms: int, should_cancel: Callable[[], bool]
    ) -> Any:
        return decode_audio(source, max_duration_ms=max_duration_ms, should_cancel=should_cancel)

    def timeline(self, audio: Any) -> SpeechTimeline:
        timeline = SpeechTimeline(audio) if self.exact_silence else shorten_digital_pauses(audio)
        if self.capture:
            self.boundaries_ms = [
                timeline.milliseconds(start)
                for start, _chunk in _split_audio(timeline.samples)
                if start
            ]
        return timeline


def parse_conditions(value: str) -> tuple[str, ...]:
    conditions = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    if not conditions or any(item not in CONDITIONS for item in conditions):
        raise argparse.ArgumentTypeError("Conditions must be chosen from A, B, C and D.")
    return conditions


def parse_ids(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))


def join_warnings(*warnings: str | None) -> str | None:
    parts = [warning for warning in warnings if warning]
    return "; ".join(parts) or None


def window_boundaries(windows: Sequence[tuple[int, int]], cuts: Sequence[int]) -> list[int]:
    """Interior window edges, the midpoints where overlaps are split, and chunk cuts."""
    if not windows:
        return []
    duration = max(end for _start, end in windows)
    points = {edge for window in windows for edge in window if 0 < edge < duration}
    points |= {
        (right[0] + left[1]) // 2
        for left, right in zip(windows, windows[1:], strict=False)
        if right[0] < left[1]
    }
    return sorted(points | set(cuts))


def public_rows(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "speaker": row["speaker"],
            "startMs": row["startMs"],
            "endMs": row["endMs"],
            "text": row["text"],
        }
        for row in rows
    ]


def worker_result(result: Any) -> WorkerRunResult:
    """The run result the runtime reads back from the speech worker's payload."""
    return WorkerRunResult(
        segments=tuple(
            WorkerSegment(
                order=index,
                text=segment.text,
                start_ms=segment.start_ms,
                end_ms=segment.end_ms,
                words=tuple(
                    WorkerWord(word.start_ms, word.end_ms, word.text) for word in segment.words
                ),
            )
            for index, segment in enumerate(result.segments)
        ),
        engine="speech-recognition",
        model=result.model,
        digest=result.digest,
        device=result.device,
        warnings=(result.warning,) if result.warning else (),
        elapsed_ms=result.elapsed_ms,
    )


def word_records(result: WorkerRunResult) -> list[dict[str, Any]]:
    """Words in the order a capture aligns them, with their recognized sentence."""
    words = [
        {
            "startMs": word.start_ms,
            "endMs": word.end_ms,
            "text": word.text,
            "segment": segment.order,
        }
        for segment in result.segments
        for word in segment.words
    ]
    words.sort(key=lambda word: int(word["startMs"]))
    return words


def speaker_rows(result: WorkerRunResult, diarization: DiarizationResult) -> list[dict[str, Any]]:
    """The capture's speaker rows for this transcript and these turns."""
    segments, _speakers = _speaker_capture_segments(result, diarization)
    rows = []
    for segment in segments:
        locator = segment.locator
        if not isinstance(locator, TimeLocator):
            raise RuntimeError("A speaker row has no time span.")
        rows.append(
            {
                "speaker": segment.speaker,
                "startMs": locator.start_ms,
                "endMs": locator.end_ms,
                "text": segment.text,
            }
        )
    return rows


def reference_diarization(utterances: Sequence[dict[str, Any]]) -> DiarizationResult:
    """The reference turns in the shape the diarization worker returns."""
    turns = tuple(
        SpeakerTurn(int(item["startMs"]), int(item["endMs"]), str(item["speaker"]))
        for item in utterances
    )
    exclusive = tuple(
        SpeakerTurn(start, end, speaker)
        for start, end, speaker in exclusive_reference_spans(utterances)
    )
    return DiarizationResult(
        turns=turns,
        exclusive_turns=exclusive,
        duration_ms=max(turn.end_ms for turn in turns),
        engine="speaker-diarization",
        model="reference",
        digest="reference",
        device="none",
        warnings=(),
    )


def load_diarization(path: Path, digest: str) -> dict[str, DiarizationResult]:
    """Read the diarization worker payloads and check them as the runtime does."""
    stored = json.loads(path.read_text(encoding="utf-8-sig"))
    if stored.get("manifestSha256") != digest:
        raise ValueError("Diarization was run on audio from a different manifest.")
    return {
        dialogue_id: parse_diarization_result(payload)
        for dialogue_id, payload in stored["dialogues"].items()
    }


def pack_dialogue(
    dialogue_id: str,
    rows: Sequence[dict[str, Any]],
    scored: dict[str, Any],
    boundaries: Sequence[int],
    warning: str | None,
    elapsed_ms: int | None,
    accuracy: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "id": dialogue_id,
        "warning": warning,
        "elapsedMs": elapsed_ms,
        "boundariesMs": list(boundaries),
        "rows": public_rows(rows),
        **row_statistics(rows),
        "recognizedSentences": None,
        "cutLosses": scored["cutLosses"],
        "utterances": scored["utterances"],
        "mergedRows": scored["mergedRows"],
        "shortTurns": scored["shortTurns"],
        "absorbedShortTurns": scored["absorbedShortTurns"],
        "wordSpeakerCorrect": None if accuracy is None else accuracy["correct"],
        "wordSpeakerTotal": None if accuracy is None else accuracy["total"],
        "wordSpeakerMapping": None if accuracy is None else accuracy["mapping"],
        "zeroLengthWords": None if accuracy is None else accuracy["zeroLength"],
        "zeroLengthWithoutSpeaker": (
            None if accuracy is None else accuracy["zeroLengthWithoutSpeaker"]
        ),
        "turns": None,
        "words": None,
    }


def expect_speech(device: str | None, model: str | None, args: argparse.Namespace) -> None:
    if (device, model) != (args.device, args.model):
        raise RuntimeError("Adapter did not report the requested device and model.")


def load_inputs(args: argparse.Namespace) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    manifest_bytes = args.manifest.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    index = json.loads((args.audio_dir / "audio-index.json").read_text(encoding="utf-8-sig"))
    if index.get("kind") != "dialogue" or index.get("manifestSha256") != digest:
        raise ValueError("Audio index was generated from a different manifest.")
    expected = {dialogue["id"]: dialogue for dialogue in manifest["dialogues"]}
    rows = {row["id"]: row for row in index["dialogues"]}
    if not rows or len(rows) != len(index["dialogues"]) or rows.keys() - expected.keys():
        raise ValueError("Audio index must contain unique IDs from the manifest.")
    if not args.allow_subset and rows.keys() != expected.keys():
        raise ValueError("Mix every dialogue or pass --allow-subset for a smoke run.")
    if args.dialogue:
        unknown = [dialogue_id for dialogue_id in args.dialogue if dialogue_id not in expected]
        if unknown:
            raise ValueError("Dialogue selection contains an unknown ID.")
        missing = [dialogue_id for dialogue_id in args.dialogue if dialogue_id not in rows]
        if missing:
            raise ValueError("Audio is missing for dialogue " + ", ".join(missing) + ".")
        if set(args.dialogue) != set(expected) and not args.allow_subset:
            raise ValueError("Pass --allow-subset to run selected dialogues.")
        chosen = set(args.dialogue)
    else:
        chosen = set(rows)
    dialogues = [
        _loaded_dialogue(planned, rows[dialogue_id], args.audio_dir)
        for dialogue_id, planned in expected.items()
        if dialogue_id in chosen
    ]
    if not dialogues:
        raise ValueError("No dialogue audio was found for this selection.")
    return manifest, dialogues, digest


def _loaded_dialogue(
    planned: dict[str, Any], row: dict[str, Any], audio_dir: Path
) -> dict[str, Any]:
    mix_path = audio_dir / row["mix"]
    reference_path = audio_dir / row["reference"]
    utterance_paths = [audio_dir / name for name in row["utterances"]]
    if not mix_path.is_file() or not reference_path.is_file():
        raise ValueError(f"Audio is missing for dialogue {planned['id']}.")
    if len(utterance_paths) != len(planned["utterances"]) or any(
        not path.is_file() for path in utterance_paths
    ):
        raise ValueError(f"Utterance audio is missing for dialogue {planned['id']}.")
    reference = json.loads(reference_path.read_text(encoding="utf-8-sig"))
    timed = _reference_utterances(planned, reference)
    return {
        "id": planned["id"],
        "plan": planned,
        "utterances": timed,
        "mix": mix_path,
        "utterancePaths": utterance_paths,
    }


def _reference_utterances(
    planned: dict[str, Any], reference: dict[str, Any]
) -> list[dict[str, Any]]:
    actual = reference["utterances"]
    if reference.get("id") != planned["id"] or len(actual) != len(planned["utterances"]):
        raise ValueError(f"Reference does not match the manifest for {planned['id']}.")
    timed = []
    for plan, heard in zip(planned["utterances"], actual, strict=True):
        for key in ("speaker", "text", "gapBeforeMs", "designLength"):
            if plan[key] != heard[key]:
                raise ValueError(f"Reference does not match the manifest for {planned['id']}.")
        start_ms, end_ms = int(heard["startMs"]), int(heard["endMs"])
        if end_ms <= start_ms:
            raise ValueError(f"Reference timing is invalid for {planned['id']}.")
        timed.append({**plan, "startMs": start_ms, "endMs": end_ms})
    return timed


def build_adapter(args: argparse.Namespace, decoder: BoundaryDecoder) -> TeaAsrAdapter:
    return TeaAsrAdapter(
        args.model_dir,
        model=args.model,
        content="cpu" if args.device == "cpu" else None,
        prefer_gpu=args.device == "cuda",
        allow_cpu_fallback=False,
        max_duration_ms=MAX_DURATION_MS,
        word_timestamps=False,
        decoder=decoder,
    )


def transcribe_words(
    adapter: TeaAsrAdapter, source: Path, decoder: BoundaryDecoder
) -> tuple[WorkerRunResult, list[int]]:
    adapter.word_timestamps = True
    decoder.capture = True
    try:
        result = adapter.transcribe(source, should_cancel=lambda: False)
    finally:
        decoder.capture = False
    return worker_result(result), list(decoder.boundaries_ms)


def score_assigned(
    dialogue: dict[str, Any],
    result: WorkerRunResult,
    diarization: DiarizationResult,
    boundaries: Sequence[int],
    warning: str | None,
) -> dict[str, Any]:
    words = word_records(result)
    rows = assign_row_words(speaker_rows(result, diarization), words)
    labels = [
        item.speaker
        for item in assign_speakers(
            [(int(word["startMs"]), int(word["endMs"])) for word in words],
            diarization.exclusive_turns,
            diarization.turns,
        )
    ]
    utterances = dialogue["utterances"]
    accuracy = score_word_speakers(words, labels, utterances)
    scored = score_timeline(utterances, rows, boundaries_ms=boundaries)
    turns = [
        {"startMs": turn.start_ms, "endMs": turn.end_ms, "speaker": turn.speaker}
        for turn in diarization.exclusive_turns
    ]
    causes = turn_causes(utterances, words, labels, turns, accuracy["mapping"])
    for item, cause in zip(scored["utterances"], causes, strict=True):
        item.update(cause)
    packed = pack_dialogue(
        dialogue["id"], rows, scored, boundaries, warning, result.elapsed_ms, accuracy
    )
    packed["turns"] = turns
    packed["recognizedSentences"] = len(result.segments)
    packed["words"] = [
        {**word, "speaker": label} for word, label in zip(words, labels, strict=True)
    ]
    return packed


def windowed_rows(
    adapter: TeaAsrAdapter, source: Path, temp_dir: Path, chunks: BoundaryDecoder
) -> tuple[list[dict[str, Any]], list[int], str | None, Any]:
    """Run the production window decoder and stitch its transcripts."""
    adapter.word_timestamps = False
    transcriber = SpeechRecognitionWindowTranscriber(adapter, temp_dir=temp_dir)
    session = ProgressiveAudioSession(transcriber=transcriber)
    decoder = PyAVFileDecoder(
        source, max_duration_ms=adapter.max_duration_ms, should_cancel=lambda: False
    )
    spans: list[tuple[int, int]] = []
    cuts: list[int] = []
    windows = decoder.windows()
    chunks.capture = True
    try:
        for window in windows:
            spans.append((window.start_ms, window.end_ms))
            session.consume_window(window)
            cuts.extend(window.start_ms + cut for cut in chunks.boundaries_ms)
    finally:
        chunks.capture = False
        windows.close()
    session.finish()
    # Segment events announce only newly sealed rows; a duplicate heard again in
    # the next window widens an existing row in place without an event. The
    # final rows and warnings are the session's private lists after finish.
    rows = []
    for segment in session._segments:
        locator = segment.locator
        if not isinstance(locator, TimeLocator):
            raise RuntimeError("Windowed recognition returned a row without a time span.")
        rows.append(
            {
                "speaker": segment.speaker,
                "startMs": locator.start_ms,
                "endMs": locator.end_ms,
                "text": segment.text,
            }
        )
    return (
        rows,
        window_boundaries(spans, cuts),
        join_warnings(*session._warnings),
        session.extraction_engine,
    )


def isolated_texts(
    adapter: TeaAsrAdapter, paths: Sequence[Path]
) -> tuple[list[str], str | None, Any, int]:
    adapter.word_timestamps = False
    hypotheses = []
    warnings: list[str] = []
    result = None
    elapsed_ms = 0
    for path in paths:
        result = adapter.transcribe(path, should_cancel=lambda: False)
        hypotheses.append("".join(segment.text for segment in result.segments))
        elapsed_ms += result.elapsed_ms or 0
        if result.warning:
            warnings.append(result.warning)
    return hypotheses, join_warnings(*warnings), result, elapsed_ms


def run_dialogue(
    adapter: TeaAsrAdapter,
    diarization: dict[str, DiarizationResult] | None,
    decoder: BoundaryDecoder,
    dialogue: dict[str, Any],
    conditions: Sequence[str],
    temp_dir: Path,
    args: argparse.Namespace,
) -> dict[str, dict[str, Any]]:
    outcomes: dict[str, dict[str, Any]] = {}
    if "A" in conditions or "D" in conditions:
        result, boundaries = transcribe_words(adapter, dialogue["mix"], decoder)
        expect_speech(result.device, result.model, args)
        speech_warning = join_warnings(*result.warnings)
        if "A" in conditions:
            assert diarization is not None
            diarized = diarization[dialogue["id"]]
            outcomes["A"] = score_assigned(
                dialogue,
                result,
                diarized,
                boundaries,
                join_warnings(speech_warning, *diarized.warnings),
            )
        if "D" in conditions:
            outcomes["D"] = score_assigned(
                dialogue,
                result,
                reference_diarization(dialogue["utterances"]),
                boundaries,
                speech_warning,
            )
    if "B" in conditions:
        rows, edges, warning, engine = windowed_rows(adapter, dialogue["mix"], temp_dir, decoder)
        if engine is None:
            raise RuntimeError("Windowed recognition produced no provenance.")
        expect_speech(engine.device, engine.model, args)
        scored = score_timeline(dialogue["utterances"], rows, boundaries_ms=edges)
        outcomes["B"] = pack_dialogue(
            dialogue["id"], rows, scored, edges, warning, engine.elapsed_ms, None
        )
    if "C" in conditions:
        hypotheses, warning, result, elapsed_ms = isolated_texts(
            adapter, dialogue["utterancePaths"]
        )
        if result is None:
            raise RuntimeError("Isolated recognition produced no transcript.")
        expect_speech(result.device, result.model, args)
        scored = score_paired(dialogue["utterances"], hypotheses)
        rows = [
            {
                "speaker": utterance["speaker"],
                "startMs": utterance["startMs"],
                "endMs": utterance["endMs"],
                "text": hypothesis,
            }
            for utterance, hypothesis in zip(dialogue["utterances"], hypotheses, strict=True)
        ]
        outcomes["C"] = pack_dialogue(dialogue["id"], rows, scored, [], warning, elapsed_ms, None)
    return outcomes


def measure(args: argparse.Namespace) -> dict[str, Any]:
    import torch
    import transformers

    manifest, dialogues, digest = load_inputs(args)
    conditions = args.conditions
    diarization = None
    if "A" in conditions:
        diarization = load_diarization(args.diarization, digest)
        missing = [item["id"] for item in dialogues if item["id"] not in diarization]
        if missing:
            raise ValueError("Diarization is missing for dialogue " + ", ".join(missing) + ".")
    diarized = [diarization[item["id"]] for item in dialogues] if diarization else []
    decoder = BoundaryDecoder(args.exact_silence)
    adapter = build_adapter(args, decoder)
    collected: dict[str, list[dict[str, Any]]] = {condition: [] for condition in conditions}
    control = patch.object(speech_recognition, "shorten_digital_pauses", decoder.timeline)
    level = (
        patch.object(speech_recognition, "raise_quiet_speech", lambda audio: audio)
        if args.original_level
        else nullcontext()
    )
    with control, level, tempfile.TemporaryDirectory(prefix="speech-dialogue-") as temp:
        temp_dir = Path(temp)
        for dialogue in dialogues:
            outcomes = run_dialogue(
                adapter, diarization, decoder, dialogue, conditions, temp_dir, args
            )
            for condition, outcome in outcomes.items():
                collected[condition].append(outcome)
    return {
        "manifestSha256": digest,
        "exactSilence": args.exact_silence,
        "originalLevel": args.original_level,
        "dialogueCount": len(dialogues),
        "manifestDialogueCount": len(manifest["dialogues"]),
        "model": args.model,
        "device": args.device,
        "diarizationModel": ", ".join(sorted({item.model for item in diarized})) or None,
        "diarizationDevice": ", ".join(sorted({item.device for item in diarized})) or None,
        "torchVersion": torch.__version__,
        "transformersVersion": transformers.__version__,
        "gpuName": torch.cuda.get_device_name() if args.device == "cuda" else None,
        "conditions": {
            condition: {
                "note": CONDITION_NOTES[condition],
                "aggregate": summarize(collected[condition]),
                "dialogues": collected[condition],
            }
            for condition in conditions
        },
        "comparison": compare_conditions(collected),
    }


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.2%}"


def plain(value: int | float | None) -> str:
    return "—" if value is None else f"{value:g}"


def markdown(report: dict[str, Any]) -> str:
    diarization = report["diarizationModel"] or "not run"
    device = report["diarizationDevice"] or "—"
    lines = [
        "# Two-speaker dialogue benchmark",
        "",
        f"{report['model']} on {report['device']}, diarization {diarization} on {device}, "
        f"{report['dialogueCount']} of {report['manifestDialogueCount']} dialogues.",
        f"Digital pause shortening {'off' if report['exactSilence'] else 'on'}, "
        f"raising of quiet speech {'off' if report['originalLevel'] else 'on'}.",
        "",
        "A missing turn has character recall below 0.2 in one alignment of the whole "
        "dialogue. A short or mid turn is absorbed when its text is present and the rows that "
        "cover at least half of it each also contain another speaker. Near boundary counts "
        "missing turns within 2 s "
        "of a recognition-chunk cut (A, D) or of a chunk cut, window edge or overlap midpoint "
        "(B).",
        "",
        "| Condition | Utterances | Missing | Recall | Merged rows | Absorbed short | "
        "Word speaker | Missing median ms | Kept median ms | Near boundary |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for condition, body in report["conditions"].items():
        stats = body["aggregate"]
        lines.append(
            f"| {condition} | {stats['utterances']} | {stats['missingUtterances']} | "
            f"{percent(stats['meanCharacterRecall'])} | {plain(stats['mergedRows'])} | "
            f"{percent(stats['absorbedShortTurnShare'])} | "
            f"{percent(stats['wordSpeakerAccuracy'])} | "
            f"{plain(stats['missingBoundaryDistanceMedianMs'])} | "
            f"{plain(stats['keptBoundaryDistanceMedianMs'])} | "
            f"{plain(stats['missingNearBoundary'])} |"
        )
    lines.extend(
        [
            "",
            "## Characters, rows and chunk cuts",
            "",
            "Zero-length words start and end at the same millisecond; they count as wrong in "
            "Word speaker when they have no speaker. A cut drops speech when at least 40% of the "
            "reference characters timed in the 5 s after it are lost. Far missing short turns "
            "are more than 2 s from every cut.",
            "",
            "| Condition | Characters lost | Zero-length words without speaker | Rows | "
            "Rows without speaker | Zero-length rows without speaker | Rows of at most two "
            "characters | Recognized sentences | Cuts inside turns | Dropped after cuts inside "
            "turns | Dropped after cuts between turns | Far missing short (median ms) | "
            "Kept short median ms |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
            "---: | ---: |",
        ]
    )
    for condition, body in report["conditions"].items():
        stats = body["aggregate"]
        cuts = stats["cuts"]
        lines.append(
            f"| {condition} | {stats['charactersLost']} of {stats['characters']} | "
            f"{plain(stats['zeroLengthWordsWithoutSpeaker'])} of "
            f"{plain(stats['zeroLengthWords'])} | {plain(stats['rows'])} | "
            f"{plain(stats['rowsWithoutSpeaker'])} | "
            f"{plain(stats['zeroLengthRowsWithoutSpeaker'])} | "
            f"{plain(stats['rowsOfAtMostTwoCharacters'])} | "
            f"{plain(stats['recognizedSentences'])} | "
            f"{stats['cutsInsideTurns']} of {cuts} | {stats['droppedAfterCutsInsideTurns']} | "
            f"{stats['droppedAfterCutsBetweenTurns']} | {stats['shortMissingFarFromCut']} "
            f"({plain(stats['shortMissingFarFromCutMedianMs'])}) | "
            f"{plain(stats['shortKeptBoundaryDistanceMedianMs'])} |"
        )
    comparison = report.get("comparison") or []
    if comparison:
        names = list(report["conditions"])
        lines.extend(
            [
                "",
                "## Missing turns by length",
                "",
                "| Length | Utterances | "
                + " | ".join(f"Missing {name}" for name in names)
                + " | Missing in A, kept in C |",
                "| --- | ---: | " + " | ".join("---:" for _name in names) + " | ---: |",
            ]
        )
        for row in comparison:
            cells = " | ".join(str(row[f"missing{name}"]) for name in names)
            lines.append(
                f"| {row['length']} | {row['utterances']} | {cells} | "
                f"{plain(row.get('missingAKeptC'))} |"
            )
    for condition, body in report["conditions"].items():
        causes = body["aggregate"]["causes"]
        if not causes:
            continue
        lines.extend(
            [
                "",
                f"## {condition}: short and mid turns",
                "",
                "Undiarized: the exclusive turns give the turn's speaker under half of it. "
                "Sharing a sentence: one recognized sentence also holds another speaker's words.",
                "",
                "| Length | Turns | Missing | Absorbed | Absorbed, undiarized | "
                "Absorbed, sharing a sentence | Undiarized | Sharing a sentence | "
                "Words on the right speaker |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in causes:
            lines.append(
                f"| {row['length']} | {row['utterances']} | {row['missing']} | "
                f"{row['absorbed']} | {row['absorbedUndiarized']} | "
                f"{row['absorbedSharingSentence']} | {row['diarizedUnderHalf']} | "
                f"{row['sharingSentence']} | {row['wordsOnRightSpeaker']} of {row['ownedWords']} |"
            )
    for condition, body in report["conditions"].items():
        lines.extend(["", f"## {condition}", "", body["note"], ""])
        lines.extend(
            [
                "| Length | Gap | Utterances | Missing | Recall | Absorbed |",
                "| --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in body["aggregate"]["byLengthAndGap"]:
            lines.append(
                f"| {row['length']} | {row['gap']} | {row['utterances']} | {row['missing']} | "
                f"{percent(row['meanRecall'])} | {row['absorbed']} |"
            )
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
    parser.add_argument(
        "--diarization", type=Path, help="Output of speech_dialogue_diarize.py (condition A)."
    )
    parser.add_argument("--model", required=True, choices=("tea-asr-1.1", "tea-asr-1.1-mini"))
    parser.add_argument("--device", required=True, choices=("cuda", "cpu"))
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--conditions", default="A,B,C,D", type=parse_conditions)
    parser.add_argument("--dialogue", default="", type=parse_ids)
    parser.add_argument("--allow-subset", action="store_true")
    parser.add_argument("--exact-silence", action="store_true", help="Keep digital pauses intact.")
    parser.add_argument("--original-level", action="store_true", help="Do not raise quiet speech.")
    args = parser.parse_args()
    if "A" in args.conditions and args.diarization is None:
        parser.error("Condition A needs --diarization.")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if any((args.output_dir / name).exists() for name in REPORT_FILES):
        parser.exit(1, "The output directory already holds a report. Choose a new one.\n")
    logs = io.StringIO()
    try:
        with redirect_stdout(logs), redirect_stderr(logs):
            report = measure(args)
    except Exception:
        logs.write(traceback.format_exc())
        write_once(args.output_dir / "speech-dialogue-error.log", logs.getvalue())
        parser.exit(1, "See speech-dialogue-error.log in the output directory.\n")
    write_once(
        args.output_dir / "speech-dialogue.json",
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
    )
    write_once(args.output_dir / "speech-dialogue.md", markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
