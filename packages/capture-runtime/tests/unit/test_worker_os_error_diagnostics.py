"""A worker's OSError reaches the runtime's diagnostics by type and number only."""

from __future__ import annotations

import io
import json
import os
import struct
import sys
from typing import Any

import pytest

from capture_runtime.processing_error import SpeechRecognitionMemoryExhausted
from capture_runtime.speech.infrastructure.progressive_audio import ProgressiveSessionEvent
from capture_runtime.speech.infrastructure.speech_session import (
    SessionFrameType,
    encode_control,
)
from capture_runtime.worker_process import WorkerFailureDiagnostics, _worker_diagnostics
from capture_runtime.worker_stage_policy import (
    WorkerOsError,
    os_error_number,
    parse_worker_error_marker,
    worker_error_marker,
)
from capture_runtime.workers.server import report_worker_error
from capture_runtime.workers.speech_session_server import serve_session

_PRIVATE = r"C:\Users\secret-user\models\aligner\model.safetensors"


class _WindowsError(OSError):
    """An OSError carrying a Windows error code, on any platform."""

    winerror = 1455


def _paging_file_error() -> OSError:
    """What a failed commit raises on Windows, built on any platform."""

    error = OSError(12, "The paging file is too small", _PRIVATE)
    error.winerror = 1455  # type: ignore[misc]
    return error


class _LibraryError(FileNotFoundError):
    """An OSError subclass of a dependency, with a name of its own."""


def test_an_os_error_with_a_windows_error_reports_type_and_that_number(
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = _WindowsError(12, "The paging file is too small", _PRIVATE)

    report_worker_error(error)

    assert capsys.readouterr().err == "\ncapture-worker-error:OSError:1455\n"


@pytest.mark.skipif(os.name != "nt", reason="Python sets winerror only on Windows")
def test_a_windows_os_error_reports_its_windows_error_not_its_errno() -> None:
    error = OSError(None, "The paging file is too small", _PRIVATE, 1455)

    assert error.winerror == 1455
    assert error.errno != 1455
    assert worker_error_marker(error) == "capture-worker-error:OSError:1455"


def test_an_os_error_with_only_errno_reports_type_and_errno(
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_worker_error(FileNotFoundError(2, "No such file or directory", _PRIVATE))

    assert capsys.readouterr().err == "\ncapture-worker-error:FileNotFoundError:2\n"


def test_an_os_error_without_a_number_reports_its_type_only() -> None:
    assert worker_error_marker(OSError(_PRIVATE)) == "capture-worker-error:OSError"


def test_a_dependencys_os_error_is_reported_as_its_nearest_built_in_type() -> None:
    error = _LibraryError(2, "missing", _PRIVATE)

    assert worker_error_marker(error) == "capture-worker-error:FileNotFoundError:2"


def test_a_wrapped_rust_os_error_reports_its_type_and_number_without_paths() -> None:
    inner = _rust_error(
        f"{_PRIVATE}: The paging file is too small for this operation to complete. (os error 1455)"
    )
    wrapped = RuntimeError(f"failed to load {_PRIVATE}")
    wrapped.__cause__ = inner

    marker = worker_error_marker(wrapped)

    assert marker == "capture-worker-error:OSError:1455"
    assert "secret-user" not in marker
    assert "failed to load" not in marker


def _rust_error(message: str) -> OSError:
    """What a Rust library such as safetensors raises: no errno and no winerror."""

    error = OSError(message)
    assert (error.errno, getattr(error, "winerror", None)) == (None, None)
    return error


def test_a_rust_os_error_reports_the_number_at_the_end_of_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = _rust_error(
        f"{_PRIVATE}: The paging file is too small for this operation to complete. (os error 1455)"
    )

    report_worker_error(error)

    err = capsys.readouterr().err
    assert err == "\ncapture-worker-error:OSError:1455\n"
    assert "secret-user" not in err
    assert parse_worker_error_marker(err) == WorkerOsError("OSError", 1455)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            _WindowsError(12, "Access is denied. (os error 5)", _PRIVATE),
            "capture-worker-error:OSError:1455",
        ),
        (
            FileNotFoundError(2, "No such file or directory (os error 1455)", _PRIVATE),
            "capture-worker-error:FileNotFoundError:2",
        ),
    ],
)
def test_winerror_and_errno_come_before_the_message(error: OSError, expected: str) -> None:
    assert worker_error_marker(error) == expected


class _OutOfRangeWindowsError(OSError):
    winerror = 2**32


@pytest.mark.parametrize(
    "error",
    [
        OSError(-1, "Access is denied. (os error 5)"),
        OSError(True, "Access is denied. (os error 5)"),
        _OutOfRangeWindowsError("Access is denied. (os error 5)"),
    ],
)
def test_an_invalid_carried_number_is_not_replaced_by_the_message(error: OSError) -> None:
    # errno True makes Python pick PermissionError; only the missing number matters here.
    marker = worker_error_marker(error)
    assert marker is not None
    assert marker == f"capture-worker-error:{marker.split(':')[1]}"
    assert os_error_number(error) is None


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("The operation completed. (os error 0)", 0),
        ("Unknown error. (os error 4294967295)", 0xFFFF_FFFF),
        ("Access is denied. (os error 5) \n", 5),
    ],
)
def test_a_rust_os_error_reports_each_number_in_range(message: str, expected: int) -> None:
    assert worker_error_marker(_rust_error(message)) == f"capture-worker-error:OSError:{expected}"


@pytest.mark.parametrize(
    "message",
    [
        f"The paging file is too small: {_PRIVATE}",
        "The paging file is too small. (os error )",
        "The paging file is too small. (os error -1455)",
        "The paging file is too small. (os error - 1455)",
        "The paging file is too small. (os error 10000000000)",
        "The paging file is too small. (OS error 1455)",
        "The paging file is too small. (os error  1455)",
        "The paging file is too small. (os error 0x5AF)",
        "The paging file is too small. (os error 4294967296)",
        "The paging file is too small. (os error 99999999999)",
        "The paging file is too small. (os error ١٤٥٥)",
        f"The paging file is too small. (os error 1455): {_PRIVATE}",
        "(os error 1455",
        "",
    ],
)
def test_a_rust_os_error_without_a_valid_trailing_number_reports_its_type_only(
    message: str,
) -> None:
    assert worker_error_marker(_rust_error(message)) == "capture-worker-error:OSError"


@pytest.mark.parametrize(
    "error", [RuntimeError(_PRIVATE), MemoryError(), ValueError(_PRIVATE), KeyError(_PRIVATE)]
)
def test_another_exception_reports_nothing(
    capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    report_worker_error(error)

    assert worker_error_marker(error) is None
    assert capsys.readouterr().err == ""


def test_a_report_that_cannot_be_written_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", None)

    report_worker_error(_WindowsError(12, "The paging file is too small", _PRIVATE))


def test_report_worker_error_surrounds_the_marker_with_newlines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = _WindowsError(12, "The paging file is too small", _PRIVATE)

    report_worker_error(error)

    err = capsys.readouterr().err
    assert err.startswith("\n")
    assert err.endswith("\n")
    assert err[1:-1] == worker_error_marker(error)


def test_a_carriage_return_line_followed_by_a_reported_error_still_parses(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sys.stderr.write("progress 50%\r")
    report_worker_error(_WindowsError(12, "The paging file is too small", _PRIVATE))

    assert parse_worker_error_marker(capsys.readouterr().err) == WorkerOsError("OSError", 1455)


def test_a_marker_appended_directly_after_carriage_return_parses_to_nothing() -> None:
    stderr = "progress 50%\rcapture-worker-error:OSError:1455\n"

    assert parse_worker_error_marker(stderr) == WorkerOsError(None, None)


_START = encode_control(
    SessionFrameType.START,
    {
        "protocolVersion": "3",
        "sessionId": "session-1",
        "sampleRate": 16_000,
        "channels": 1,
        "windowMs": 120_000,
        "overlapMs": 30_000,
        "source": {
            "sha256": "a" * 64,
            "fileName": "sample.wav",
            "mediaType": "audio/wav",
            "bytes": 1_000,
        },
    },
)


class _FailingBackend:
    def start(self, metadata: dict[str, Any]) -> None:
        raise _paging_file_error()

    def input(self, window: object) -> list[ProgressiveSessionEvent]:
        return []

    def finish(self) -> list[ProgressiveSessionEvent]:
        return []

    def cancel(self) -> None:
        pass


def test_a_session_worker_reports_the_os_error_and_keeps_its_failure_frame(
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = io.BytesIO()

    serve_session(
        _FailingBackend(),
        stdin=io.BytesIO(_START),
        stdout=output,
        failure_context=lambda: "speech-transcription-call-complete",
    )

    frame = output.getvalue()
    frame_type, size = struct.unpack(">BI", frame[:5])
    assert frame_type == ord(SessionFrameType.ERROR.value)
    assert json.loads(frame[5 : 5 + size]) == {
        "code": "session_failed",
        "message": "Speech recognition session failed at OSError after stage "
        "speech-transcription-call-complete.",
        "retryable": True,
    }
    assert capsys.readouterr().err == "\ncapture-worker-error:OSError:1455\n"


class _MemoryExhaustedBackend(_FailingBackend):
    def start(self, metadata: dict[str, Any]) -> None:
        raise SpeechRecognitionMemoryExhausted() from _paging_file_error()


def test_a_session_worker_that_ran_out_of_memory_reports_its_code_and_the_number(
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = io.BytesIO()

    serve_session(
        _MemoryExhaustedBackend(),
        stdin=io.BytesIO(_START),
        stdout=output,
        failure_context=lambda: "speech-transcription-call-complete",
    )

    frame = output.getvalue()
    frame_type, size = struct.unpack(">BI", frame[:5])
    assert frame_type == ord(SessionFrameType.ERROR.value)
    assert json.loads(frame[5 : 5 + size]) == {
        "code": "speech_recognition_memory_exhausted",
        "message": "Speech recognition ran out of memory.",
        "retryable": True,
    }
    assert capsys.readouterr().err == "\ncapture-worker-error:OSError:1455\n"


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("capture-worker-error:OSError:1455\n", WorkerOsError("OSError", 1455)),
        ("capture-worker-error:PermissionError:5\r\n", WorkerOsError("PermissionError", 5)),
        ("capture-worker-error:OSError", WorkerOsError("OSError", None)),
        ("capture-worker-error:OSError:4294967295\n", WorkerOsError("OSError", 0xFFFF_FFFF)),
        # The last marker is the error that ended the run.
        (
            "capture-worker-error:FileNotFoundError:2\ncapture-worker-error:OSError:1455\n",
            WorkerOsError("OSError", 1455),
        ),
        # An older worker writes no marker.
        ("capture-worker-stage:speech-transcription-call-complete\n", WorkerOsError(None, None)),
        ("", WorkerOsError(None, None)),
    ],
)
def test_the_runtime_reads_a_valid_marker(stderr: str, expected: WorkerOsError) -> None:
    assert parse_worker_error_marker(stderr) == expected


@pytest.mark.parametrize(
    ("marker", "expected"),
    [
        (f"SafetensorError:{_PRIVATE}", WorkerOsError(None, None)),
        ("C_Users_secret_user:1455", WorkerOsError(None, 1455)),
        ("oserror:1455", WorkerOsError(None, 1455)),
        ("OSError:4294967296", WorkerOsError("OSError", None)),
        ("OSError:99999999999999999999", WorkerOsError("OSError", None)),
        ("OSError:-1", WorkerOsError("OSError", None)),
        ("OSError:0x5AF", WorkerOsError("OSError", None)),
        ("OSError:1455 paging file", WorkerOsError("OSError", None)),
        (f"OSError:1455:{_PRIVATE}", WorkerOsError("OSError", None)),
        ("OSError:١٤٥٥", WorkerOsError("OSError", None)),
        ("x" * 4096, WorkerOsError(None, None)),
    ],
)
def test_the_runtime_drops_each_value_that_does_not_validate(
    marker: str, expected: WorkerOsError
) -> None:
    assert parse_worker_error_marker(f"capture-worker-error:{marker}\n") == expected


def test_worker_diagnostics_carry_the_marker_and_no_other_stderr_text() -> None:
    stderr = "\n".join(
        [
            f"OSError: [WinError 1455] The paging file is too small: '{_PRIVATE}'",
            "capture-worker-stage:speech-transcription-call-complete",
            "capture-worker-error:OSError:1455",
        ]
    )

    diagnostics = _worker_diagnostics(
        stderr,
        failure_class="response-error",
        fallback_stage="worker-process-response-error",
        exit_code=1,
    )

    assert diagnostics == WorkerFailureDiagnostics(
        stage_sequence=("speech-transcription-call-complete",),
        failure_class="response-error",
        exit_code=1,
        worker_error_type="OSError",
        os_error_number=1455,
    )


def test_worker_diagnostics_without_a_marker_have_no_os_error() -> None:
    diagnostics = _worker_diagnostics(
        "capture-worker-stage:speech-transcription-call-complete\n",
        failure_class="response-error",
        exit_code=1,
    )

    assert (diagnostics.worker_error_type, diagnostics.os_error_number) == (None, None)


@pytest.mark.parametrize(
    ("worker_error_type", "os_error_number"),
    [(_PRIVATE, -1), ("RuntimeError", 2**32), (["OSError"], True), (None, "1455")],
)
def test_diagnostics_drop_invalid_os_error_values_instead_of_failing(
    worker_error_type: Any, os_error_number: Any
) -> None:
    diagnostics = WorkerFailureDiagnostics(
        stage_sequence=(),
        failure_class="worker",
        worker_error_type=worker_error_type,
        os_error_number=os_error_number,
    )

    assert (diagnostics.worker_error_type, diagnostics.os_error_number) == (None, None)
