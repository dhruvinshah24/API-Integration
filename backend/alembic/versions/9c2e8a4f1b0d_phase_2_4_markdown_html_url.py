"""phase 2.4 markdown html and url origin

Revision ID: 9c2e8a4f1b0d
Revises: 7b9c4e12a0f1
Create Date: 2026-12-07 12:34:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9c2e8a4f1b0d"
down_revision: str | Sequence[str] | None = "7b9c4e12a0f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow markdown/html source types, url_fetch origin_kind, and origin_url column."""
    op.add_column(
        "documentation_sources",
        sa.Column("origin_url", sa.String(length=2048), nullable=True),
    )

    op.drop_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        "source_type IN ('openapi_json', 'openapi_yaml', 'pdf', "
        "'postman_collection', 'markdown', 'html')",
    )

    op.drop_constraint(
        op.f("ck_documentation_sources_origin_kind_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_origin_kind_valid"),
        "documentation_sources",
        "origin_kind IN ('upload', 'url_fetch')",
    )


def downgrade() -> None:
    """Revert constraints and origin_url column back to Milestone 2.3."""
    op.drop_constraint(
        op.f("ck_documentation_sources_origin_kind_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_origin_kind_valid"),
        "documentation_sources",
        "origin_kind IN ('upload')",
    )

    op.drop_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        "source_type IN ('openapi_json', 'openapi_yaml', 'pdf', 'postman_collection')",
    )

    op.drop_column("documentation_sources", "origin_url")
