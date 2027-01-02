"""A persistent worker that records how its run went, in `options.record` with its process id."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from capture_runtime.worker_contracts import WorkerRequest
from capture_runtime.workers.server import serve


def _record(request: WorkerRequest, event: str) -> None:
    line = json.dumps({"event": event, "pid": os.getpid(), "requestId": request.request_id})
    path = f"{request.payload['options']['record']}.{os.getpid()}"
    with open(path, "a", encoding="utf-8") as record:
        record.write(line + "\n")


def prepare(request: WorkerRequest) -> None:
    _record(request, "preparing")
    time.sleep(request.payload["options"].get("prepareSeconds", 0))


def handle(
    request: WorkerRequest,
    cancellation: threading.Event,
    progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    mode = request.payload["options"]["mode"]
    _record(request, "started")
    try:
        if mode == "ignore-cancel" or request.operation != "run":
            progress({"type": "page", "page": 1})
            time.sleep(60)
        if mode in {"pages", "quiet-pages"}:
            for page in range(1, 1000):
                # The page in progress is always finished, like a recognized page.
                time.sleep(0.02)
                if cancellation.is_set():
                    raise InterruptedError
                if mode == "pages":
                    progress({"type": "page", "page": page})
        return {"pid": os.getpid(), "requestId": request.request_id}
    finally:
        _record(request, "cleaned-up")


if __name__ == "__main__":
    serve(handle, prepare=prepare, persistent=True)
