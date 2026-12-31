"""Phase 5.1 authorization and workspace initialization records."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class ExecutionRun(Base, TimestampMixin):
    __tablename__ = "execution_runs"
    __table_args__ = (
        CheckConstraint("plan_version >= 1", name="plan_version_positive"),
        CheckConstraint(
            "status IN ('initializing', 'initialized', 'failed', 'accepted', 'rejected', 'closed')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status IN ('accepted', 'rejected', 'closed')) = (retention_until IS NOT NULL) "
            "AND (cleaned_at IS NULL OR retention_until IS NOT NULL) "
            "AND (cleanup_retry_at IS NULL OR "
            "(retention_until IS NOT NULL AND cleaned_at IS NULL))",
            name="retention_consistent",
        ),
        CheckConstraint(
            "(status = 'failed') = (failure_code IS NOT NULL)", name="failure_consistent"
        ),
        UniqueConstraint(
            "case_id",
            "authorized_by",
            "idempotency_key",
            name="uq_execution_runs_authorization_key",
        ),
        UniqueConstraint("id", "execution_binding_digest"),
        Index(
            "ix_execution_runs_retention",
            "retention_until",
            postgresql_where=text("cleaned_at IS NULL AND retention_until IS NOT NULL"),
        ),
        Index(
            "uq_execution_runs_case_one_active",
            "case_id",
            unique=True,
            postgresql_where=text("status IN ('initializing', 'initialized')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integration_cases.id"))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integration_plans.id"))
    plan_version: Mapped[int]
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_approvals.id"))
    approval_digest: Mapped[str] = mapped_column(String(64))
    repository_source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("repository_sources.id"))
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    execution_binding_digest: Mapped[str] = mapped_column(String(64))
    authorized_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    authorized_role: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleanup_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionDelivery(Base):
    __tablename__ = "execution_deliveries"
    __table_args__ = (UniqueConstraint("run_id", "execution_binding_digest", "diff_sha256"),)

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("execution_runs.id"), primary_key=True)
    execution_binding_digest: Mapped[str] = mapped_column(String(64))
    baseline_commit: Mapped[str] = mapped_column(String(40))
    head_commit: Mapped[str] = mapped_column(String(40))
    diff_sha256: Mapped[str] = mapped_column(String(64))
    artifacts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    final_diff: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    change_matrix: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    validation_summary: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    security_report: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    rollback_patch: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExecutionDecision(Base):
    __tablename__ = "execution_decisions"
    __table_args__ = (
        CheckConstraint("decision IN ('accepted', 'rejected', 'closed')", name="decision_valid"),
        CheckConstraint("decision = 'accepted' OR reason IS NOT NULL", name="terminal_reason"),
        CheckConstraint(
            "(decision = 'closed') = (expected_diff_sha256 IS NULL) "
            "AND (decision = 'closed') = (closeout_evidence IS NOT NULL)",
            name="evidence_consistent",
        ),
        ForeignKeyConstraint(
            ["run_id", "execution_binding_digest"],
            ["execution_runs.id", "execution_runs.execution_binding_digest"],
        ),
        ForeignKeyConstraint(
            ["run_id", "execution_binding_digest", "expected_diff_sha256"],
            [
                "execution_deliveries.run_id",
                "execution_deliveries.execution_binding_digest",
                "execution_deliveries.diff_sha256",
            ],
        ),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    execution_binding_digest: Mapped[str] = mapped_column(String(64))
    expected_diff_sha256: Mapped[str | None] = mapped_column(String(64))
    closeout_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(255))
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(1000))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
