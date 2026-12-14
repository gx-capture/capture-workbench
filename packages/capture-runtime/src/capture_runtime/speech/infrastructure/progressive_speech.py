"""Window transcriber adapter that preserves speech recognition provenance rules."""

from __future__ import annotations

import tempfile
import wave
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from capture_runtime.constants import PROGRESSIVE_WINDOW_TEMP_PREFIX
from capture_runtime.contracts import CaptureEngine
from capture_runtime.speech.domain.window.models import (
    WindowTranscript,
    WindowTranscriptSegment,
)
from capture_runtime.speech.infrastructure.progressive_audio import (
    DecodedAudioWindow,
    ProgressiveAudioSession,
    ProgressiveSessionEvent,
)
from capture_runtime.speech.infrastructure.speech_transcript import SpeechRecognitionAdapter


class SpeechRecognitionWindowTranscriber:
    """Adapt bounded PCM windows to the GPU-first TEA-ASR adapter."""

    def __init__(
        self,
        adapter: SpeechRecognitionAdapter,
        *,
        temp_dir: Path,
        sample_rate: int = 16_000,
        language: str | None = None,
        expected_terms: list[str] | None = None,
    ) -> None:
        if sample_rate <= 0:
            raise ValueError("Speech recognition sample rate must be positive")
        self.adapter = adapter
        self.temp_dir = temp_dir
        self.sample_rate = sample_rate
        self.language = language
        self._expected_terms = expected_terms
        # Provenance times the whole recording, so add up every window.
        self._elapsed_ms = 0
        self._stage_ms: dict[str, int] = {}
        self._recognition_device: str | None = None

    def transcribe(self, window: DecodedAudioWindow) -> WindowTranscript:
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=PROGRESSIVE_WINDOW_TEMP_PREFIX,
            suffix=".wav",
            dir=self.temp_dir,
            delete=False,
        ) as temporary:
            path = Path(temporary.name)
        try:
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(self.sample_rate)
                audio.writeframes(window.payload)
            result = self.adapter.transcribe(
                path,
                should_cancel=lambda: False,
                language=self.language,
                expected_terms=self._expected_terms,
            )
            self._elapsed_ms += result.elapsed_ms or 0
            if not result.silent:
                self._recognition_device = result.device
            for stage, milliseconds in (result.stage_ms or {}).items():
                self._stage_ms[stage] = self._stage_ms.get(stage, 0) + milliseconds
            return WindowTranscript(
                segments=tuple(
                    WindowTranscriptSegment(item.start_ms, item.end_ms, item.text, item.words)
                    for item in result.segments
                ),
                extraction_engine=CaptureEngine(
                    engine="speech-recognition",
                    model=result.model,
                    digest=result.digest,
                    device=self._recognition_device or result.device,
                    elapsed_ms=self._elapsed_ms if result.elapsed_ms is not None else None,
                    stage_ms=dict(self._stage_ms) or None,
                    expected_term_count=len(self._expected_terms or ()) or None,
                ),
                warnings=(result.device_warning,) if result.device_warning else (),
                unfinished_chunks=result.unfinished_chunks,
            )
        finally:
            path.unlink(missing_ok=True)


class ProgressiveSpeechWorkerBackend:
    """Bind the binary worker protocol to one progressive session per START."""

    def __init__(
        self, session_factory: Callable[[dict[str, Any]], ProgressiveAudioSession]
    ) -> None:
        self._session_factory = session_factory
        self._session: ProgressiveAudioSession | None = None

    @property
    def session(self) -> ProgressiveAudioSession:
        if self._session is None:
            raise RuntimeError("progressive session has not started")
        return self._session

    def start(self, metadata: dict[str, Any]) -> None:
        self._session = self._session_factory(metadata)

    def input(self, window: DecodedAudioWindow) -> Iterable[ProgressiveSessionEvent]:
        return tuple(self._with_provenance(self.session.consume_window(window)))

    def finish(self) -> Iterable[ProgressiveSessionEvent]:
        try:
            return tuple(self._with_provenance(self.session.finish()))
        finally:
            self._session = None

    def cancel(self) -> None:
        try:
            self.session.cancel()
        finally:
            self._session = None

    def _with_provenance(
        self,
        events: Iterable[ProgressiveSessionEvent],
    ) -> Iterable[ProgressiveSessionEvent]:
        for event in events:
            yield replace(event, extraction_engine=self.session.extraction_engine)


__all__ = [
    "SpeechRecognitionWindowTranscriber",
    "ProgressiveSpeechWorkerBackend",
]
