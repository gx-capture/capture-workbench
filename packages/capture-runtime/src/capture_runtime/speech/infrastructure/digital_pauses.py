"""Shortens long digital pauses before recognition and maps times back to the recording.

A long stretch of exact silence inside a chunk makes TEA-ASR leave out whole turns (#570).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from typing import Any, NamedTuple

SAMPLE_RATE = 16_000
# One step of 16-bit audio: dithered silence counts as silence, room noise does not.
_SILENCE_STEP = 1 / 32768
_PAUSE_LIMIT = SAMPLE_RATE // 2
# What stays of a shortened pause on each side of the cut.
_PAUSE_EDGE = _PAUSE_LIMIT // 2
_SCAN_SAMPLES = SAMPLE_RATE * 10


class SpeechTimeline(NamedTuple):
    """Shortened audio, and where each of its samples lies in the original recording.

    ``cuts`` are the positions in the shortened audio where silence was removed.
    ``offsets`` are the samples removed up to each position, starting with none.
    """

    samples: Any
    cuts: tuple[int, ...] = ()
    offsets: tuple[int, ...] = (0,)
    silent: bool = False

    @property
    def duration_ms(self) -> int:
        """The length of the original recording."""
        return round((len(self.samples) + self.offsets[-1]) / SAMPLE_RATE * 1000)

    def original(self, sample: int, *, end: bool = False) -> int:
        """Where silence was removed, an end lies before it and a start after it."""
        position = min(max(0, sample), len(self.samples))
        index = (bisect_left if end else bisect_right)(self.cuts, position)
        return position + self.offsets[index]

    def milliseconds(self, sample: int, *, end: bool = False) -> int:
        return min(self.duration_ms, round(self.original(sample, end=end) * 1000 / SAMPLE_RATE))

    def word_times(self, begin: float, end: float, chunk_end: float) -> tuple[int, int]:
        """A word's range in the recording, from its seconds in the shortened audio."""
        begin, end = min(begin, chunk_end), min(end, chunk_end)
        if not self.cuts:
            return round(begin * 1000), round(max(begin, end) * 1000)
        first, last = round(begin * SAMPLE_RATE), round(end * SAMPLE_RATE)
        # A word is spoken on one side of removed silence: the side where it starts, unless
        # the aligner started it inside the pause and only the other side has sound.
        index = bisect_right(self.cuts, first)
        if index < len(self.cuts):
            cut = self.cuts[index]
            if first >= cut - _PAUSE_EDGE and last > cut + _PAUSE_EDGE:
                first = cut + _PAUSE_EDGE
                index += 1
        if index < len(self.cuts):
            last = min(last, self.cuts[index])
        # A word capped at the chunk boundary belongs to the chunk that just ended.
        start_ms = self.milliseconds(first, end=first == round(chunk_end * SAMPLE_RATE))
        return start_ms, max(start_ms, self.milliseconds(last, end=True))


def _digital_pauses(audio: Any) -> Iterator[tuple[int, int]]:
    """Carry the last audible sample across blocks, so a pause may last for hours."""
    import numpy as np

    previous = -1
    for offset in range(0, len(audio), _SCAN_SAMPLES):
        block = audio[offset : offset + _SCAN_SAMPLES]
        audible = np.flatnonzero(np.abs(block) > _SILENCE_STEP) + offset
        if not audible.size:
            continue
        indices = np.insert(audible, 0, previous)
        for index in np.flatnonzero(np.diff(indices) > _PAUSE_LIMIT + 1):
            yield int(indices[index]) + 1, int(indices[index + 1])
        previous = int(audible[-1])
    if previous == -1 or len(audio) - previous > _PAUSE_LIMIT + 1:
        yield previous + 1, len(audio)


def shorten_digital_pauses(audio: Any) -> SpeechTimeline:
    """Keep both edges of each pause, so speech keeps its immediate context."""
    import numpy as np

    pieces = []
    cuts: list[int] = []
    offsets = [0]
    cursor = 0
    for left, right in _digital_pauses(audio):
        if left == 0 and right == len(audio):
            return SpeechTimeline(audio, silent=True)
        stop = left + _PAUSE_EDGE
        pieces.append(audio[cursor:stop])
        cuts.append(stop - offsets[-1])
        cursor = right - _PAUSE_EDGE
        offsets.append(cursor - cuts[-1])
    if not cuts:
        return SpeechTimeline(audio)
    pieces.append(audio[cursor:])
    return SpeechTimeline(np.concatenate(pieces), tuple(cuts), tuple(offsets))
