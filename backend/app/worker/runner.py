"""Standalone execution worker process, polling loop, heartbeat, and graceful shutdown."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from types import FrameType

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_db_engine, create_session_factory
from app.schemas.job import JobType
from app.services.execution_retention import sweep_execution_workspaces
from app.worker.handlers.analyse_docs import AnalyseDocsHandler
from app.worker.handlers.analyse_gaps import AnalyseGapsHandler
from app.worker.handlers.analyse_repo import AnalyseRepoHandler
from app.worker.handlers.dummy import DummyNoopHandler
from app.worker.handlers.generate_plan import GeneratePlanHandler
from app.worker.lease_service import ClaimedJob, WorkerLeaseService
from app.worker.registry import (
    JobExecutionContext,
    JobHandlerRegistry,
    LeaseLostError,
    PermanentJobError,
    TransientJobError,
    WorkerShutdownError,
)

logger = logging.getLogger(__name__)


def build_default_registry(
    *,
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> JobHandlerRegistry:
    """Create and populate the worker handler registry."""
    registry = JobHandlerRegistry()
    registry.register(JobType.DUMMY_NOOP.value, DummyNoopHandler())
    if settings is not None and session_factory is not None:
        registry.register(
            JobType.ANALYSE_DOCS.value,
            AnalyseDocsHandler(settings=settings, session_factory=session_factory),
        )
        registry.register(
            JobType.ANALYSE_REPO.value,
            AnalyseRepoHandler(settings=settings, session_factory=session_factory),
        )
        registry.register(
            JobType.ANALYSE_GAPS.value,
            AnalyseGapsHandler(settings=settings, session_factory=session_factory),
        )
        registry.register(
            JobType.GENERATE_PLAN.value,
            GeneratePlanHandler(settings=settings, session_factory=session_factory),
        )
    return registry


def resolve_worker_id(settings: Settings) -> str:
    """Return configured worker_id or generate a unique host/pid worker identity."""
    if settings.worker_id and settings.worker_id.strip():
        return settings.worker_id.strip()
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class ExecutionWorker:
    """Independent PostgreSQL-backed execution worker."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        registry: JobHandlerRegistry | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.registry = registry or build_default_registry(
            settings=settings,
            session_factory=session_factory,
        )
        self.worker_id = worker_id or resolve_worker_id(settings)
        self.stop_event = threading.Event()

    def request_shutdown(self) -> None:
        """Signal the worker polling loop and any active handler to stop safely."""
        if not self.stop_event.is_set():
            logger.info(
                "Worker shutdown requested",
                extra={"extra_fields": {"worker_id": self.worker_id}},
            )
            self.stop_event.set()

    def install_signal_handlers(self) -> None:
        """Register SIGINT and SIGTERM handlers when running on the main thread."""
        if threading.current_thread() is not threading.main_thread():
            return

        def _handle_signal(signum: int, _frame: FrameType | None) -> None:
            logger.info(
                "Received OS termination signal",
                extra={"extra_fields": {"worker_id": self.worker_id, "signal": signum}},
            )
            self.request_shutdown()

        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_signal)

    def run_once(self) -> dict[str, int]:
        """Execute one recovery + claim + execution cycle synchronously."""
        recovered_count = 0
        claimed_count = 0
        succeeded_count = 0
        failed_or_requeued_count = 0

        with self.session_factory() as session:
            recovered = WorkerLeaseService(session).recover_expired_leases(
                recovery_worker_id=self.worker_id,
                batch_size=self.settings.worker_recovery_batch_size,
            )
            recovered_count = len(recovered)
            for job_id, outcome in recovered:
                logger.warning(
                    "Recovered abandoned job lease",
                    extra={
                        "extra_fields": {
                            "worker_id": self.worker_id,
                            "job_id": str(job_id),
                            "outcome": outcome,
                        }
                    },
                )

        if self.stop_event.is_set():
            return {
                "recovered": recovered_count,
                "claimed": 0,
                "succeeded": 0,
                "failed_or_requeued": 0,
            }

        for _ in range(self.settings.worker_max_jobs_per_cycle):
            if self.stop_event.is_set():
                break

            with self.session_factory() as session:
                claimed_jobs = WorkerLeaseService(session).claim_next_jobs(
                    worker_id=self.worker_id,
                    lease_duration_seconds=self.settings.worker_lease_duration_seconds,
                    batch_size=1,
                )
            if not claimed_jobs:
                break

            claimed = claimed_jobs[0]
            claimed_count += 1
            outcome = self._execute_claimed_job(claimed)
            if outcome == "succeeded":
                succeeded_count += 1
            elif outcome in {"requeued", "failed"}:
                failed_or_requeued_count += 1

        return {
            "recovered": recovered_count,
            "claimed": claimed_count,
            "succeeded": succeeded_count,
            "failed_or_requeued": failed_or_requeued_count,
        }

    def _execute_claimed_job(self, claimed: ClaimedJob) -> str:
        """Execute one claimed job with background heartbeat renewal."""
        lease_lost_event = threading.Event()
        hb_stop_event = threading.Event()

        def _heartbeat_loop() -> None:
            while not hb_stop_event.wait(self.settings.worker_heartbeat_interval_seconds):
                try:
                    with self.session_factory() as session:
                        renewed = WorkerLeaseService(session).renew_heartbeat(
                            job_id=claimed.id,
                            worker_id=self.worker_id,
                            lease_duration_seconds=self.settings.worker_lease_duration_seconds,
                            emit_audit=False,
                        )
                    if not renewed:
                        lease_lost_event.set()
                        logger.warning(
                            "Heartbeat rejected; lease no longer owned",
                            extra={
                                "extra_fields": {
                                    "worker_id": self.worker_id,
                                    "job_id": str(claimed.id),
                                }
                            },
                        )
                        return
                except Exception as exc:
                    logger.warning(
                        "Heartbeat update error: %s",
                        type(exc).__name__,
                        extra={
                            "extra_fields": {
                                "worker_id": self.worker_id,
                                "job_id": str(claimed.id),
                            }
                        },
                    )

        def _progress_callback(progress_pct: int, current_step: str) -> bool:
            with self.session_factory() as session:
                return WorkerLeaseService(session).renew_heartbeat(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                    lease_duration_seconds=self.settings.worker_lease_duration_seconds,
                    progress_pct=progress_pct,
                    current_step=current_step,
                    emit_audit=True,
                )

        hb_thread = threading.Thread(
            target=_heartbeat_loop,
            name=f"hb-{claimed.id}",
            daemon=True,
        )
        hb_thread.start()

        ctx = JobExecutionContext(
            job_id=claimed.id,
            case_id=claimed.case_id,
            worker_id=self.worker_id,
            attempt=claimed.attempts,
            max_attempts=claimed.max_attempts,
            progress_callback=_progress_callback,
            stop_event=self.stop_event,
            lease_lost_event=lease_lost_event,
        )

        try:
            handler = self.registry.get(claimed.job_type)
            result = handler.execute(claimed.payload_json, ctx)
            with self.session_factory() as session:
                completed = WorkerLeaseService(session).complete_job_success(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                    result_json=result,
                )
            if not completed:
                logger.warning(
                    "Stale worker completion rejected",
                    extra={
                        "extra_fields": {
                            "worker_id": self.worker_id,
                            "job_id": str(claimed.id),
                        }
                    },
                )
                return "stale_rejected"
            return "succeeded"
        except LeaseLostError:
            logger.warning(
                "Aborted job execution after lease loss",
                extra={"extra_fields": {"worker_id": self.worker_id, "job_id": str(claimed.id)}},
            )
            return "stale_rejected"
        except WorkerShutdownError:
            with self.session_factory() as session:
                outcome = WorkerLeaseService(session).release_on_shutdown(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                )
            return outcome or "stale_rejected"
        except PermanentJobError as exc:
            with self.session_factory() as session:
                outcome = WorkerLeaseService(session).handle_job_failure(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                    error_code="permanent_job_error",
                    error_message=str(exc),
                    retryable=False,
                )
            return outcome or "stale_rejected"
        except TransientJobError as exc:
            with self.session_factory() as session:
                outcome = WorkerLeaseService(session).handle_job_failure(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                    error_code="transient_job_error",
                    error_message=str(exc),
                    retryable=True,
                )
            return outcome or "stale_rejected"
        except Exception as exc:
            logger.exception(
                "Unexpected handler failure",
                extra={"extra_fields": {"worker_id": self.worker_id, "job_id": str(claimed.id)}},
            )
            with self.session_factory() as session:
                outcome = WorkerLeaseService(session).handle_job_failure(
                    job_id=claimed.id,
                    worker_id=self.worker_id,
                    error_code=type(exc).__name__,
                    error_message="Unexpected worker handler error.",
                    retryable=True,
                )
            return outcome or "stale_rejected"
        finally:
            hb_stop_event.set()
            hb_thread.join(timeout=2.0)

    def run_forever(self, *, max_cycles: int | None = None) -> None:
        """Run polling loop until stop_event is set or max_cycles completes."""
        self.install_signal_handlers()
        with self.session_factory() as session:
            WorkerLeaseService(session).record_worker_lifecycle(
                worker_id=self.worker_id,
                event_type="worker.started",
            )
        logger.info(
            "Execution worker started",
            extra={
                "extra_fields": {
                    "worker_id": self.worker_id,
                    "handlers": self.registry.registered_types(),
                }
            },
        )

        cycles = 0
        next_retention_sweep = 0.0
        try:
            while not self.stop_event.is_set():
                if time.monotonic() >= next_retention_sweep:
                    next_retention_sweep = time.monotonic() + 60
                    try:
                        with self.session_factory() as session:
                            sweep_execution_workspaces(session, self.settings)
                    except Exception as exc:
                        logger.warning("Execution retention sweep failed (%s)", type(exc).__name__)
                self.run_once()
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                self.stop_event.wait(self.settings.worker_poll_interval_seconds)
        finally:
            with self.session_factory() as session:
                WorkerLeaseService(session).record_worker_lifecycle(
                    worker_id=self.worker_id,
                    event_type="worker.stopped",
                )
            logger.info(
                "Execution worker stopped",
                extra={"extra_fields": {"worker_id": self.worker_id}},
            )


def main() -> int:
    """CLI entrypoint for `python -m app.worker`."""
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(
        settings.database_url,
        pool_size=settings.worker_db_pool_size,
        max_overflow=settings.worker_db_max_overflow,
        echo=settings.db_echo,
    )
    session_factory = create_session_factory(engine)
    worker = ExecutionWorker(settings=settings, session_factory=session_factory)
    try:
        worker.run_forever()
    finally:
        engine.dispose()
    return 0
