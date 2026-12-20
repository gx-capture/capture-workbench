"""Installation aggregate root and state machine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class InstallationStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    MANUAL_ACTION_REQUIRED = "manual_action_required"


TERMINAL_STATUSES = frozenset(
    {
        InstallationStatus.COMPLETED,
        InstallationStatus.FAILED,
        InstallationStatus.CANCELLED,
        InstallationStatus.MANUAL_ACTION_REQUIRED,
    }
)


@dataclass(slots=True)
class InstallationJob:
    """Aggregate root managing requirement installation lifecycle and state transitions."""

    installation_id: str
    requirement_id: str
    status: InstallationStatus = InstallationStatus.QUEUED
    progress: float = 0.0
    download_bytes: int | None = None
    downloaded_bytes: int | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    retryable: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None
    # install, update or reuse, fixed when the job starts; None outside the engine catalog.
    install_kind: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def mark_running(self, now: datetime, initial_progress: float = 0.05) -> None:
        if self.is_terminal:
            return
        self.status = InstallationStatus.RUNNING
        self.progress = max(0.0, min(1.0, initial_progress))
        self.updated_at = now

    def update_progress(self, value: float, now: datetime) -> None:
        if self.is_terminal:
            return
        self.progress = max(self.progress, min(1.0, value))
        self.updated_at = now

    def update_download(self, downloaded: int, total: int, now: datetime) -> None:
        if self.is_terminal:
            return
        # The first report freezes the total. A later report must not raise it
        # when a cached file turns out to need a download, and must not move
        # the received count backwards.
        total_bytes = self.download_bytes
        if total_bytes is None:
            if total < 1:
                return
            total_bytes = total
            self.download_bytes = total_bytes
        downloaded = max(0, min(downloaded, total_bytes))
        received = self.downloaded_bytes
        if received is not None:
            downloaded = max(received, downloaded)
        self.downloaded_bytes = downloaded
        self.updated_at = now

    def mark_completed(self, now: datetime) -> None:
        if self.is_terminal:
            return
        self.status = InstallationStatus.COMPLETED
        self.progress = 1.0
        self.updated_at = now
        self.completed_at = now

    def mark_failed(
        self,
        code: str,
        message: str,
        *,
        retryable: bool,
        now: datetime,
        manual_action: bool = False,
    ) -> None:
        if self.is_terminal:
            return
        self.status = (
            InstallationStatus.MANUAL_ACTION_REQUIRED
            if manual_action
            else InstallationStatus.FAILED
        )
        self.failure_code = code
        self.failure_message = message[:500]
        self.retryable = retryable
        self.updated_at = now
        self.completed_at = now

    def mark_cancelled(self, now: datetime) -> None:
        if self.is_terminal:
            return
        self.status = InstallationStatus.CANCELLED
        self.failure_code = "installation_cancelled"
        self.failure_message = "Runtime installation was cancelled."
        self.retryable = True
        self.updated_at = now
        self.completed_at = now
