"""phase 2.3 postman source type

Revision ID: 7b9c4e12a0f1
Revises: 2308c4d368a1
Create Date: 2026-12-07 12:18:30.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "7b9c4e12a0f1"
down_revision: str | Sequence[str] | None = "2308c4d368a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow postman_collection source_type in documentation_sources."""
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


def downgrade() -> None:
    """Revert documentation_sources source_type constraint back to Milestone 2.2."""
    op.drop_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        "source_type IN ('openapi_json', 'openapi_yaml', 'pdf')",
    )
