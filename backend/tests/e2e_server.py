"""Isolated E2E backend + worker runner for Playwright tests against iap_test_db."""

from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path

import uvicorn
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import select, text

from alembic import command

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.models import IntegrationPlan, User, Workspace, WorkspaceMember  # noqa: E402
from app.db.session import create_db_engine, create_session_factory  # noqa: E402
from app.main import create_app  # noqa: E402
from app.worker.runner import ExecutionWorker  # noqa: E402


def _truncate_test_db(migration_url: str) -> None:
    engine = create_db_engine(migration_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                    "integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )
    finally:
        engine.dispose()


def _seed_test_data(test_db_url: str) -> None:
    engine = create_db_engine(test_db_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as session:
            dev_user = User(
                email="dev@example.com",
                full_name="Dev Engineer",
                hashed_password=hash_password("Password123!"),
                is_active=True,
            )
            viewer_user = User(
                email="viewer@example.com",
                full_name="Read Only Viewer",
                hashed_password=hash_password("Password123!"),
                is_active=True,
            )
            session.add_all([dev_user, viewer_user])
            session.flush()

            ws_alpha = Workspace(
                name="Workspace Alpha",
                slug="workspace-alpha",
                owner_id=dev_user.id,
            )
            ws_beta = Workspace(name="Workspace Beta", slug="workspace-beta", owner_id=dev_user.id)
            session.add_all([ws_alpha, ws_beta])
            session.flush()

            session.add_all(
                [
                    WorkspaceMember(
                        workspace_id=ws_alpha.id,
                        user_id=dev_user.id,
                        role="developer",
                    ),
                    WorkspaceMember(
                        workspace_id=ws_beta.id,
                        user_id=dev_user.id,
                        role="viewer",
                    ),
                    WorkspaceMember(
                        workspace_id=ws_alpha.id,
                        user_id=viewer_user.id,
                        role="viewer",
                    ),
                ]
            )
            session.commit()
    finally:
        engine.dispose()


def _seed_execution_fixture(app: FastAPI, worker: ExecutionWorker) -> None:
    from fastapi.testclient import TestClient

    from tests.integration.test_phase4_4_plan_approval_integration import _bootstrap_plan

    client = TestClient(app)
    login = client.post(
        "/api/v1/auth/login", json={"email": "dev@example.com", "password": "Password123!"}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    headers["X-Workspace-Id"] = next(
        item["workspace_id"] for item in me.json()["workspaces"] if item["role"] == "developer"
    )
    case_id = _bootstrap_plan(client, worker, headers, "Execution browser fixture", "execution-e2e")
    with worker.session_factory() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        steps = [
            {**step, "affected_files": ["routes/api.php"], "depends_on": []}
            for step in plan.plan_json["api_integration_steps"][:2]
        ]
        assert len(steps) == 2
        plan.plan_json = {**plan.plan_json, "api_integration_steps": steps}
        db.commit()
    url = f"/api/v1/integrations/{case_id}/plans/1"
    submitted = client.post(f"{url}/submit", headers=headers)
    assert submitted.status_code == 200, submitted.text
    approved = client.post(f"{url}/decisions", headers=headers, json={"decision": "approved"})
    assert approved.status_code == 201, approved.text


def main() -> None:
    from tests.isolated_database import pin_test_database

    base_settings = get_settings()
    pin_test_database(base_settings)
    migration_url = base_settings.test_migration_database_url
    test_db_url = base_settings.test_database_url
    if "iap_test_db" not in migration_url or "iap_test_db" not in test_db_url:
        raise RuntimeError("E2E server must run exclusively against isolated iap_test_db.")

    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    try:
        command.upgrade(cfg, "head")
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)

    _truncate_test_db(migration_url)
    _seed_test_data(test_db_url)

    e2e_jwt_secret = "e2e-test-jwt-secret-key-at-least-32-chars"
    os.environ["DATABASE_URL"] = test_db_url
    os.environ["JWT_SECRET_KEY"] = e2e_jwt_secret
    get_settings.cache_clear()

    e2e_settings = Settings(
        database_url=test_db_url,
        jwt_secret_key=e2e_jwt_secret,
        worker_poll_interval_seconds=0.25,
    )

    worker_engine = create_db_engine(test_db_url, pool_size=6, max_overflow=4)
    worker_session_factory = create_session_factory(worker_engine)
    worker = ExecutionWorker(
        settings=e2e_settings,
        session_factory=worker_session_factory,
        worker_id="e2e-worker-1",
    )

    app = create_app(e2e_settings)
    if os.environ.get("E2E_EXECUTION_FIXTURE") == "1":
        _seed_execution_fixture(app, worker)
    worker_thread = threading.Thread(target=worker.run_forever, daemon=True)
    worker_thread.start()
    port = int(os.environ.get("E2E_BACKEND_PORT", "8000"))

    def _handle_signal(_signum: int, _frame: object) -> None:
        worker.request_shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        worker.request_shutdown()
        worker_thread.join(timeout=5)
        worker_engine.dispose()
        _truncate_test_db(migration_url)


if __name__ == "__main__":
    main()
