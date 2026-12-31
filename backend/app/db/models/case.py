"""Integration Case ORM model (Phase 1 foundation)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.db.models.auth import User, Workspace
    from app.db.models.documentation import (
        DocumentationSection,
        DocumentationSource,
        ServiceSpecification,
    )
    from app.db.models.job import Job
    from app.db.models.planning import AiPlanRun, GapMatrixRecord, IntegrationPlan
    from app.db.models.repository import CapabilityMapRecord, RepositorySource


class IntegrationCase(Base, TimestampMixin):
    """Top-level integration request tracked through the 10-stage pipeline."""

    __tablename__ = "integration_cases"
    __table_args__ = (
        CheckConstraint("current_stage >= 1 AND current_stage <= 10", name="stage_range"),
        CheckConstraint(
            "status IN ('intake', 'needs_clarification', 'docs_ingested', 'spec_ready', "
            "'repo_analysed', 'gaps_identified', 'plan_ready', 'awaiting_approval', "
            "'approved', 'stale', 'executing', 'completed', 'failed', 'cancelled')",
            name="status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    constraints_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="intake",
        server_default="intake",
        index=True,
    )
    current_stage: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    repo_source_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    active_doc_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    active_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    active_plan_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    workspace: Mapped[Workspace] = relationship(back_populates="integration_cases")
    creator: Mapped[User] = relationship(
        back_populates="created_cases",
        foreign_keys=[created_by],
    )
    jobs: Mapped[list[Job]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    documentation_sources: Mapped[list[DocumentationSource]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    documentation_sections: Mapped[list[DocumentationSection]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    service_specifications: Mapped[list[ServiceSpecification]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    repository_sources: Mapped[list[RepositorySource]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    capability_maps: Mapped[list[CapabilityMapRecord]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    gap_matrices: Mapped[list[GapMatrixRecord]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    ai_plan_runs: Mapped[list[AiPlanRun]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
    integration_plans: Mapped[list[IntegrationPlan]] = relationship(
        back_populates="integration_case",
        cascade="all, delete-orphan",
    )
