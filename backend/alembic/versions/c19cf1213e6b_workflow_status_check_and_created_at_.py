"""workflow status check and created_at indexes

Revision ID: c19cf1213e6b
Revises: c9474c896d53
Create Date: 2026-12-04 12:10:54.177907
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c19cf1213e6b"
down_revision: str | Sequence[str] | None = "c9474c896d53"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ALLOWED_CASE_STATUSES = (
    "'intake', 'needs_clarification', 'docs_ingested', 'spec_ready', "
    "'repo_analysed', 'gaps_identified', 'plan_ready', 'awaiting_approval', "
    "'approved', 'stale', 'executing', 'completed', 'failed', 'cancelled'"
)


def upgrade() -> None:
    """Apply migration."""
    op.create_index(
        op.f("ix_idempotency_keys_created_at"),
        "idempotency_keys",
        ["created_at"],
        unique=False,
    )
    op.create_index(op.f("ix_jobs_created_at"), "jobs", ["created_at"], unique=False)
    op.create_check_constraint(
        "ck_integration_cases_status_valid",
        "integration_cases",
        f"status IN ({_ALLOWED_CASE_STATUSES})",
    )


def downgrade() -> None:
    """Revert migration."""
    op.drop_constraint(
        "ck_integration_cases_status_valid",
        "integration_cases",
        type_="check",
    )
    op.drop_index(op.f("ix_jobs_created_at"), table_name="jobs")
    op.drop_index(op.f("ix_idempotency_keys_created_at"), table_name="idempotency_keys")
