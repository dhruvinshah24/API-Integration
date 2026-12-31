"""Database-backed job creation, querying, cancellation, retry, and lifecycle service."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.db.models.case import IntegrationCase
from app.db.models.job import Job
from app.schemas.job import JobCreateRequest, JobResponse, JobStatus, JobType
from app.services.audit.service import ActorType, AuditService
from app.services.idempotency.service import IdempotencyService, compute_request_hash

logger = logging.getLogger(__name__)

ALLOWED_JOB_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED, JobStatus.FAILED}),
    JobStatus.RUNNING: frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.QUEUED}),
    JobStatus.FAILED: frozenset({JobStatus.QUEUED}),
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}


class JobService:
    """Manage queued jobs, idempotency, retries, and lifecycle transitions."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._audit = AuditService(db)
        self._idempotency = IdempotencyService(db)

    def create_job_idempotent(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        payload: JobCreateRequest,
    ) -> tuple[int, dict[str, Any], bool]:
        """Atomically create a queued job or replay an existing idempotent response.

        Returns `(http_status, response_body_dict, replayed)`.
        """
        request_hash = compute_request_hash(
            method="POST",
            endpoint=endpoint,
            workspace_id=workspace_id,
            payload={
                "case_id": str(case_id),
                "job_type": payload.job_type.value,
                "payload_json": payload.payload_json,
                "max_attempts": payload.max_attempts,
            },
        )

        replay = self._idempotency.check_existing(
            user_id=actor_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            case_id=case_id,
        )
        if replay is not None:
            return replay.status_code, replay.body, True

        try:
            case = self._db.execute(
                select(IntegrationCase)
                .where(
                    IntegrationCase.id == case_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if case is None:
                raise NotFoundError(f"Integration case '{case_id}' was not found.")
            if case.status == "cancelled":
                raise ConflictError("Cannot enqueue a job on a cancelled integration case.")

            job = Job(
                case_id=case.id,
                created_by=actor_id,
                job_type=payload.job_type.value,
                status=JobStatus.QUEUED.value,
                progress_pct=0,
                payload_json=payload.payload_json,
                attempts=0,
                max_attempts=payload.max_attempts,
            )
            self._db.add(job)
            self._db.flush()

            response_body = JobResponse.model_validate(job).model_dump(mode="json")

            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="job.created",
                resource_type="job",
                resource_id=job.id,
                details={
                    "job_type": job.job_type,
                    "max_attempts": job.max_attempts,
                    "idempotency_key": idempotency_key,
                },
            )
            self._idempotency.stage_record(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=202,
                response_body=response_body,
            )
            self._db.commit()
            return 202, response_body, False
        except IntegrityError:
            self._db.rollback()
            concurrent_replay = self._idempotency.check_existing(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                case_id=case_id,
            )
            if concurrent_replay is not None:
                return concurrent_replay.status_code, concurrent_replay.body, True
            raise
        except Exception:
            self._db.rollback()
            raise

    def get_job(self, *, job_id: uuid.UUID, workspace_id: uuid.UUID) -> Job:
        """Retrieve a single job scoped to the caller's workspace."""
        job = self._db.execute(
            select(Job)
            .join(IntegrationCase, IntegrationCase.id == Job.case_id)
            .where(
                Job.id == job_id,
                IntegrationCase.workspace_id == workspace_id,
            )
        ).scalar_one_or_none()
        if job is None:
            raise NotFoundError(f"Job '{job_id}' was not found.")
        return job

    def list_jobs(
        self,
        *,
        workspace_id: uuid.UUID,
        case_id: uuid.UUID | None = None,
        status: JobStatus | None = None,
        job_type: JobType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Job], int]:
        """List workspace-scoped jobs with optional filtering and pagination."""
        filters = [IntegrationCase.workspace_id == workspace_id]
        if case_id is not None:
            filters.append(Job.case_id == case_id)
        if status is not None:
            filters.append(Job.status == status.value)
        if job_type is not None:
            filters.append(Job.job_type == job_type.value)

        total = int(
            self._db.execute(
                select(func.count())
                .select_from(Job)
                .join(IntegrationCase, IntegrationCase.id == Job.case_id)
                .where(*filters)
            ).scalar_one()
        )
        items = list(
            self._db.execute(
                select(Job)
                .join(IntegrationCase, IntegrationCase.id == Job.case_id)
                .where(*filters)
                .order_by(Job.created_at.desc(), Job.id.desc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total

    def cancel_job(
        self,
        *,
        job_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
    ) -> Job:
        """Safely cancel a queued job (rejects running or terminal jobs)."""
        try:
            job = self._db.execute(
                select(Job)
                .join(IntegrationCase, IntegrationCase.id == Job.case_id)
                .where(
                    Job.id == job_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
                .with_for_update(of=Job)
            ).scalar_one_or_none()
            if job is None:
                raise NotFoundError(f"Job '{job_id}' was not found.")

            if job.status != JobStatus.QUEUED.value:
                raise ConflictError(
                    f"Cannot safely cancel job in status '{job.status}'. "
                    "Only queued jobs can be cancelled."
                )

            job.status = JobStatus.CANCELLED.value
            job.finished_at = datetime.now(UTC)
            job.lease_owner = None
            job.lease_expires_at = None

            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=job.case_id,
                event_type="job.cancelled",
                resource_type="job",
                resource_id=job.id,
                details={"previous_status": JobStatus.QUEUED.value},
            )
            self._db.commit()
            self._db.refresh(job)
            return job
        except Exception:
            self._db.rollback()
            raise

    def retry_job(
        self,
        *,
        job_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
    ) -> Job:
        """Re-queue a failed job if attempts remain below max_attempts."""
        try:
            job = self._db.execute(
                select(Job)
                .join(IntegrationCase, IntegrationCase.id == Job.case_id)
                .where(
                    Job.id == job_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
                .with_for_update(of=Job)
            ).scalar_one_or_none()
            if job is None:
                raise NotFoundError(f"Job '{job_id}' was not found.")

            if job.status != JobStatus.FAILED.value:
                raise ConflictError(
                    f"Only failed jobs can be retried; current status is '{job.status}'."
                )
            if job.attempts >= job.max_attempts:
                raise ConflictError(
                    f"Retry limit reached ({job.attempts}/{job.max_attempts} attempts used)."
                )

            job.status = JobStatus.QUEUED.value
            job.progress_pct = 0
            job.current_step = None
            job.error_json = None
            job.lease_owner = None
            job.lease_expires_at = None
            job.finished_at = None

            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=job.case_id,
                event_type="job.retried",
                resource_type="job",
                resource_id=job.id,
                details={"attempts": job.attempts, "max_attempts": job.max_attempts},
            )
            self._db.commit()
            self._db.refresh(job)
            return job
        except Exception:
            self._db.rollback()
            raise

    def transition_job_status(
        self,
        *,
        job_id: uuid.UUID,
        workspace_id: uuid.UUID,
        target_status: JobStatus,
        actor_type: ActorType,
        actor_id: uuid.UUID | None = None,
        expected_status: JobStatus | None = None,
        progress_pct: int | None = None,
        current_step: str | None = None,
        error_json: dict[str, Any] | None = None,
        result_json: dict[str, Any] | None = None,
        lease_owner: str | None = None,
        lease_expires_at: datetime | None = None,
        increment_attempt: bool = False,
    ) -> Job:
        """Apply a validated job status transition with optimistic/stale checks."""
        try:
            job = self._db.execute(
                select(Job)
                .join(IntegrationCase, IntegrationCase.id == Job.case_id)
                .where(
                    Job.id == job_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
                .with_for_update(of=Job)
            ).scalar_one_or_none()
            if job is None:
                raise NotFoundError(f"Job '{job_id}' was not found.")

            current = JobStatus(job.status)
            if expected_status is not None and current != expected_status:
                raise ConflictError(
                    f"Stale job transition: expected '{expected_status.value}', "
                    f"found '{current.value}'."
                )
            if target_status not in ALLOWED_JOB_TRANSITIONS[current]:
                raise ConflictError(
                    f"Illegal job transition from '{current.value}' to '{target_status.value}'."
                )
            if increment_attempt and job.attempts >= job.max_attempts:
                raise ConflictError("Job has exhausted max_attempts.")

            if increment_attempt:
                job.attempts += 1
            if progress_pct is not None:
                job.progress_pct = progress_pct
            if current_step is not None:
                job.current_step = current_step
            if error_json is not None:
                job.error_json = error_json
            if result_json is not None:
                job.result_json = result_json

            now = datetime.now(UTC)
            if target_status == JobStatus.RUNNING:
                if job.started_at is None:
                    job.started_at = now
                job.lease_owner = lease_owner
                job.lease_expires_at = lease_expires_at
                job.heartbeat_at = now
            elif target_status in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}:
                job.finished_at = now
                job.lease_owner = None
                job.lease_expires_at = None
            elif target_status == JobStatus.QUEUED:
                job.lease_owner = None
                job.lease_expires_at = None

            job.status = target_status.value

            self._audit.record_event(
                actor_type=actor_type,
                actor_id=actor_id,
                case_id=job.case_id,
                event_type="job.status_changed",
                resource_type="job",
                resource_id=job.id,
                details={
                    "from_status": current.value,
                    "to_status": target_status.value,
                    "attempts": job.attempts,
                    "progress_pct": job.progress_pct,
                },
            )
            self._db.commit()
            self._db.refresh(job)
            return job
        except Exception:
            self._db.rollback()
            raise
