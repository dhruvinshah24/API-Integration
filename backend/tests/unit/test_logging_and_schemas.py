"""Unit tests for structured logging, secret redaction, schemas, and DB transactions."""

from __future__ import annotations

import json
import logging
import uuid
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.logging import (
    JsonLogFormatter,
    SecretRedactionFilter,
    correlation_id_var,
    redact_dict,
)
from app.schemas.integration_case import IntegrationCaseCreate, IntegrationCaseUpdate
from app.services.cases.service import IntegrationCaseService


def test_redact_dict_masks_sensitive_keys() -> None:
    """Sensitive keys are masked recursively in structured log payloads."""
    raw = {
        "user": "dev",
        "password": "my-secret-password",
        "nested": {"api_key": "sk-123", "Authorization": "Bearer abc", "safe": "ok"},
    }
    redacted = redact_dict(raw)
    assert redacted["user"] == "dev"
    assert redacted["password"] == "[REDACTED]"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert redacted["nested"]["Authorization"] == "[REDACTED]"
    assert redacted["nested"]["safe"] == "ok"


def test_json_log_formatter_includes_correlation_id() -> None:
    """JsonLogFormatter emits valid JSON with correlation ID and redacted extras."""
    formatter = JsonLogFormatter()
    token = correlation_id_var.set("corr-xyz")
    try:
        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Test event",
            args=(),
            exc_info=None,
        )
        record.extra_fields = {"token": "secret", "case_id": "123"}
        rendered = json.loads(formatter.format(record))
    finally:
        correlation_id_var.reset(token)

    assert rendered["correlation_id"] == "corr-xyz"
    assert rendered["token"] == "[REDACTED]"
    assert rendered["case_id"] == "123"


def test_case_create_rejects_unsafe_repo_paths() -> None:
    """repo_source_path must remain inside samples/ with no traversal."""
    valid = IntegrationCaseCreate(
        title="Sample OCR",
        goal="Integrate sample OCR API",
        repo_source_path="samples/target-fastapi-app",
    )
    assert valid.repo_source_path == "samples/target-fastapi-app"

    for bad_path in ("../etc/passwd", "/abs/path", "C:/windows", "backend/app"):
        with pytest.raises(ValidationError):
            IntegrationCaseCreate(
                title="Bad Path",
                goal="Should fail path validation",
                repo_source_path=bad_path,
            )


def test_case_update_forbids_restricted_fields() -> None:
    """IntegrationCaseUpdate rejects system-controlled fields."""
    for restricted in (
        {"status": "approved"},
        {"current_stage": 8},
        {"workspace_id": str(uuid.uuid4())},
        {"created_by": str(uuid.uuid4())},
        {"active_plan_version": 2},
    ):
        with pytest.raises(ValidationError):
            IntegrationCaseUpdate(**restricted)


def test_case_service_rolls_back_on_commit_error() -> None:
    """IntegrationCaseService rolls back the transaction when commit fails."""
    mock_db = MagicMock()
    mock_db.commit.side_effect = SQLAlchemyError("simulated commit failure")
    service = IntegrationCaseService(mock_db)

    payload = IntegrationCaseCreate(title="Rollback Case", goal="Verify rollback on error")
    with pytest.raises(SQLAlchemyError):
        service.create_case(
            workspace_id=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            payload=payload,
        )

    mock_db.rollback.assert_called_once()


def test_secret_redaction_filter_scrubs_inline_and_nested_secrets() -> None:
    """SecretRedactionFilter scrubs Bearer tokens, URL passwords, inline secrets, and lists."""
    log_filter = SecretRedactionFilter()
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="security.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Auth header=%s db=%s api_key=inline_secret_val",
        args=(
            "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
            "postgresql+psycopg://iap_app:super_db_pass@127.0.0.1:5432/iap_db",
        ),
        exc_info=None,
    )
    record.extra_fields = {
        "headers": [{"authorization": "Bearer topsecret", "safe": "yes"}],
        "dsn": "postgresql+psycopg://user:pw@localhost/db",
    }

    assert log_filter.filter(record) is True
    rendered = json.loads(formatter.format(record))

    assert "eyJhbGciOiJIUzI1NiJ9" not in rendered["message"]
    assert "super_db_pass" not in rendered["message"]
    assert "inline_secret_val" not in rendered["message"]
    assert "Bearer [REDACTED]" in rendered["message"]
    assert "iap_app:[REDACTED]@" in rendered["message"]
    assert rendered["dsn"] == "[REDACTED]"
    assert rendered["headers"][0]["authorization"] == "[REDACTED]"
    assert rendered["headers"][0]["safe"] == "yes"


def test_json_log_formatter_scrubs_exception_messages_and_tracebacks() -> None:
    """Exception messages, tracebacks, and stack_info are scrubbed of secret values."""
    log_filter = SecretRedactionFilter()
    formatter = JsonLogFormatter()
    try:
        raise RuntimeError(
            "Connection failed for postgresql+psycopg://svc:secret_pw@127.0.0.1/iap_db "
            "with Bearer header_secret_jwt and api_key=leak_me_not"
        )
    except RuntimeError as exc:
        record = logging.LogRecord(
            name="exception.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Operation failed",
            args=(),
            exc_info=(type(exc), exc, exc.__traceback__),
            sinfo="Stack frame with password=stack_secret_value",
        )

    assert log_filter.filter(record) is True
    rendered = json.loads(formatter.format(record))

    for field_name in ("exc_message", "exc_traceback", "stack_info"):
        content = rendered[field_name]
        assert "secret_pw" not in content
        assert "header_secret_jwt" not in content
        assert "leak_me_not" not in content
        assert "stack_secret_value" not in content
