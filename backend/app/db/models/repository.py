"""Repository snapshot source and CapabilityMap ORM models for Phase 3."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.db.models.case import IntegrationCase


class RepositorySource(Base):
    """Immutable uploaded/ingested target PHP repository snapshot metadata."""

    __tablename__ = "repository_sources"
    __table_args__ = (
        CheckConstraint(
            "origin_kind IN ('zip_upload', 'github', 'folder_upload')", name="origin_kind_valid"
        ),
        CheckConstraint(
            "analysis_status IN ('uploaded', 'analysing', 'analysed', 'failed')",
            name="analysis_status_valid",
        ),
        CheckConstraint("byte_size >= 0", name="byte_size_non_negative"),
        CheckConstraint("file_count >= 0", name="file_count_non_negative"),
        CheckConstraint("excluded_files_count >= 0", name="excluded_files_count_non_negative"),
        CheckConstraint(
            "total_uncompressed_bytes >= 0",
            name="total_uncompressed_non_negative",
        ),
        UniqueConstraint("case_id", "archive_sha256", name="uq_repo_sources_case_sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    origin_kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="zip_upload",
        server_default="zip_upload",
    )
    retrieval_metadata: Mapped[dict[str, str] | None] = mapped_column(JSONB, nullable=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    archive_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_rel_path: Mapped[str] = mapped_column(String(500), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    analysis_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="uploaded",
        server_default="uploaded",
    )
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    excluded_files_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    total_uncompressed_bytes: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    files_manifest_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    excluded_files_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    coverage_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    integration_case: Mapped[IntegrationCase] = relationship(back_populates="repository_sources")
    capability_maps: Mapped[list[CapabilityMapRecord]] = relationship(
        back_populates="repository_source",
        cascade="all, delete-orphan",
    )


class CapabilityMapRecord(Base):
    """Versioned, evidence-backed PHP CapabilityMap extracted by ExecutionWorker."""

    __tablename__ = "capability_maps"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        UniqueConstraint("case_id", "version", name="uq_capability_maps_case_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repository_source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("repository_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    primary_framework: Mapped[str] = mapped_column(String(64), nullable=False)
    map_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    integration_case: Mapped[IntegrationCase] = relationship(back_populates="capability_maps")
    repository_source: Mapped[RepositorySource] = relationship(back_populates="capability_maps")
