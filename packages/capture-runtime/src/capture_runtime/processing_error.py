"""Capture processing failures.

The engine workers raise and report some of these, so this module does not import
the failure code registry: a new code would otherwise change every worker. The
runtime makes a failure from a registered code with `problem_registry.registered_failure`.
"""

from __future__ import annotations


class CaptureProcessingError(RuntimeError):
    """A safe runtime-side capture processing failure.

    Every failure states its code and whether trying again can succeed.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool,
        stage: str = "extraction",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.stage = stage


class SpeechRecognitionMemoryExhausted(CaptureProcessingError):
    """The speech recognition worker could not get the memory it needed.

    Raised from the error that ran out of memory, which stays its cause for the
    runtime's diagnostic log.
    """

    CODE = "speech_recognition_memory_exhausted"

    def __init__(self) -> None:
        super().__init__(
            "Speech recognition ran out of memory.",
            code=self.CODE,
            retryable=True,
        )


class SpeechGpuUnavailable(CaptureProcessingError):
    CODE = "speech_recognition_gpu_unavailable"

    def __init__(self) -> None:
        super().__init__(
            "Speech recognition cannot run on a GPU.",
            code=self.CODE,
            retryable=False,
        )
