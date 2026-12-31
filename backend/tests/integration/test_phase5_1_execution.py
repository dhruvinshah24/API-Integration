"""Phase 5.1 authorization against approved inputs and the real PostgreSQL constraints."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.db.models import AuditEvent, ExecutionRun, IntegrationPlan, RepositorySource
from app.services import execution_workspace
from app.worker.runner import ExecutionWorker
from tests.integration.test_phase4_4_plan_approval_integration import (
    _bootstrap_plan,
)
from tests.integration.test_phase4_4_plan_approval_integration import (
    p44_world as p44_world,
)

pytestmark = pytest.mark.integration


def _prepare(world: dict[str, Any]) -> str:
    worker = ExecutionWorker(
        settings=world["settings"],
        session_factory=world["session_factory"],
        worker_id="execution-fixture",
    )
    case_id = _bootstrap_plan(
        world["client"], worker, world["dev_headers"], "Execution preflight", "execution"
    )
    return f"/api/v1/integrations/{case_id}"


def _approve(world: dict[str, Any], prefix: str) -> None:
    client = world["client"]
    assert client.post(f"{prefix}/plans/1/submit", headers=world["dev_headers"]).status_code == 200
    response = client.post(
        f"{prefix}/plans/1/decisions",
        headers=world["admin_headers"],
        json={"decision": "approved"},
    )
    assert response.status_code == 201, response.text


def test_preflight_denials_and_concurrent_authorization(p44_world: dict[str, Any]) -> None:
    world = p44_world
    client = world["client"]
    dev = world["dev_headers"]
    prefix = _prepare(world)
    url = f"{prefix}/executions"
    request = {"plan_version": 1}

    def rejection(code: str, version: int = 1) -> None:
        response = client.post(f"{url}/preflight", headers=dev, json={"plan_version": version})
        assert response.status_code == 200, response.text
        assert response.json()["ready"] is False
        assert response.json()["error_code"] == code

    rejection("execution_plan_unapproved")
    assert (
        client.post(f"{url}/preflight", headers=world["viewer_headers"], json=request).status_code
        == 403
    )
    assert (
        client.post(f"{url}/preflight", headers=world["outsider_headers"], json=request).status_code
        == 404
    )
    _approve(world, prefix)
    rejection("execution_plan_version", 2)
    assert (
        client.post(
            f"{url}/preflight",
            headers=dev,
            json={"plan_version": 1, "approval_digest": "client-supplied"},
        ).status_code
        == 422
    )
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        original = plan.plan_json
        plan.plan_json = {**original, "executive_summary": "Changed since approval."}
        db.commit()
        rejection("execution_approval_digest")
        plan.plan_json = original
        db.commit()
        plan.status = "stale"
        db.commit()
        rejection("execution_plan_stale")
        plan.status = "approved"
        db.commit()
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        original_zip = archive.read_bytes()
        archive.unlink()
        rejection("execution_repository_missing")
        archive.write_bytes(original_zip + b"changed")
        rejection("execution_repository_changed")
        archive.write_bytes(original_zip)
        assert db.scalars(select(ExecutionRun)).all() == []

    execution_dir = archive.parent.parent / "executions"
    execution_dir.write_bytes(b"keep this existing file")
    rejection("execution_storage_unavailable")
    assert execution_dir.read_bytes() == b"keep this existing file"
    execution_dir.unlink()

    assert client.post(f"{url}/preflight", headers=dev, json=request).json()["ready"]
    assert (
        client.post(
            url, headers={**world["viewer_headers"], "Idempotency-Key": "viewer"}, json=request
        ).status_code
        == 403
    )
    barrier = Barrier(2, timeout=15)

    def authorize(key: str) -> Any:
        barrier.wait()
        return client.post(url, headers={**dev, "Idempotency-Key": key}, json=request)

    key = "first"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(authorize, key) for _ in range(2)]
        first, duplicate = [future.result(timeout=30) for future in futures]
    assert first.status_code == duplicate.status_code == 201, (first.text, duplicate.text)
    result = first.json()
    assert result == duplicate.json()
    assert {first.headers["Idempotency-Replayed"], duplicate.headers["Idempotency-Replayed"]} == {
        "true",
        "false",
    }
    competing = client.post(url, headers={**dev, "Idempotency-Key": "other"}, json=request)
    assert competing.status_code == 409
    assert competing.json()["error_code"] == "execution_active"
    replay = client.post(url, headers={**dev, "Idempotency-Key": key}, json=request)
    assert replay.status_code == 201 and replay.json() == result
    mismatch = client.post(url, headers={**dev, "Idempotency-Key": key}, json={"plan_version": 2})
    assert mismatch.json()["error_code"] == "execution_idempotency_conflict"
    rejection("execution_active")
    assert result["status"] == "initialized"
    view_url = f"{url}/{result['id']}"
    assert client.get(view_url, headers=world["viewer_headers"]).json() == result
    assert client.get(view_url, headers=world["outsider_headers"]).status_code == 404
    root = archive.parent.parent / "executions" / result["id"]
    assert (root / "source" / "routes" / "api.php").is_file()
    assert not (root / "source" / ".git").exists()
    assert archive.read_bytes() == original_zip
    with world["session_factory"]() as db:
        assert len(db.scalars(select(ExecutionRun)).all()) == 1
        events = set(db.scalars(select(AuditEvent.event_type)))
        assert {
            "execution.authorized",
            "execution.initialized",
            "execution.preflight_failed",
        } <= events


def test_initialization_failure_is_cleaned_up_and_can_be_reauthorized(
    p44_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = p44_world
    prefix = _prepare(world)
    _approve(world, prefix)
    url = f"{prefix}/executions"
    original = execution_workspace.inspect_execution_archive

    def fail_after_extraction(*args: Any, **kwargs: Any) -> None:
        original(*args, **kwargs)
        raise OSError("private OS error detail")

    with monkeypatch.context() as patches:
        patches.setattr(execution_workspace, "inspect_execution_archive", fail_after_extraction)
        response = world["client"].post(
            url,
            headers={**world["dev_headers"], "Idempotency-Key": "failed"},
            json={"plan_version": 1},
        )
    assert response.status_code == 201, response.text
    failed = response.json()
    assert failed["status"] == "failed"
    assert failed["failure_code"] == "execution_workspace_initialization_failed"
    assert "private" not in response.text
    execution_dir = (
        world["settings"].storage_root / "workspaces" / failed["workspace_id"] / "executions"
    )
    assert list(execution_dir.iterdir()) == []
    response = world["client"].post(
        url,
        headers={**world["dev_headers"], "Idempotency-Key": "retry"},
        json={"plan_version": 1},
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "initialized"


def test_lost_commit_acknowledgement_preserves_workspace_and_replays(
    p44_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = p44_world
    prefix = _prepare(world)
    _approve(world, prefix)
    url = f"{prefix}/executions"
    headers = {**world["dev_headers"], "Idempotency-Key": "lost-commit-ack"}
    session_class = world["session_factory"].class_
    original_commit = session_class.commit
    commit_attempts = 0

    def commit_without_ack(db: Session) -> None:
        nonlocal commit_attempts
        commit_attempts += 1
        original_commit(db)  # PostgreSQL commits before the simulated connection loss.
        raise OperationalError(
            None,
            None,
            OSError("simulated lost commit acknowledgement"),
            connection_invalidated=True,
        )

    with monkeypatch.context() as patches:
        patches.setattr(session_class, "commit", commit_without_ack)
        response = TestClient(world["app"], raise_server_exceptions=False).post(
            url, headers=headers, json={"plan_version": 1}
        )
    assert commit_attempts == 1
    with world["session_factory"]() as db:
        run = db.scalars(select(ExecutionRun)).one()
        assert run.status == "initialized"
        run_id = str(run.id)
        root = world["settings"].storage_root / "workspaces" / str(run.workspace_id) / "executions"
    assert (root / run_id / "source" / "routes" / "api.php").is_file()
    assert response.status_code == 503, response.text
    assert response.json()["error_code"] == "execution_commit_unconfirmed"

    replay = world["client"].post(url, headers=headers, json={"plan_version": 1})
    assert replay.status_code == 201, replay.text
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["id"] == run_id
    assert replay.json()["status"] == "initialized"
    assert list(root.iterdir()) == [root / run_id]
    with world["session_factory"]() as db:
        assert db.scalar(select(func.count()).select_from(ExecutionRun)) == 1
        for event in ("execution.authorized", "execution.initialized"):
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(AuditEvent)
                    .where(AuditEvent.event_type == event)
                )
                == 1
            )
