"""Empty recognition completes in every mode without invoking structuring."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from capture_runtime.capture.application.streaming_capture_service import StreamingCaptureService
from capture_runtime.capture.domain.size_policy import DOCUMENT_MAX_UPLOAD_BYTES, SourceSizePolicy
from capture_runtime.capture.infrastructure.capture_extraction import CaptureExtractionOutcome
from capture_runtime.capture.infrastructure.source_sniffing import sniff_source
from capture_runtime.capture.infrastructure.streaming_repository import StreamingRepository
from capture_runtime.constants.runtime_version import RUNTIME_VERSION
from capture_runtime.contracts import (
    CaptureEngine,
    CaptureEventType,
    CaptureSourceKind,
    CaptureStatus,
    RawCapture,
    StartCapture,
    StructuringMode,
)
from capture_runtime.ocr.infrastructure.ocr_projection import OcrPageInput, OcrPipeline
from capture_runtime.speech.infrastructure.progressive_capture_event import ProgressiveCaptureEvent
from tests.integration.test_streaming_progressive import FixedClock, _open
from tests.unit.test_capture_failure_retryability import _png
from tests.unit.test_speaker_extraction import AUDIO


@pytest.mark.parametrize("mode", list(StructuringMode))
@pytest.mark.parametrize(
    "path", ["ocr", "extraction", "buffered-recording", "progressive-recording"]
)
def test_empty_capture_completes_with_document_and_no_structuring(
    tmp_path: Path, mode: StructuringMode, path: str
) -> None:
    async def scenario() -> None:
        clock = FixedClock()
        recording = path.endswith("recording")
        kind = CaptureSourceKind.RECORDING if recording else CaptureSourceKind.IMAGE
        policy = SourceSizePolicy(DOCUMENT_MAX_UPLOAD_BYTES)
        repository = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        repository.initialize()
        ingestion_id, _ = _open(repository, kind, source=AUDIO if recording else _png())
        engine = CaptureEngine(
            engine="speech-recognition" if recording else "text-recognition",
            model="empty-test",
            digest="sha256:" + "b" * 64,
            device="cpu",
        )
        # Speaker separation runs with the buffered recording and finds no one.
        diarization = (
            CaptureEngine(
                engine="speaker-diarization",
                model="empty-test",
                digest="sha256:" + "c" * 64,
                device="cpu",
            )
            if path == "buffered-recording"
            else None
        )

        class Extractor:
            sniff = staticmethod(sniff_source)

            async def extract(
                self, content: Any, source: Any, cancellation: Any, **kwargs: Any
            ) -> CaptureExtractionOutcome:
                projection = None
                if path == "ocr":
                    projection = OcrPipeline(runtime_version=RUNTIME_VERSION).build(
                        capture_id="empty-capture",
                        source=source,
                        provenance=engine,
                        created_at=clock.now(),
                        pages=[
                            OcrPageInput(
                                page=number,
                                text=" \t",
                                raster_width=10,
                                raster_height=10,
                                raster_scale=1,
                            )
                            for number in (1, 2)
                        ],
                    )
                return CaptureExtractionOutcome(
                    raw=RawCapture(
                        source=source,
                        segments=[],
                        source_text="",
                        extraction_engine=engine,
                        diarization_engine=diarization,
                        created_at=clock.now(),
                    ),
                    ocr_projection=projection,
                )

        class Processor:
            async def process(self, *, source: Any, sink: Any, **kwargs: Any) -> RawCapture:
                await sink(
                    (ProgressiveCaptureEvent(CaptureEventType.COMPLETED, "completed"),), None
                )
                return RawCapture(
                    source=source,
                    segments=[],
                    source_text="",
                    extraction_engine=engine,
                    created_at=clock.now(),
                )

        class Structurer:
            engine_identity = None

            async def structure(self, *args: Any, **kwargs: Any) -> Any:
                pytest.fail("empty recognition must not invoke structuring")

        service = StreamingCaptureService(
            repository,
            clock=clock,
            policy=policy,
            extractor=Extractor(),
            processor=Processor() if path == "progressive-recording" else None,
            structurer=Structurer(),
        )
        try:
            operation = service.start_capture_use_case.execute(
                StartCapture(
                    client_request_id="empty-capture",
                    ingestion_id=ingestion_id,
                    structuring_mode=mode,
                    identify_speakers=path == "buffered-recording",
                )
            )
            await service._tasks[operation.capture_id]
            terminal = service.terminal_result(operation.capture_id)
            assert terminal.operation.status is CaptureStatus.COMPLETED
            assert terminal.operation.error is None
            assert terminal.raw.segments == []
            assert terminal.raw.source_text == ""
            document = terminal.result
            assert document.schema_version == "2"
            assert document.raw_segments == document.blocks == []
            assert document.source_text == document.target_text == ""
            assert document.structuring_engine is None
            assert document.extraction_engine == engine
            assert document.diarization_engine == diarization
            assert document.speakers == []
            # Every processed page is done: two OCR pages, or the one image page.
            pages = {"ocr": (2, 2), "extraction": (1, 1)}.get(path, (None, None))
            assert (terminal.operation.pages_done, terminal.operation.pages_total) == pages
            assert repository.read_result(operation.capture_id) == document
            events = repository.read_events(operation.capture_id, after_sequence=0)
            assert events[-1].event_type is CaptureEventType.COMPLETED
            assert all(
                event.stage not in {"awaiting_structuring", "structuring"} for event in events
            )
            if path == "ocr":
                projection = repository.read_ocr_projection(operation.capture_id)
                assert projection.status.value == "completed"
                assert [page.status.value for page in projection.pages] == ["empty", "empty"]
        finally:
            await service.shutdown()
        reloaded = StreamingRepository(
            tmp_path / "streaming", clock=clock, retention_hours=4, policy=policy
        )
        reloaded.initialize()
        assert reloaded.get_capture(operation.capture_id).status is CaptureStatus.COMPLETED
        assert reloaded.read_result(operation.capture_id) == document

    asyncio.run(scenario())
