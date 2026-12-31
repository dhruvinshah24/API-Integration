"""Add Phase 5.1 execution authorizations and workspace status."""

import re

import sqlalchemy as sa

from alembic import op
from app.core.config import get_settings

revision = "b5e1a7c49026"
down_revision = "ab30c5e97104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("case_id", sa.Uuid(), sa.ForeignKey("integration_cases.id"), nullable=False),
        sa.Column("plan_id", sa.Uuid(), sa.ForeignKey("integration_plans.id"), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), sa.ForeignKey("plan_approvals.id"), nullable=False),
        sa.Column("approval_digest", sa.String(64), nullable=False),
        sa.Column(
            "repository_source_id",
            sa.Uuid(),
            sa.ForeignKey("repository_sources.id"),
            nullable=False,
        ),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("execution_binding_digest", sa.String(64), nullable=False),
        sa.Column("authorized_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("authorized_role", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("failure_code", sa.String(64)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("plan_version >= 1", name="plan_version_positive"),
        sa.CheckConstraint(
            "status IN ('initializing', 'initialized', 'failed')", name="status_valid"
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_code IS NOT NULL)", name="failure_consistent"
        ),
        sa.UniqueConstraint(
            "case_id",
            "authorized_by",
            "idempotency_key",
            name="uq_execution_runs_authorization_key",
        ),
    )
    op.create_index(
        "uq_execution_runs_case_one_active",
        "execution_runs",
        ["case_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('initializing', 'initialized')"),
    )
    role = get_settings().app_db_user
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError("Invalid application database role.")
    op.execute(f'REVOKE ALL ON execution_runs FROM PUBLIC, "{role}"')
    op.execute(f'GRANT SELECT, INSERT ON execution_runs TO "{role}"')
    op.execute(f'GRANT UPDATE (status, failure_code, updated_at) ON execution_runs TO "{role}"')


def downgrade() -> None:
    op.execute("LOCK TABLE execution_runs IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM execution_runs) THEN
                RAISE EXCEPTION 'Cannot downgrade while execution authorizations exist.'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    op.drop_table("execution_runs")
