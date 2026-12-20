"""The free system commit a session worker reads before a model load (#515)."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

import pytest

from capture_runtime.speech.infrastructure import available_commit
from capture_runtime.speech.infrastructure.available_commit import available_commit_bytes


@pytest.mark.skipif(sys.platform != "win32", reason="Windows commit accounting")
def test_windows_reports_the_free_commit_in_bytes() -> None:
    free = available_commit_bytes()

    assert isinstance(free, int)
    # Some commit is always left while this test runs, and no more than 1 PiB exists.
    assert 0 < free < 1 << 50


def test_other_systems_do_not_read_a_commit_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(available_commit.sys, "platform", "linux")

    assert available_commit_bytes() is None


def _performance_info_stub(
    *, commit_limit: int, commit_total: int, page_size: int, result: int = 1
) -> Any:
    def _stub(info_ptr: Any, size: int) -> int:
        info = ctypes.cast(
            info_ptr, ctypes.POINTER(available_commit._PerformanceInformation)
        ).contents
        assert size == ctypes.sizeof(available_commit._PerformanceInformation)
        info.CommitLimit = commit_limit
        info.CommitTotal = commit_total
        info.PageSize = page_size
        return result

    return _stub


def test_windows_computes_free_commit_bytes_from_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(available_commit.sys, "platform", "win32")

    free = available_commit_bytes(
        get_performance_info=_performance_info_stub(
            commit_limit=1000, commit_total=250, page_size=4096
        )
    )

    assert free == (1000 - 250) * 4096


def test_windows_clamps_free_commit_at_zero_when_total_exceeds_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(available_commit.sys, "platform", "win32")

    free = available_commit_bytes(
        get_performance_info=_performance_info_stub(
            commit_limit=500, commit_total=600, page_size=4096
        )
    )

    assert free == 0


def test_windows_returns_none_when_performance_info_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(available_commit.sys, "platform", "win32")

    free = available_commit_bytes(
        get_performance_info=_performance_info_stub(
            commit_limit=1000, commit_total=250, page_size=4096, result=0
        )
    )

    assert free is None
