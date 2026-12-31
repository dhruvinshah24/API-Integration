"""Regression checks for disposable PostgreSQL routing."""

import pytest

from app.core.config import Settings
from tests.isolated_database import pin_test_database

_TARGET = "postgresql+psycopg://127.0.0.1:55456/iap_test_db"


def test_fixture_ignoring_dotenv_still_uses_selected_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for field in ("TEST_DATABASE_URL", "TEST_MIGRATION_DATABASE_URL"):
        monkeypatch.setenv(field, _TARGET)
        monkeypatch.delenv(field)
    with pytest.raises(RuntimeError, match="explicitly"):
        pin_test_database(Settings(_env_file=None))
    pin_test_database(
        Settings(_env_file=None, test_database_url=_TARGET, test_migration_database_url=_TARGET)
    )
    direct = Settings(_env_file=None)
    assert direct.test_database_url == direct.test_migration_database_url == _TARGET


@pytest.mark.parametrize(
    "target",
    [
        _TARGET.replace("55456", "5432"),
        _TARGET.replace("127.0.0.1", "example.org"),
        _TARGET + "_prod",
        _TARGET + "?host=example.org",
    ],
)
def test_rejects_ambiguous_test_target(target: str) -> None:
    with pytest.raises(RuntimeError, match="separate local"):
        pin_test_database(
            Settings(_env_file=None, test_database_url=_TARGET, test_migration_database_url=target)
        )
