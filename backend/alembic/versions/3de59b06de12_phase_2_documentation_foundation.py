"""phase 2 documentation foundation

Revision ID: 3de59b06de12
Revises: c19cf1213e6b
Create Date: 2026-12-07 11:12:37.440361
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_DOC_TABLES = (
    "documentation_sources",
    "documentation_sections",
    "service_specifications",
)

revision: str = "3de59b06de12"
down_revision: str | Sequence[str] | None = "c19cf1213e6b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply migration."""
    op.create_table(
        "documentation_sources",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("origin_kind", sa.String(length=32), server_default="upload", nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("storage_rel_path", sa.String(length=500), nullable=False),
        sa.Column("parser_version", sa.String(length=32), nullable=False),
        sa.Column("parse_status", sa.String(length=32), server_default="uploaded", nullable=False),
        sa.Column(
            "warnings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("parse_error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "origin_kind IN ('upload')",
            name=op.f("ck_documentation_sources_origin_kind_valid"),
        ),
        sa.CheckConstraint(
            "parse_status IN ('uploaded', 'parsing', 'parsed', 'failed')",
            name=op.f("ck_documentation_sources_parse_status_valid"),
        ),
        sa.CheckConstraint(
            "source_type IN ('openapi_json', 'openapi_yaml')",
            name=op.f("ck_documentation_sources_source_type_valid"),
        ),
        sa.CheckConstraint(
            "byte_size >= 0",
            name=op.f("ck_documentation_sources_byte_size_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_documentation_sources_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_documentation_sources_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documentation_sources")),
        sa.UniqueConstraint("case_id", "content_sha256", name="uq_doc_sources_case_sha256"),
    )
    op.create_index(
        op.f("ix_documentation_sources_case_id"),
        "documentation_sources",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_documentation_sources_content_sha256"),
        "documentation_sources",
        ["content_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_documentation_sources_created_at"),
        "documentation_sources",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "documentation_sections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("section_order", sa.Integer(), nullable=False),
        sa.Column("section_key", sa.String(length=255), nullable=False),
        sa.Column("heading", sa.String(length=500), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column(
            "source_pointer_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("content_text", sa.Text(), nullable=False),
        sa.Column("search_vector", postgresql.TSVECTOR(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "section_order >= 0",
            name=op.f("ck_documentation_sections_section_order_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_documentation_sections_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["documentation_sources.id"],
            name=op.f("fk_documentation_sections_source_id_documentation_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documentation_sections")),
    )
    op.create_index(
        op.f("ix_documentation_sections_case_id"),
        "documentation_sections",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        "ix_documentation_sections_search_vector",
        "documentation_sections",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        op.f("ix_documentation_sections_source_id"),
        "documentation_sections",
        ["source_id"],
        unique=False,
    )

    op.create_table(
        "service_specifications",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("created_by_job_id", sa.UUID(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("doc_bundle_hash", sa.String(length=64), nullable=False),
        sa.Column("spec_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_service_specifications_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_service_specifications_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_job_id"],
            ["jobs.id"],
            name=op.f("fk_service_specifications_created_by_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_specifications")),
        sa.UniqueConstraint("case_id", "version", name="uq_service_specs_case_version"),
    )
    op.create_index(
        op.f("ix_service_specifications_case_id"),
        "service_specifications",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_service_specifications_created_at"),
        "service_specifications",
        ["created_at"],
        unique=False,
    )

    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    for table_name in _DOC_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table_name} TO {quoted_role}")


def downgrade() -> None:
    """Revert migration."""
    op.drop_index(op.f("ix_service_specifications_created_at"), table_name="service_specifications")
    op.drop_index(op.f("ix_service_specifications_case_id"), table_name="service_specifications")
    op.drop_table("service_specifications")
    op.drop_index(op.f("ix_documentation_sections_source_id"), table_name="documentation_sections")
    op.drop_index(
        "ix_documentation_sections_search_vector",
        table_name="documentation_sections",
        postgresql_using="gin",
    )
    op.drop_index(op.f("ix_documentation_sections_case_id"), table_name="documentation_sections")
    op.drop_table("documentation_sections")
    op.drop_index(op.f("ix_documentation_sources_created_at"), table_name="documentation_sources")
    op.drop_index(
        op.f("ix_documentation_sources_content_sha256"),
        table_name="documentation_sources",
    )
    op.drop_index(op.f("ix_documentation_sources_case_id"), table_name="documentation_sources")
    op.drop_table("documentation_sources")
