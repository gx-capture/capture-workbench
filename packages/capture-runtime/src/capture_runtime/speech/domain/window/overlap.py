"""Joins the text of two consecutive windows in the stretch that both of them heard."""

from __future__ import annotations

from difflib import SequenceMatcher
from itertools import chain, takewhile

from capture_runtime.speech.domain.transcript.models import SENTENCE_ENDINGS, SpeechWord

# The words of one recognized sentence, in the time of the recording.
Sentence = tuple[SpeechWord, ...]

# A shorter run of equal words can also come from two different utterances.
MIN_COMMON_WORDS = 8
# The recognizer's longest chunk, and so the longest sentence a single window writes.
MAX_SENTENCE_MS = 35_000


def join_overlap(
    earlier: list[Sentence], later: list[Sentence], *, middle_ms: int, end_ms: int
) -> tuple[list[Sentence], list[Sentence]]:
    """What stays of the earlier window's last sentences, and of the later window's.

    The windows meet at the end of the longest run of words that both of them wrote. Times
    alone cannot show where that is: when the recognizer leaves out a stretch, the aligner
    can place the words after it many seconds too early. Without such a run, the earlier
    window keeps its words up to the middle of the overlap, and the later one from there.
    """
    heard = takewhile(lambda word: word.start_ms < end_ms, chain.from_iterable(later))
    run = SequenceMatcher(
        None,
        [_spoken(word) for word in chain.from_iterable(earlier)],
        [_spoken(word) for word in heard],
        autojunk=False,
    ).find_longest_match()
    if run.size < MIN_COMMON_WORDS:
        return (
            _split(earlier, _words_before(middle_ms, earlier))[0],
            _split(later, _words_before(middle_ms, later))[1],
        )
    kept, _ = _split(earlier, run.a + run.size)
    dropped, rest = _split(later, run.b + run.size)
    last = kept[-1][-1]
    rest = _not_before(last.end_ms, rest)
    inside_sentence = len(dropped) + len(rest) > len(later)
    if inside_sentence and not last.text.rstrip().endswith(SENTENCE_ENDINGS):
        whole = kept[-1] + rest[0]
        if whole[-1].end_ms - whole[0].start_ms <= MAX_SENTENCE_MS:
            kept.pop()
            rest[0] = whole
    return kept, rest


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


def _not_before(time_ms: int, sentences: list[Sentence]) -> list[Sentence]:
    """Move words that were placed too early, in their order, so no text changes its place."""

    def moved(word: SpeechWord) -> SpeechWord:
        nonlocal time_ms
        if word.start_ms >= time_ms:
            return word
        start_ms, time_ms = time_ms, time_ms + 1
        return SpeechWord(start_ms, max(word.end_ms, time_ms), word.text)

    return [tuple(moved(word) for word in sentence) for sentence in sentences]
