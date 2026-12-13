"""Compare treatments of the speech level on the dialogues from speech_dialogue_mix.py.

Without a model directory the report has only levels, delay and run time. With
--model-dir it also scores the text, and with --diarization-model-dir the speaker
separation. See speech_benchmark.md.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
from fractions import Fraction
from functools import cache, partial
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import patch

import av
import numpy as np
import speech_dialogue_benchmark as dialogue
import speech_dialogue_mix as mix
import speech_dialogue_score as score
from speech_dialogue_diarize import diarize_dialogues
from speech_dialogue_mix import SAMPLE_RATE

from capture_runtime.diarization.domain.turn.models import assign_speakers
from capture_runtime.diarization.infrastructure.speaker_diarization import DIARIZATION_MODEL
from capture_runtime.speech.infrastructure import speech_level, speech_recognition

LEVELS = (0, -10, -20, -30, -35)
NOISE_DB = -50  # Against A. Leaves 15 dB above the floor at the lowest setting.
NOISE_SEED = 42  # Keep the same room across level changes.
ROOM_SECONDS = 0.5  # Reverberation of a meeting room: the echo falls 60 dB in this time.
GAP_MS = 20_000  # Leave time for several invented sentences.
A_DBFS = -22  # Leave headroom for speech peaks and overlapping turns.
WINDOW = SAMPLE_RATE  # Average over syllables for one second.
ACTIVITY = SAMPLE_RATE // 50  # Keep a pause inside a one-second window near the floor.
GATE_DBFS = -64  # Stay above the room floor and below the quietest voice.
MAX_GAIN_DB = 24  # Limit the noise carried up with distant speech.
PEAK = 0.98  # Leave room for PCM rounding.
HIGH_PASS = "f=80"  # Reject rumble before measuring level.
# About a second of lookahead for short replies. Without b=1 the gain returns to one
# at the start and the end, and a quiet last turn stays quiet.
DYNAMIC = "f=250:g=9:m=20:b=1"
LOUDNESS = "I=-20:TP=-2:LRA=7"  # Narrow the range in one pass with true peak headroom.
FILTERS = {
    "dynaudnorm": [("highpass", HIGH_PASS), ("dynaudnorm", DYNAMIC)],
    "loudnorm": [("loudnorm", LOUDNESS)],
}
TREATMENTS = ("none", "gain", "speechnorm", *FILTERS)  # speechnorm is the runtime's own.
MEANS = {"ADbfs", "BDbfs", "noiseDbfs", "delaySamples"}
SHARES = (
    ("cer", "errors", "characters"),
    ("bCer", "bErrors", "bCharacters"),
    ("untreatedError", "untreatedWrong", "scoredWords"),
    ("treatedError", "treatedWrong", "scoredWords"),
)
PERCENT = {share for share, _, _ in SHARES}
TABLES = {
    "Levels in dBFS, delay before correction, run time": [
        "ADbfs",
        "BDbfs",
        "noiseDbfs",
        "delaySamples",
        "treatmentMs",
    ],
    "Character errors": ["cer", "characters", "deletions", "insertions", "substitutions"],
    "Speaker B": ["bCer", "bLost", "bCharacters"],
    "Text in gaps": ["gapCharacters", "gapMs"],
    "Recordings with the same text as none": ["identical"],
    "Words with the wrong speaker": ["untreatedError", "treatedError", "scoredWords"],
}


def check_filters(names):
    required = {key for name in names for key, _ in FILTERS.get(name, [])}
    if required:
        required.update(("abuffer", "aresample", "aformat", "abuffersink"))
    required.update({speech_level.LEVEL_FILTER} & set(names))
    missing = required - av.filter.filters_available
    if missing:
        raise RuntimeError("PyAV's FFmpeg lacks filters: " + ", ".join(sorted(missing)))


def filtered(audio, name):
    graph = av.filter.Graph()
    source = graph.add(
        "abuffer",
        f"time_base=1/{SAMPLE_RATE}:sample_rate={SAMPLE_RATE}:sample_fmt=flt:channel_layout=mono",
    )
    tail = source
    for key, options in [
        *FILTERS[name],
        ("aresample", str(SAMPLE_RATE)),
        ("aformat", "sample_fmts=flt:channel_layouts=mono"),
    ]:
        node = graph.add(key, options)
        tail.link_to(node)
        tail = node
    sink = graph.add("abuffersink")
    tail.link_to(sink)
    graph.configure()
    pieces = []
    # Drain as we go. One long dialogue at loudnorm's internal rate can fill memory.
    for offset in range(0, len(audio), 1024):
        frame = av.AudioFrame.from_ndarray(
            audio[None, offset : offset + 1024], format="flt", layout="mono"
        )
        frame.sample_rate = SAMPLE_RATE
        frame.time_base = Fraction(1, SAMPLE_RATE)
        frame.pts = offset
        source.push(frame)
        while True:
            try:
                pieces.append(sink.pull().to_ndarray().ravel())
            except av.error.BlockingIOError:
                break
    source.push(None)
    while True:
        try:
            pieces.append(sink.pull().to_ndarray().ravel())
        except av.error.EOFError:
            break
    return np.concatenate(pieces)


@cache
def delay_samples(name):
    if name not in FILTERS:
        return 0
    # Buffering latency can disappear on flush. Correct only residual sample displacement.
    probe = np.zeros(8 * SAMPLE_RATE, dtype=np.float32)
    middle = len(probe) // 2
    probe[middle] = 0.5
    response = filtered(probe, name)
    if not np.any(response):
        raise ValueError(f"{name} lost the timing impulse")
    return int(np.argmax(np.abs(response))) - middle


def window_gain(audio):
    starts = np.arange(0, len(audio), WINDOW)
    lengths = np.diff(np.append(starts, len(audio)))
    frames = np.arange(0, len(audio), ACTIVITY)
    sizes = np.diff(np.append(frames, len(audio)))
    energy = np.add.reduceat(audio.astype(float) ** 2, frames)
    active = energy > sizes * 10 ** (GATE_DBFS / 10)
    groups = starts // ACTIVITY
    counts = np.add.reduceat(sizes * active, groups)
    speech = np.add.reduceat(energy * active, groups)
    rms = np.sqrt(speech / np.maximum(counts, 1))
    target = 10 ** (A_DBFS / 20)
    gains = np.clip(target / np.maximum(rms, 1e-10), 1, 10 ** (MAX_GAIN_DB / 20))
    gains[counts == 0] = 1
    peaks = np.maximum.reduceat(np.abs(audio), starts)
    gains = np.minimum(gains, PEAK / np.maximum(peaks, 1e-10))
    # Ramp inside each active window. A floor-only neighbour stays at unity.
    edges = np.minimum(gains[:-1], gains[1:])
    left = np.r_[gains[0], edges]
    right = np.r_[edges, gains[-1]]
    # Fade on the speech side so gain never spills into an inactive frame.
    envelope = np.r_[active[0], active[:-1] & active[1:], active[-1]]
    output = audio.copy()
    for start, length, low, gain, high in zip(starts, lengths, left, gains, right, strict=True):
        block = output[start : start + length]
        samples = np.arange(length)
        ramp = np.interp(samples, [0, length / 2, length], [low, gain, high])
        first = start // ACTIVITY
        stop = first + WINDOW // ACTIVITY + 1
        weights = envelope[first:stop]
        fade = np.interp(samples, np.arange(len(weights)) * ACTIVITY, weights)
        block *= 1 + (ramp - 1) * fade
    return output


def treat(audio, name):
    if name == "none":
        return audio
    if name == "gain":
        return window_gain(audio)
    if name == "speechnorm":
        return speech_level.raise_quiet_speech(audio)
    shift = delay_samples(name)
    # Finish the last analysis frame so a partial flush cannot lose the last word.
    frame = SAMPLE_RATE // 4 if name == "dynaudnorm" else SAMPLE_RATE // 10
    tail = max(0, shift)
    tail += -(len(audio) + tail) % frame
    result = filtered(np.pad(audio, (0, tail)) if tail else audio, name)
    if not np.isfinite(result).all():
        raise ValueError(f"{name} produced non-finite samples")
    difference = len(result) - len(audio) - tail
    if abs(difference) > abs(shift) + 1:
        raise ValueError(f"{name} changed duration by {difference} samples")
    if shift < 0:
        result = np.pad(result, (-shift, 0))
    else:
        result = result[shift:]
    if len(result) < len(audio):
        result = np.pad(result, (0, len(audio) - len(result)))
    return result[: len(audio)]


def rms(samples):
    return float(np.sqrt(np.mean(np.square(samples, dtype=float))))


def in_room(clip):
    """The clip with as much echo as direct sound, as from across a room. Keeps its length."""
    times = np.arange(int(ROOM_SECONDS * SAMPLE_RATE)) / SAMPLE_RATE
    echo = np.random.default_rng(NOISE_SEED).standard_normal(len(times))
    echo *= 10 ** (-3 * times / ROOM_SECONDS)
    echo /= np.sqrt(np.sum(echo**2))
    size = len(clip) + len(echo)
    heard = np.fft.irfft(np.fft.rfft(clip, size) * np.fft.rfft(echo, size), size)
    return (clip + heard[: len(clip)]).astype(np.float32)


def recording(item, kind, level, noise_db=NOISE_DB, room=False):
    turns = item["utterances"]
    clips = [mix.read_pcm(path).astype(np.float32) for path in item["utterancePaths"]]
    if room:
        clips = [
            in_room(clip) if turn["speaker"] == "B" else clip
            for clip, turn in zip(clips, turns, strict=True)
        ]
    gaps = [turn["gapBeforeMs"] for turn in turns]
    if kind == "long":
        gaps = [0] + [GAP_MS] * (len(turns) - 1)
    places = mix.place_utterances(list(map(len, clips)), gaps)
    timed = [
        {**turn, **place, "gapBeforeMs": gap}
        for turn, place, gap in zip(turns, places, gaps, strict=True)
    ]
    # Match each voice's pooled RMS before attenuation. Preserve differences within a voice.
    gains = {}
    for speaker, db in (("A", A_DBFS), ("B", A_DBFS + level)):
        voice = [x for x, t in zip(clips, turns, strict=True) if t["speaker"] == speaker]
        gains[speaker] = 10 ** (db / 20) / rms(np.concatenate(voice))
    rng = np.random.default_rng(NOISE_SEED)
    audio = rng.standard_normal(max(t["endSample"] for t in timed), dtype=np.float32)
    audio *= 10 ** ((A_DBFS + noise_db) / 20) / rms(audio)
    for clip, turn in zip(clips, timed, strict=True):
        audio[turn["startSample"] : turn["endSample"]] += clip * gains[turn["speaker"]]
    audio /= max(1, float(np.max(np.abs(audio))) / PEAK)
    return audio, timed


def intervals(turns):
    return [(a["endMs"], b["startMs"]) for a, b in pairwise(turns) if b["startMs"] > a["endMs"]]


def gap_characters(words, turns):
    gaps = intervals(turns)
    return sum(
        len(score.normalize(word["text"]))
        for word in words
        if any(2 * start <= word["startMs"] + word["endMs"] < 2 * end for start, end in gaps)
    )


def levels(audio, turns):
    # Exclude overlap so A cannot mask B in the level check.
    spans = {"A": [], "B": [], "noise": []}
    for index, turn in enumerate(turns):
        start, end = turn["startSample"], turn["endSample"]
        if index:
            previous = turns[index - 1]["endSample"]
            if previous < start:
                spans["noise"].append(audio[previous:start])
            start = max(start, previous)
        if index + 1 < len(turns):
            end = min(end, turns[index + 1]["startSample"])
        if end > start:
            spans[turn["speaker"]].append(audio[start:end])
    readings = {}
    for key, parts in spans.items():
        value = rms(np.concatenate(parts)) if parts else 0
        readings[key + "Dbfs"] = round(float(20 * np.log10(value)), 2) if value else None
    return readings


def edits(reference, hypothesis):
    """Levenshtein counts with diagonal first on ties, as in matched_positions."""
    ref, hyp = score.normalize(reference), score.normalize(hypothesis)
    # Keep just one row of (cost, deletions, insertions, substitutions).
    previous = [(i, 0, i, 0) for i in range(len(hyp) + 1)]
    for i, expected in enumerate(ref, 1):
        row = [(i, i, 0, 0)]
        for j, heard in enumerate(hyp, 1):
            cost, d, ins, s = previous[j - 1]
            change = int(expected != heard)
            best = (cost + change, d, ins, s + change)
            cost, d, ins, s = previous[j]
            if cost + 1 < best[0]:
                best = (cost + 1, d + 1, ins, s)
            cost, d, ins, s = row[-1]
            if cost + 1 < best[0]:
                best = (cost + 1, d, ins + 1, s)
            row.append(best)
        previous = row
    cost, deleted, inserted, replaced = previous[-1]
    return {
        "characters": len(ref),
        "errors": cost,
        "deletions": deleted,
        "insertions": inserted,
        "substitutions": replaced,
    }


def quiet_errors(words, turns):
    """Errors in B's turns, each turn aligned alone with the words timed in it."""
    heard = [""] * len(turns)
    for word in words:
        owner = score.word_owner(word, turns)
        if owner is not None:
            heard[owner] += word["text"]
    counts = [
        edits(turn["text"], text)
        for turn, text in zip(turns, heard, strict=True)
        if turn["speaker"] == "B"
    ]
    return sum(item["errors"] for item in counts), sum(item["characters"] for item in counts)


def quiet_lost(text, turns):
    """Characters of B that one alignment of the whole text does not keep. Needs no times."""
    kept = score.aligned_kept([turn["text"] for turn in turns], text)
    return sum(
        row.count(False) for row, turn in zip(kept, turns, strict=True) if turn["speaker"] == "B"
    )


def wrong_speakers(words, turns, result):
    labels = assign_speakers(
        [(word["startMs"], word["endMs"]) for word in words],
        result.exclusive_turns,
        result.turns,
    )
    stats = score.word_speaker_accuracy(words, [label.speaker for label in labels], turns)
    return stats["total"] - stats["correct"], stats["total"]


def diarize(args, directory, digest, names):
    index = {
        "kind": "dialogue",
        "manifestSha256": digest,
        "dialogues": [{"id": name, "mix": name + ".wav"} for name in names],
    }
    mix.write_json(directory / "audio-index.json", index)
    path = directory / "turns.json"
    if args.diarization_python:
        subprocess.run(
            [
                args.diarization_python,
                Path(__file__).with_name("speech_dialogue_diarize.py"),
                "--audio-dir",
                directory,
                "--model-dir",
                args.diarization_model_dir,
                "--output",
                path,
            ],
            check=True,
        )
    else:
        mix.write_json(path, diarize_dialogues(directory, args.diarization_model_dir))
    results = dialogue.load_diarization(path, digest)
    for result in results.values():
        if result.model != DIARIZATION_MODEL:
            raise RuntimeError("Unexpected diarization model.")
    return results


def treated_chunks(audio, name, untreated_cuts):
    """What the runtime does before recognition, with the treatment of this name.

    A treatment changes which 100 ms are the quietest, so it also moves the cuts, and a
    moved cut alone can cost a turn. The runtime cuts where the untreated audio is quiet.
    """
    treated = treat(audio, name)
    cuts = speech_recognition._split_audio(audio if untreated_cuts else treated)
    return treated, [(start, treated[start : start + len(chunk)]) for start, chunk in cuts]


def recognize(args, adapter, directory, turns, rows):
    heard = {}
    baseline = None
    for row in rows:
        name = row["treatment"]
        # Like the runtime, treat the decoded recording, not audio that is then written as PCM.
        treatment = partial(treated_chunks, name=name, untreated_cuts=args.untreated_cuts)
        with patch.object(speech_recognition, "_raised_chunks", treatment):
            result = adapter.transcribe(directory / "none.wav", should_cancel=lambda: False)
        dialogue.expect_speech(result.device, result.model, args)
        words = heard[name] = dialogue.word_records(dialogue.worker_result(result))
        text = "".join(segment.text for segment in result.segments)
        if name == "none":
            baseline = text
        errors, characters = quiet_errors(words, turns)
        row.update(
            edits("".join(turn["text"] for turn in turns), text),
            model=result.model,
            device=result.device,
            warning=result.warning,
            bErrors=errors,
            bCharacters=characters,
            bLost=quiet_lost(text, turns),
            gapCharacters=gap_characters(words, turns),
            gapMs=sum(end - start for start, end in intervals(turns)),
            identical=int(text == baseline),
            text=text,
        )
    return heard


def separate(args, directory, turns, rows, heard, digest):
    """Score the same words under the turns of the untreated and of the treated audio."""
    results = diarize(args, directory, digest, list(heard))
    for row in rows:
        words, result = heard[row["treatment"]], results[row["treatment"]]
        wrong, total = wrong_speakers(words, turns, results["none"])
        row.update(
            diarizationModel=result.model,
            diarizationDevice=result.device,
            diarizationWarnings=list(result.warnings),
            scoredWords=total,
            untreatedWrong=wrong,
            treatedWrong=wrong_speakers(words, turns, result)[0],
        )


def measure_recording(args, item, kind, level, adapter, digest):
    audio, turns = recording(item, kind, level, args.noise_db, args.room)
    rows = []
    with tempfile.TemporaryDirectory(prefix="speech-level-") as temp:
        directory = Path(temp)
        for name in args.treatments:
            delay = delay_samples(name)
            start = time.perf_counter()
            output = treat(audio, name)
            elapsed = time.perf_counter() - start
            if adapter is not None:
                # The recognizer treats none.wav itself. The speaker separation reads each file.
                pcm = np.rint(output * 32768).clip(-32768, 32767).astype(np.int16)
                mix.write_pcm(directory / (name + ".wav"), pcm)
            rows.append(
                {
                    "dialogue": item["id"],
                    "recording": kind,
                    "bDb": level,
                    "treatment": name,
                    "delaySamples": delay,
                    "treatmentMs": round(elapsed * 1000, 4),
                    **levels(output, turns),
                }
            )
        if adapter is not None:
            heard = recognize(args, adapter, directory, turns, rows)
            if args.diarization_model_dir:
                separate(args, directory, turns, rows, heard, digest)
    return rows


def pooled(rows):
    """Add up the dialogues of each recording kind, level and treatment."""
    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["recording"], row["bDb"], row["treatment"]), []).append(row)
    pools = []
    for (kind, level, name), members in groups.items():
        pool = {"recording": kind, "bDb": level, "treatment": name, "dialogues": len(members)}
        for key in members[0]:
            values = [member.get(key) for member in members]
            if key in pool or any(type(value) not in (int, float) for value in values):
                continue
            total = sum(values)
            pool[key] = round(total / len(values), 2) if key in MEANS else total
        for share, part, whole in SHARES:
            if pool.get(whole):
                pool[share] = pool[part] / pool[whole]
        pools.append(pool)
    return pools


def table_line(cells):
    return "| " + " | ".join(map(str, cells)) + " |"


def markdown(report):
    lines = [
        "# Speech levels",
        "",
        "One line adds up the dialogues of a recording kind, level and treatment. B is the voice "
        "whose level changes. CER uses normalized characters. B's CER aligns each turn with the "
        "words timed in it; its lost characters come from one alignment of the whole text and "
        "need no times. Text in gaps counts words whose middle lies between two turns. Speaker "
        "errors compare the same words under the turns of the untreated and the treated audio.",
        "",
    ]
    pools = pooled(report["rows"])
    for title, metrics in TABLES.items():
        if metrics[0] not in pools[0]:
            continue
        columns = ["recording", "bDb", "treatment", "dialogues", *metrics]
        lines.extend(["## " + title, "", table_line(columns), table_line(["---"] * len(columns))])
        for pool in pools:
            cells = [pool.get(key, "—") for key in columns]
            for index, key in enumerate(columns):
                if key in PERCENT and cells[index] != "—":
                    cells[index] = dialogue.percent(cells[index])
            lines.append(table_line(cells))
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest", type=Path, default=Path(__file__).with_name("speech_dialogue_manifest.json")
    )
    parser.add_argument("--audio-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dialogue", type=dialogue.parse_ids, default="", help="Comma-separated")
    parser.add_argument("--levels", nargs="+", type=int, choices=LEVELS, default=LEVELS)
    kinds = ("planned", "long")
    parser.add_argument("--recordings", nargs="+", choices=kinds, default=kinds)
    parser.add_argument("--treatments", nargs="+", choices=TREATMENTS, default=TREATMENTS)
    parser.add_argument("--noise-db", type=int, default=NOISE_DB, help="Room noise against A")
    parser.add_argument("--room", action="store_true", help="Put B across a room with an echo")
    parser.add_argument(
        "--untreated-cuts", action="store_true", help="Cut where the untreated audio is quiet"
    )
    parser.add_argument("--model-dir", type=Path)
    models = ("tea-asr-1.1-mini", "tea-asr-1.1")
    parser.add_argument("--model", choices=models, default=models[0])
    parser.add_argument("--diarization-model-dir", type=Path)
    parser.add_argument("--diarization-python", type=Path)
    parser.set_defaults(allow_subset=True, device="cuda")
    args = parser.parse_args()
    if args.diarization_model_dir and not args.model_dir:
        parser.error("The speaker separation is scored on recognized words: give --model-dir.")
    paths = [args.output_dir / ("speech-level." + ext) for ext in ("json", "md")]
    if any(path.exists() for path in paths):
        parser.error("Choose a new output directory. A speech level report already exists.")
    if args.model_dir:
        args.treatments = list(dict.fromkeys(["none", *args.treatments]))
    check_filters(args.treatments)
    _, items, digest = dialogue.load_inputs(args)
    adapter = None
    if args.model_dir:
        adapter = dialogue.build_adapter(args, dialogue.BoundaryDecoder())
        adapter.word_timestamps = True
    rows: list[dict[str, Any]] = []
    for item in items:
        for kind in args.recordings:
            for level in args.levels:
                rows.extend(measure_recording(args, item, kind, level, adapter, digest))
                print(item["id"], kind, level, flush=True)
    report = {
        "manifestSha256": digest,
        "noiseDb": args.noise_db,
        "room": args.room,
        "untreatedCuts": args.untreated_cuts,
        "rows": rows,
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    dialogue.write_once(paths[0], json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    dialogue.write_once(paths[1], markdown(report))


if __name__ == "__main__":
    main()
