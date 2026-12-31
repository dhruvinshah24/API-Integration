"""phase 3 repository foundation

Revision ID: a1f4c820e9b3
Revises: 9c2e8a4f1b0d
Create Date: 2026-12-07 13:52:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_REPO_TABLES = ("repository_sources", "capability_maps")

revision: str = "a1f4c820e9b3"
down_revision: str | Sequence[str] | None = "9c2e8a4f1b0d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create repository_sources and capability_maps tables with dual-role grants."""
    op.create_table(
        "repository_sources",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("origin_kind", sa.String(length=32), server_default="zip_upload", nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("archive_sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("storage_rel_path", sa.String(length=500), nullable=False),
        sa.Column("parser_version", sa.String(length=32), nullable=False),
        sa.Column(
            "analysis_status",
            sa.String(length=32),
            server_default="uploaded",
            nullable=False,
        ),
        sa.Column("file_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("excluded_files_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "total_uncompressed_bytes",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "files_manifest_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "excluded_files_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("coverage_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "origin_kind IN ('zip_upload')",
            name=op.f("ck_repository_sources_origin_kind_valid"),
        ),
        sa.CheckConstraint(
            "analysis_status IN ('uploaded', 'analysing', 'analysed', 'failed')",
            name=op.f("ck_repository_sources_analysis_status_valid"),
        ),
        sa.CheckConstraint(
            "byte_size >= 0",
            name=op.f("ck_repository_sources_byte_size_non_negative"),
        ),
        sa.CheckConstraint(
            "file_count >= 0",
            name=op.f("ck_repository_sources_file_count_non_negative"),
        ),
        sa.CheckConstraint(
            "excluded_files_count >= 0",
            name=op.f("ck_repository_sources_excluded_files_count_non_negative"),
        ),
        sa.CheckConstraint(
            "total_uncompressed_bytes >= 0",
            name=op.f("ck_repository_sources_total_uncompressed_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_repository_sources_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_repository_sources_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repository_sources")),
        sa.UniqueConstraint("case_id", "archive_sha256", name="uq_repo_sources_case_sha256"),
    )
    op.create_index(
        op.f("ix_repository_sources_case_id"),
        "repository_sources",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_repository_sources_archive_sha256"),
        "repository_sources",
        ["archive_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_repository_sources_created_at"),
        "repository_sources",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "capability_maps",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("repository_source_id", sa.UUID(), nullable=False),
        sa.Column("created_by_job_id", sa.UUID(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("primary_framework", sa.String(length=64), nullable=False),
        sa.Column("map_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "version >= 1",
            name=op.f("ck_capability_maps_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_capability_maps_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_source_id"],
            ["repository_sources.id"],
            name=op.f("fk_capability_maps_repository_source_id_repository_sources"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_job_id"],
            ["jobs.id"],
            name=op.f("fk_capability_maps_created_by_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_capability_maps")),
        sa.UniqueConstraint("case_id", "version", name="uq_capability_maps_case_version"),
    )
    op.create_index(
        op.f("ix_capability_maps_case_id"),
        "capability_maps",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_capability_maps_repository_source_id"),
        "capability_maps",
        ["repository_source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_capability_maps_created_at"),
        "capability_maps",
        ["created_at"],
        unique=False,
    )

    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    for table_name in _REPO_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table_name} TO {quoted_role}")


def downgrade() -> None:
    """Drop Phase 3 repository and capability map tables."""
    op.drop_index(op.f("ix_capability_maps_created_at"), table_name="capability_maps")
    op.drop_index(op.f("ix_capability_maps_repository_source_id"), table_name="capability_maps")
    op.drop_index(op.f("ix_capability_maps_case_id"), table_name="capability_maps")
    op.drop_table("capability_maps")

    op.drop_index(op.f("ix_repository_sources_created_at"), table_name="repository_sources")
    op.drop_index(op.f("ix_repository_sources_archive_sha256"), table_name="repository_sources")
    op.drop_index(op.f("ix_repository_sources_case_id"), table_name="repository_sources")
    op.drop_table("repository_sources")
