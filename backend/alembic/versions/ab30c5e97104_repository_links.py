"""Preserve public repository snapshot provenance."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ab30c5e97104"
down_revision = "g2c4e6a81b3d"
branch_labels = None
depends_on = None


def _origins(expression: str) -> None:
    name = op.f("ck_repository_sources_origin_kind_valid")
    op.drop_constraint(name, "repository_sources", type_="check")
    op.create_check_constraint(name, "repository_sources", expression)


def upgrade() -> None:
    op.add_column("repository_sources", sa.Column("retrieval_metadata", postgresql.JSONB()))
    _origins("origin_kind IN ('zip_upload', 'github')")


def downgrade() -> None:
    # Keep the check and subsequent DDL atomic with respect to concurrent writes.
    op.execute("LOCK TABLE repository_sources IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM repository_sources WHERE retrieval_metadata IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: repository_sources contains retrieval metadata.'
                    USING ERRCODE = '55000';
            END IF;
        END;
        $$;
    """)
    _origins("origin_kind IN ('zip_upload')")
    op.drop_column("repository_sources", "retrieval_metadata")
