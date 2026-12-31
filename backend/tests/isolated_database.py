"""Protect database-backed tests from default credentials and wrong targets."""

import os

from sqlalchemy.engine import make_url

from app.core.config import Settings


def pin_test_database(settings: Settings) -> None:
    """Bridge configured URLs to fixtures that intentionally skip reading dotenv."""
    fields = ("test_database_url", "test_migration_database_url")
    if not set(fields).issubset(settings.model_fields_set):
        raise RuntimeError("Configure both disposable test URLs explicitly before running tests.")
    app, migration = (make_url(getattr(settings, field)) for field in fields)
    if (
        any(
            url.database != "iap_test_db"
            or url.host not in {"127.0.0.1", "localhost", "::1"}
            or url.get_backend_name() != "postgresql"
            or url.query
            for url in (app, migration)
        )
        or (app.host, app.port or 5432) != (migration.host, migration.port or 5432)
        or any(
            make_url(value).database == "iap_test_db"
            for value in (settings.database_url, settings.migration_database_url)
        )
    ):
        raise RuntimeError("Tests require a separate local iap_test_db on one PostgreSQL instance.")
    for field in fields:
        os.environ[field.upper()] = getattr(settings, field)
