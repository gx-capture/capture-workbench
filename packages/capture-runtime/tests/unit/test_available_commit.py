"""The free system commit a session worker reads before a model load (#515)."""

from __future__ import annotations

import sys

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
