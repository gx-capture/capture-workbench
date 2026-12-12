"""A content-sniffed capture extractor with fixed output, for CI and the desktop e2e."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Unpack

from capture_runtime._pdf_source import PdfPageSelectionError
from capture_runtime.capture.infrastructure.capture_extraction import CaptureExtractionOutcome
from capture_runtime.capture.infrastructure.source_sniffing import (
    SNIFF_BYTES,
    SniffedSource,
    sniff_source,
)
from capture_runtime.clock import Clock
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureSource,
    CaptureSourceKind,
    OcrPageScope,
    PageLocator,
    RawCapture,
    RawCaptureSegment,
    TimeLocator,
    project_source_text,
)
from capture_runtime.pdf_page_selection import is_pdf_page_selection
from capture_runtime.processing_error import SpeechGpuUnavailable
from capture_runtime.speech.application.use_cases import SpeechCaptureOptions


def _engine_digest(engine: str, model: str) -> str:
    value = hashlib.sha256(f"{engine}:{model}".encode()).hexdigest()
    return f"sha256:{value}"


class DeterministicCaptureExtractor:
    """Content-sniffed fake for CI and the independently testable harness."""

    def __init__(
        self, clock: Clock, *, delay_seconds: float = 0, speech_gpu_available: bool = True
    ) -> None:
        self._speech_gpu_available = speech_gpu_available
        self._clock = clock
        self._delay_seconds = delay_seconds

    def sniff(self, content: bytes) -> SniffedSource:
        return sniff_source(content)

    async def extract(
        self,
        content: bytes | Path,
        source: CaptureSource,
        cancel_event: asyncio.Event,
        *,
        pdf_page_numbers: tuple[int, ...] | None = None,
        ocr_progress: Callable[[int, int], None] | None = None,
        identify_speakers: bool = False,
        staged_progress: Callable[[str, int], None] | None = None,
        **speech_options: Unpack[SpeechCaptureOptions],
    ) -> CaptureExtractionOutcome:
        if isinstance(content, Path):
            with content.open("rb") as recording:
                sniffed = self.sniff(recording.read(SNIFF_BYTES))
                recording.seek(0)
                content = recording.read(1024 * 1024)
        else:
            sniffed = self.sniff(content[:SNIFF_BYTES])
        if self._delay_seconds:
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=self._delay_seconds)
            except TimeoutError:
                pass
        if cancel_event.is_set():
            raise asyncio.CancelledError

        text = self._fixture_text(content, sniffed.kind, source.sha256)
        scope: OcrPageScope | None = None
        if sniffed.kind is CaptureSourceKind.RECORDING:
            required = speech_options.get("require_speech_recognition_gpu", False)
            if required and not self._speech_gpu_available:
                raise SpeechGpuUnavailable()
            parts = [part.strip() for part in text.split("|") if part.strip()]
            segments = [
                RawCaptureSegment(
                    segment_id=f"segment-{index + 1}",
                    order=index,
                    locator=TimeLocator(
                        start_ms=index * 1000,
                        end_ms=(index + 1) * 1000,
                    ),
                    text=part,
                )
                for index, part in enumerate(parts)
            ]
            engine = CaptureEngine(
                engine="speech-recognition",
                model="deterministic-speech-v1",
                digest=_engine_digest("speech-recognition", "deterministic-speech-v1"),
                device="cuda" if required else "fake",
                expected_term_count=len(speech_options.get("expected_terms") or ()) or None,
            )
        else:
            source_pages = [part.strip() for part in text.split("\f")]
            page_numbers = tuple(range(1, len(source_pages) + 1))
            if pdf_page_numbers is not None:
                if not is_pdf_page_selection(pdf_page_numbers):
                    raise PdfPageSelectionError(
                        "PDF page selection must list source pages in ascending order "
                        "without duplicates."
                    )
                if pdf_page_numbers[-1] > len(source_pages):
                    raise PdfPageSelectionError(
                        f"PDF page selection includes page {pdf_page_numbers[-1]}, "
                        f"but the PDF has {len(source_pages)} pages."
                    )
                page_numbers = tuple(pdf_page_numbers)
            # Each page keeps its source page number, selected or not.
            page_texts = [
                (page_number, source_pages[page_number - 1])
                for page_number in page_numbers
                if source_pages[page_number - 1]
            ]
            segments = [
                RawCaptureSegment(
                    segment_id=f"segment-{index + 1}",
                    order=index,
                    locator=PageLocator(page=page_number),
                    text=part,
                )
                for index, (page_number, part) in enumerate(page_texts)
            ]
            engine = CaptureEngine(
                engine="text-recognition",
                model="deterministic-ocr-v1",
                digest=_engine_digest("text-recognition", "deterministic-ocr-v1"),
                device="fake",
            )
            scope = (
                OcrPageScope(
                    source_page_count=len(text.split("\f")),
                    requested_page_numbers=list(pdf_page_numbers),
                    processed_page_numbers=list(pdf_page_numbers),
                )
                if sniffed.kind is CaptureSourceKind.PDF and pdf_page_numbers is not None
                else None
            )
        return CaptureExtractionOutcome(
            raw=RawCapture(
                source=source,
                segments=segments,
                source_text=project_source_text(segments),
                extraction_engine=engine,
                warnings=[],
                ocr_page_scope=scope,
                created_at=self._clock.now(),
            )
        )

    @staticmethod
    def _fixture_text(content: bytes, kind: CaptureSourceKind, sha256: str) -> str:
        marker = b"CAPTURE_TEXT:"
        marker_index = content.find(marker)
        if marker_index >= 0:
            candidate = content[marker_index + len(marker) :].decode("utf-8", errors="ignore")
            candidate = candidate.strip("\x00\r\n ")
            if candidate:
                return candidate
        return f"Deterministic {kind.value} capture {sha256[:12]}"


__all__ = ["DeterministicCaptureExtractor"]
