"""Persist immutable execution deliveries and acceptance decisions."""

import re

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.core.config import get_settings

revision = "ec47aef73b97"
down_revision = "b5e1a7c49026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = get_settings().app_db_user
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise ValueError("Invalid application database role.")
    op.add_column("execution_runs", sa.Column("retention_until", sa.DateTime(timezone=True)))
    op.add_column("execution_runs", sa.Column("cleaned_at", sa.DateTime(timezone=True)))
    op.add_column("execution_runs", sa.Column("cleanup_retry_at", sa.DateTime(timezone=True)))
    op.create_unique_constraint(None, "execution_runs", ["id", "execution_binding_digest"])
    op.drop_constraint(op.f("ck_execution_runs_status_valid"), "execution_runs", type_="check")
    op.create_check_constraint(
        "status_valid",
        "execution_runs",
        "status IN ('initializing', 'initialized', 'failed', 'accepted', 'rejected', 'closed')",
    )
    op.create_check_constraint(
        "retention_consistent",
        "execution_runs",
        "(status IN ('accepted', 'rejected', 'closed')) = (retention_until IS NOT NULL) "
        "AND (cleaned_at IS NULL OR retention_until IS NOT NULL) "
        "AND (cleanup_retry_at IS NULL OR (retention_until IS NOT NULL AND cleaned_at IS NULL))",
    )
    op.create_index(
        "ix_execution_runs_retention",
        "execution_runs",
        ["retention_until"],
        postgresql_where=sa.text("cleaned_at IS NULL AND retention_until IS NOT NULL"),
    )
    op.create_table(
        "execution_deliveries",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("execution_runs.id"), primary_key=True),
        sa.Column("execution_binding_digest", sa.String(64), nullable=False),
        sa.Column("baseline_commit", sa.String(40), nullable=False),
        sa.Column("head_commit", sa.String(40), nullable=False),
        sa.Column("diff_sha256", sa.String(64), nullable=False),
        sa.Column("artifacts", JSONB(), nullable=False),
        sa.Column("final_diff", sa.LargeBinary(), nullable=False),
        sa.Column("change_matrix", sa.LargeBinary(), nullable=False),
        sa.Column("validation_summary", sa.LargeBinary(), nullable=False),
        sa.Column("security_report", sa.LargeBinary(), nullable=False),
        sa.Column("rollback_patch", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("run_id", "execution_binding_digest", "diff_sha256"),
    )
    op.create_table(
        "execution_decisions",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("execution_binding_digest", sa.String(64), nullable=False),
        sa.Column("expected_diff_sha256", sa.String(64)),
        sa.Column("closeout_evidence", JSONB(none_as_null=True)),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(1000)),
        sa.Column(
            "decided_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("decision IN ('accepted', 'rejected', 'closed')", name="decision_valid"),
        sa.CheckConstraint("decision = 'accepted' OR reason IS NOT NULL", name="terminal_reason"),
        sa.CheckConstraint(
            "(decision = 'closed') = (expected_diff_sha256 IS NULL) "
            "AND (decision = 'closed') = (closeout_evidence IS NOT NULL)",
            name="evidence_consistent",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "execution_binding_digest"],
            ["execution_runs.id", "execution_runs.execution_binding_digest"],
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "execution_binding_digest", "expected_diff_sha256"],
            [
                "execution_deliveries.run_id",
                "execution_deliveries.execution_binding_digest",
                "execution_deliveries.diff_sha256",
            ],
        ),
    )
    op.execute("""
        CREATE FUNCTION prevent_execution_review_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'Execution delivery and decision records are immutable.'
                USING ERRCODE = '55000';
        END $$;
    """)
    for table in ("execution_deliveries", "execution_decisions"):
        op.execute(f"""
            CREATE TRIGGER prevent_execution_review_mutation
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION prevent_execution_review_mutation()
        """)
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, "{role}"')
        op.execute(f'GRANT SELECT, INSERT ON {table} TO "{role}"')
    op.execute(
        "GRANT UPDATE (retention_until, cleaned_at, cleanup_retry_at) "
        f'ON execution_runs TO "{role}"'
    )


def downgrade() -> None:
    op.execute(
        "LOCK TABLE execution_runs, execution_deliveries, execution_decisions "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM execution_deliveries)
                OR EXISTS (SELECT 1 FROM execution_decisions)
                OR EXISTS (SELECT 1 FROM execution_runs WHERE retention_until IS NOT NULL)
            THEN
                RAISE EXCEPTION 'Cannot downgrade while execution review records exist.'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    op.drop_table("execution_decisions")
    op.drop_table("execution_deliveries")
    op.execute("DROP FUNCTION prevent_execution_review_mutation()")
    op.drop_index("ix_execution_runs_retention", table_name="execution_runs")
    op.drop_constraint(
        op.f("ck_execution_runs_retention_consistent"), "execution_runs", type_="check"
    )
    op.drop_constraint(op.f("ck_execution_runs_status_valid"), "execution_runs", type_="check")
    op.create_check_constraint(
        "status_valid", "execution_runs", "status IN ('initializing', 'initialized', 'failed')"
    )
    op.drop_constraint(op.f("uq_execution_runs_id"), "execution_runs", type_="unique")
    op.drop_column("execution_runs", "cleanup_retry_at")
    op.drop_column("execution_runs", "cleaned_at")
    op.drop_column("execution_runs", "retention_until")
