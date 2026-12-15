"""Download progress a runtime-requirement install reports while it runs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class DownloadedBytes:
    """Network bytes received so far, out of the total fixed when the install started."""

    done: int
    total: int


# Installs that download nothing (the shared cache already holds every file,
# or the strategy has no size) never report a pair. The progress fraction
# still runs from 0 to 1 through report_progress.
DownloadProgress = Callable[[DownloadedBytes], None]


@dataclass
class NetworkDownload:
    """Network bytes fixed when the install starts.

    A file the shared cache already holds is left out. If that file later
    fails its digest and has to be downloaded, its bytes stay out: counting
    them would pass the total the host was shown.
    """

    total: int | None
    _on_network: dict[str, int]
    _seen: dict[str, int]
    _report: DownloadProgress | None

    def observe(self, key: str, copied: int, *, size: int) -> None:
        total = self.total
        if key not in self._on_network or total is None or self._report is None:
            return
        copied = max(0, min(copied, size))
        if copied <= self._seen.get(key, 0):
            return
        self._seen[key] = copied
        self._report(DownloadedBytes(min(total, sum(self._seen.values())), total))
