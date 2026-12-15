"""Joins the text of two consecutive windows in the stretch that both of them heard."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import chain, takewhile

from capture_runtime.speech.domain.transcript.models import (
    ASR_CHUNK_SECONDS,
    CHUNK_CUT_MARGIN_SECONDS,
    SENTENCE_ENDINGS,
    SpeechWord,
)

# The words of one recognized sentence, in the time of the recording.
Sentence = tuple[SpeechWord, ...]

# A shorter run of equal words can also come from two different utterances.
MIN_COMMON_WORDS = 8
# The recognizer's longest chunk, and so the longest sentence a single window writes.
MAX_SENTENCE_MS = 35_000
# How much earlier the later window may place a word than the earlier window did. After a
# stretch the recognizer left out, the aligner places the next words of that chunk too early,
# up to 24 s in the measured recordings (#590); it places words within their chunk, so never
# by more than the longest chunk (30 s, cut up to 5 s late).
LATER_COPY_MAX_EARLY_MS = (ASR_CHUNK_SECONDS + CHUNK_CUT_MARGIN_SECONDS) * 1000
# How much later the later window may place a word. Copies of the same speech were at most a
# few seconds later in the measured recordings (#590); a later copy more than one chunk-cut
# margin later is a separate utterance that repeats the words.
LATER_COPY_MAX_LATE_MS = CHUNK_CUT_MARGIN_SECONDS * 1000


def join_overlap(
    earlier: list[Sentence],
    later: list[Sentence],
    *,
    middle_ms: int,
    overlap_end_ms: int,
    later_end_ms: int,
) -> tuple[list[Sentence], list[Sentence]]:
    """What stays of the earlier window's last sentences, and of the later window's.

    The windows meet at the end of the longest run of words that both of them wrote. The
    text places the join, not the times: when the recognizer leaves out a stretch, the
    aligner can place the words after it many seconds too early, so times only rule out
    equal words that cannot be the same speech. If both windows heard the overlap but share
    no such run, it is divided at its middle. A silent later overlap leaves both transcripts
    intact.
    """
    heard = list(takewhile(lambda word: word.start_ms < overlap_end_ms, chain.from_iterable(later)))
    if not heard:
        return earlier, later
    earlier_start, later_start, length = _longest_match(list(chain.from_iterable(earlier)), heard)
    if length < MIN_COMMON_WORDS:
        return (
            _split(earlier, _words_before(middle_ms, earlier))[0],
            _split(later, _words_before(middle_ms, later))[1],
        )
    kept, _ = _split(earlier, earlier_start + length)
    dropped, rest = _split(later, later_start + length)
    last = kept[-1][-1]
    rest = _not_before(last.end_ms, rest, end_ms=later_end_ms)
    inside_sentence = len(dropped) + len(rest) > len(later)
    if inside_sentence and not last.text.rstrip().endswith(SENTENCE_ENDINGS):
        dropped_text = dropped[-1][-1].text
        space = dropped_text[len(dropped_text.rstrip()) :]
        if last.text[-1].isspace() or rest[0][0].text[0].isspace():
            space = ""
        whole = kept[-1][:-1] + (replace(last, text=last.text + space),) + rest[0]
        if whole[-1].end_ms - whole[0].start_ms <= MAX_SENTENCE_MS:
            kept.pop()
            rest[0] = whole
    return kept, rest


def _longest_match(earlier: list[SpeechWord], later: list[SpeechWord]) -> tuple[int, int, int]:
    """Find a contiguous run, preferring the earliest starts when lengths tie."""
    by_text: dict[str, list[int]] = defaultdict(list)
    for index, word in enumerate(later):
        if spoken := _spoken(word):
            by_text[spoken].append(index)

    best_earlier = best_later = best_length = 0
    previous: dict[int, int] = {}
    for index, word in enumerate(earlier):
        current: dict[int, int] = {}
        for other_index in by_text.get(_spoken(word), ()):
            shift_ms = later[other_index].start_ms - word.start_ms
            if not -LATER_COPY_MAX_EARLY_MS <= shift_ms <= LATER_COPY_MAX_LATE_MS:
                continue
            length = previous.get(other_index - 1, 0) + 1
            current[other_index] = length
            if length > best_length:
                best_earlier = index - length + 1
                best_later = other_index - length + 1
                best_length = length
        previous = current
    return best_earlier, best_later, best_length


def _spoken(word: SpeechWord) -> str:
    return "".join(filter(str.isalnum, word.text)).casefold()


def _words_before(time_ms: int, sentences: list[Sentence]) -> int:
    return sum(
        (word.start_ms + word.end_ms) // 2 < time_ms for word in chain.from_iterable(sentences)
    )


def _split(sentences: list[Sentence], index: int) -> tuple[list[Sentence], list[Sentence]]:
    """The words before ``index`` and those from it on, still in their sentences."""
    before: list[Sentence] = []
    after: list[Sentence] = []
    for sentence in sentences:
        if sentence[:index]:
            before.append(sentence[:index])
        if sentence[index:]:
            after.append(sentence[index:])
        index = max(0, index - len(sentence))
    return before, after


def _not_before(time_ms: int, sentences: list[Sentence], *, end_ms: int) -> list[Sentence]:
    """Move early words forward in order, sharing the final millisecond if needed."""

    def moved(word: SpeechWord) -> SpeechWord:
        nonlocal time_ms
        if word.start_ms >= time_ms:
            return word
        start_ms = min(time_ms, end_ms - 1)
        time_ms = start_ms + 1
        return SpeechWord(start_ms, max(word.end_ms, time_ms), word.text)

    return [tuple(moved(word) for word in sentence) for sentence in sentences]
