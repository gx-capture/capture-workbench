"""One OCR page as an OCR adapter returns it, and the adapter ports.

``OcrTextResult`` carries the recognized text and regions of one page image
with its provenance; the layout evidence and page route are internal audit
records that no public contract projects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from capture_runtime.contracts import OcrProvenance
from capture_runtime.ocr.domain import PageRegion, UnwrittenLine
from capture_runtime.ocr.infrastructure.ocr_composite_regions import CompositeSplit
from capture_runtime.ocr.infrastructure.ocr_reading_order import ReadingPlan
from capture_runtime.ocr.infrastructure.ocr_region_lineage import RegionSource
from capture_runtime.ocr.infrastructure.ocr_vertical_routing import PageRoute
from capture_runtime.worker_probe import EngineProbe


@dataclass(frozen=True, slots=True)
class OcrTextResult:
    text: str
    device: str
    model: str
    digest: str
    warning: str | None = None
    regions: tuple[OcrRegion, ...] = ()
    raster_width: int | None = None
    raster_height: int | None = None
    raster_scale: float = 1
    region_confidences: tuple[float, ...] = ()
    # Printed lines beside the text with nothing written on them. No part of the text.
    unwritten_lines: tuple[UnwrittenLine, ...] = ()
    profile_id: str | None = None
    profile_spec_sha256: str | None = None
    provenance: OcrProvenance | None = None
    # Internal source/span audit only; worker/projection public schemas are unchanged.
    layout_evidence: OcrLayoutEvidence | None = None
    # Internal: which reader produced the page and why. Absent when no reader is installed.
    page_route: PageRoute | None = None
    # Internal: how many degrees clockwise the page as given is turned from the picture
    # that was recognized. Every position above is on the page as given.
    page_turn: int = 0
    # Internal: the page had no text, so its recognition models did not run and this
    # run's DirectML execution evidence is still open. Such a result has no provenance;
    # the worker holds the page back until a later page closes the evidence.
    execution_evidence_pending: bool = False


# Backwards compatibility alias for domain PageRegion
OcrRegion = PageRegion


@dataclass(frozen=True, slots=True)
class OcrLayoutEvidence:
    reading_plan: ReadingPlan
    sources: tuple[RegionSource, ...]
    splits: tuple[CompositeSplit, ...]
    parent_regions: tuple[OcrRegion, ...]
    parent_slots: tuple[tuple[int, int], ...]


class VerticalReaderLine(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def polygon(self) -> tuple[tuple[float, float], ...]: ...

    @property
    def confidence(self) -> float: ...


class VerticalReader(Protocol):
    def read_png(self, image_png: bytes) -> tuple[VerticalReaderLine, ...]: ...


class OcrAdapter(Protocol):
    def probe(self) -> EngineProbe: ...

    def extract_png(self, image_png: bytes) -> OcrTextResult: ...


__all__ = [
    "OcrAdapter",
    "OcrLayoutEvidence",
    "OcrRegion",
    "OcrTextResult",
    "VerticalReader",
    "VerticalReaderLine",
]
