"""Unit tests for worker config, handler registry, dummy_noop handler, and DB rollbacks."""

from __future__ import annotations

import threading
import uuid
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.worker.handlers.dummy import DummyNoopHandler
from app.worker.lease_service import WorkerLeaseService
from app.worker.registry import (
    JobExecutionContext,
    JobHandlerRegistry,
    LeaseLostError,
    PermanentJobError,
    TransientJobError,
    WorkerShutdownError,
)
from app.worker.runner import build_default_registry
from app.worker.runner import main as worker_main


def test_worker_config_rejects_heartbeat_gte_lease() -> None:
    """Settings must reject heartbeat interval >= lease duration."""
    with pytest.raises(ValidationError, match="WORKER_HEARTBEAT_INTERVAL_SECONDS"):
        Settings(
            _env_file=None,
            worker_lease_duration_seconds=10,
            worker_heartbeat_interval_seconds=10.0,
        )


def test_default_registry_contains_only_dummy_noop() -> None:
    """Milestone 1.6 default registry registers only dummy_noop and rejects unknowns."""
    registry: JobHandlerRegistry = build_default_registry()
    assert registry.registered_types() == ["dummy_noop"]
    assert isinstance(registry.get("dummy_noop"), DummyNoopHandler)

    with pytest.raises(PermanentJobError, match="No handler registered"):
        registry.get("unknown_job_type")


def test_dummy_handler_progress_and_failure_modes() -> None:
    """DummyNoopHandler updates progress deterministically and handles failure simulations."""
    handler = DummyNoopHandler()
    recorded_progress: list[tuple[int, str]] = []
    stop_event = threading.Event()
    lease_lost_event = threading.Event()

    def _record_progress(pct: int, step: str) -> bool:
        recorded_progress.append((pct, step))
        return True

    def _make_ctx(*, attempt: int = 1) -> JobExecutionContext:
        return JobExecutionContext(
            job_id=uuid.uuid4(),
            case_id=uuid.uuid4(),
            worker_id="unit-worker",
            attempt=attempt,
            max_attempts=3,
            progress_callback=_record_progress,
            stop_event=stop_event,
            lease_lost_event=lease_lost_event,
        )

    result = handler.execute({"steps": 3, "note": "hello"}, _make_ctx())
    assert result["ok"] is True
    assert result["steps_completed"] == 3
    assert result["note"] == "hello"
    assert recorded_progress == [
        (30, "dummy_step_1_of_3"),
        (60, "dummy_step_2_of_3"),
        (90, "dummy_step_3_of_3"),
    ]

    with pytest.raises(PermanentJobError, match="Invalid dummy_noop payload"):
        handler.execute({"steps": -1}, _make_ctx())

    with pytest.raises(PermanentJobError, match="Simulated permanent"):
        handler.execute({"simulate_failure": "permanent"}, _make_ctx())

    with pytest.raises(TransientJobError, match="attempt 1"):
        handler.execute(
            {"simulate_failure": "transient", "fail_until_attempt": 1},
            _make_ctx(attempt=1),
        )

    # Attempt 2 succeeds when fail_until_attempt=1
    retry_ok = handler.execute(
        {"simulate_failure": "transient", "fail_until_attempt": 1},
        _make_ctx(attempt=2),
    )
    assert retry_ok["ok"] is True


def test_execution_context_abort_signals() -> None:
    """Context raises LeaseLostError or WorkerShutdownError when signalled."""
    stop_event = threading.Event()
    lease_lost_event = threading.Event()
    ctx = JobExecutionContext(
        job_id=uuid.uuid4(),
        case_id=uuid.uuid4(),
        worker_id="unit-worker",
        attempt=1,
        max_attempts=3,
        progress_callback=lambda _pct, _step: True,
        stop_event=stop_event,
        lease_lost_event=lease_lost_event,
    )

    stop_event.set()
    with pytest.raises(WorkerShutdownError):
        ctx.check_abort()

    lease_lost_event.set()
    with pytest.raises(LeaseLostError):
        ctx.check_abort()


def test_worker_lease_service_rolls_back_on_db_error() -> None:
    """WorkerLeaseService rolls back transactions on SQLAlchemy errors."""
    mock_db = MagicMock()
    mock_db.execute.side_effect = SQLAlchemyError("db connection dropped")
    svc = WorkerLeaseService(mock_db)

    with pytest.raises(SQLAlchemyError):
        svc.claim_next_jobs(worker_id="w1", lease_duration_seconds=30, batch_size=1)
    mock_db.rollback.assert_called_once()


def test_worker_cli_main_disposes_engine() -> None:
    """Worker CLI main() configures engine, runs worker, and disposes engine cleanly."""
    mock_engine = MagicMock()
    mock_worker = MagicMock()
    settings = Settings(_env_file=None, app_env="test")

    with (
        patch("app.worker.runner.get_settings", return_value=settings),
        patch("app.worker.runner.create_db_engine", return_value=mock_engine),
        patch("app.worker.runner.create_session_factory", return_value=MagicMock()),
        patch("app.worker.runner.ExecutionWorker", return_value=mock_worker),
    ):
        exit_code = worker_main()

    assert exit_code == 0
    mock_worker.run_forever.assert_called_once_with()
    mock_engine.dispose.assert_called_once_with()
