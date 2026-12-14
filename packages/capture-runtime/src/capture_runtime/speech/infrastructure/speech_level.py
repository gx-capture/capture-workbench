"""Raises quiet speech for recognition, so that a distant speaker is less often left out (#529)."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from capture_runtime.speech.infrastructure.digital_pauses import SAMPLE_RATE

LEVEL_FILTER = "speechnorm"
# Raise each half wave towards a peak of 0.95, by no more than 20 times (26 dB).
LEVEL_OPTIONS = "p=0.95:e=20"


def can_raise_quiet_speech() -> bool:
    import av.filter

    return LEVEL_FILTER in av.filter.filters_available


def raise_quiet_speech(audio: Any) -> Any:
    """Return the same mono audio with its quiet stretches louder. No sample moves.

    Give it a whole recording, not single chunks: the gain depends on the sound before, and
    the benefit was measured with one pass over the recording.
    """
    import av.filter
    import numpy as np

    graph = av.filter.Graph()
    graph.link_nodes(
        graph.add_abuffer(format="fltp", sample_rate=SAMPLE_RATE, layout="mono"),
        graph.add(LEVEL_FILTER, LEVEL_OPTIONS),
        graph.add("abuffersink"),
    ).configure()
    raised = np.empty(len(audio), dtype=np.float32)
    filled = 0

    def collect() -> None:
        nonlocal filled
        while True:
            try:
                piece = graph.pull().to_ndarray()[0]
            except (BlockingIOError, EOFError):
                return
            raised[filled : filled + len(piece)] = piece[: len(raised) - filled]
            filled += len(piece)

    for offset in range(0, len(audio), SAMPLE_RATE):
        frame = av.AudioFrame.from_ndarray(
            audio[None, offset : offset + SAMPLE_RATE], format="fltp", layout="mono"
        )
        frame.sample_rate = SAMPLE_RATE
        frame.time_base = Fraction(1, SAMPLE_RATE)
        frame.pts = offset
        graph.push(frame)
        collect()
    graph.push(None)
    collect()
    if filled != len(audio):
        raise ValueError("Raising quiet speech changed the length of the audio.")
    return raised
