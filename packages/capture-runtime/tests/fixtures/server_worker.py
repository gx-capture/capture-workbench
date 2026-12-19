from __future__ import annotations

import os
import threading

from capture_runtime.worker_contracts import WorkerRequest
from capture_runtime.workers.server import serve

prepared_on_main_thread = False


def prepare(_request: WorkerRequest) -> None:
    global prepared_on_main_thread
    prepared_on_main_thread = threading.current_thread() is threading.main_thread()


def handle(
    request: WorkerRequest,
    _cancellation: threading.Event,
    progress: object,
) -> dict[str, object]:
    if request.operation == "preflight":
        return {
            "contractSetSha256": request.payload["contractSetSha256"],
            "runtimeVersion": request.payload["runtimeVersion"],
            "mode": "gpu",
            "adapterClass": "dedicated",
            "userNoticeRequired": False,
        }
    if request.operation == "run" and request.payload.get("mode") == "stdin-free":
        # A native library touching stdin mid-run must not wait on the listener.
        done = threading.Event()
        threading.Thread(target=lambda: (os.close(os.dup(0)), done.set()), daemon=True).start()
        return {"stdinFree": done.wait(2)}
    if request.operation == "run" and request.payload.get("mode") == "cancel":
        assert callable(progress)
        progress({"type": "waiting-for-cancel"})
        if _cancellation.wait(5):
            raise InterruptedError
        return {"cancelled": False}
    if request.operation == "run" and request.payload.get("mode") == "progress":
        assert callable(progress)
        progress({"type": "progress-fixture", "completed": 1})
    return {
        "mainThread": threading.current_thread() is threading.main_thread(),
        "operation": request.operation,
        "preparedOnMainThread": prepared_on_main_thread,
    }


serve(handle, prepare=prepare)
