"""Measure stretches with speech but no recognized word on saved dialogue mixes.

Two detectors look for them: the recording's own frame energy, and the speaker
turns of the diarization worker. The turns on changed audio need a run of
`speech_dialogue_diarize.py` on the files that `--write-variants` writes.
"""

from __future__ import annotations

import argparse
import json
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from itertools import groupby, product
from pathlib import Path
from typing import Any

import numpy as np
from speech_dialogue_mix import (
    SAMPLE_RATE,
    mix_at_offsets,
    mix_audio_name,
    read_pcm,
    write_json,
    write_pcm,
)
from speech_dialogue_score import aligned_kept

FRAME_MS = 20
MARGIN_MS = 100
SAMPLES_PER_MS = SAMPLE_RATE // 1000
MINIMUM_MS = (1000, 1500, 2000, 3000, 5000)
SHARES = (50, 70)
SEED = 557
INSERT_MS = 5000
INSERTED_KINDS = ("hum", "clicks", "tone", "breathing", "laughter", "babble")
BABBLE_VOICES = 8
NOTE = (
    "All variants reuse clean recognition and timing. Noise may change recognition. "
    "B uses stitched rows as a proxy and can hide gaps inside sentences. "
    "C has only reference times and is excluded. "
    "D has reference turns, so its turn detector is measured on clean audio only."
)
type Span = tuple[int, int]
type Record = dict[str, Any]


def frame_energy(samples: np.ndarray) -> np.ndarray:
    width = FRAME_MS * SAMPLES_PER_MS
    frames = samples[: len(samples) // width * width].reshape(-1, width)
    return np.sqrt(np.mean(np.square(frames, dtype=float), axis=1))


def active_frames(levels: np.ndarray) -> np.ndarray:
    if not levels.size:
        return levels > 0
    low, high = np.percentile(levels, [10, 90])
    # A silent floor needs a lower bound relative to the louder speech.
    return levels > max(min(low * 1.5, high * 0.8), high * 0.1)


def union(spans: list[Span]) -> list[Span]:
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def gaps(spans: list[Span], length: int) -> Iterator[Span]:
    cursor = 0
    for start, end in union(spans):
        if start > cursor:
            yield cursor, min(start, length)
        cursor = max(cursor, end)
        if cursor >= length:
            return
    if cursor < length:
        yield cursor, length


def _windows(active: np.ndarray, width: int, percent: int) -> Iterator[Span]:
    counts = np.concatenate(([0], np.cumsum(active)))
    valid = (counts[width:] - counts[:-width]) * 100 >= width * percent
    start = end = -1
    for index in np.flatnonzero(valid).tolist():
        stop = index + width
        if start < 0 or index > end:
            if start >= 0:
                yield start, end
            start, end = index, stop
        elif (counts[stop] - counts[start]) * 100 >= (stop - start) * percent:
            # Two overlapping windows can share all their loud frames.
            end = stop
        elif index == end:
            yield start, end
            start, end = index, stop
    if start >= 0:
        yield start, end


def _word_spans(words: list[Record]) -> list[Span]:
    return [(w["startMs"] - MARGIN_MS, w["endMs"] + MARGIN_MS) for w in words]


def stretches(active: np.ndarray, words: list[Record], minimum_ms: int, percent: int) -> list[Span]:
    alarms = []
    for left, right in gaps(_word_spans(words), len(active) * FRAME_MS):
        first = (left + FRAME_MS - 1) // FRAME_MS
        available = active[first : right // FRAME_MS]
        for start, end in _windows(available, minimum_ms // FRAME_MS, percent):
            alarms.append(((first + start) * FRAME_MS, (first + end) * FRAME_MS))
    return alarms


def turn_stretches(
    turns: list[Record], words: list[Record], length_ms: int, minimum_ms: int
) -> list[Span]:
    """Stretches of the union of all speakers' turns that no word touches."""
    unspoken = gaps([(t["startMs"], t["endMs"]) for t in turns], length_ms)
    free = gaps([*unspoken, *_word_spans(words)], length_ms)
    return [(start, end) for start, end in free if end - start >= minimum_ms]


def lost_parts(dialogue: Record) -> list[Span]:
    turns = dialogue["utterances"]
    rows = sorted(dialogue["rows"], key=lambda r: (r["startMs"], r["endMs"]))
    kept = aligned_kept([t["text"] for t in turns], "".join(r["text"] for r in rows))
    parts = []
    for turn, marks in zip(turns, kept, strict=True):
        start = turn["startMs"]
        duration = turn["endMs"] - start
        offset = 0
        for recognized, run in groupby(marks):
            stop = offset + len(list(run))
            if not recognized:
                left = start + round(duration * offset / len(marks))
                right = start + round(duration * stop / len(marks))
                parts.append((left, right))
            offset = stop
    return parts


def sounds_with_alarm(alarms: list[Span], sounds: Sequence[Span]) -> int:
    return sum(any(a < end and b > start for a, b in alarms) for start, end in sounds)


def _shared(span: Span, others: list[Span]) -> int:
    return sum(max(0, min(span[1], b) - max(span[0], a)) for a, b in others)


def _chance_starts(windows: list[Span], sounds: Sequence[Span], minimum: int, total: int) -> int:
    # Each sound lasts longer than half of N. A midpoint in a gap of at most
    # half of N also puts at least half the alarm on the two surrounding sounds.
    half = minimum // 2
    blocked: list[Span] = []
    for a, b in sounds:
        if blocked and a - half - blocked[-1][1] <= half:
            blocked[-1] = (blocked[-1][0], b - half)
        else:
            blocked.append((a - half, b - half))
    allowed = list(gaps([(a * SAMPLES_PER_MS, b * SAMPLES_PER_MS) for a, b in blocked], total))
    hits = union([((a - minimum) * SAMPLES_PER_MS, b * SAMPLES_PER_MS) for a, b in windows])
    return sum(_shared(span, allowed) for span in hits)


def matching(
    alarms: list[Span], lost: list[Span], samples: int, minimum: int, sounds: Sequence[Span] = ()
) -> Record:
    """Judge each alarm; one that lies mostly on an inserted sound never counts as true."""
    coverage = union(lost)
    eligible = [(a, b) for a, b in coverage if b - a >= 1000]
    strict_hits = set()
    listening = []
    pointing = []
    for start, end in alarms:
        shared = _shared((start, end), coverage)
        on_sound = _shared((start, end), list(sounds)) * 2 >= end - start
        if not on_sound:
            pointing.append((start, end))
        strict = shared * 2 >= end - start and not on_sound
        if strict:
            strict_hits.update(i for i, (a, b) in enumerate(eligible) if a < end and b > start)
        listening.append(
            {
                "startMs": start,
                "endMs": end,
                "lostMs": shared,
                "strict": strict,
                "onSound": on_sound,
            }
        )
    result: Record = {
        "alarms": listening,
        "samples": samples,
        "starts": max(0, samples - minimum * SAMPLES_PER_MS),
        "eligible": len(eligible),
        "missesStrict": len(eligible) - len(strict_hits),
        "shortParts": len(coverage) - len(eligible),
        "sounds": len(sounds),
        "soundsWithAlarm": sounds_with_alarm(alarms, sounds),
    }
    for tolerance, suffix in ((2000, ""), (5000, "5s")):
        windows = [(a - tolerance, b + tolerance) for a, b in eligible]
        for alarm, (start, end) in zip(listening, alarms, strict=True):
            alarm["true" + suffix] = not alarm["onSound"] and any(
                a <= end and b >= start for a, b in windows
            )
        result["misses" + suffix] = sum(
            not any(a <= end and b >= start for start, end in pointing) for a, b in windows
        )
        result["trueStarts" + suffix] = _chance_starts(windows, sounds, minimum, result["starts"])
    return result


def _unit(sound: np.ndarray) -> np.ndarray:
    return sound / np.sqrt(np.mean(sound**2))


def _band_noise(size: int, rng: np.random.Generator) -> np.ndarray:
    spectrum = np.fft.rfft(rng.standard_normal(size))
    hz = np.fft.rfftfreq(size, 1 / SAMPLE_RATE)
    spectrum[(hz < 300) | (hz > 3400)] = 0
    return np.fft.irfft(spectrum, n=size)


def _laughter(time: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Short voiced bursts of falling pitch with an open vowel's resonances and breath between."""
    breath = _unit(_band_noise(len(time), rng))
    position = time * rng.uniform(4, 5.5) % 1
    burst = np.where(position < 0.5, np.sin(2 * np.pi * position), 0)
    pitch = rng.uniform(280, 360) * (1 - 0.06 * time)
    phase = 2 * np.pi * np.cumsum(pitch) / SAMPLE_RATE
    voice = np.zeros(len(time))
    for harmonic in range(1, 12):
        hz = harmonic * pitch
        resonance = 1 / (1 + ((hz - 900) / 300) ** 2) + 0.4 / (1 + ((hz - 2600) / 400) ** 2)
        voice += resonance * np.sin(harmonic * phase)
    return _unit(_unit(voice) * burst + 0.15 * breath)


def _babble(samples: np.ndarray, size: int, rng: np.random.Generator) -> np.ndarray:
    """Excerpts of the recording itself on top of each other, so no voice stands out."""
    starts = rng.integers(0, max(1, len(samples) - size), BABBLE_VOICES)
    voices = [np.resize(samples[start : start + size], size) for start in starts]
    return _unit(np.sum(voices, axis=0, dtype=float))


def _gap_sound(kind: str, size: int, rng: np.random.Generator) -> np.ndarray:
    time = np.arange(size) / SAMPLE_RATE
    if kind == "laughter":
        return _laughter(time, rng)
    if kind == "breathing":
        noise = _band_noise(size, rng)
        return _unit(noise * (1 - np.cos(2 * np.pi * rng.uniform(2, 6) * time)))
    if kind != "clicks":
        frequency = 60 if kind == "hum" else 880
        return np.sqrt(2) * np.sin(2 * np.pi * frequency * time + rng.uniform(0, 2 * np.pi))
    sound = np.zeros(size)
    offset = 0
    while offset < size:
        click = sound[offset : offset + SAMPLE_RATE // 25]
        click[:] = rng.standard_normal(len(click)) * np.exp(-time[: len(click)] / 0.012)
        offset += int(rng.uniform(0.06, 0.16) * SAMPLE_RATE)
    return _unit(sound)


def variants(samples: np.ndarray, turns: list[Record]) -> Iterator[tuple[str, np.ndarray]]:
    rng = np.random.default_rng(SEED)
    audio = samples.astype(float)
    rms = np.sqrt(np.mean(audio**2))
    yield "clean", audio
    yield "gain -20 dB", audio * 0.1
    noise = rng.standard_normal(len(audio))
    noise *= rms / np.sqrt(np.mean(noise**2))
    for snr in (20, 10):
        yield f"SNR {snr} dB", audio + noise * 10 ** (-snr / 20)
    speech = [(t["startMs"] * SAMPLES_PER_MS, t["endMs"] * SAMPLES_PER_MS) for t in turns]
    for kind in ("hum", "clicks", "tone"):
        mixed = audio.copy()
        for start, end in gaps(speech, len(audio)):
            mixed[start:end] += rms * _gap_sound(kind, end - start, rng)
        yield kind, mixed


def _shift(start: int, end: int, cuts: list[int]) -> Iterator[Span]:
    offset = bisect_right(cuts, start) * INSERT_MS
    for cut in cuts:
        if start < cut < end:
            yield start + offset, cut + offset
            start = cut
            offset += INSERT_MS
    yield start + offset, end + offset


def _shift_item(item: Record, cuts: list[int]) -> Iterator[Record]:
    parts = list(_shift(item["startMs"], item["endMs"], cuts))
    longest = max(parts, key=lambda span: span[1] - span[0])
    for part in parts:
        shifted = {**item, "startMs": part[0], "endMs": part[1]}
        if part != longest and "text" in item:
            shifted["text"] = ""
        yield shifted


def _cuts(turns: list[Record]) -> list[int]:
    # Wait for overlapping speech to finish before inserting silence.
    cuts = []
    end = 0
    for index, turn in enumerate(turns, 1):
        end = max(end, turn["endMs"])
        if index % 3:
            continue
        for following in turns[index:]:
            if following["startMs"] >= end:
                break
            end = max(end, following["endMs"])
        if not cuts or cuts[-1] != end:
            cuts.append(end)
    return cuts


def inserted_sounds(samples: np.ndarray, dialogue: Record, kind: str) -> tuple[np.ndarray, Record]:
    cuts = _cuts(dialogue["utterances"])
    shifted = dict(dialogue)
    shifted["lost"] = [part for a, b in dialogue.get("lost", []) for part in _shift(a, b, cuts)]
    for key in ("utterances", "words", "rows"):
        if dialogue.get(key):
            shifted[key] = [part for item in dialogue[key] for part in _shift_item(item, cuts)]
    starts = [cut + index * INSERT_MS + 500 for index, cut in enumerate(cuts)]
    shifted["sounds"] = [(start, start + INSERT_MS - 1000) for start in starts]
    rng = np.random.default_rng(SEED)
    rms = np.sqrt(np.mean(np.square(samples, dtype=float)))
    chunks = []
    cursor = 0
    for cut in cuts:
        stop = cut * SAMPLES_PER_MS
        pause = np.zeros(INSERT_MS * SAMPLES_PER_MS)
        sound = pause[SAMPLE_RATE // 2 : -SAMPLE_RATE // 2]
        if kind == "babble":
            sound[:] = rms * _babble(samples, len(sound), rng)
        else:
            sound[:] = rms * _gap_sound(kind, len(sound), rng)
        chunks.extend((samples[cursor:stop], pause))
        cursor = stop
    return np.concatenate([*chunks, samples[cursor:]]), shifted


def _trials(samples: np.ndarray, dialogue: Record) -> Iterator[tuple[str, np.ndarray, Record]]:
    for name, audio in variants(samples, dialogue["utterances"]):
        yield name, audio, dialogue
    for kind in INSERTED_KINDS:
        audio, shifted = inserted_sounds(samples, dialogue, kind)
        yield f"inserted {kind}", audio, shifted


def variant_id(dialogue_id: str, variant: str) -> str:
    return f"{dialogue_id}--{variant.replace(' ', '-')}"


def _read_mix(dialogue: Record, audio_dir: Path) -> np.ndarray:
    samples = read_pcm(audio_dir / mix_audio_name(dialogue["id"]))
    if round(len(samples) / SAMPLES_PER_MS) != max(t["endMs"] for t in dialogue["utterances"]):
        raise ValueError(f"Mix duration differs from report for {dialogue['id']}.")
    return samples


def write_variants(report: Record, audio_dir: Path, output_dir: Path) -> None:
    """Write every changed mix with the index that the diarization script reads."""
    index = []
    for dialogue in report["conditions"]["A"]["dialogues"]:
        for variant, audio, _ in _trials(_read_mix(dialogue, audio_dir), dialogue):
            if variant != "clean":
                name = variant_id(dialogue["id"], variant)
                write_pcm(output_dir / mix_audio_name(name), mix_at_offsets([(0, audio)]))
                index.append({"id": name, "mix": mix_audio_name(name)})
    write_json(
        output_dir / "audio-index.json",
        {"kind": "dialogue", "manifestSha256": report["manifestSha256"], "dialogues": index},
    )


def _detections(
    audio: np.ndarray, words: list[Record], turns: list[Record] | None
) -> Iterator[tuple[str, int, int | None, list[Span]]]:
    active = active_frames(frame_energy(audio))
    for minimum, share in product(MINIMUM_MS, SHARES):
        yield "energy", minimum, share, stretches(active, words, minimum, share)
    if turns is not None:
        length = len(audio) // SAMPLES_PER_MS
        for minimum in MINIMUM_MS:
            yield "turns", minimum, None, turn_stretches(turns, words, length, minimum)


def _measure_dialogue(
    dialogue: Record, samples: np.ndarray, timing: str, variant_turns: Record
) -> Iterator[Record]:
    turns = dialogue["utterances"]
    dialogue = {**dialogue, "lost": lost_parts(dialogue)}
    for variant, audio, trial in _trials(samples, dialogue):
        speakers = variant_turns.get(variant_id(dialogue["id"], variant))
        if variant == "clean":
            speakers = dialogue.get("turns")
        for detector, minimum, share, alarms in _detections(audio, trial[timing], speakers):
            result = matching(alarms, trial["lost"], len(audio), minimum, trial.get("sounds", ()))
            for alarm in result["alarms"]:
                alarm["dialogue"] = dialogue["id"]
            yield {
                "setting": (variant, detector, minimum, share),
                "shortReplies": sum(t["missing"] and t["durationMs"] < minimum for t in turns),
                **result,
            }


def summarize(results: list[Record]) -> Record:
    alarms = [alarm for result in results for alarm in result["alarms"]]
    total = len(alarms)
    eligible = sum(r["eligible"] for r in results)
    samples = sum(r["samples"] for r in results)
    seconds = samples / SAMPLE_RATE
    summary: Record = {
        "seconds": seconds,
        "eligible": eligible,
        "shortParts": sum(r["shortParts"] for r in results),
        "shortReplies": sum(r["shortReplies"] for r in results),
        "sounds": sum(r["sounds"] for r in results),
        "soundsWithAlarm": sum(r["soundsWithAlarm"] for r in results),
        "alarmsPerHour": total * 3600 / seconds,
        "alarms": alarms,
    }
    for flag, suffix in (("true", ""), ("true5s", "5s"), ("strict", "Strict")):
        true = sum(a[flag] for a in alarms)
        misses = sum(r["misses" + suffix] for r in results)
        summary["trueAlarms" + suffix] = true
        summary["falseAlarms" + suffix] = total - true
        summary["misses" + suffix] = misses
        summary["precision" + suffix] = true / total if total else None
        summary["recall" + suffix] = (eligible - misses) / eligible if eligible else None
        if flag != "strict":
            starts = sum(r["starts"] for r in results)
            hits = sum(r["trueStarts" + suffix] for r in results)
            summary["chance" + suffix] = hits / starts if starts else None
    return summary


def _variant_turns(diarization: Record | None, digest: str) -> Record:
    if diarization is None:
        return {}
    if diarization["manifestSha256"] != digest:
        raise ValueError("Diarization and report use different manifests.")
    return {name: payload["turns"] for name, payload in diarization["dialogues"].items()}


def measure(report: Record, audio_dir: Path, diarization: Record | None = None) -> Record:
    digest = report["manifestSha256"]
    index = json.loads((audio_dir / "audio-index.json").read_text(encoding="utf-8-sig"))
    if index["manifestSha256"] != digest:
        raise ValueError("Audio and report use different manifests.")
    diarized = _variant_turns(diarization, digest)
    settings = []
    for condition, body in report["conditions"].items():
        if condition == "C":
            continue
        timing = "rows" if condition == "B" else "words"
        variant_turns = diarized if condition == "A" else {}
        groups: dict[tuple[str, str, int, int | None], list[Record]] = {}
        for dialogue in body["dialogues"]:
            samples = _read_mix(dialogue, audio_dir)
            for result in _measure_dialogue(dialogue, samples, timing, variant_turns):
                groups.setdefault(result["setting"], []).append(result)
        for (variant, detector, minimum, share), results in groups.items():
            settings.append(
                {
                    "condition": condition,
                    "timing": timing,
                    "variant": variant,
                    "detector": detector,
                    "minimumMs": minimum,
                    "activePercent": share,
                    **summarize(results),
                }
            )
    if not settings:
        raise ValueError("The report needs mixed dialogue recognition.")
    return {
        "model": report["model"],
        "manifestSha256": digest,
        "note": NOTE,
        "frameMs": FRAME_MS,
        "marginMs": MARGIN_MS,
        "seed": SEED,
        "settings": settings,
    }


def _rate(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _detector(row: Record) -> str:
    share = row["activePercent"]
    return "turns" if share is None else f"energy {share}%"


def _clean_table(rows: list[Record]) -> list[str]:
    first = rows[0]
    lines = [
        "",
        f"## {first['condition']} ({first['timing']})",
        "",
        f"{first['eligible']} losses.",
        "",
        "| Detector | N (s) | Alarms | P 2 s | R 2 s | P strict | R strict | P 5 s | R 5 s "
        "| Chance 2 s | Chance 5 s |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in sorted(rows, key=lambda r: (_detector(r), r["minimumMs"])):
        rates = " | ".join(
            _rate(row[key + suffix])
            for suffix in ("", "Strict", "5s")
            for key in ("precision", "recall")
        )
        lines.append(
            f"| {_detector(row)} | {row['minimumMs'] / 1000:g} | {len(row['alarms'])} | {rates} "
            f"| {_rate(row['chance'])} | {_rate(row['chance5s'])} |"
        )
    return lines


def _variant_table(rows: list[Record]) -> list[str]:
    lines = [
        "",
        f"## {rows[0]['condition']}, changed audio",
        "",
        "| Audio | Detector | N (s) | Alarms | Alarms per hour | P 2 s | R 2 s "
        "| Chance 2 s | Chance 5 s | Sounds with an alarm |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        sounds = f"{row['soundsWithAlarm']} of {row['sounds']}" if row["sounds"] else "—"
        lines.append(
            f"| {row['variant']} | {_detector(row)} | {row['minimumMs'] / 1000:g} | "
            f"{len(row['alarms'])} | {row['alarmsPerHour']:.1f} | {_rate(row['precision'])} | "
            f"{_rate(row['recall'])} | {_rate(row['chance'])} | {_rate(row['chance5s'])} | "
            f"{sounds} |"
        )
    return lines


def markdown(report: Record) -> str:
    lines = [
        f"# Unrecognized stretches ({report['model']})",
        "",
        NOTE,
        "",
        "P and R are precision and recall for losses of at least 1 s. "
        "Strict alarms need half their duration covered by lost time.",
    ]
    for _, group in groupby(report["settings"], key=lambda r: r["condition"]):
        rows = list(group)
        lines.extend(_clean_table([r for r in rows if r["variant"] == "clean"]))
        changed = [r for r in rows if r["variant"] != "clean" and r["activePercent"] != 70]
        # Conditions A and D share their words, so D's rows here would repeat A's.
        if rows[0]["condition"] != "D":
            lines.extend(_variant_table(changed))
    return "\n".join(lines) + "\n"


def _read_json(path: Path) -> Record:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--audio-dir", required=True, type=Path)
    parser.add_argument(
        "--variant-diarization",
        type=Path,
        help="Output of speech_dialogue_diarize.py for the files of --write-variants.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output-dir", type=Path)
    target.add_argument("--write-variants", type=Path, metavar="DIR")
    args = parser.parse_args()
    directory = args.output_dir or args.write_variants
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        parser.error("Choose a new or empty directory.")
    source = _read_json(args.report)
    if args.write_variants:
        write_variants(source, args.audio_dir, directory)
        return
    diarization = _read_json(args.variant_diarization) if args.variant_diarization else None
    report = measure(source, args.audio_dir, diarization)
    data = directory / "speech-unrecognized-stretches.json"
    write_json(data, report)
    data.with_suffix(".md").write_text(markdown(report), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
