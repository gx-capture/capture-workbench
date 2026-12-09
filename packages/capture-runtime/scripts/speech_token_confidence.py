"""Token probabilities from greedy speech decoding, as a recognition-confidence signal.

The benchmark asks the loaded model for per-token scores and keeps the probability
of each chosen token. Those probabilities are placed on the hypothesis characters
and compared with the character alignment the benchmark already uses for term
errors. Nothing here changes the recognizer.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

# log(0) is undefined. The stored probability is left unchanged; only the log uses this floor.
LOG_PROBABILITY_FLOOR = 1e-12
# What a decoder writes for the first bytes of a character split across tokens.
REPLACEMENT_CHARACTER = chr(0xFFFD)
CONFIDENCE_THRESHOLDS = (0.5, 0.7, 0.9)
TOKEN_SCORE_METHOD = (
    "Greedy decoding. Each hypothesis character gets the probability of the token "
    "that produced it, or the minimum when that character spans several tokens "
    "(a character split into byte tokens takes the lowest of them). The parsed "
    "language prefix is not part of the hypothesis. Character ROC AUC scores 1 "
    "minus that probability against a wrong character (substitution or "
    "insertion). The term-errors-against-other-text ROC AUC keeps wrong characters "
    "inside a reference term as the positive class and correct characters outside "
    "every term as the negative class. The within-term ROC AUC compares wrong and "
    "correct characters inside reference terms only. Clip ROC AUC scores the "
    "negative mean log-probability (probability clamped to 1e-12 inside the log "
    "only) and 1 minus the minimum probability against whether the clip has any "
    "substitution, insertion or deletion. Deletions have no character score. "
    "Clips whose kept transcriptions cannot be placed on the token text, or do "
    "not normalize to the hypothesis, are mappingFailed and are omitted from the "
    "curves. ROC AUC is null when only one class is present. Flagged-per-minute "
    "uses the duration of mapped clips."
)


@dataclass(frozen=True, slots=True)
class HypothesisCharacter:
    wrong: bool
    term_span: bool


@dataclass(frozen=True, slots=True)
class HypothesisLabels:
    characters: tuple[HypothesisCharacter, ...]
    deletions: int
    term_span_deletions: int


@dataclass(frozen=True, slots=True)
class KeptGeneration:
    """One decoded generation: token pieces, their probabilities, and the parsed text.

    `transcription` is None when the decoder did not return the parsed shape.
    `failed` means this call has no usable probabilities.
    """

    token_texts: tuple[str, ...]
    probabilities: tuple[float, ...]
    transcription: str | None
    failed: bool = False

    @staticmethod
    def failure(transcription: str | None) -> KeptGeneration:
        return KeptGeneration((), (), transcription, True)


@dataclass(frozen=True, slots=True)
class _Pending:
    token_ids: tuple[int, ...] | None
    probabilities: tuple[float, ...] | None


def probabilities_from_scores(
    scores: Sequence[Any], token_ids: Sequence[int]
) -> list[float] | None:
    """Softmax probability of each chosen token.

    Greedy decoding chooses the argmax of the score row. A row whose argmax is
    not the generated token is refused, so a probability is never paired with a
    different token's text.
    """
    if len(scores) != len(token_ids):
        return None
    probabilities: list[float] = []
    for score, token_id in zip(scores, token_ids, strict=True):
        row = score[0].detach().float()
        chosen = int(row.argmax())
        if chosen != int(token_id):
            return None
        exponent = (row - row.max()).exp()
        probabilities.append(float(exponent[chosen] / exponent.sum()))
    return probabilities


def token_pieces(
    tokenizer: Any, token_ids: Sequence[int], probabilities: Sequence[float]
) -> tuple[list[str], list[float]] | None:
    """Text piece of each token, as the suffix added when that token is decoded.

    Special tokens (the end-of-turn marker) decode to nothing, so no text can be
    located inside them. Byte-level tokens can split one character: decoding up
    to the first of them ends in U+FFFD, and the next token rewrites it. The
    complete text before U+FFFD becomes a piece at once; the split character
    becomes one piece when it is complete, with the lowest probability of the
    tokens that carry its bytes. Any other rewrite of earlier text returns None,
    so the caller flags the clip instead of guessing which token produced which
    character. The pieces concatenate to the full decode.
    """
    if len(token_ids) != len(probabilities):
        return None
    pieces: list[str] = []
    piece_probabilities: list[float] = []
    stable = ""
    held: list[float] = []
    for end in range(1, len(token_ids) + 1):
        held.append(probabilities[end - 1])
        current = tokenizer.decode(list(token_ids[:end]), skip_special_tokens=True)
        if not isinstance(current, str):
            return None
        incomplete = current.endswith(REPLACEMENT_CHARACTER) and end < len(token_ids)
        if incomplete:
            current = current.rstrip(REPLACEMENT_CHARACTER)
        if not current.startswith(stable):
            return None
        if current != stable or not incomplete:
            pieces.append(current[len(stable) :])
            piece_probabilities.append(min(held))
            # The token that ends here may also carry the first bytes of a split character.
            stable, held = current, held[-1:] if incomplete else []
    return pieces, piece_probabilities


def token_probability_for_span(
    ranges: Sequence[tuple[int, int, float]], start: int, end: int
) -> float | None:
    """Minimum probability among tokens whose text overlaps the half-open span."""
    covered = [probability for left, right, probability in ranges if left < end and start < right]
    if not covered:
        return None
    return min(covered)


def locate_character_probabilities(
    token_texts: Sequence[str], probabilities: Sequence[float], hypothesis: str
) -> list[float] | None:
    """Probability of each hypothesis character, located inside the token text.

    A language prefix precedes the transcription, so the hypothesis must sit at
    the end of the decoded tokens, followed by nothing but whitespace. A
    character takes the minimum probability when its span meets more than one
    token.
    """
    if len(token_texts) != len(probabilities):
        return None
    if hypothesis == "":
        return []
    ranges: list[tuple[int, int, float]] = []
    cursor = 0
    for text, probability in zip(token_texts, probabilities, strict=True):
        ranges.append((cursor, cursor + len(text), probability))
        cursor += len(text)
    text = "".join(token_texts)
    start = text.rfind(hypothesis)
    if start < 0 or text[start + len(hypothesis) :].strip():
        return None
    located: list[float] = []
    for index in range(len(hypothesis)):
        probability = token_probability_for_span(ranges, start + index, start + index + 1)
        if probability is None:
            return None
        located.append(probability)
    return located


def normalized_character_probabilities(
    generations: Sequence[KeptGeneration], normalize: Callable[[str], str]
) -> tuple[str, list[float]] | None:
    """Normalized text of the kept transcriptions, with a probability per character.

    Each parsed transcription is located in its own token text, after the language
    prefix, and its probabilities are carried through `normalize`. The caller
    compares the text with the normalized hypothesis: comparing normalized text
    ignores the spaces and punctuation the aligner may drop or re-split.
    """
    texts: list[str] = []
    probabilities: list[float] = []
    for generation in generations:
        if generation.failed or generation.transcription is None:
            return None
        located = locate_character_probabilities(
            generation.token_texts, generation.probabilities, generation.transcription
        )
        carried = carry_normalized(generation.transcription, located, normalize)
        if carried is None:
            return None
        texts.append(normalize(generation.transcription))
        probabilities.extend(carried)
    return "".join(texts), probabilities


def carry_normalized(
    text: str, probabilities: Sequence[float] | None, normalize: Callable[[str], str]
) -> list[float] | None:
    """Carry probabilities through `normalize`, or None if an earlier character changes.

    A dropped space or punctuation mark takes its probability with it. A character
    that casefolds into several characters shares its probability with each of them.
    """
    if probabilities is None or len(probabilities) != len(text):
        return None
    carried: list[float] = []
    produced: list[str] = []
    for index in range(len(text)):
        before = normalize(text[:index])
        after = normalize(text[: index + 1])
        if not after.startswith(before):
            return None
        for _expanded in after[len(before) :]:
            produced.append(_expanded)
            carried.append(probabilities[index])
    if "".join(produced) != normalize(text):
        return None
    return carried


def _alignment_costs(reference: str, hypothesis: str) -> list[list[int]]:
    rows, columns = len(reference) + 1, len(hypothesis) + 1
    cost = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        cost[row][0] = row
    for column in range(columns):
        cost[0][column] = column
    for row in range(1, rows):
        for column in range(1, columns):
            substitution = reference[row - 1] != hypothesis[column - 1]
            cost[row][column] = min(
                cost[row - 1][column - 1] + substitution,
                cost[row - 1][column] + 1,
                cost[row][column - 1] + 1,
            )
    return cost


def _walk_alignment(
    reference: str, hypothesis: str, term_positions: set[int], cost: list[list[int]]
) -> HypothesisLabels:
    """Same backtrace as `outside_term_edits`: diagonal, then deletion, then insertion.

    An insertion is inside a term when a term character is on either side of it.
    That is the edit `outside_term_edits` charges to the term.
    """
    characters: list[HypothesisCharacter] = []
    deletions = 0
    term_deletions = 0
    row, column = len(reference), len(hypothesis)
    while row or column:
        if _consumes_diagonal(reference, hypothesis, cost, row, column):
            characters.append(
                HypothesisCharacter(
                    wrong=reference[row - 1] != hypothesis[column - 1],
                    term_span=row - 1 in term_positions,
                )
            )
            row, column = row - 1, column - 1
        elif row and cost[row][column] == cost[row - 1][column] + 1:
            deletions += 1
            term_deletions += row - 1 in term_positions
            row -= 1
        else:
            inside = row - 1 in term_positions or row in term_positions
            characters.append(HypothesisCharacter(wrong=True, term_span=inside))
            column -= 1
    characters.reverse()
    return HypothesisLabels(tuple(characters), deletions, term_deletions)


def _consumes_diagonal(
    reference: str, hypothesis: str, cost: list[list[int]], row: int, column: int
) -> bool:
    if not row or not column:
        return False
    substitution = reference[row - 1] != hypothesis[column - 1]
    return cost[row][column] == cost[row - 1][column - 1] + substitution


def label_hypothesis_characters(
    reference: str, hypothesis: str, term_positions: set[int]
) -> HypothesisLabels:
    """Mark each hypothesis character correct or wrong. Deletions have no character.

    `reference` and `hypothesis` are already normalized. `term_positions` indexes
    `reference`. A wrong character is a substitution or an insertion.
    """
    costs = _alignment_costs(reference, hypothesis)
    return _walk_alignment(reference, hypothesis, term_positions, costs)


def roc_auc(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """ROC AUC of `scores` for the positive labels, with average ranks on ties.

    Higher scores are more positive. Returns None when either class is absent.
    """
    if len(scores) != len(labels):
        raise ValueError("Scores and labels must have the same length.")
    positive = sum(bool(label) for label in labels)
    negative = len(labels) - positive
    if positive == 0 or negative == 0:
        return None
    order = sorted(range(len(scores)), key=lambda index: scores[index])
    ranks = _average_ranks(scores, order)
    positive_ranks = sum(ranks[index] for index, label in enumerate(labels) if label)
    return (positive_ranks - positive * (positive + 1) / 2) / (positive * negative)


def _average_ranks(scores: Sequence[float], order: Sequence[int]) -> list[float]:
    ranks = [0.0] * len(scores)
    start = 0
    while start < len(scores):
        end = start
        while end + 1 < len(scores) and scores[order[end + 1]] == scores[order[start]]:
            end += 1
        average = (start + 1 + end + 1) / 2
        for position in range(start, end + 1):
            ranks[order[position]] = average
        start = end + 1
    return ranks


def sequence_scores(probabilities: Sequence[float]) -> tuple[float, float]:
    """Mean natural log-probability, and the minimum probability."""
    logs = [math.log(max(probability, LOG_PROBABILITY_FLOOR)) for probability in probabilities]
    return sum(logs) / len(logs), min(probabilities)


def quantile(values: Sequence[float], fraction: float) -> float:
    """Linear quantile (type 7): position `fraction * (n - 1)` in the sorted values."""
    ordered = sorted(values)
    position = fraction * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def probability_quantiles(probabilities: Sequence[float]) -> dict[str, float | int | None]:
    if not probabilities:
        return {
            "count": 0,
            "minimum": None,
            "lowerQuartile": None,
            "median": None,
            "upperQuartile": None,
            "maximum": None,
        }
    return {
        "count": len(probabilities),
        "minimum": quantile(probabilities, 0),
        "lowerQuartile": quantile(probabilities, 0.25),
        "median": quantile(probabilities, 0.5),
        "upperQuartile": quantile(probabilities, 0.75),
        "maximum": quantile(probabilities, 1),
    }


def threshold_metrics(
    characters: Sequence[dict[str, Any]],
    thresholds: Sequence[float],
    audio_ms: int,
) -> list[dict[str, Any]]:
    """Precision and recall of flagging a character whose probability is below a threshold."""
    wrong_total = sum(bool(character["wrong"]) for character in characters)
    minutes = audio_ms / 60_000 if audio_ms else 0
    rows = []
    for threshold in thresholds:
        flagged = [character for character in characters if character["probability"] < threshold]
        true_positives = sum(bool(character["wrong"]) for character in flagged)
        rows.append(
            {
                "probabilityBelow": threshold,
                "precision": true_positives / len(flagged) if flagged else None,
                "recall": true_positives / wrong_total if wrong_total else None,
                "flaggedCharacters": len(flagged),
                "flaggedPerMinute": len(flagged) / minutes if minutes else None,
            }
        )
    return rows


def clip_token_confidence(
    reference: str,
    hypothesis: str,
    term_positions: set[int],
    generations: Sequence[KeptGeneration],
    duration_ms: int,
    normalize: Callable[[str], str],
) -> dict[str, Any]:
    """Label `hypothesis` and attach a probability to each normalized character.

    `term_positions` indexes `normalize(reference)`. `mappingFailed` is set when
    the token text cannot be aligned to the hypothesis; deletions are still counted.
    """
    normalized_hypothesis = normalize(hypothesis)
    labels = label_hypothesis_characters(
        normalize(reference), normalized_hypothesis, term_positions
    )
    mapped = normalized_character_probabilities(generations, normalize)
    probabilities = None if mapped is None or mapped[0] != normalized_hypothesis else mapped[1]
    return _assemble_clip(labels, normalized_hypothesis, probabilities, duration_ms)


def _assemble_clip(
    labels: HypothesisLabels,
    normalized_hypothesis: str,
    probabilities: list[float] | None,
    duration_ms: int,
) -> dict[str, Any]:
    has_error = any(character.wrong for character in labels.characters) or labels.deletions > 0
    base = {
        "durationMs": duration_ms,
        "deletions": labels.deletions,
        "termSpanDeletions": labels.term_span_deletions,
        "hasError": has_error,
    }
    if probabilities is None or len(probabilities) != len(labels.characters):
        return {
            **base,
            "mappingFailed": True,
            "meanLogProbability": None,
            "minimumProbability": None,
            "characters": None,
        }
    characters = [
        {
            "character": character,
            "probability": probability,
            "wrong": label.wrong,
            "termSpan": label.term_span,
        }
        for character, probability, label in zip(
            normalized_hypothesis, probabilities, labels.characters, strict=True
        )
    ]
    mean_log, minimum = sequence_scores(probabilities) if probabilities else (None, None)
    return {
        **base,
        "mappingFailed": False,
        "meanLogProbability": mean_log,
        "minimumProbability": minimum,
        "characters": characters,
    }


def _mapped(clips: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [clip for clip in clips if not clip["mappingFailed"]]


def _flat_characters(clips: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for clip in _mapped(clips):
        flat.extend(clip["characters"] or [])
    return flat


def _term_errors_or_other_text(character: dict[str, Any]) -> bool:
    """Wrong characters inside a term, or correct characters outside every term."""
    wrong = bool(character["wrong"])
    term_span = bool(character["termSpan"])
    return (wrong and term_span) or not (wrong or term_span)


def _character_auc(
    characters: Sequence[dict[str, Any]], included: Callable[[dict[str, Any]], bool]
) -> float | None:
    compared = [character for character in characters if included(character)]
    scores = [1 - character["probability"] for character in compared]
    return roc_auc(scores, [bool(character["wrong"]) for character in compared])


def _clip_auc(
    clips: Sequence[dict[str, Any]],
    field: str,
    higher_is_worse: Callable[[float], float],
) -> float | None:
    scored = [clip for clip in _mapped(clips) if clip[field] is not None]
    scores = [higher_is_worse(clip[field]) for clip in scored]
    labels = [bool(clip["hasError"]) for clip in scored]
    return roc_auc(scores, labels)


def summarize_token_confidence(clips: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-clip token confidence for one prompt condition."""
    mapped = _mapped(clips)
    characters = _flat_characters(clips)
    audio_ms = sum(clip["durationMs"] for clip in mapped)
    wrong = [character for character in characters if character["wrong"]]
    correct = [character for character in characters if not character["wrong"]]
    return {
        "mappedClips": len(mapped),
        "unmappedClips": len(clips) - len(mapped),
        "clipsWithoutCharacters": sum(not clip["characters"] for clip in mapped),
        "characters": len(characters),
        "wrongCharacters": len(wrong),
        "termSpanWrongCharacters": sum(character["termSpan"] for character in wrong),
        "outsideCorrectCharacters": sum(not character["termSpan"] for character in correct),
        "deletions": sum(clip["deletions"] for clip in mapped),
        "termSpanDeletions": sum(clip["termSpanDeletions"] for clip in mapped),
        "mappedAudioMilliseconds": audio_ms,
        "characterRocAuc": _character_auc(characters, lambda _character: True),
        "termErrorsAgainstOtherTextRocAuc": _character_auc(characters, _term_errors_or_other_text),
        "withinTermRocAuc": _character_auc(characters, lambda character: character["termSpan"]),
        "clipMeanLogRocAuc": _clip_auc(clips, "meanLogProbability", lambda value: -value),
        "clipMinimumRocAuc": _clip_auc(clips, "minimumProbability", lambda value: 1 - value),
        "thresholds": threshold_metrics(characters, CONFIDENCE_THRESHOLDS, audio_ms),
        "correctQuantiles": probability_quantiles(
            [character["probability"] for character in correct]
        ),
        "wrongQuantiles": probability_quantiles([character["probability"] for character in wrong]),
    }


class TokenScoreRecorder:
    """Probabilities for the generations whose text the adapter keeps.

    `TeaAsrAdapter` may call `generate` and then discard that attempt: a chunk
    that hits the generation limit is split and retried, and only the attempts
    it keeps are passed to `decode`. This recorder stores every `generate` call,
    then commits the latest pending call whose generated token ids are the ones
    `decode` received. `take` drops whatever was never decoded, so a discarded
    retry does not become a confidence. Probabilities are copied out during
    `generate`; the score tensors are not retained.
    """

    def __init__(self) -> None:
        self._pending: list[_Pending] = []
        self._kept: list[KeptGeneration] = []

    def begin(self) -> None:
        self._pending = []
        self._kept = []

    def record_generate(self, output: Any, kwargs: dict[str, Any]) -> None:
        token_ids = _generated_token_ids(output, kwargs)
        if token_ids is None:
            self._pending.append(_Pending(None, None))
            return
        if not token_ids:
            self._pending.append(_Pending((), ()))
            return
        scores = getattr(output, "scores", None)
        probabilities = None if scores is None else probabilities_from_scores(scores, token_ids)
        stored = None if probabilities is None else tuple(probabilities)
        self._pending.append(_Pending(token_ids, stored))

    def record_decode(self, generated: Any, tokenizer: Any, decoded: Any) -> None:
        token_ids = _row_token_ids(generated)
        transcription = parsed_transcription(decoded)
        pending = self._pop_matching(token_ids)
        pieces = None
        if pending is not None and pending.probabilities is not None:
            pieces = token_pieces(tokenizer, token_ids, pending.probabilities)
        if pieces is None:
            self._kept.append(KeptGeneration.failure(transcription))
            return
        texts, probabilities = pieces
        self._kept.append(KeptGeneration(tuple(texts), tuple(probabilities), transcription))

    def take(self) -> list[KeptGeneration]:
        """Return committed generations and drop undecoded retries."""
        kept = self._kept
        self.begin()
        return kept

    def _pop_matching(self, token_ids: tuple[int, ...]) -> _Pending | None:
        for index in range(len(self._pending) - 1, -1, -1):
            pending = self._pending[index]
            if pending.token_ids is not None and pending.token_ids == token_ids:
                return self._pending.pop(index)
        return None


class ScoredModel:
    """Proxy that asks `generate` for token scores and returns `.sequences`."""

    def __init__(self, model: Any, recorder: TokenScoreRecorder) -> None:
        self._model = model
        self._recorder = recorder

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        requested = {**kwargs, "output_scores": True, "return_dict_in_generate": True}
        output = self._model.generate(*args, **requested)
        self._recorder.record_generate(output, requested)
        sequences = getattr(output, "sequences", None)
        return output if sequences is None else sequences

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)


def parsed_transcription(decoded: Any) -> str | None:
    if not isinstance(decoded, list) or not decoded or not isinstance(decoded[0], dict):
        return None
    text = decoded[0].get("transcription")
    return text if isinstance(text, str) else None


def _generated_token_ids(output: Any, kwargs: dict[str, Any]) -> tuple[int, ...] | None:
    sequences = getattr(output, "sequences", None)
    shape = getattr(sequences, "shape", None)
    if sequences is None or shape is None or len(shape) != 2 or shape[0] != 1:
        return None
    scores = getattr(output, "scores", None)
    if kwargs.get("input_ids") is None:
        prompt_length = shape[-1] - (len(scores) if scores is not None else 0)
    else:
        prompt_length = int(kwargs["input_ids"].shape[-1])
    if prompt_length < 0 or prompt_length > shape[-1]:
        return None
    row = sequences[0, prompt_length:]
    values = row.tolist() if hasattr(row, "tolist") else list(row)
    return tuple(int(value) for value in values)


def _row_token_ids(generated: Any) -> tuple[int, ...]:
    row = generated[0] if getattr(generated, "ndim", 1) > 1 else generated
    values = row.tolist() if hasattr(row, "tolist") else list(row)
    return tuple(int(value) for value in values)


def confidence_markdown(report: dict[str, Any]) -> str:
    """Compact token-confidence section, or "" when the run did not record scores."""
    conditions = [
        (size, condition["tokenConfidence"])
        for size, condition in report["conditions"].items()
        if "tokenConfidence" in condition
    ]
    if not conditions:
        return ""
    lines = ["## Token confidence", ""]
    method = report.get("tokenScoreMethod")
    if method:
        lines.extend([method, ""])
    lines.extend(_auc_table(conditions))
    lines.extend(["", *_threshold_table(conditions), "", *_quantile_table(conditions)])
    return "\n".join(lines)


def _auc_table(conditions: Sequence[tuple[Any, dict[str, Any]]]) -> list[str]:
    lines = [
        "| Terms | Mapped | Unmapped | No characters | Char AUC | Term errors vs other AUC | "
        "Within-term AUC | Clip mean-log AUC | Clip min AUC | Deletions | Term deletions |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for size, stats in conditions:
        lines.append(
            f"| {size} | {stats['mappedClips']} | {stats['unmappedClips']} | "
            f"{stats['clipsWithoutCharacters']} | {_decimal(stats['characterRocAuc'])} | "
            f"{_decimal(stats['termErrorsAgainstOtherTextRocAuc'])} | "
            f"{_decimal(stats['withinTermRocAuc'])} | {_decimal(stats['clipMeanLogRocAuc'])} | "
            f"{_decimal(stats['clipMinimumRocAuc'])} | {stats['deletions']} | "
            f"{stats['termSpanDeletions']} |"
        )
    return lines


def _threshold_table(conditions: Sequence[tuple[Any, dict[str, Any]]]) -> list[str]:
    lines = [
        "| Terms | Below | Precision | Recall | Flagged | Per minute |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for size, stats in conditions:
        for row in stats["thresholds"]:
            per_minute = row["flaggedPerMinute"]
            lines.append(
                f"| {size} | {row['probabilityBelow']:g} | {_percent(row['precision'])} | "
                f"{_percent(row['recall'])} | {row['flaggedCharacters']} | "
                f"{'—' if per_minute is None else f'{per_minute:.2f}'} |"
            )
    return lines


def _quantile_table(conditions: Sequence[tuple[Any, dict[str, Any]]]) -> list[str]:
    lines = [
        "| Terms | Class | n | Min | Q1 | Median | Q3 | Max |",
        "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for size, stats in conditions:
        pairs = (("correct", stats["correctQuantiles"]), ("wrong", stats["wrongQuantiles"]))
        for label, quantiles in pairs:
            lines.append(
                f"| {size} | {label} | {quantiles['count']} | {_decimal(quantiles['minimum'])} | "
                f"{_decimal(quantiles['lowerQuartile'])} | {_decimal(quantiles['median'])} | "
                f"{_decimal(quantiles['upperQuartile'])} | {_decimal(quantiles['maximum'])} |"
            )
    return lines


def _decimal(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.2%}"
