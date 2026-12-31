"""phase 4.1 gap matrices

Revision ID: d4b7f130c2e8
Revises: a1f4c820e9b3
Create Date: 2026-12-08 12:35:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_PLANNING_TABLES = ("gap_matrices",)

revision: str = "d4b7f130c2e8"
down_revision: str | Sequence[str] | None = "a1f4c820e9b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create gap_matrices table with least-privilege iap_app role grants."""
    op.create_table(
        "gap_matrices",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("service_spec_id", sa.UUID(), nullable=False),
        sa.Column("capability_map_id", sa.UUID(), nullable=False),
        sa.Column("created_by_job_id", sa.UUID(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("service_spec_version", sa.Integer(), nullable=False),
        sa.Column("capability_map_version", sa.Integer(), nullable=False),
        sa.Column("doc_bundle_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("engine_version", sa.String(length=32), nullable=False),
        sa.Column("rules_version", sa.String(length=32), nullable=False),
        sa.Column("input_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "analysis_status",
            sa.String(length=32),
            server_default="valid",
            nullable=False,
        ),
        sa.Column(
            "is_current",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("primary_framework", sa.String(length=64), nullable=False),
        sa.Column(
            "summary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("matrix_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_gap_matrices_version_positive")),
        sa.CheckConstraint(
            "service_spec_version >= 1",
            name=op.f("ck_gap_matrices_service_spec_version_positive"),
        ),
        sa.CheckConstraint(
            "capability_map_version >= 1",
            name=op.f("ck_gap_matrices_capability_map_version_positive"),
        ),
        sa.CheckConstraint(
            "analysis_status IN ('valid', 'stale', 'invalid')",
            name=op.f("ck_gap_matrices_analysis_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_gap_matrices_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["service_spec_id"],
            ["service_specifications.id"],
            name=op.f("fk_gap_matrices_service_spec_id_service_specifications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["capability_map_id"],
            ["capability_maps.id"],
            name=op.f("fk_gap_matrices_capability_map_id_capability_maps"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_job_id"],
            ["jobs.id"],
            name=op.f("fk_gap_matrices_created_by_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_gap_matrices")),
        sa.UniqueConstraint("case_id", "version", name="uq_gap_matrices_case_version"),
    )
    op.create_index(op.f("ix_gap_matrices_case_id"), "gap_matrices", ["case_id"], unique=False)
    op.create_index(
        "ix_gap_matrices_case_current",
        "gap_matrices",
        ["case_id", "is_current"],
        unique=False,
    )
    op.create_index(
        op.f("ix_gap_matrices_service_spec_id"),
        "gap_matrices",
        ["service_spec_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_gap_matrices_capability_map_id"),
        "gap_matrices",
        ["capability_map_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_gap_matrices_input_fingerprint"),
        "gap_matrices",
        ["input_fingerprint"],
        unique=False,
    )
    op.create_index(
        op.f("ix_gap_matrices_created_at"),
        "gap_matrices",
        ["created_at"],
        unique=False,
    )

    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    for table_name in _PLANNING_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table_name} TO {quoted_role}")


def downgrade() -> None:
    """Drop gap_matrices table."""
    op.drop_index(op.f("ix_gap_matrices_created_at"), table_name="gap_matrices")
    op.drop_index(op.f("ix_gap_matrices_input_fingerprint"), table_name="gap_matrices")
    op.drop_index(op.f("ix_gap_matrices_capability_map_id"), table_name="gap_matrices")
    op.drop_index(op.f("ix_gap_matrices_service_spec_id"), table_name="gap_matrices")
    op.drop_index("ix_gap_matrices_case_current", table_name="gap_matrices")
    op.drop_index(op.f("ix_gap_matrices_case_id"), table_name="gap_matrices")
    op.drop_table("gap_matrices")
