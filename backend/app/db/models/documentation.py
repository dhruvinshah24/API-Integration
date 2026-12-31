"""Documentation source, parsed section, and versioned ServiceSpec ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.db.models.case import IntegrationCase


class DocumentationSource(Base):
    """Immutable metadata pointer for an uploaded or fetched documentation artifact."""

    __tablename__ = "documentation_sources"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('openapi_json', 'openapi_yaml', 'pdf', "
            "'postman_collection', 'markdown', 'html')",
            name="source_type_valid",
        ),
        CheckConstraint("origin_kind IN ('upload', 'url_fetch')", name="origin_kind_valid"),
        CheckConstraint(
            "parse_status IN "
            "('uploaded', 'parsing', 'parsed', 'needs_ocr_or_manual_review', 'failed')",
            name="parse_status_valid",
        ),
        CheckConstraint("byte_size >= 0", name="byte_size_non_negative"),
        UniqueConstraint("case_id", "content_sha256", name="uq_doc_sources_case_sha256"),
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
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    origin_kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="upload",
        server_default="upload",
    )
    origin_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_rel_path: Mapped[str] = mapped_column(String(500), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    parse_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="uploaded",
        server_default="uploaded",
    )
    warnings_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    parse_error_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    integration_case: Mapped[IntegrationCase] = relationship(
        back_populates="documentation_sources"
    )
    sections: Mapped[list[DocumentationSection]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )


class DocumentationSection(Base):
    """Normalized parsed documentation chunk with source pointer and PostgreSQL FTS vector."""

    __tablename__ = "documentation_sections"
    __table_args__ = (
        CheckConstraint("section_order >= 0", name="section_order_non_negative"),
        Index(
            "ix_documentation_sections_search_vector",
            "search_vector",
            postgresql_using="gin",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documentation_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    section_order: Mapped[int] = mapped_column(Integer, nullable=False)
    section_key: Mapped[str] = mapped_column(String(255), nullable=False)
    heading: Mapped[str] = mapped_column(String(500), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_pointer_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    search_vector: Mapped[Any | None] = mapped_column(TSVECTOR, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    source: Mapped[DocumentationSource] = relationship(back_populates="sections")
    integration_case: Mapped[IntegrationCase] = relationship(
        back_populates="documentation_sections"
    )


class ServiceSpecification(Base):
    """Versioned, evidence-linked ServiceSpec extracted for an Integration Case."""

    __tablename__ = "service_specifications"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        UniqueConstraint("case_id", "version", name="uq_service_specs_case_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    case_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    doc_bundle_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    integration_case: Mapped[IntegrationCase] = relationship(
        back_populates="service_specifications"
    )
