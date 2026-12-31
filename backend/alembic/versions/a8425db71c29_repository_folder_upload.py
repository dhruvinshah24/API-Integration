"""Allow directly uploaded repository folders to retain their origin."""

from alembic import op

revision = "a8425db71c29"
down_revision = "ec47aef73b97"
branch_labels = None
depends_on = None


def _origins(expression: str) -> None:
    name = op.f("ck_repository_sources_origin_kind_valid")
    op.drop_constraint(name, "repository_sources", type_="check")
    op.create_check_constraint(name, "repository_sources", expression)


def upgrade() -> None:
    _origins("origin_kind IN ('zip_upload', 'github', 'folder_upload')")


def downgrade() -> None:
    op.execute("LOCK TABLE repository_sources IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM repository_sources WHERE origin_kind = 'folder_upload') THEN
                RAISE EXCEPTION 'Cannot downgrade while folder repository snapshots exist.'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    _origins("origin_kind IN ('zip_upload', 'github')")
