"""Job handler protocol, execution context, registry, and worker exceptions."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any, Protocol


class PermanentJobError(Exception):
    """Non-retryable job failure (e.g., invalid payload or unsupported job type)."""


class TransientJobError(Exception):
    """Retryable failure eligible for bounded retries up to max_attempts."""


class LeaseLostError(Exception):
    """Raised when the worker detects its job lease expired or was reassigned."""


class WorkerShutdownError(Exception):
    """Raised when graceful shutdown interrupts an active job."""


class JobExecutionContext:
    """Controlled execution context passed to job handlers.

    Hides raw DB sessions and restricts handlers to safe progress updates and
    cancellation/abort checks.
    """

    def __init__(
        self,
        *,
        job_id: uuid.UUID,
        case_id: uuid.UUID,
        worker_id: str,
        attempt: int,
        max_attempts: int,
        progress_callback: Callable[[int, str], bool],
        stop_event: threading.Event,
        lease_lost_event: threading.Event,
    ) -> None:
        self.job_id = job_id
        self.case_id = case_id
        self.worker_id = worker_id
        self.attempt = attempt
        self.max_attempts = max_attempts
        self._progress_callback = progress_callback
        self._stop_event = stop_event
        self._lease_lost_event = lease_lost_event

    def check_abort(self) -> None:
        """Raise LeaseLostError or WorkerShutdownError if execution must stop."""
        if self._lease_lost_event.is_set():
            raise LeaseLostError(f"Lease lost for job '{self.job_id}'.")
        if self._stop_event.is_set():
            raise WorkerShutdownError(f"Shutdown requested during job '{self.job_id}'.")

    def sleep_or_abort(self, seconds: float) -> None:
        """Wait up to `seconds`, waking early if shutdown or lease loss occurs."""
        if seconds <= 0:
            self.check_abort()
            return
        # Poll in short slices so either stop_event or lease_lost_event aborts promptly.
        remaining = seconds
        while remaining > 0:
            self.check_abort()
            slice_s = min(0.05, remaining)
            if self._stop_event.wait(slice_s):
                self.check_abort()
            remaining -= slice_s
        self.check_abort()

    def update_progress(self, progress_pct: int, current_step: str) -> None:
        """Persist bounded progress (0..99 while running) and verify ownership."""
        self.check_abort()
        bounded_pct = max(0, min(99, progress_pct))
        still_owned = self._progress_callback(bounded_pct, current_step)
        if not still_owned:
            self._lease_lost_event.set()
            raise LeaseLostError(f"Lease ownership rejected for job '{self.job_id}'.")


class JobHandler(Protocol):
    """Protocol implemented by all registered job handlers."""

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Execute job payload deterministically and return structured JSON result."""
        ...


class JobHandlerRegistry:
    """Registry mapping validated job_type names to handler implementations."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, job_type: str, handler: JobHandler) -> None:
        """Register a handler for a specific job_type."""
        self._handlers[job_type] = handler

    def get(self, job_type: str) -> JobHandler:
        """Retrieve handler or raise PermanentJobError for unknown job types."""
        handler = self._handlers.get(job_type)
        if handler is None:
            raise PermanentJobError(f"No handler registered for job_type '{job_type}'.")
        return handler

    def registered_types(self) -> list[str]:
        """Return sorted list of registered job_type names."""
        return sorted(self._handlers.keys())
