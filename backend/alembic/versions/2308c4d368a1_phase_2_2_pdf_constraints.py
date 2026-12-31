"""phase 2.2 pdf constraints

Revision ID: 2308c4d368a1
Revises: 3de59b06de12
Create Date: 2026-12-07 11:52:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "2308c4d368a1"
down_revision: str | Sequence[str] | None = "3de59b06de12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow PDF source_type and needs_ocr_or_manual_review parse_status."""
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

    op.drop_constraint(
        op.f("ck_documentation_sources_parse_status_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_parse_status_valid"),
        "documentation_sources",
        "parse_status IN ('uploaded', 'parsing', 'parsed', 'needs_ocr_or_manual_review', 'failed')",
    )


def downgrade() -> None:
    """Revert constraints back to Milestone 2.1 OpenAPI-only values."""
    op.drop_constraint(
        op.f("ck_documentation_sources_parse_status_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_parse_status_valid"),
        "documentation_sources",
        "parse_status IN ('uploaded', 'parsing', 'parsed', 'failed')",
    )

    op.drop_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_documentation_sources_source_type_valid"),
        "documentation_sources",
        "source_type IN ('openapi_json', 'openapi_yaml')",
    )
