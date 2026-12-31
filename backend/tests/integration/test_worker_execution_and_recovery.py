"""PostgreSQL integration tests for worker claiming, heartbeats, recovery, and shutdown."""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import AuditEvent, IntegrationCase, Job, User, Workspace, WorkspaceMember
from app.db.session import create_db_engine, create_session_factory
from app.schemas.job import JobStatus, JobType
from app.worker.lease_service import WorkerLeaseService
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_worker_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated for worker integration tests."""
    settings = get_settings()
    migration_url = settings.test_migration_database_url
    assert "iap_test_db" in migration_url
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    command.upgrade(cfg, "head")
    try:
        yield settings.test_database_url
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture()
def worker_engines(
    migrated_worker_db_url: str,
) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine (`iap_app`) and migrator cleanup engine."""
    app_engine = create_db_engine(migrated_worker_db_url, pool_size=12, max_overflow=10)
    migrator_engine = create_db_engine(get_settings().test_migration_database_url)
    try:
        yield app_engine, migrator_engine
    finally:
        app_engine.dispose()
        migrator_engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                    "integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )


@pytest.fixture()
def worker_world(worker_engines: tuple[Engine, Engine]) -> dict[str, uuid.UUID]:
    """Seed user, workspace, and IntegrationCase in iap_test_db."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)
    with factory() as session:
        user = User(
            email="worker-tester@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Worker Tester",
        )
        session.add(user)
        session.flush()
        ws = Workspace(name="Worker WS", slug="worker-ws", owner_id=user.id)
        session.add(ws)
        session.flush()
        session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="developer"))
        case = IntegrationCase(
            workspace_id=ws.id,
            created_by=user.id,
            title="Worker Test Case",
            goal="Verify background worker execution",
        )
        session.add(case)
        session.commit()
        return {"user_id": user.id, "ws_id": ws.id, "case_id": case.id}


def _enqueue_job(
    factory: sessionmaker[Session],
    *,
    case_id: uuid.UUID,
    user_id: uuid.UUID,
    payload: dict[str, object] | None = None,
    max_attempts: int = 3,
    job_type: str = JobType.DUMMY_NOOP.value,
) -> uuid.UUID:
    with factory() as session:
        job = Job(
            case_id=case_id,
            created_by=user_id,
            job_type=job_type,
            status=JobStatus.QUEUED.value,
            payload_json=payload or {"steps": 3},
            max_attempts=max_attempts,
        )
        session.add(job)
        session.commit()
        return job.id


def _worker_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "worker_poll_interval_seconds": 0.05,
        "worker_lease_duration_seconds": 10,
        "worker_heartbeat_interval_seconds": 1.0,
        "worker_max_jobs_per_cycle": 5,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def test_successful_dummy_job_execution_progress_and_audit(
    worker_engines: tuple[Engine, Engine],
    worker_world: dict[str, uuid.UUID],
) -> None:
    """Worker claims queued dummy_noop job, updates progress, succeeds, and records audits."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)
    job_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        payload={"steps": 3, "note": "smoke"},
    )

    worker = ExecutionWorker(
        settings=_worker_settings(worker_id="worker-alpha"),
        session_factory=factory,
    )
    worker.run_forever(max_cycles=1)

    with factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        assert job.status == JobStatus.SUCCEEDED.value
        assert job.progress_pct == 100
        assert job.current_step == "completed"
        assert job.attempts == 1
        assert job.lease_owner is None
        assert job.lease_expires_at is None
        assert job.result_json is not None
        assert job.result_json["ok"] is True
        assert job.result_json["steps_completed"] == 3
        assert job.result_json["worker_id"] == "worker-alpha"

        events = list(
            session.execute(select(AuditEvent).order_by(AuditEvent.created_at.asc())).scalars()
        )
        event_types = [e.event_type for e in events]
        assert "worker.started" in event_types
        assert "job.claimed" in event_types
        assert "job.heartbeat" in event_types
        assert "job.succeeded" in event_types
        assert "worker.stopped" in event_types


def test_concurrent_workers_skip_locked_prevent_duplicate_claims(
    worker_engines: tuple[Engine, Engine],
    worker_world: dict[str, uuid.UUID],
) -> None:
    """Multiple concurrent workers never claim the same job and process distinct jobs."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)

    # First verify 6 workers racing on 1 job: exactly 1 claim wins
    single_job_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
    )

    def _claim_single(idx: int) -> int:
        with factory() as session:
            claimed = WorkerLeaseService(session).claim_next_jobs(
                worker_id=f"racer-{idx}",
                lease_duration_seconds=30,
                batch_size=1,
            )
            return len(claimed)

    with ThreadPoolExecutor(max_workers=6) as pool:
        claim_counts = list(pool.map(_claim_single, range(6)))

    assert sum(claim_counts) == 1
    assert claim_counts.count(1) == 1

    # Complete single job cleanly, then enqueue 6 jobs across 3 concurrent workers
    with factory() as session:
        job = session.get(Job, single_job_id)
        assert job is not None
        assert job.lease_owner is not None
        WorkerLeaseService(session).complete_job_success(
            job_id=single_job_id,
            worker_id=job.lease_owner,
            result_json={"ok": True},
        )

    batch_ids = [
        _enqueue_job(
            factory,
            case_id=worker_world["case_id"],
            user_id=worker_world["user_id"],
            payload={"steps": 2, "step_delay_seconds": 0.02, "note": f"job-{i}"},
        )
        for i in range(6)
    ]

    def _run_worker(idx: int) -> int:
        w = ExecutionWorker(
            settings=_worker_settings(
                worker_id=f"concurrent-worker-{idx}",
                worker_max_jobs_per_cycle=2,
            ),
            session_factory=factory,
        )
        stats = w.run_once()
        return stats["succeeded"]

    with ThreadPoolExecutor(max_workers=3) as pool:
        succeeded_counts = list(pool.map(_run_worker, range(3)))

    assert sum(succeeded_counts) == 6
    with factory() as session:
        for jid in batch_ids:
            job = session.get(Job, jid)
            assert job is not None
            assert job.status == JobStatus.SUCCEEDED.value
            assert job.attempts == 1


def test_heartbeat_renewal_and_stale_worker_ownership_rejection(
    worker_engines: tuple[Engine, Engine],
    worker_world: dict[str, uuid.UUID],
) -> None:
    """Active worker renews lease; stale worker with expired/replaced lease is rejected."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)
    job_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
    )

    with factory() as session:
        claimed = WorkerLeaseService(session).claim_next_jobs(
            worker_id="worker-old",
            lease_duration_seconds=10,
            batch_size=1,
        )
        assert len(claimed) == 1

    # Active worker renews heartbeat cleanly
    with factory() as session:
        job_before = session.get(Job, job_id)
        assert job_before is not None
        old_expiry = job_before.lease_expires_at
        assert old_expiry is not None

    time.sleep(0.05)
    with factory() as session:
        renewed = WorkerLeaseService(session).renew_heartbeat(
            job_id=job_id,
            worker_id="worker-old",
            lease_duration_seconds=20,
            progress_pct=40,
            current_step="renewed_step",
            emit_audit=True,
        )
        assert renewed is True

    with factory() as session:
        job_after = session.get(Job, job_id)
        assert job_after is not None
        assert job_after.lease_expires_at is not None
        assert job_after.lease_expires_at > old_expiry
        assert job_after.progress_pct == 40

        # Simulate worker-old crashing and lease expiring
        job_after.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        session.commit()

    # Stale worker-old cannot renew or complete even before recovery runs
    with factory() as session:
        assert (
            WorkerLeaseService(session).renew_heartbeat(
                job_id=job_id,
                worker_id="worker-old",
                lease_duration_seconds=20,
            )
            is False
        )
        assert (
            WorkerLeaseService(session).complete_job_success(
                job_id=job_id,
                worker_id="worker-old",
                result_json={"stale": True},
            )
            is False
        )

    # Recovery service requeues abandoned job, and worker-new claims & completes it
    with factory() as session:
        recovered = WorkerLeaseService(session).recover_expired_leases(
            recovery_worker_id="worker-new",
        )
        assert recovered == [(job_id, "requeued")]

    new_worker = ExecutionWorker(
        settings=_worker_settings(worker_id="worker-new"),
        session_factory=factory,
    )
    stats = new_worker.run_once()
    assert stats["succeeded"] == 1

    # Stale worker-old still cannot overwrite succeeded job
    with factory() as session:
        assert (
            WorkerLeaseService(session).complete_job_success(
                job_id=job_id,
                worker_id="worker-old",
                result_json={"hijack": True},
            )
            is False
        )
        assert (
            WorkerLeaseService(session).handle_job_failure(
                job_id=job_id,
                worker_id="worker-old",
                error_code="stale",
                error_message="stale",
                retryable=True,
            )
            is None
        )
        final_job = session.get(Job, job_id)
        assert final_job is not None
        assert final_job.status == JobStatus.SUCCEEDED.value
        assert final_job.attempts == 2
        assert final_job.result_json is not None
        assert final_job.result_json["worker_id"] == "worker-new"


def test_bounded_retries_exhaustion_and_permanent_failure(
    worker_engines: tuple[Engine, Engine],
    worker_world: dict[str, uuid.UUID],
) -> None:
    """Verify transient retry recovery, exhaustion at max_attempts, and permanent failures."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)

    # 1. Transient failure on attempt 1, succeeds on attempt 2
    recoverable_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        payload={"steps": 2, "simulate_failure": "transient", "fail_until_attempt": 1},
        max_attempts=3,
    )
    # 2. Always transient failure with max_attempts=2 -> exhausted & failed
    exhausted_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        payload={"steps": 2, "simulate_failure": "transient"},
        max_attempts=2,
    )
    # 3. Invalid payload -> permanent failure on attempt 1 (never retried)
    invalid_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        payload={"steps": -99},
        max_attempts=3,
    )

    worker = ExecutionWorker(
        settings=_worker_settings(worker_id="retry-worker"),
        session_factory=factory,
    )
    worker.run_once()
    worker.run_once()
    worker.run_once()

    with factory() as session:
        rec = session.get(Job, recoverable_id)
        exh = session.get(Job, exhausted_id)
        inv = session.get(Job, invalid_id)

        assert rec is not None and rec.status == JobStatus.SUCCEEDED.value and rec.attempts == 2
        assert exh is not None and exh.status == JobStatus.FAILED.value and exh.attempts == 2
        assert inv is not None and inv.status == JobStatus.FAILED.value and inv.attempts == 1


def test_crash_recovery_exhaustion_and_graceful_shutdown(
    worker_engines: tuple[Engine, Engine],
    worker_world: dict[str, uuid.UUID],
) -> None:
    """Abandoned job at max_attempts moves to failed; graceful shutdown releases unfinished job."""
    app_engine, _ = worker_engines
    factory = create_session_factory(app_engine)

    # Exhausted crashed job (attempts == max_attempts == 1, expired lease)
    crashed_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        max_attempts=1,
    )
    with factory() as session:
        WorkerLeaseService(session).claim_next_jobs(
            worker_id="crashed-worker",
            lease_duration_seconds=10,
            batch_size=1,
        )
        crashed_job = session.get(Job, crashed_id)
        assert crashed_job is not None
        crashed_job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=2)
        session.commit()

    with factory() as session:
        recovered = WorkerLeaseService(session).recover_expired_leases(
            recovery_worker_id="sweeper-worker",
        )
        assert recovered == [(crashed_id, "failed")]
        crashed_job = session.get(Job, crashed_id)
        assert crashed_job is not None
        assert crashed_job.status == JobStatus.FAILED.value
        assert crashed_job.error_json is not None
        assert crashed_job.error_json["code"] == "lease_expired_exhausted"

    # Graceful shutdown during a multi-step slow job relinquishes job cleanly as queued
    slow_id = _enqueue_job(
        factory,
        case_id=worker_world["case_id"],
        user_id=worker_world["user_id"],
        payload={"steps": 10, "step_delay_seconds": 0.2},
        max_attempts=3,
    )
    worker = ExecutionWorker(
        settings=_worker_settings(
            worker_id="shutdown-worker",
            worker_poll_interval_seconds=0.05,
        ),
        session_factory=factory,
    )
    t = threading.Thread(target=worker.run_forever, daemon=True)
    t.start()

    # Wait until the job is actively running, then request graceful shutdown
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with factory() as session:
            j = session.get(Job, slow_id)
            if j is not None and j.status == JobStatus.RUNNING.value:
                break
        time.sleep(0.05)

    worker.request_shutdown()
    t.join(timeout=5.0)
    assert not t.is_alive()

    with factory() as session:
        slow_job = session.get(Job, slow_id)
        assert slow_job is not None
        # Must NOT falsely be marked succeeded; released back to queued for restart recovery
        assert slow_job.status == JobStatus.QUEUED.value
        assert slow_job.attempts == 1
        assert slow_job.lease_owner is None
