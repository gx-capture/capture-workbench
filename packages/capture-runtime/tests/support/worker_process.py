from __future__ import annotations

import asyncio
import ctypes
import os
from collections.abc import Mapping
from pathlib import Path

from capture_runtime.worker_process import WorkerProcess as BaseWorkerProcess


class WorkerProcess(BaseWorkerProcess):
    def __init__(self, *, base_environment: Mapping[str, str] | None = None) -> None:
        super().__init__(base_environment=base_environment)
        self.spawned: list[asyncio.subprocess.Process] = []

    async def _spawn(self, executable: Path) -> asyncio.subprocess.Process:
        process = await super()._spawn(executable)
        self.spawned.append(process)
        return process

    @property
    def active_process_count(self) -> int:
        return len(self._active)

    @property
    def open_job_count(self) -> int:
        return len(self._windows_job_handles)

    @property
    def warm_worker_count(self) -> int:
        return len(self._warm)


def active_process_count(owner: BaseWorkerProcess) -> int:
    return len(owner._active)


def pid_is_live(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.WaitForSingleObject.restype = ctypes.c_ulong
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.OpenProcess(0x00100000, False, pid)
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x00000102
    finally:
        kernel32.CloseHandle(handle)
