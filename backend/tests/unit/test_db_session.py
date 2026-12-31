"""Unit tests for SQLAlchemy engine/session helpers and Phase 1 model metadata."""

import contextlib
from unittest.mock import MagicMock, patch

from app.core.config import Settings
from app.db.models import Base
from app.db.session import create_db_engine, create_session_factory, get_db


def test_expected_tables_registered() -> None:
    """Application tables through Phase 5.1 are registered on Base.metadata."""
    expected_tables = {
        "users",
        "workspaces",
        "workspace_members",
        "integration_cases",
        "jobs",
        "idempotency_keys",
        "audit_events",
        "documentation_sources",
        "documentation_sections",
        "service_specifications",
        "repository_sources",
        "capability_maps",
        "gap_matrices",
        "ai_plan_runs",
        "integration_plans",
        "plan_steps",
        "plan_approvals",
        "execution_runs",
        "execution_deliveries",
        "execution_decisions",
    }
    assert set(Base.metadata.tables.keys()) == expected_tables


def test_get_db_closes_session_on_exit() -> None:
    """get_db generator always closes the session after yielding."""
    mock_session = MagicMock()
    mock_factory = MagicMock(return_value=mock_session)

    with patch("app.db.session.get_session_factory", return_value=mock_factory):
        gen = get_db()
        yielded = next(gen)
        assert yielded is mock_session
        with contextlib.suppress(StopIteration):
            next(gen)

    mock_session.close.assert_called_once()


def test_create_db_engine_and_session_factory_config() -> None:
    """Engine and sessionmaker build cleanly with pool_pre_ping enabled."""
    settings = Settings(_env_file=None)
    engine = create_db_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )
    try:
        assert engine.pool._pre_ping is True  # noqa: SLF001
        factory = create_session_factory(engine)
        assert factory.kw["expire_on_commit"] is False
        assert factory.kw["autoflush"] is False
    finally:
        engine.dispose()
