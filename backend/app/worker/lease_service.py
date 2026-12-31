"""PostgreSQL atomic job claiming, heartbeat renewal, and abandoned-job recovery."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.logging import redact_dict
from app.db.models.job import Job
from app.schemas.job import JobStatus
from app.services.audit.service import AuditService


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """Snapshot of a claimed job passed to the execution layer without holding DB locks."""

    id: uuid.UUID
    case_id: uuid.UUID
    job_type: str
    payload_json: dict[str, Any]
    attempts: int
    max_attempts: int


class WorkerLeaseService:
    """Transactional DB operations for worker claiming, leases, completion, and recovery."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._audit = AuditService(db)

    def record_worker_lifecycle(self, *, worker_id: str, event_type: str) -> None:
        """Persist worker.started or worker.stopped audit event."""
        try:
            self._audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=None,
                event_type=event_type,
                resource_type="worker",
                resource_id=worker_id,
                details={"worker_id": worker_id},
                correlation_id=f"worker:{worker_id}",
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

    def claim_next_jobs(
        self,
        *,
        worker_id: str,
        lease_duration_seconds: int,
        batch_size: int = 1,
    ) -> list[ClaimedJob]:
        """Atomically claim up to batch_size queued jobs via FOR UPDATE SKIP LOCKED."""
        now = datetime.now(UTC)
        lease_until = now + timedelta(seconds=lease_duration_seconds)

        try:
            jobs = list(
                self._db.execute(
                    select(Job)
                    .where(
                        Job.status == JobStatus.QUEUED.value,
                        Job.attempts < Job.max_attempts,
                    )
                    .order_by(Job.created_at.asc(), Job.id.asc())
                    .with_for_update(skip_locked=True)
                    .limit(batch_size)
                ).scalars()
            )
            if not jobs:
                self._db.rollback()
                return []

            claimed: list[ClaimedJob] = []
            for job in jobs:
                job.status = JobStatus.RUNNING.value
                job.attempts += 1
                job.lease_owner = worker_id
                job.lease_expires_at = lease_until
                job.heartbeat_at = now
                if job.started_at is None:
                    job.started_at = now

                self._audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=job.case_id,
                    event_type="job.claimed",
                    resource_type="job",
                    resource_id=job.id,
                    details={
                        "worker_id": worker_id,
                        "attempt": job.attempts,
                        "max_attempts": job.max_attempts,
                        "lease_expires_at": lease_until.isoformat(),
                    },
                    correlation_id=f"job:{job.id}",
                )
                claimed.append(
                    ClaimedJob(
                        id=job.id,
                        case_id=job.case_id,
                        job_type=job.job_type,
                        payload_json=dict(job.payload_json),
                        attempts=job.attempts,
                        max_attempts=job.max_attempts,
                    )
                )

            self._db.commit()
            return claimed
        except Exception:
            self._db.rollback()
            raise

    def renew_heartbeat(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        lease_duration_seconds: int,
        progress_pct: int | None = None,
        current_step: str | None = None,
        emit_audit: bool = False,
    ) -> bool:
        """Renew lease and optionally update progress only if caller still owns active lease."""
        now = datetime.now(UTC)
        new_expiry = now + timedelta(seconds=lease_duration_seconds)

        values: dict[str, Any] = {
            "heartbeat_at": now,
            "lease_expires_at": new_expiry,
        }
        if progress_pct is not None:
            values["progress_pct"] = progress_pct
        if current_step is not None:
            values["current_step"] = current_step

        try:
            row = self._db.execute(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.status == JobStatus.RUNNING.value,
                    Job.lease_owner == worker_id,
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at > now,
                )
                .values(**values)
                .returning(Job.id, Job.case_id, Job.progress_pct)
            ).one_or_none()

            if row is None:
                self._db.rollback()
                return False

            if emit_audit:
                self._audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=row.case_id,
                    event_type="job.heartbeat",
                    resource_type="job",
                    resource_id=row.id,
                    details={
                        "worker_id": worker_id,
                        "progress_pct": row.progress_pct,
                        "current_step": current_step,
                    },
                    correlation_id=f"job:{row.id}",
                )

            self._db.commit()
            return True
        except Exception:
            self._db.rollback()
            raise

    def complete_job_success(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        result_json: dict[str, Any],
    ) -> bool:
        """Atomically mark job succeeded only if caller still owns valid active lease."""
        now = datetime.now(UTC)
        sanitized_result = redact_dict(result_json)

        try:
            row = self._db.execute(
                update(Job)
                .where(
                    Job.id == job_id,
                    Job.status == JobStatus.RUNNING.value,
                    Job.lease_owner == worker_id,
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at > now,
                )
                .values(
                    status=JobStatus.SUCCEEDED.value,
                    progress_pct=100,
                    current_step="completed",
                    result_json=sanitized_result,
                    error_json=None,
                    finished_at=now,
                    lease_owner=None,
                    lease_expires_at=None,
                )
                .returning(Job.id, Job.case_id, Job.attempts)
            ).one_or_none()

            if row is None:
                self._db.rollback()
                return False

            self._audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=row.case_id,
                event_type="job.succeeded",
                resource_type="job",
                resource_id=row.id,
                details={"worker_id": worker_id, "attempts": row.attempts},
                correlation_id=f"job:{row.id}",
            )
            self._db.commit()
            return True
        except Exception:
            self._db.rollback()
            raise

    def handle_job_failure(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        error_code: str,
        error_message: str,
        retryable: bool,
    ) -> str | None:
        """Handle handler failure: schedule bounded retry or mark permanently failed.

        Returns `'requeued'`, `'failed'`, or `None` if lease ownership was already lost.
        """
        now = datetime.now(UTC)
        sanitized_error = redact_dict({"code": error_code, "message": error_message})

        try:
            job = self._db.execute(
                select(Job)
                .where(
                    Job.id == job_id,
                    Job.status == JobStatus.RUNNING.value,
                    Job.lease_owner == worker_id,
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at > now,
                )
                .with_for_update()
            ).scalar_one_or_none()

            if job is None:
                self._db.rollback()
                return None

            job.error_json = sanitized_error
            job.lease_owner = None
            job.lease_expires_at = None

            if retryable and job.attempts < job.max_attempts:
                job.status = JobStatus.QUEUED.value
                job.progress_pct = 0
                job.current_step = None
                outcome = "requeued"
                self._audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=job.case_id,
                    event_type="job.retry_scheduled",
                    resource_type="job",
                    resource_id=job.id,
                    details={
                        "worker_id": worker_id,
                        "attempts": job.attempts,
                        "max_attempts": job.max_attempts,
                        "error_code": error_code,
                    },
                    correlation_id=f"job:{job.id}",
                )
            else:
                job.status = JobStatus.FAILED.value
                job.finished_at = now
                outcome = "failed"
                self._audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=job.case_id,
                    event_type="job.failed",
                    resource_type="job",
                    resource_id=job.id,
                    details={
                        "worker_id": worker_id,
                        "attempts": job.attempts,
                        "max_attempts": job.max_attempts,
                        "retryable": retryable,
                        "error_code": error_code,
                    },
                    correlation_id=f"job:{job.id}",
                )

            self._db.commit()
            return outcome
        except Exception:
            self._db.rollback()
            raise

    def release_on_shutdown(self, *, job_id: uuid.UUID, worker_id: str) -> str | None:
        """Safely relinquish an interrupted in-flight job during graceful shutdown."""
        return self.handle_job_failure(
            job_id=job_id,
            worker_id=worker_id,
            error_code="worker_shutdown",
            error_message="Job execution interrupted by graceful worker shutdown.",
            retryable=True,
        )

    def recover_expired_leases(
        self,
        *,
        recovery_worker_id: str,
        batch_size: int = 10,
    ) -> list[tuple[uuid.UUID, str]]:
        """Detect running jobs with expired leases and requeue or mark failed."""
        now = datetime.now(UTC)
        try:
            expired_jobs = list(
                self._db.execute(
                    select(Job)
                    .where(
                        Job.status == JobStatus.RUNNING.value,
                        Job.lease_expires_at.is_not(None),
                        Job.lease_expires_at <= now,
                    )
                    .order_by(Job.lease_expires_at.asc(), Job.id.asc())
                    .with_for_update(skip_locked=True)
                    .limit(batch_size)
                ).scalars()
            )
            if not expired_jobs:
                self._db.rollback()
                return []

            recovered: list[tuple[uuid.UUID, str]] = []
            for job in expired_jobs:
                previous_owner = job.lease_owner
                job.lease_owner = None
                job.lease_expires_at = None

                if job.attempts < job.max_attempts:
                    job.status = JobStatus.QUEUED.value
                    job.progress_pct = 0
                    job.current_step = None
                    job.error_json = redact_dict(
                        {
                            "code": "lease_expired",
                            "message": f"Recovered abandoned job from worker '{previous_owner}'.",
                        }
                    )
                    outcome = "requeued"
                    self._audit.record_event(
                        actor_type="worker",
                        actor_id=None,
                        case_id=job.case_id,
                        event_type="job.recovered",
                        resource_type="job",
                        resource_id=job.id,
                        details={
                            "recovered_by": recovery_worker_id,
                            "previous_lease_owner": previous_owner,
                            "outcome": outcome,
                            "attempts": job.attempts,
                            "max_attempts": job.max_attempts,
                        },
                        correlation_id=f"job:{job.id}",
                    )
                else:
                    job.status = JobStatus.FAILED.value
                    job.finished_at = now
                    job.error_json = redact_dict(
                        {
                            "code": "lease_expired_exhausted",
                            "message": (
                                f"Abandoned job exhausted max_attempts "
                                f"({job.attempts}/{job.max_attempts})."
                            ),
                        }
                    )
                    outcome = "failed"
                    self._audit.record_event(
                        actor_type="worker",
                        actor_id=None,
                        case_id=job.case_id,
                        event_type="job.recovered",
                        resource_type="job",
                        resource_id=job.id,
                        details={
                            "recovered_by": recovery_worker_id,
                            "previous_lease_owner": previous_owner,
                            "outcome": outcome,
                            "attempts": job.attempts,
                            "max_attempts": job.max_attempts,
                        },
                        correlation_id=f"job:{job.id}",
                    )
                    self._audit.record_event(
                        actor_type="worker",
                        actor_id=None,
                        case_id=job.case_id,
                        event_type="job.failed",
                        resource_type="job",
                        resource_id=job.id,
                        details={
                            "worker_id": recovery_worker_id,
                            "attempts": job.attempts,
                            "max_attempts": job.max_attempts,
                            "error_code": "lease_expired_exhausted",
                        },
                        correlation_id=f"job:{job.id}",
                    )

                recovered.append((job.id, outcome))

            self._db.commit()
            return recovered
        except Exception:
            self._db.rollback()
            raise
