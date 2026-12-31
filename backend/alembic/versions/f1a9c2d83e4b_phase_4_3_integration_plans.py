"""phase 4.3 integration plans and normalized plan steps

Revision ID: f1a9c2d83e4b
Revises: e8c3a519f702
Create Date: 2026-12-08 15:50:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_PLAN_TABLES = ("integration_plans", "plan_steps")

revision: str = "f1a9c2d83e4b"
down_revision: str | Sequence[str] | None = "e8c3a519f702"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create integration_plans, plan_steps, and link ai_plan_runs cleanly."""
    op.create_table(
        "integration_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("gap_matrix_id", sa.UUID(), nullable=False),
        sa.Column("gap_matrix_version", sa.Integer(), nullable=False),
        sa.Column("service_spec_id", sa.UUID(), nullable=False),
        sa.Column("service_spec_version", sa.Integer(), nullable=False),
        sa.Column("capability_map_id", sa.UUID(), nullable=False),
        sa.Column("capability_map_version", sa.Integer(), nullable=False),
        sa.Column("gap_input_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("service_spec_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("doc_bundle_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("ai_plan_run_id", sa.UUID(), nullable=True),
        sa.Column("created_by_job_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("prompt_template_id", sa.String(length=64), nullable=False),
        sa.Column("prompt_template_version", sa.String(length=32), nullable=False),
        sa.Column("primary_framework", sa.String(length=64), nullable=False),
        sa.Column("plan_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="ready_for_review",
            nullable=False,
        ),
        sa.Column(
            "is_current",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "generated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_integration_plans_version_positive")),
        sa.CheckConstraint(
            "gap_matrix_version >= 1",
            name=op.f("ck_integration_plans_gap_matrix_version_positive"),
        ),
        sa.CheckConstraint(
            "service_spec_version >= 1",
            name=op.f("ck_integration_plans_service_spec_version_positive"),
        ),
        sa.CheckConstraint(
            "capability_map_version >= 1",
            name=op.f("ck_integration_plans_capability_map_version_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('ready_for_review', 'superseded', 'stale', 'invalid', "
            "'awaiting_approval', 'approved', 'rejected', 'changes_requested')",
            name=op.f("ck_integration_plans_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_integration_plans_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_integration_plans_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["gap_matrix_id"],
            ["gap_matrices.id"],
            name=op.f("fk_integration_plans_gap_matrix_id_gap_matrices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["service_spec_id"],
            ["service_specifications.id"],
            name=op.f("fk_integration_plans_service_spec_id_service_specifications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["capability_map_id"],
            ["capability_maps.id"],
            name=op.f("fk_integration_plans_capability_map_id_capability_maps"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ai_plan_run_id"],
            ["ai_plan_runs.id"],
            name=op.f("fk_integration_plans_ai_plan_run_id_ai_plan_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_job_id"],
            ["jobs.id"],
            name=op.f("fk_integration_plans_created_by_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_integration_plans")),
        sa.UniqueConstraint("case_id", "version", name="uq_integration_plans_case_version"),
    )
    op.create_index(
        op.f("ix_integration_plans_workspace_id"),
        "integration_plans",
        ["workspace_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_plans_case_id"), "integration_plans", ["case_id"], unique=False
    )
    op.create_index(
        op.f("ix_integration_plans_gap_matrix_id"),
        "integration_plans",
        ["gap_matrix_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_plans_service_spec_id"),
        "integration_plans",
        ["service_spec_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_plans_capability_map_id"),
        "integration_plans",
        ["capability_map_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_plans_gap_input_fingerprint"),
        "integration_plans",
        ["gap_input_fingerprint"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_plans_ai_plan_run_id"),
        "integration_plans",
        ["ai_plan_run_id"],
        unique=False,
    )
    op.create_index(
        "ix_integration_plans_workspace_case",
        "integration_plans",
        ["workspace_id", "case_id"],
        unique=False,
    )
    op.create_index(
        "ix_integration_plans_case_current",
        "integration_plans",
        ["case_id", "is_current"],
        unique=False,
    )
    op.create_index(
        "uq_integration_plans_case_one_current",
        "integration_plans",
        ["case_id"],
        unique=True,
        postgresql_where=sa.text("is_current IS TRUE"),
    )

    op.create_table(
        "plan_steps",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("step_id", sa.String(length=64), nullable=False),
        sa.Column("step_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "depends_on_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "target_requirement_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "affected_files_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "acceptance_criteria_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "doc_source_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("epistemic_status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("step_order >= 1", name=op.f("ck_plan_steps_step_order_positive")),
        sa.CheckConstraint(
            "epistemic_status IN "
            "('verified_fact', 'inferred_from_evidence', 'assumption', 'recommendation')",
            name=op.f("ck_plan_steps_epistemic_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["integration_plans.id"],
            name=op.f("fk_plan_steps_plan_id_integration_plans"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_plan_steps_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_steps")),
        sa.UniqueConstraint("plan_id", "step_id", name="uq_plan_steps_plan_step_id"),
        sa.UniqueConstraint("plan_id", "step_order", name="uq_plan_steps_plan_step_order"),
    )
    op.create_index(op.f("ix_plan_steps_plan_id"), "plan_steps", ["plan_id"], unique=False)
    op.create_index(op.f("ix_plan_steps_case_id"), "plan_steps", ["case_id"], unique=False)

    op.add_column("ai_plan_runs", sa.Column("integration_plan_id", sa.UUID(), nullable=True))
    op.add_column(
        "ai_plan_runs",
        sa.Column("integration_plan_version", sa.Integer(), nullable=True),
    )
    op.create_index(
        op.f("ix_ai_plan_runs_integration_plan_id"),
        "ai_plan_runs",
        ["integration_plan_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_ai_plan_runs_integration_plan_id_integration_plans",
        "ai_plan_runs",
        "integration_plans",
        ["integration_plan_id"],
        ["id"],
        ondelete="SET NULL",
    )

    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    for table_name in _PLAN_TABLES:
        op.execute(f"REVOKE ALL ON TABLE {table_name} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table_name} TO {quoted_role}")


def downgrade() -> None:
    """Drop Phase 4.3 plan linkage, plan_steps, and integration_plans cleanly."""
    op.drop_constraint(
        "fk_ai_plan_runs_integration_plan_id_integration_plans",
        "ai_plan_runs",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_ai_plan_runs_integration_plan_id"), table_name="ai_plan_runs")
    op.drop_column("ai_plan_runs", "integration_plan_version")
    op.drop_column("ai_plan_runs", "integration_plan_id")

    op.drop_index(op.f("ix_plan_steps_case_id"), table_name="plan_steps")
    op.drop_index(op.f("ix_plan_steps_plan_id"), table_name="plan_steps")
    op.drop_table("plan_steps")

    op.drop_index("uq_integration_plans_case_one_current", table_name="integration_plans")
    op.drop_index("ix_integration_plans_case_current", table_name="integration_plans")
    op.drop_index("ix_integration_plans_workspace_case", table_name="integration_plans")
    op.drop_index(op.f("ix_integration_plans_ai_plan_run_id"), table_name="integration_plans")
    op.drop_index(
        op.f("ix_integration_plans_gap_input_fingerprint"), table_name="integration_plans"
    )
    op.drop_index(op.f("ix_integration_plans_capability_map_id"), table_name="integration_plans")
    op.drop_index(op.f("ix_integration_plans_service_spec_id"), table_name="integration_plans")
    op.drop_index(op.f("ix_integration_plans_gap_matrix_id"), table_name="integration_plans")
    op.drop_index(op.f("ix_integration_plans_case_id"), table_name="integration_plans")
    op.drop_index(op.f("ix_integration_plans_workspace_id"), table_name="integration_plans")
    op.drop_table("integration_plans")
