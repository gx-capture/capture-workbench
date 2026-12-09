"""Score two-speaker dialogue transcripts against a timed reference.

Character recall, merged rows, length and gap buckets, and distance to a
recognition boundary are pure functions of the reference and the rows. The
benchmark script supplies the rows from the production recognizer.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from itertools import combinations, permutations
from statistics import median
from typing import Any

MISSING_RECALL = 0.2
# A row touches two speakers when each one occupies at least this much of it.
# Three hundred milliseconds is the largest planned overlap, so a row that only
# shares that planned overlap is not treated as a merged row.
MERGED_OVERLAP_MS = 400
BOUNDARY_NEAR_MS = 2_000
LENGTH_LIMITS = (("short", 2_000), ("mid", 8_000), ("long", None))
GAP_LIMITS = (("overlap", -1), ("close", 299), ("near", 799), ("separated", None))
LENGTH_ORDER = tuple(name for name, _limit in LENGTH_LIMITS)
GAP_ORDER = ("opening", *(name for name, _limit in GAP_LIMITS))


def normalize(text: str) -> str:
    """Fold width and case, and drop spaces and punctuation."""
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", text).casefold()
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def matched_positions(reference: str, hypothesis: str) -> list[bool]:
    """Mark each reference character an edit alignment keeps."""
    rows, columns = len(reference) + 1, len(hypothesis) + 1
    cost = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        cost[row][0] = row
    for column in range(columns):
        cost[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            substitute = reference[row - 1] != hypothesis[column - 1]
            cost[row][column] = min(
                cost[row - 1][column - 1] + substitute,
                cost[row - 1][column] + 1,
                cost[row][column - 1] + 1,
            )
    kept = [False] * len(reference)
    row, column = len(reference), len(hypothesis)
    while row or column:
        if row and column:
            substitute = reference[row - 1] != hypothesis[column - 1]
            if cost[row][column] == cost[row - 1][column - 1] + substitute:
                kept[row - 1] = not substitute
                row, column = row - 1, column - 1
                continue
        if row and cost[row][column] == cost[row - 1][column] + 1:
            row -= 1
        else:
            column -= 1
    return kept


def character_recall(reference: str, hypothesis: str) -> float:
    """Share of the reference text kept by the hypothesis."""
    ref, hyp = normalize(reference), normalize(hypothesis)
    if not ref:
        return 1.0
    return sum(matched_positions(ref, hyp)) / len(ref)


def aligned_recalls(texts: Sequence[str], hypothesis: str) -> list[float]:
    """Recall of each reference text within one alignment of the whole dialogue.

    The texts are in reference time order and the hypothesis in recognized time
    order. A character counts only where the alignment of the whole dialogue
    keeps it, so a one-character reply is not credited for the same character
    written elsewhere in a long row.
    """
    parts = [normalize(text) for text in texts]
    kept = matched_positions("".join(parts), normalize(hypothesis))
    recalls, offset = [], 0
    for part in parts:
        recalls.append(sum(kept[offset : offset + len(part)]) / len(part) if part else 1.0)
        offset += len(part)
    return recalls


def length_bucket(duration_ms: int) -> str:
    return _bucket(duration_ms, LENGTH_LIMITS)


def gap_bucket(gap_ms: int, *, opening: bool = False) -> str:
    """Bucket a planned gap. The first utterance of a dialogue is `opening`."""
    if opening:
        return "opening"
    return _bucket(gap_ms, GAP_LIMITS)


def _bucket(value: int, limits: Sequence[tuple[str, int | None]]) -> str:
    for name, limit in limits:
        if limit is None or value <= limit:
            return name
    raise RuntimeError("Bucket limits do not cover every value.")


def overlap_ms(left: Mapping[str, Any], right: Mapping[str, Any]) -> int:
    shared = min(int(left["endMs"]), int(right["endMs"])) - max(
        int(left["startMs"]), int(right["startMs"])
    )
    return max(0, shared)


def reference_speaker(
    span: Mapping[str, Any], utterances: Sequence[Mapping[str, Any]]
) -> str | None:
    """The reference speaker with the greatest overlap, or None when it is a tie."""
    best_speaker, best, tie = None, 0, False
    for utterance in utterances:
        shared = overlap_ms(span, utterance)
        speaker = str(utterance["speaker"])
        if shared > best:
            best_speaker, best, tie = speaker, shared, False
        elif shared == best and shared > 0 and speaker != best_speaker:
            tie = True
    if tie or best == 0:
        return None
    return best_speaker


def exclusive_reference_spans(
    utterances: Sequence[Mapping[str, Any]],
) -> list[tuple[int, int, str]]:
    """Non-overlapping spans covering the reference speech.

    Where two utterances overlap, the speaker who started earlier keeps that
    stretch. A later utterance keeps only the part the earlier one has left.
    Silence between utterances is not a span.
    """
    points = sorted(
        {int(item["startMs"]) for item in utterances} | {int(item["endMs"]) for item in utterances}
    )
    spans: list[tuple[int, int, str]] = []
    for left, right in zip(points, points[1:], strict=False):
        if right <= left:
            continue
        active = [
            item
            for item in utterances
            if int(item["startMs"]) < right and int(item["endMs"]) > left
        ]
        if not active:
            continue
        chosen = min(active, key=lambda item: (int(item["startMs"]), str(item["speaker"])))
        speaker = str(chosen["speaker"])
        if spans and spans[-1][2] == speaker and spans[-1][1] == left:
            spans[-1] = (spans[-1][0], right, speaker)
        else:
            spans.append((left, right, speaker))
    return spans


def row_reference_speakers(
    row: Mapping[str, Any], utterances: Sequence[Mapping[str, Any]]
) -> set[str]:
    """Speakers whose words or time the row takes.

    Word-timed rows use each word's reference speaker. A word inside two
    utterances is a tie and counts for neither. Rows without words use time
    against the exclusive reference spans: a speaker counts when the row covers
    `MERGED_OVERLAP_MS` or half of one of that speaker's spans, whichever is
    less, so a short reply after a planned overlap still counts.
    """
    if "words" in row:
        speakers = set()
        for word in row["words"]:
            speaker = reference_speaker(word, utterances)
            if speaker is not None:
                speakers.add(speaker)
        return speakers
    speakers = set()
    for start_ms, end_ms, speaker in exclusive_reference_spans(utterances):
        shared = overlap_ms(row, {"startMs": start_ms, "endMs": end_ms})
        if shared > 0 and shared >= min(MERGED_OVERLAP_MS, (end_ms - start_ms) / 2):
            speakers.add(speaker)
    return speakers


def assign_row_words(
    rows: Sequence[Mapping[str, Any]], words: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Attach the contiguous words whose joined text is each row, in order."""
    remaining = list(words)
    assigned = []
    for row in rows:
        taken, remaining = _take_words(remaining, str(row["text"]))
        assigned.append({**row, "words": taken})
    if remaining:
        raise ValueError("Recognized words were left outside every row.")
    return assigned


def _take_words(
    words: Sequence[Mapping[str, Any]], text: str
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    target = text.strip()
    if not target:
        return [], list(words)
    taken: list[Mapping[str, Any]] = []
    for index, word in enumerate(words):
        taken.append(word)
        if "".join(str(item["text"]) for item in taken).strip() == target:
            return taken, list(words[index + 1 :])
    raise ValueError("Row text does not match the recognized words.")


def boundary_distance_ms(start_ms: int, end_ms: int, boundaries_ms: Sequence[int]) -> int | None:
    """Distance from the turn interval to the nearest boundary. Inside is zero."""
    if not boundaries_ms:
        return None
    if end_ms < start_ms:
        raise ValueError("Turn times are reversed.")
    best = None
    for boundary in boundaries_ms:
        if start_ms <= boundary <= end_ms:
            distance = 0
        elif boundary < start_ms:
            distance = start_ms - boundary
        else:
            distance = boundary - end_ms
        best = distance if best is None else min(best, distance)
    return best


def _absorbed(utterance: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> bool | None:
    """Whether a short or mid turn lies in rows that each hold another speaker too."""
    duration = int(utterance["endMs"]) - int(utterance["startMs"])
    if length_bucket(duration) == "long" or duration <= 0:
        return None
    covering = [row for row in rows if overlap_ms(row, utterance) * 2 >= duration]
    return bool(covering) and all(row["merged"] for row in covering)


def describe_utterance(
    utterance: Mapping[str, Any],
    index: int,
    recall: float,
    absorbed: bool | None,
    boundaries_ms: Sequence[int] | None,
) -> dict[str, Any]:
    start_ms, end_ms = int(utterance["startMs"]), int(utterance["endMs"])
    duration = end_ms - start_ms
    missing = recall < MISSING_RECALL
    return {
        "speaker": utterance["speaker"],
        "startMs": start_ms,
        "endMs": end_ms,
        "text": utterance["text"],
        "gapBeforeMs": int(utterance["gapBeforeMs"]),
        "designLength": utterance.get("designLength"),
        "durationMs": duration,
        "lengthBucket": length_bucket(duration),
        "gapBucket": gap_bucket(int(utterance["gapBeforeMs"]), opening=index == 0),
        "characterRecall": recall,
        "missing": missing,
        "absorbed": absorbed,
        "boundaryDistanceMs": boundary_distance_ms(start_ms, end_ms, boundaries_ms or []),
    }


def score_timeline(
    utterances: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    *,
    boundaries_ms: Sequence[int] | None = None,
) -> dict[str, Any]:
    """Score rows that share one timeline with the reference utterances."""
    prepared = sorted(
        (dict(row) for row in rows), key=lambda row: (int(row["startMs"]), int(row["endMs"]))
    )
    for row in prepared:
        row["merged"] = len(row_reference_speakers(row, utterances)) >= 2
    recalls = aligned_recalls(
        [str(utterance["text"]) for utterance in utterances],
        "".join(str(row["text"]) for row in prepared),
    )
    scored = [
        describe_utterance(utterance, index, recall, _absorbed(utterance, prepared), boundaries_ms)
        for index, (utterance, recall) in enumerate(zip(utterances, recalls, strict=True))
    ]
    shorts = [item for item in scored if item["lengthBucket"] == "short"]
    return {
        "utterances": scored,
        "mergedRows": sum(bool(row["merged"]) for row in prepared),
        "shortTurns": len(shorts),
        "absorbedShortTurns": sum(bool(item["absorbed"]) for item in shorts),
    }


def score_paired(
    utterances: Sequence[Mapping[str, Any]], hypotheses: Sequence[str]
) -> dict[str, Any]:
    """Score each utterance against the transcript of that utterance alone."""
    if len(utterances) != len(hypotheses):
        raise ValueError("Each utterance needs its own transcript.")
    scored = [
        describe_utterance(
            utterance, index, character_recall(str(utterance["text"]), hypothesis), None, None
        )
        for index, (utterance, hypothesis) in enumerate(zip(utterances, hypotheses, strict=True))
    ]
    return {
        "utterances": scored,
        "mergedRows": None,
        "shortTurns": None,
        "absorbedShortTurns": None,
    }


def best_label_map(pairs: Sequence[tuple[str | None, str]]) -> dict[str, str]:
    """Map hypothesis labels onto reference labels to maximize correct words."""
    hypotheses = sorted({label for label, _reference in pairs if isinstance(label, str)})
    references = sorted({label for _hypothesis, label in pairs})
    if not hypotheses or not references:
        return {}
    best_map: dict[str, str] = {}
    best_score = -1
    width = min(len(hypotheses), len(references))
    for selected in combinations(hypotheses, width):
        for chosen in permutations(references, width):
            mapping = dict(zip(selected, chosen, strict=True))
            score = sum(mapping.get(hypothesis) == reference for hypothesis, reference in pairs)
            if score > best_score:
                best_score = score
                best_map = mapping
    return best_map


def word_speaker_accuracy(
    words: Sequence[Mapping[str, Any]],
    hypotheses: Sequence[str | None],
    utterances: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Accuracy after the best mapping from hypothesis labels to A and B.

    A word with no single reference speaker, including one inside an overlap,
    is counted as uncovered and left out of the rate.
    """
    if len(words) != len(hypotheses):
        raise ValueError("Each word needs one hypothesis speaker.")
    pairs: list[tuple[str | None, str]] = []
    uncovered = 0
    for word, hypothesis in zip(words, hypotheses, strict=True):
        reference = reference_speaker(word, utterances)
        if reference is None:
            uncovered += 1
            continue
        pairs.append((hypothesis, reference))
    mapping = best_label_map(pairs)
    correct = sum(
        hypothesis is not None and mapping.get(hypothesis) == reference
        for hypothesis, reference in pairs
    )
    total = len(pairs)
    return {
        "correct": correct,
        "total": total,
        "uncovered": uncovered,
        "accuracy": correct / total if total else None,
        "mapping": mapping,
    }


def word_owner(word: Mapping[str, Any], utterances: Sequence[Mapping[str, Any]]) -> int | None:
    """The utterance a word overlaps most, or None when it is a tie or overlaps none."""
    shares = [overlap_ms(word, utterance) for utterance in utterances]
    best = max(shares, default=0)
    if best == 0 or shares.count(best) > 1:
        return None
    return shares.index(best)


def turn_causes(
    utterances: Sequence[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
    word_speakers: Sequence[str | None],
    exclusive_turns: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Per utterance: what speaker assignment and sentence splitting did with it.

    `diarizedShare` is the share of the utterance that the exclusive turns give
    to its speaker after `mapping`. `wordsOnRightSpeaker` counts the words the
    utterance owns (by time) that were assigned its speaker. `sharesSentence`
    says a recognized sentence holds words of this utterance and of another
    speaker's utterance.
    """
    owners = [word_owner(word, utterances) for word in words]
    sentences: dict[int, set[int]] = {}
    for word, owner in zip(words, owners, strict=True):
        if owner is not None:
            sentences.setdefault(owner, set()).add(int(word["segment"]))
    causes = []
    for index, utterance in enumerate(utterances):
        speaker = str(utterance["speaker"])
        others: set[int] = set()
        for other, segments in sentences.items():
            if str(utterances[other]["speaker"]) != speaker:
                others |= segments
        owned = [word_speakers[position] for position, owner in enumerate(owners) if owner == index]
        covered = sum(
            overlap_ms(utterance, turn)
            for turn in exclusive_turns
            if mapping.get(str(turn["speaker"])) == speaker
        )
        duration = int(utterance["endMs"]) - int(utterance["startMs"])
        causes.append(
            {
                "ownedWords": len(owned),
                "wordsOnRightSpeaker": sum(
                    label is not None and mapping.get(label) == speaker for label in owned
                ),
                "sharesSentence": bool(sentences.get(index, set()) & others),
                "diarizedShare": covered / duration if duration > 0 else None,
            }
        )
    return causes


def cause_summary(utterances: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Count, for short and mid turns, what went with a loss or an absorbed turn."""
    rows = []
    for length in ("short", "mid"):
        items = [
            item
            for item in utterances
            if item["lengthBucket"] == length and item.get("diarizedShare") is not None
        ]
        if not items:
            continue
        absorbed = [item for item in items if item["absorbed"]]
        rows.append(
            {
                "length": length,
                "utterances": len(items),
                "missing": sum(item["missing"] for item in items),
                "absorbed": len(absorbed),
                "absorbedUndiarized": sum(item["diarizedShare"] < 0.5 for item in absorbed),
                "absorbedSharingSentence": sum(item["sharesSentence"] for item in absorbed),
                "diarizedUnderHalf": sum(item["diarizedShare"] < 0.5 for item in items),
                "sharingSentence": sum(item["sharesSentence"] for item in items),
                "wordsOnRightSpeaker": sum(item["wordsOnRightSpeaker"] for item in items),
                "ownedWords": sum(item["ownedWords"] for item in items),
            }
        )
    return rows


def compare_conditions(
    conditions: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Missing turns per condition by length, and the turns lost in A that C kept."""
    keyed: dict[str, dict[tuple[str, int], Mapping[str, Any]]] = {
        condition: {
            (str(dialogue["id"]), index): item
            for dialogue in dialogues
            for index, item in enumerate(dialogue["utterances"])
        }
        for condition, dialogues in conditions.items()
    }
    first = next(iter(keyed.values()), {})
    rows = []
    for length in LENGTH_ORDER:
        keys = [key for key, item in first.items() if item["lengthBucket"] == length]
        if not keys:
            continue
        row: dict[str, Any] = {"length": length, "utterances": len(keys)}
        for condition, items in keyed.items():
            row[f"missing{condition}"] = sum(bool(items[key]["missing"]) for key in keys)
        if "A" in keyed and "C" in keyed:
            row["missingAKeptC"] = sum(
                bool(keyed["A"][key]["missing"]) and not keyed["C"][key]["missing"] for key in keys
            )
        rows.append(row)
    return rows


def _optional_sum(dialogues: Sequence[Mapping[str, Any]], key: str) -> int | None:
    values = [dialogue[key] for dialogue in dialogues]
    if any(value is None for value in values):
        return None
    return sum(values)


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: Sequence[int]) -> float | None:
    return median(values) if values else None


def summarize(dialogues: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate per-dialogue scores into one condition summary."""
    utterances = [item for dialogue in dialogues for item in dialogue["utterances"]]
    missing = [item for item in utterances if item["missing"]]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in utterances:
        groups.setdefault((item["lengthBucket"], item["gapBucket"]), []).append(item)
    known_distances = [
        item["boundaryDistanceMs"] for item in missing if item["boundaryDistanceMs"] is not None
    ]
    kept_distances = [
        item["boundaryDistanceMs"]
        for item in utterances
        if not item["missing"] and item["boundaryDistanceMs"] is not None
    ]
    correct = _optional_sum(dialogues, "wordSpeakerCorrect")
    total = _optional_sum(dialogues, "wordSpeakerTotal")
    short_turns = _optional_sum(dialogues, "shortTurns")
    absorbed = _optional_sum(dialogues, "absorbedShortTurns")
    return {
        "utterances": len(utterances),
        "missingUtterances": len(missing),
        "missingRate": len(missing) / len(utterances) if utterances else None,
        "meanCharacterRecall": _mean([item["characterRecall"] for item in utterances]),
        "mergedRows": _optional_sum(dialogues, "mergedRows"),
        "shortTurns": short_turns,
        "absorbedShortTurns": absorbed,
        "absorbedShortTurnShare": (
            absorbed / short_turns if absorbed is not None and short_turns else None
        ),
        "wordSpeakerCorrect": correct,
        "wordSpeakerTotal": total,
        "wordSpeakerAccuracy": correct / total if correct is not None and total else None,
        "missingBoundaryDistanceMedianMs": _median(known_distances),
        "keptBoundaryDistanceMedianMs": _median(kept_distances),
        "causes": cause_summary(utterances),
        "missingNearBoundary": (
            None
            if not known_distances
            else sum(distance <= BOUNDARY_NEAR_MS for distance in known_distances)
        ),
        "byLengthAndGap": [
            {
                "length": length,
                "gap": gap,
                "utterances": len(items),
                "missing": sum(item["missing"] for item in items),
                "meanRecall": _mean([item["characterRecall"] for item in items]),
                "absorbed": sum(bool(item["absorbed"]) for item in items),
            }
            for length, gap, items in sorted(
                ((length, gap, items) for (length, gap), items in groups.items()),
                key=lambda item: (LENGTH_ORDER.index(item[0]), GAP_ORDER.index(item[1])),
            )
        ],
    }
