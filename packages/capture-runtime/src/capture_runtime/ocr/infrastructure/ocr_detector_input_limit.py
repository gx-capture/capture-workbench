"""Bound detector memory while retaining detail on small text."""

from capture_runtime.contracts import OcrAdapterClass

DETAIL_LIMIT = 2560
REDUCED_MEMORY_LIMIT = 2048
MIN_DEDICATED_MEMORY_BYTES = 7 * 1024**3


def detector_input_limit(
    use_dml: bool, adapter_class: OcrAdapterClass, dedicated_memory_bytes: int | None
) -> tuple[int, str]:
    if not use_dml:
        return DETAIL_LIMIT, "cpu"
    if adapter_class is not OcrAdapterClass.DEDICATED:
        return REDUCED_MEMORY_LIMIT, "non-dedicated"
    if dedicated_memory_bytes is None:
        return REDUCED_MEMORY_LIMIT, "unknown-memory"
    if dedicated_memory_bytes < MIN_DEDICATED_MEMORY_BYTES:
        return REDUCED_MEMORY_LIMIT, "limited-memory"
    return DETAIL_LIMIT, "sufficient-memory"
