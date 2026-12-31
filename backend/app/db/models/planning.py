"""Versioned deterministic GapMatrix persistence ORM model (Phase 4.1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.db.models.auth import Workspace
    from app.db.models.case import IntegrationCase
    from app.db.models.documentation import ServiceSpecification
    from app.db.models.repository import CapabilityMapRecord


class GapMatrixRecord(Base):
    """Persisted versioned deterministic GapMatrix comparing ServiceSpec vs CapabilityMap."""

    __tablename__ = "gap_matrices"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("service_spec_version >= 1", name="service_spec_version_positive"),
        CheckConstraint("capability_map_version >= 1", name="capability_map_version_positive"),
        CheckConstraint(
            "analysis_status IN ('valid', 'stale', 'invalid')",
            name="analysis_status_valid",
        ),
        UniqueConstraint("case_id", "version", name="uq_gap_matrices_case_version"),
        Index("ix_gap_matrices_case_current", "case_id", "is_current"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    service_spec_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("service_specifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    capability_map_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("capability_maps.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    service_spec_version: Mapped[int] = mapped_column(Integer, nullable=False)
    capability_map_version: Mapped[int] = mapped_column(Integer, nullable=False)
    doc_bundle_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_version: Mapped[str] = mapped_column(String(32), nullable=False)
    input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    analysis_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="valid",
        server_default="valid",
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    primary_framework: Mapped[str] = mapped_column(String(64), nullable=False)
    summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    matrix_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    integration_case: Mapped[IntegrationCase] = relationship(back_populates="gap_matrices")
    service_specification: Mapped[ServiceSpecification] = relationship()
    capability_map: Mapped[CapabilityMapRecord] = relationship()


class AiPlanRun(Base):
    """Observability ledger for AI planning attempts (zero secrets/raw prompts persisted)."""

    __tablename__ = "ai_plan_runs"
    __table_args__ = (
        CheckConstraint("gap_matrix_version >= 1", name="gap_matrix_version_positive"),
        CheckConstraint("status IN ('started', 'succeeded', 'failed')", name="status_valid"),
        CheckConstraint("latency_ms >= 0", name="latency_ms_non_negative"),
        CheckConstraint("validation_attempts >= 0", name="validation_attempts_non_negative"),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="input_tokens_non_negative",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="output_tokens_non_negative",
        ),
        CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= 0",
            name="total_tokens_non_negative",
        ),
        Index("ix_ai_plan_runs_workspace_case", "workspace_id", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    gap_matrix_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("gap_matrices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    gap_matrix_version: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_template_version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="started",
        server_default="started",
    )
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 6),
        nullable=True,
    )
    latency_ms: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    validation_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    context_truncated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message_safe: Mapped[str | None] = mapped_column(String(500), nullable=True)
    integration_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "integration_plans.id",
            name="fk_ai_plan_runs_integration_plan_id_integration_plans",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
        index=True,
    )
    integration_plan_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace: Mapped[Workspace] = relationship()
    integration_case: Mapped[IntegrationCase] = relationship(back_populates="ai_plan_runs")
    gap_matrix: Mapped[GapMatrixRecord] = relationship()


class IntegrationPlan(Base, TimestampMixin):
    """Versioned, evidence-backed AI IntegrationPlan linked to GapMatrix & snapshots."""

    __tablename__ = "integration_plans"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("gap_matrix_version >= 1", name="gap_matrix_version_positive"),
        CheckConstraint("service_spec_version >= 1", name="service_spec_version_positive"),
        CheckConstraint("capability_map_version >= 1", name="capability_map_version_positive"),
        CheckConstraint(
            "status IN ('ready_for_review', 'superseded', 'stale', 'invalid', "
            "'awaiting_approval', 'approved', 'rejected', 'changes_requested')",
            name="status_valid",
        ),
        UniqueConstraint("case_id", "version", name="uq_integration_plans_case_version"),
        Index("ix_integration_plans_workspace_case", "workspace_id", "case_id"),
        Index("ix_integration_plans_case_current", "case_id", "is_current"),
        Index(
            "uq_integration_plans_case_one_current",
            "case_id",
            unique=True,
            postgresql_where=text("is_current IS TRUE"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_matrix_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("gap_matrices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    gap_matrix_version: Mapped[int] = mapped_column(Integer, nullable=False)
    service_spec_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("service_specifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    service_spec_version: Mapped[int] = mapped_column(Integer, nullable=False)
    capability_map_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("capability_maps.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    capability_map_version: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    service_spec_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    doc_bundle_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ai_plan_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_plan_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_template_version: Mapped[str] = mapped_column(String(32), nullable=False)
    primary_framework: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="ready_for_review",
        server_default="ready_for_review",
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latest_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    latest_decision_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    latest_decision_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    latest_decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    workspace: Mapped[Workspace] = relationship()
    integration_case: Mapped[IntegrationCase] = relationship(back_populates="integration_plans")
    gap_matrix: Mapped[GapMatrixRecord] = relationship()
    service_specification: Mapped[ServiceSpecification] = relationship()
    capability_map: Mapped[CapabilityMapRecord] = relationship()
    ai_plan_run: Mapped[AiPlanRun | None] = relationship(foreign_keys=[ai_plan_run_id])
    steps: Mapped[list[PlanStep]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="PlanStep.step_order",
    )
    approvals: Mapped[list[PlanApproval]] = relationship(
        back_populates="plan",
        order_by="PlanApproval.decided_at",
        viewonly=True,
    )


class PlanStep(Base):
    """Normalized dependency-ordered execution step within an IntegrationPlan."""

    __tablename__ = "plan_steps"
    __table_args__ = (
        CheckConstraint("step_order >= 1", name="step_order_positive"),
        CheckConstraint(
            "epistemic_status IN "
            "('verified_fact', 'inferred_from_evidence', 'assumption', 'recommendation')",
            name="epistemic_status_valid",
        ),
        UniqueConstraint("plan_id", "step_id", name="uq_plan_steps_plan_step_id"),
        UniqueConstraint("plan_id", "step_order", name="uq_plan_steps_plan_step_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    depends_on_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    target_requirement_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    affected_files_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    acceptance_criteria_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    doc_source_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    epistemic_status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    plan: Mapped[IntegrationPlan] = relationship(back_populates="steps")


class PlanApproval(Base):
    """Immutable append-only human review & approval decision ledger (Phase 4.4)."""

    __tablename__ = "plan_approvals"
    __table_args__ = (
        CheckConstraint("plan_version >= 1", name="plan_version_positive"),
        CheckConstraint("gap_matrix_version >= 1", name="gap_matrix_version_positive"),
        CheckConstraint(
            "decision IN ('approved', 'rejected', 'changes_requested')",
            name="decision_valid",
        ),
        CheckConstraint(
            "decision = 'approved' OR "
            "(decision_reason IS NOT NULL AND char_length(btrim(decision_reason)) > 0)",
            name="reason_required_on_non_approval",
        ),
        Index("ix_plan_approvals_workspace_case", "workspace_id", "case_id"),
        Index("ix_plan_approvals_plan_version", "plan_id", "plan_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_plans.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    gap_matrix_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("gap_matrices.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    gap_matrix_version: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_input_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    service_spec_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    doc_bundle_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_digest: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    step_comments_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    plan: Mapped[IntegrationPlan] = relationship(back_populates="approvals", viewonly=True)
