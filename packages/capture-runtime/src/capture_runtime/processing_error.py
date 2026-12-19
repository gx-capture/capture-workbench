"""Capture processing failures."""

from __future__ import annotations

from capture_runtime.problem_registry import failure_retryable


class CaptureProcessingError(RuntimeError):
    """A safe runtime-side capture processing failure.

    Every failure states its code and whether trying again can succeed;
    `from_registry` takes that value from the failure code registry.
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

    @classmethod
    def from_registry(
        cls, message: str, *, code: str, stage: str = "extraction"
    ) -> CaptureProcessingError:
        """A failure whose retryability is the registered value of its code."""

        return cls(message, code=code, retryable=failure_retryable(code), stage=stage)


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
            retryable=failure_retryable(self.CODE),
        )


class SpeechGpuUnavailable(CaptureProcessingError):
    CODE = "speech_recognition_gpu_unavailable"

    def __init__(self) -> None:
        super().__init__(
            "Speech recognition cannot run on a GPU.",
            code=self.CODE,
            retryable=failure_retryable(self.CODE),
        )
