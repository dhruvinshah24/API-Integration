"""phase 4.2 ai plan runs

Revision ID: e8c3a519f702
Revises: d4b7f130c2e8
Create Date: 2026-12-08 15:25:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_AI_RUN_TABLES = ("ai_plan_runs",)

revision: str = "e8c3a519f702"
down_revision: str | Sequence[str] | None = "d4b7f130c2e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create ai_plan_runs table with least-privilege iap_app grants."""
    op.create_table(
        "ai_plan_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("gap_matrix_id", sa.UUID(), nullable=False),
        sa.Column("gap_matrix_version", sa.Integer(), nullable=False),
        sa.Column("gap_input_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_by_job_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("prompt_template_id", sa.String(length=64), nullable=False),
        sa.Column("prompt_template_version", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="started", nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("validation_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "context_truncated",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("error_message_safe", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "gap_matrix_version >= 1",
            name=op.f("ck_ai_plan_runs_gap_matrix_version_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed')",
            name=op.f("ck_ai_plan_runs_status_valid"),
        ),
        sa.CheckConstraint(
            "latency_ms >= 0",
            name=op.f("ck_ai_plan_runs_latency_ms_non_negative"),
        ),
        sa.CheckConstraint(
            "validation_attempts >= 0",
            name=op.f("ck_ai_plan_runs_validation_attempts_non_negative"),
        ),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name=op.f("ck_ai_plan_runs_input_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name=op.f("ck_ai_plan_runs_output_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= 0",
            name=op.f("ck_ai_plan_runs_total_tokens_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_ai_plan_runs_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_ai_plan_runs_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["gap_matrix_id"],
            ["gap_matrices.id"],
            name=op.f("fk_ai_plan_runs_gap_matrix_id_gap_matrices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_job_id"],
            ["jobs.id"],
            name=op.f("fk_ai_plan_runs_created_by_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_plan_runs")),
    )
    op.create_index(
        op.f("ix_ai_plan_runs_workspace_id"), "ai_plan_runs", ["workspace_id"], unique=False
    )
    op.create_index(op.f("ix_ai_plan_runs_case_id"), "ai_plan_runs", ["case_id"], unique=False)
    op.create_index(
        op.f("ix_ai_plan_runs_gap_matrix_id"), "ai_plan_runs", ["gap_matrix_id"], unique=False
    )
    op.create_index(
        "ix_ai_plan_runs_workspace_case",
        "ai_plan_runs",
        ["workspace_id", "case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ai_plan_runs_created_at"), "ai_plan_runs", ["created_at"], unique=False
    )

    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    for table_name in _AI_RUN_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table_name} TO {quoted_role}")


def downgrade() -> None:
    """Drop ai_plan_runs table."""
    op.drop_index(op.f("ix_ai_plan_runs_created_at"), table_name="ai_plan_runs")
    op.drop_index("ix_ai_plan_runs_workspace_case", table_name="ai_plan_runs")
    op.drop_index(op.f("ix_ai_plan_runs_gap_matrix_id"), table_name="ai_plan_runs")
    op.drop_index(op.f("ix_ai_plan_runs_case_id"), table_name="ai_plan_runs")
    op.drop_index(op.f("ix_ai_plan_runs_workspace_id"), table_name="ai_plan_runs")
    op.drop_table("ai_plan_runs")
