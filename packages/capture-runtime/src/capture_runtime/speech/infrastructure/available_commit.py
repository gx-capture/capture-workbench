"""How much memory the system can still commit, read from the operating system."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from typing import Any


class _PerformanceInformation(ctypes.Structure):
    _fields_ = (
        ("cb", ctypes.c_ulong),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_ulong),
        ("ProcessCount", ctypes.c_ulong),
        ("ThreadCount", ctypes.c_ulong),
    )


def available_commit_bytes(
    *,
    get_performance_info: Callable[[Any, int], int] | None = None,
) -> int | None:
    """The system's free commit in bytes, or ``None`` where it is not read.

    On Windows this is the commit limit less the commit total, both in pages
    (``GetPerformanceInfo``). Elsewhere it is ``None``: GPU memory is not charged
    to a process's commit there, and Linux does not refuse an allocation at a
    commit limit by default.
    """

    if sys.platform != "win32":
        return None
    info = _PerformanceInformation()
    info.cb = ctypes.sizeof(_PerformanceInformation)
    api = (
        ctypes.windll.kernel32.K32GetPerformanceInfo
        if get_performance_info is None
        else get_performance_info
    )
    if not api(ctypes.byref(info), info.cb):
        return None
    return max(0, int(info.CommitLimit) - int(info.CommitTotal)) * int(info.PageSize)


__all__ = ["available_commit_bytes"]
