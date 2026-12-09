"""Trim, place, and mix synthesized utterances into one dialogue recording.

The synthesis script writes one 16 kHz mono WAV per utterance. This module
removes the leading and trailing silence, places what remains at the planned
gaps, and sums overlaps with a single gain change when the sum would clip.
Numpy and the standard library are the only dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import wave
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_RATE = 16_000
TRIM_THRESHOLD = 200
PEAK = 32_767


def trim_silence(
    samples: np.ndarray, threshold: int = TRIM_THRESHOLD
) -> tuple[np.ndarray, int, int]:
    """Drop quiet edges. The returned counts are leading and trailing samples."""
    audio = np.asarray(samples, dtype=np.int16).reshape(-1)
    loud = np.flatnonzero(np.abs(audio) > threshold)
    if loud.size == 0:
        return audio[:0], int(audio.size), 0
    start, end = int(loud[0]), int(loud[-1]) + 1
    return audio[start:end], start, int(audio.size) - end


def place_utterances(
    length_samples: Sequence[int], gaps_ms: Sequence[int], sample_rate: int = SAMPLE_RATE
) -> list[dict[str, int]]:
    """Place each utterance after the previous one by `gaps_ms`.

    A negative gap starts the utterance that many milliseconds before the
    previous one ends. The first gap is zero. A gap that would start before
    the dialogue is an error.
    """
    if len(length_samples) != len(gaps_ms) or not length_samples:
        raise ValueError("Each utterance needs a length and a gap.")
    if int(gaps_ms[0]) != 0:
        raise ValueError("The first utterance starts at zero.")
    placed = []
    previous_end = 0
    for index, (length, gap_ms) in enumerate(zip(length_samples, gaps_ms, strict=True)):
        if length <= 0:
            raise ValueError("Utterance audio is empty after trimming silence.")
        gap_samples = 0 if index == 0 else int(round(gap_ms * sample_rate / 1000))
        start = 0 if index == 0 else previous_end + gap_samples
        if start < 0:
            raise ValueError("A gap pulls an utterance before the start of the dialogue.")
        end = start + int(length)
        start_ms = round(start * 1000 / sample_rate)
        end_ms = round(end * 1000 / sample_rate)
        if end_ms <= start_ms:
            end_ms = start_ms + 1
        placed.append(
            {"startSample": start, "endSample": end, "startMs": start_ms, "endMs": end_ms}
        )
        previous_end = end
    return placed


def mix_at_offsets(pieces: Sequence[tuple[int, np.ndarray]]) -> np.ndarray:
    """Sum pieces at sample offsets. Scale the whole mix when the peak would clip."""
    if not pieces:
        return np.zeros(0, dtype=np.int16)
    total = 0
    for start, samples in pieces:
        if start < 0:
            raise ValueError("Mix offset is negative.")
        total = max(total, start + int(samples.shape[0]))
    mixed = np.zeros(total, dtype=np.float64)
    for start, samples in pieces:
        mixed[start : start + len(samples)] += np.asarray(samples, dtype=np.float64)
    peak = float(np.max(np.abs(mixed))) if total else 0.0
    if peak > PEAK:
        mixed *= PEAK / peak
    return np.rint(mixed).astype(np.int16)


def render_dialogue(
    utterances: Sequence[Mapping[str, Any]],
    *,
    sample_rate: int = SAMPLE_RATE,
    threshold: int = TRIM_THRESHOLD,
) -> tuple[np.ndarray, list[dict[str, Any]], list[np.ndarray]]:
    """Trim, place, and mix. The third value is each trimmed utterance alone."""
    trimmed: list[np.ndarray] = []
    described_inputs: list[tuple[int, int, Mapping[str, Any]]] = []
    for utterance in utterances:
        audio, leading, trailing = trim_silence(np.asarray(utterance["samples"]), threshold)
        if audio.size == 0:
            raise ValueError("Utterance audio is empty after trimming silence.")
        trimmed.append(audio)
        described_inputs.append((leading, trailing, utterance))
    placed = place_utterances(
        [int(audio.size) for audio in trimmed],
        [int(utterance["gapBeforeMs"]) for utterance in utterances],
        sample_rate,
    )
    mixed = mix_at_offsets(
        [(item["startSample"], audio) for item, audio in zip(placed, trimmed, strict=True)]
    )
    described = []
    for item, (leading, trailing, source) in zip(placed, described_inputs, strict=True):
        kept = {key: value for key, value in source.items() if key != "samples"}
        described.append(
            {
                **kept,
                **item,
                "trimmedLeadingSamples": leading,
                "trimmedTrailingSamples": trailing,
                "trimmedLeadingMs": round(leading * 1000 / sample_rate),
                "trimmedTrailingMs": round(trailing * 1000 / sample_rate),
            }
        )
    return mixed, described, trimmed


def utterance_audio_name(dialogue_id: str, index: int) -> str:
    if index < 0 or index > 99:
        raise ValueError("Utterance index must fit in two digits.")
    return f"{dialogue_id}-u{index:02d}.wav"


def mix_audio_name(dialogue_id: str) -> str:
    return f"{dialogue_id}.wav"


def reference_name(dialogue_id: str) -> str:
    return f"{dialogue_id}-reference.json"


def read_pcm(path: Path, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        channels, width, rate = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
        if channels != 1 or width != 2 or rate != sample_rate:
            raise ValueError(f"Expected {sample_rate} Hz mono 16-bit WAV: {path.name}")
        frames = audio.readframes(audio.getnframes())
    return np.frombuffer(frames, dtype="<i2").copy()


def write_pcm(path: Path, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> None:
    audio = np.asarray(samples, dtype=np.int16).reshape(-1)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(audio.tobytes())


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def _selected(manifest: dict[str, Any], dialogue_ids: set[str] | None) -> list[dict[str, Any]]:
    dialogues = list(manifest["dialogues"])
    known = {dialogue["id"] for dialogue in dialogues}
    if dialogue_ids is None:
        return dialogues
    unknown = dialogue_ids - known
    if unknown:
        raise ValueError("Dialogue selection contains an unknown ID.")
    return [dialogue for dialogue in dialogues if dialogue["id"] in dialogue_ids]


def mix_directory(
    manifest_path: Path,
    utterance_dir: Path,
    output_dir: Path,
    *,
    dialogue_ids: set[str] | None = None,
) -> None:
    """Mix the utterance WAVs named `{id}-u00.wav` and write the reference files."""
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8-sig"))
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    output_dir.mkdir(parents=True, exist_ok=True)
    index_rows = []
    for dialogue in _selected(manifest, dialogue_ids):
        dialogue_id = str(dialogue["id"])
        pieces = []
        names = []
        for index, utterance in enumerate(dialogue["utterances"]):
            name = utterance_audio_name(dialogue_id, index)
            samples = read_pcm(utterance_dir / name)
            pieces.append({**utterance, "samples": samples, "audio": name})
            names.append(name)
        _mixed, described, trimmed = render_dialogue(pieces)
        for name, audio in zip(names, trimmed, strict=True):
            write_pcm(output_dir / name, audio)
        mix_name = mix_audio_name(dialogue_id)
        write_pcm(output_dir / mix_name, _mixed)
        reference = reference_name(dialogue_id)
        write_json(
            output_dir / reference,
            {
                "id": dialogue_id,
                "sampleRate": SAMPLE_RATE,
                "durationMs": max(item["endMs"] for item in described),
                "utterances": described,
            },
        )
        index_rows.append(
            {"id": dialogue_id, "mix": mix_name, "reference": reference, "utterances": names}
        )
    write_json(
        output_dir / "audio-index.json",
        {"manifestSha256": digest, "kind": "dialogue", "dialogues": index_rows},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--utterance-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--dialogue", default="", help="Comma-separated dialogue IDs to mix.")
    args = parser.parse_args()
    selected = {item.strip() for item in args.dialogue.split(",") if item.strip()} or None
    mix_directory(args.manifest, args.utterance_dir, args.output_dir, dialogue_ids=selected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
