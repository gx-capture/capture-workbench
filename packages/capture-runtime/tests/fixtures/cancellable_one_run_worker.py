"""`cancellable_worker.py` serving one run, as the speech and speaker workers do."""

from __future__ import annotations

from cancellable_worker import handle, prepare

from capture_runtime.workers.server import serve

serve(handle, prepare=prepare)
