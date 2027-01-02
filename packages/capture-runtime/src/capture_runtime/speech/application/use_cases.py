"""Application use cases for speech transcription."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, TypedDict, TypeGuard

from capture_runtime.speech.domain.transcript import (
    RepetitionLoopPolicy,
    SpeechTranscript,
    SpeechTranscriptSegment,
    SpeechWord,
)
from capture_runtime.speech.domain.transcript.models import SpeechRecognitionResult
from capture_runtime.speech.domain.window import (
    AudioWindow,
    WindowSlicingPolicy,
)
from capture_runtime.speech.domain.window.models import WindowTranscript

# Bounds of what a worker accepts, far above what a capture can ask for. Which languages there
# are and what a term may contain is the contract's; the runtime checks it before a worker starts.
MAX_LANGUAGE_CODE_LENGTH = 16
MAX_EXPECTED_TERMS_LENGTH = 16_384


def looks_like_language_code(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and 0 < len(value) <= MAX_LANGUAGE_CODE_LENGTH


def looks_like_expected_terms(value: object) -> TypeGuard[list[str] | None]:
    return value is None or (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(term, str) and term for term in value)
        and sum(map(len, value)) <= MAX_EXPECTED_TERMS_LENGTH
    )


class SpeechCaptureOptions(TypedDict, total=False):
    require_speech_recognition_gpu: bool
    spoken_language: str | None
    expected_terms: list[str] | None


def expected_terms_prompt(
    terms: Sequence[str], *, lead_in: str = "錄音中可能出現的專有名詞："
) -> str:
    return lead_in + "、".join(terms)


class AudioTranscriber(Protocol):
    """Protocol for transcribing complete audio sources."""

    def transcribe(
        self,
        source_path: Path,
        *,
        should_cancel: Callable[[], bool],
        language: str | None = None,
        expected_terms: list[str] | None = None,
    ) -> SpeechRecognitionResult: ...


class WindowTranscriberPort(Protocol):
    """Protocol for transcribing individual audio windows."""

    def transcribe(self, window: AudioWindow) -> WindowTranscript: ...


class TranscribeAudio:
    """Execute speech transcription on an audio file and return a domain transcript."""

    def __init__(self, transcriber: AudioTranscriber) -> None:
        self._transcriber = transcriber

    def execute(
        self,
        source_path: Path,
        *,
        should_cancel: Callable[[], bool] | None = None,
        language: str | None = None,
        expected_terms: list[str] | None = None,
    ) -> SpeechTranscript:
        cancel_cb = should_cancel or (lambda: False)
        result = self._transcriber.transcribe(
            source_path,
            should_cancel=cancel_cb,
            language=language,
            expected_terms=expected_terms,
        )
        segments = tuple(
            SpeechTranscriptSegment(
                start_ms=s.start_ms,
                end_ms=s.end_ms,
                text=s.text,
                words=tuple(
                    SpeechWord(start_ms=w.start_ms, end_ms=w.end_ms, text=w.text) for w in s.words
                ),
            )
            for s in result.segments
        )
        transcript = SpeechTranscript(
            segments=segments,
            duration_ms=result.duration_ms,
            model=result.model,
            device=result.device,
            digest=result.digest,
            warning=result.warning,
            elapsed_ms=result.elapsed_ms,
            stage_ms=result.stage_ms,
        )
        _ = transcript.text
        return transcript


class TranscribeAudioWindow:
    """Transcribe a decoded audio window in progressive capture."""

    def __init__(self, transcriber: WindowTranscriberPort) -> None:
        self._transcriber = transcriber

    def execute(self, window: AudioWindow) -> WindowTranscript:
        return self._transcriber.transcribe(window)


class SliceAudioStream:
    """Compute progressive window intervals with overlap for an audio duration."""

    def __init__(self, policy: WindowSlicingPolicy | None = None) -> None:
        self._policy = policy or WindowSlicingPolicy()

    def execute(
        self, total_duration_ms: int, *, start_ms: int = 0, include_partial: bool = True
    ) -> tuple[tuple[int, int], ...]:
        return self._policy.compute_windows(
            total_duration_ms, start_ms=start_ms, include_partial=include_partial
        )


class DetectRepetitionLoop:
    """Evaluate token sequence repetition stopping policy."""

    def __init__(self, policy: RepetitionLoopPolicy | None = None) -> None:
        self._policy = policy or RepetitionLoopPolicy()

    def execute(self, tokens: list[int]) -> bool:
        return self._policy.is_repeating_sequence(tokens)


__all__ = [
    "DetectRepetitionLoop",
    "SliceAudioStream",
    "TranscribeAudio",
    "TranscribeAudioWindow",
]
