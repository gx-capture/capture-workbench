from __future__ import annotations

import locale
from types import SimpleNamespace

import pytest

from capture_runtime.ocr.infrastructure.native_error_text import native_error_text
from capture_runtime.ocr.infrastructure.ocr_onnx_adapter import OnnxOcrAdapter
from capture_runtime.worker_probe import EngineRuntimeUnavailableError


def test_decodes_cp950_unicode_decode_error(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "887A0006 GPU 將不會回應更多命令".encode("cp950")
    error = UnicodeDecodeError("utf-8", raw, 13, 14, "invalid start byte")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp950")

    result = native_error_text(error)

    assert result.startswith("UnicodeDecodeError: ")
    assert "887A0006" in result
    assert "將不會回應更多命令" in result


def test_decodes_chained_unicode_decode_error(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "887A0006 GPU 將不會回應更多命令".encode("cp950")
    decode_error = UnicodeDecodeError("utf-8", raw, 13, 14, "invalid start byte")
    try:
        raise RuntimeError("outer failure") from decode_error
    except RuntimeError as exc:
        chained = exc
    monkeypatch.setattr(locale, "getencoding", lambda: "cp950")

    result = native_error_text(chained)

    assert result.startswith("RuntimeError: ")
    assert "887A0006" in result
    assert "將不會回應更多命令" in result


def test_decodes_implicit_context_unicode_decode_error(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "887A0006 GPU 將不會回應更多命令".encode("cp950")
    decode_error = UnicodeDecodeError("utf-8", raw, 13, 14, "invalid start byte")
    try:
        try:
            raise decode_error
        except UnicodeDecodeError:
            raise RuntimeError("outer failure")  # noqa: B904
    except RuntimeError as exc:
        chained = exc
    monkeypatch.setattr(locale, "getencoding", lambda: "cp950")

    result = native_error_text(chained)

    assert result.startswith("RuntimeError: ")
    assert "887A0006" in result
    assert "將不會回應更多命令" in result


def test_ordinary_exception_keeps_existing_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(locale, "getencoding", lambda: "cp950")
    error = RuntimeError("predict failed at stage")

    assert native_error_text(error) == "RuntimeError: predict failed at stage"


def test_undecodable_bytes_do_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    error = UnicodeDecodeError("utf-8", b"\xff\xfe\xfd", 0, 1, "invalid start byte")
    monkeypatch.setattr(locale, "getencoding", lambda: "ascii")

    result = native_error_text(error)

    assert result.startswith("UnicodeDecodeError:")

    monkeypatch.setattr(locale, "getencoding", lambda: "unknown-encoding-name")
    fallback_error = UnicodeDecodeError("utf-8", b"hello \xff", 6, 7, "invalid start byte")
    fallback_result = native_error_text(fallback_error)

    assert fallback_result.startswith("UnicodeDecodeError: hello")


def test_strips_whitespace_and_limits_to_2000_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(locale, "getencoding", lambda: "utf-8")
    raw = ("  \n" + ("a" * 2500) + "  \r\n").encode("utf-8")
    decode_error = UnicodeDecodeError("utf-8", raw, 0, 1, "invalid")

    decoded_result = native_error_text(decode_error)
    assert len(decoded_result) == 2000
    assert decoded_result.startswith("UnicodeDecodeError: a")

    long_error = RuntimeError(("b" * 2500) + "  \r\n")
    ordinary_result = native_error_text(long_error)
    assert len(ordinary_result) == 2000
    assert ordinary_result.startswith("RuntimeError: b")


def test_inference_failure_uses_native_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "887A0006 GPU 將不會回應更多命令".encode("cp950")
    decode_error = UnicodeDecodeError("utf-8", raw, 13, 14, "invalid start byte")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp950")
    fake_adapter = SimpleNamespace(
        _report_stage=lambda _stage: None,
        _device="gpu",
        _pipeline_with_open_profiles=lambda: None,
        _abort_provider_evidence=lambda _pipeline: None,
    )

    result = OnnxOcrAdapter._inference_failure(fake_adapter, decode_error, "predict")  # type: ignore[arg-type]

    assert isinstance(result, EngineRuntimeUnavailableError)
    assert "887A0006" in str(result)
    assert "將不會回應更多命令" in str(result)
