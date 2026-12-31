"""phase 4.4 plan submission metadata and immutable approval ledger

Revision ID: g2c4e6a81b3d
Revises: f1a9c2d83e4b
Create Date: 2026-12-08 16:30:00.000000
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.core.config import get_settings

_PG_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

revision: str = "g2c4e6a81b3d"
down_revision: str | Sequence[str] | None = "f1a9c2d83e4b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add submission/decision metadata and append-only plan_approvals ledger."""
    op.add_column("integration_plans", sa.Column("submitted_by", sa.UUID(), nullable=True))
    op.add_column(
        "integration_plans",
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "integration_plans",
        sa.Column("submission_correlation_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "integration_plans",
        sa.Column("latest_decision", sa.String(length=32), nullable=True),
    )
    op.add_column("integration_plans", sa.Column("latest_decision_by", sa.UUID(), nullable=True))
    op.add_column(
        "integration_plans",
        sa.Column("latest_decision_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "integration_plans", sa.Column("latest_decision_reason", sa.Text(), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_integration_plans_submitted_by_users"),
        "integration_plans",
        "users",
        ["submitted_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_integration_plans_latest_decision_by_users"),
        "integration_plans",
        "users",
        ["latest_decision_by"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "plan_approvals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("plan_content_hash", sa.String(length=64), nullable=False),
        sa.Column("gap_matrix_id", sa.UUID(), nullable=False),
        sa.Column("gap_matrix_version", sa.Integer(), nullable=False),
        sa.Column("gap_input_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("service_spec_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("doc_bundle_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("approval_digest", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=False),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column(
            "step_comments_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("submitted_by", sa.UUID(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submission_correlation_id", sa.String(length=64), nullable=True),
        sa.Column("decision_correlation_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "plan_version >= 1",
            name=op.f("ck_plan_approvals_plan_version_positive"),
        ),
        sa.CheckConstraint(
            "gap_matrix_version >= 1",
            name=op.f("ck_plan_approvals_gap_matrix_version_positive"),
        ),
        sa.CheckConstraint(
            "decision IN ('approved', 'rejected', 'changes_requested')",
            name=op.f("ck_plan_approvals_decision_valid"),
        ),
        sa.CheckConstraint(
            "decision = 'approved' OR "
            "(decision_reason IS NOT NULL AND char_length(btrim(decision_reason)) > 0)",
            name=op.f("ck_plan_approvals_reason_required_on_non_approval"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_plan_approvals_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["integration_cases.id"],
            name=op.f("fk_plan_approvals_case_id_integration_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["integration_plans.id"],
            name=op.f("fk_plan_approvals_plan_id_integration_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["gap_matrix_id"],
            ["gap_matrices.id"],
            name=op.f("fk_plan_approvals_gap_matrix_id_gap_matrices"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name=op.f("fk_plan_approvals_decided_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["users.id"],
            name=op.f("fk_plan_approvals_submitted_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_approvals")),
    )
    op.create_index(
        op.f("ix_plan_approvals_workspace_id"), "plan_approvals", ["workspace_id"], unique=False
    )
    op.create_index(op.f("ix_plan_approvals_case_id"), "plan_approvals", ["case_id"], unique=False)
    op.create_index(op.f("ix_plan_approvals_plan_id"), "plan_approvals", ["plan_id"], unique=False)
    op.create_index(
        op.f("ix_plan_approvals_gap_matrix_id"),
        "plan_approvals",
        ["gap_matrix_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_plan_approvals_approval_digest"),
        "plan_approvals",
        ["approval_digest"],
        unique=False,
    )
    op.create_index(
        op.f("ix_plan_approvals_decided_by"), "plan_approvals", ["decided_by"], unique=False
    )
    op.create_index(
        op.f("ix_plan_approvals_decided_at"), "plan_approvals", ["decided_at"], unique=False
    )
    op.create_index(
        "ix_plan_approvals_workspace_case",
        "plan_approvals",
        ["workspace_id", "case_id"],
        unique=False,
    )
    op.create_index(
        "ix_plan_approvals_plan_version",
        "plan_approvals",
        ["plan_id", "plan_version"],
        unique=False,
    )

    # Enforce strict append-only permissions matching audit_events plus DB mutation trigger.
    app_db_user = get_settings().app_db_user
    if not _PG_IDENT_RE.match(app_db_user):
        raise ValueError(f"Unsafe PostgreSQL role identifier: {app_db_user!r}")
    quoted_role = f'"{app_db_user}"'
    op.execute(f"REVOKE ALL ON TABLE plan_approvals FROM PUBLIC, {quoted_role}")
    op.execute(f"GRANT SELECT, INSERT ON TABLE plan_approvals TO {quoted_role}")

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_plan_approvals_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'plan_approvals is an immutable append-only ledger';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_plan_approvals_immutable
        BEFORE UPDATE OR DELETE ON plan_approvals
        FOR EACH ROW
        EXECUTE FUNCTION prevent_plan_approvals_mutation();
        """
    )


def downgrade() -> None:
    """Revert Phase 4.4 immutable approval ledger and plan review columns cleanly."""
    op.execute("DROP TRIGGER IF EXISTS trg_plan_approvals_immutable ON plan_approvals")
    op.execute("DROP FUNCTION IF EXISTS prevent_plan_approvals_mutation()")

    op.drop_index("ix_plan_approvals_plan_version", table_name="plan_approvals")
    op.drop_index("ix_plan_approvals_workspace_case", table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_decided_at"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_decided_by"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_approval_digest"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_gap_matrix_id"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_plan_id"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_case_id"), table_name="plan_approvals")
    op.drop_index(op.f("ix_plan_approvals_workspace_id"), table_name="plan_approvals")
    op.drop_table("plan_approvals")

    op.drop_constraint(
        op.f("fk_integration_plans_latest_decision_by_users"),
        "integration_plans",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_integration_plans_submitted_by_users"),
        "integration_plans",
        type_="foreignkey",
    )
    op.drop_column("integration_plans", "latest_decision_reason")
    op.drop_column("integration_plans", "latest_decision_at")
    op.drop_column("integration_plans", "latest_decision_by")
    op.drop_column("integration_plans", "latest_decision")
    op.drop_column("integration_plans", "submission_correlation_id")
    op.drop_column("integration_plans", "submitted_at")
    op.drop_column("integration_plans", "submitted_by")
