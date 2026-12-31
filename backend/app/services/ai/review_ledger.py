"""Durable append-only provider reservations serialized by the owning Job row."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models.audit import AuditEvent
from app.db.models.job import Job
from app.services.ai.review_coordinator import CallReservation, ReviewStoppedError
from app.services.audit.service import AuditService
from app.worker.registry import JobExecutionContext

_RESERVED = "ai.review.call_reserved"
_RECORDED = "ai.review.call_recorded"


class JobReviewLedger:
    """Reserve before dispatch, and fail closed if a previous lease spent any allowance."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        context: JobExecutionContext,
        settings: Settings,
    ) -> None:
        self._factory = factory
        self._ctx = context
        self._settings = settings

    def _lock(self, session: Session) -> Job:
        row = session.scalar(select(Job).where(Job.id == self._ctx.job_id).with_for_update())
        if row is None or row.case_id != self._ctx.case_id:
            raise ReviewStoppedError("Missing plan generation job.")
        return row

    def _entries(self, session: Session, event_type: str) -> Sequence[AuditEvent]:
        return session.scalars(
            select(AuditEvent).where(
                AuditEvent.case_id == self._ctx.case_id,
                AuditEvent.resource_type == "job",
                AuditEvent.resource_id == str(self._ctx.job_id),
                AuditEvent.event_type == event_type,
            )
        ).all()

    def reserve(self, call: CallReservation) -> None:
        with self._factory.begin() as session:
            job = self._lock(session)
            if (
                job.status != "running"
                or job.lease_owner != self._ctx.worker_id
                or job.attempts != self._ctx.attempt
                or job.lease_expires_at is None
                or job.lease_expires_at <= datetime.now(UTC)
            ):
                raise ReviewStoppedError("Provider reservation requires the active job lease.")
            entries = self._entries(session, _RESERVED)
            if any(e.details_json.get("job_attempt") != self._ctx.attempt for e in entries):
                raise ReviewStoppedError(
                    "A previous worker reserved this job's review budget. Human review is required."
                )
            if (
                call.ordinal != len(entries) + 1
                or call.ordinal > min(self._settings.ai_review_max_calls, 6)
                or not 0 <= call.refinement <= 2
                or call.tokens + sum(int(e.details_json["reservation_units"]) for e in entries)
                > self._settings.ai_review_token_budget
            ):
                raise ReviewStoppedError(
                    "Review call was already reserved or exceeds its durable budget."
                )
            AuditService(session).record_event(
                actor_type="worker",
                case_id=job.case_id,
                event_type=_RESERVED,
                resource_type="job",
                resource_id=job.id,
                details={
                    **asdict(call),
                    "reservation_units": call.tokens,
                    "job_attempt": job.attempts,
                },
            )

    def record(self, call: CallReservation, details: dict[str, Any]) -> None:
        with self._factory.begin() as session:
            job = self._lock(session)
            reserved = any(
                e.details_json.get("ordinal") == call.ordinal
                and e.details_json.get("job_attempt") == self._ctx.attempt
                for e in self._entries(session, _RESERVED)
            )
            if not reserved:
                raise ReviewStoppedError("Review attempt has no durable reservation.")
            if any(
                e.details_json.get("ordinal") == call.ordinal
                for e in self._entries(session, _RECORDED)
            ):
                return
            AuditService(session).record_event(
                actor_type="worker",
                case_id=job.case_id,
                event_type=_RECORDED,
                resource_type="job",
                resource_id=job.id,
                details={**asdict(call), **details, "job_attempt": self._ctx.attempt},
            )
