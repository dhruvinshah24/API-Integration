"""Exercise delivery and explicit review on PostgreSQL with real Docker validation."""

import base64
import hashlib
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from alembic import command
from app.db.models import (
    AuditEvent,
    ExecutionRun,
    IntegrationCase,
    IntegrationPlan,
    RepositorySource,
)
from app.services.execution_retention import sweep_execution_workspaces
from app.worker.runner import ExecutionWorker
from tests.integration.test_phase4_4_plan_approval_integration import (
    _alembic_config,
    _bootstrap_plan,
)
from tests.integration.test_phase5_1_execution import _approve, _prepare
from tests.integration.test_phase5_1_execution import p44_world as p44_world

pytestmark = pytest.mark.integration


def test_generated_scope_from_login_through_accepted_delivery(p44_world: dict[str, Any]) -> None:
    world = p44_world
    client = world["client"]

    def sign_in(role: str) -> dict[str, str]:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": f"p44-{role}@test.local", "password": "Phase44Test!123"},
        )
        assert login.status_code == 200, login.text
        return {
            "Authorization": f"Bearer {login.json()['access_token']}",
            "X-Workspace-Id": world[f"{role}_headers"]["X-Workspace-Id"],
        }

    dev, admin = sign_in("dev"), sign_in("admin")
    case_id = _bootstrap_plan(
        client,
        ExecutionWorker(settings=world["settings"], session_factory=world["session_factory"]),
        dev,
        "DemoPay bearer acceptance",
        "system-acceptance",
        implementation_fact_key="POST /v1/orders auth",
    )
    prefix = f"/api/v1/integrations/{case_id}"
    plan_url = f"{prefix}/plans/1"
    exec_url = f"{prefix}/executions"
    plan = client.get(plan_url, headers=dev).json()
    assert plan["status"] == "ready_for_review"
    (step,) = plan["plan_json"]["api_integration_steps"]
    path = "app/Http/Controllers/OrderController.php"
    assert step["affected_files"] == [path]
    assert step["acceptance_criteria"] and not step["depends_on"]
    (reviewed_step,) = plan["plan_json"]["plan_review"]["steps"]
    (scope,) = reviewed_step["scope"]
    assert (scope["file_path"], scope["symbol"]) == (
        path, r"App\Http\Controllers\OrderController::store"
    )
    baseline_gaps = client.get(f"{prefix}/gaps", headers=dev).json()["matrix_json"]
    assert not client.post(
        f"{exec_url}/preflight", headers=dev, json={"plan_version": 1}
    ).json()["ready"]

    assert client.post(f"{plan_url}/submit", headers=dev).status_code == 200
    approval = client.post(f"{plan_url}/decisions", headers=admin, json={"decision": "approved"})
    assert approval.status_code == 201, approval.text
    assert client.get(exec_url, headers=dev).json() == []
    started = client.post(
        exec_url,
        headers={**dev, "Idempotency-Key": "acceptance-execution"},
        json={"plan_version": 1, "expected_approval_digest": approval.json()["approval_digest"]},
    )
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    url = f"{exec_url}/{run_id}"
    root = world["settings"].storage_root / "workspaces" / dev["X-Workspace-Id"]
    source = root / "executions" / run_id / "source" / path
    original = source.read_bytes()
    search = r"\Illuminate\Support\Facades\Http::post("
    order_call = search + "'https://api.demopay.test/v1/orders'"
    assert original.count(order_call.encode()) == 1
    changed_call = order_call.replace(
        "::post(", "::withToken((string) config('services.demopay.token'))->post("
    )
    step_url = f"{url}/steps/{step['step_id']}"
    patch = client.post(
        f"{step_url}/patch",
        headers=dev,
        json={"patches": [{
            "operation": "modify",
            "file_path": path,
            "expected_before_sha256": hashlib.sha256(original).hexdigest(),
            "hunks": [{"search_block": order_call, "replace_block": changed_call}],
        }]},
    )
    assert patch.status_code == 200, patch.text
    receipt = client.post(f"{step_url}/validate", headers=dev)
    assert receipt.status_code == 200 and receipt.json()["status"] == "passed", receipt.text
    delivery = client.post(f"{url}/delivery", headers=dev)
    assert delivery.status_code == 200, delivery.text
    manifest = delivery.json()
    summary = client.get(f"{url}/artifacts/validation-summary.json", headers=dev)
    assert summary.status_code == 200, summary.text
    report = summary.json()["post_execution"]
    assert report["final_commit"] == manifest["head_commit"] == patch.json()["step_commit"]
    assert report["analysis_status"] == "complete", report["unavailable_code"]
    assert report["original_gap_fingerprint"] == baseline_gaps["input_fingerprint"]
    assert report["behavioral_tests"][0]["suite_checks"][0]["status"] == "unavailable"
    (auth,) = [
        row for row in report["requirements"] if row["requirement"] == "POST /v1/orders auth"
    ]
    assert auth["outcome"] == "resolved" and auth["static_final_evidence"]
    assert auth["behavioral_evidence"] == "requirement_not_verified"
    assert source.read_bytes() == original
    assert client.get(f"{prefix}/gaps", headers=dev).json()["matrix_json"] == baseline_gaps
    assert client.get(f"{url}/local-update", headers=dev).status_code == 404

    accepted = client.post(
        f"{url}/decisions",
        headers={**admin, "Idempotency-Key": "system-acceptance-decision"},
        json={
            "decision": "accepted",
            "execution_binding_digest": manifest["execution_binding_digest"],
            "expected_diff_sha256": manifest["diff_sha256"],
        },
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["decision"] == "accepted"
    bundle = client.get(f"{url}/local-update", headers=dev)
    assert bundle.status_code == 200, bundle.text
    assert bundle.headers["cache-control"] == "private, no-store"
    assert bundle.json()["head_commit"] == manifest["head_commit"]
    (replacement,) = bundle.json()["files"]
    assert replacement["path"] == path
    assert replacement["before_sha256"] == hashlib.sha256(original).hexdigest()
    assert base64.b64decode(replacement["content_base64"]) == original.replace(
        order_call.encode(), changed_call.encode()
    )
    assert source.read_bytes() == original


@pytest.mark.parametrize("choice", ["accepted", "rejected", "closed"])
def test_delivery_review_and_retention(
    p44_world: dict[str, Any], tmp_path: Path, choice: str
) -> None:
    world = p44_world
    client, dev, admin = world["client"], world["dev_headers"], world["admin_headers"]
    viewer, outsider = world["viewer_headers"], world["outsider_headers"]
    prefix = _prepare(world)
    relative = "routes/api.php"
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        step = {
            **plan.plan_json["api_integration_steps"][0],
            "affected_files": [relative],
            "depends_on": [],
        }
        plan.plan_json = {**plan.plan_json, "api_integration_steps": [step]}
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        archive_bytes = archive.read_bytes()
        db.commit()
    _approve(world, prefix)
    version = client.get(f"{prefix}/plans/1", headers=dev).json()
    approval_digest = next(
        approval["approval_digest"]
        for approval in version["approvals"]
        if approval["decision"] == "approved"
    )
    denied = client.post(
        f"{prefix}/executions",
        headers={**dev, "Idempotency-Key": "wrong-approval"},
        json={"plan_version": 1, "expected_approval_digest": "0" * 64},
    )
    assert denied.status_code == 409 and denied.json()["error_code"] == "execution_approval_changed"
    assert client.get(f"{prefix}/executions", headers=viewer).json() == []
    started = client.post(
        f"{prefix}/executions",
        headers={**dev, "Idempotency-Key": "delivery-run"},
        json={"plan_version": 1, "expected_approval_digest": approval_digest},
    )
    assert started.status_code == 201, started.text
    run_id = UUID(started.json()["id"])
    url = f"{prefix}/executions/{run_id}"
    assert client.get(f"{prefix}/executions", headers=viewer).json() == [started.json()]
    assert client.get(f"{prefix}/executions", headers=outsider).status_code == 404
    assert client.get(f"{url}/progress", headers=outsider).status_code == 404
    assert client.get(f"{url}/progress", headers=viewer).json() == {
        "head_commit": None,
        "steps": [],
        "inputs_current": True,
        "can_apply_next_step": True,
        "preflight_blocker": None,
    }
    root = archive.parent.parent / "executions" / str(run_id)
    original = (root / "source" / relative).read_bytes()
    replacement = b"<?php\nfunction delivery_fixture(): int { return 7; }\n"
    assert client.get(f"{url}/delivery", headers=viewer).status_code == 404
    assert client.post(f"{url}/delivery", headers=viewer).status_code == 403
    assert client.post(f"{url}/delivery", headers=dev).status_code == 409
    step_url = f"{url}/steps/{step['step_id']}"
    patched = client.post(
        f"{step_url}/patch",
        headers=dev,
        json={
            "patches": [
                {
                    "operation": "modify",
                    "file_path": relative,
                    "expected_before_sha256": hashlib.sha256(original).hexdigest(),
                    "hunks": [
                        {"search_block": original.decode(), "replace_block": replacement.decode()}
                    ],
                }
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    progress = client.get(f"{url}/progress", headers=viewer)
    assert progress.status_code == 200, progress.text
    assert progress.json()["steps"] == [
        {
            "step_id": step["step_id"],
            "commit": patched.json()["step_commit"],
            "files": [relative],
            "validation": None,
            "can_revalidate": False,
        }
    ]
    assert client.post(f"{url}/delivery", headers=dev).status_code == 409
    validated = client.post(f"{step_url}/validate", headers=dev)
    assert validated.status_code == 200 and validated.json()["status"] == "passed", validated.text
    assert (
        client.get(f"{url}/progress", headers=viewer).json()["steps"][0]["validation"]
        == validated.json()
    )
    prepared = client.post(f"{url}/delivery", headers=dev)
    assert prepared.status_code == 200, prepared.text
    manifest = prepared.json()
    assert manifest["head_commit"] == patched.json()["step_commit"]
    assert client.get(f"{url}/decisions", headers=dev).status_code == 404
    assert client.post(f"{url}/delivery", headers=admin).json() == manifest
    assert client.get(f"{url}/delivery", headers=viewer).json() == manifest
    assert client.get(f"{url}/delivery", headers=outsider).status_code == 404

    downloads = {}
    for name in (
        "final.diff",
        "change-matrix.json",
        "validation-summary.json",
        "security-report.json",
        "rollback.patch",
    ):
        download = client.get(f"{url}/artifacts/{name}", headers=viewer)
        assert download.status_code == 200, download.text
        entry = manifest["artifacts"][name]
        assert hashlib.sha256(download.content).hexdigest() == entry["sha256"]
        assert len(download.content) == entry["byte_size"]
        assert download.headers["content-disposition"] == f'attachment; filename="{name}"'
        downloads[name] = download
    assert client.get(f"{url}/artifacts/final.diff", headers=outsider).status_code == 404
    assert client.get(f"{url}/artifacts/other", headers=viewer).status_code == 404
    assert (
        downloads["validation-summary.json"].json()["steps"][0]["checks"][-1]["status"] == "skipped"
    )
    change_matrix = downloads["change-matrix.json"].json()
    assert change_matrix["steps"][0]["requirement_ids"] == step["target_requirement_ids"]
    assert change_matrix["files"] == [
        {
            "path": relative,
            "status": "modified",
            "step_ids": [step["step_id"]],
            "before_sha256": hashlib.sha256(original).hexdigest(),
            "after_sha256": hashlib.sha256(replacement).hexdigest(),
        }
    ]
    assert {
        check["kind"] for check in downloads["security-report.json"].json()["steps"][0]["checks"]
    } == {"scope", "security"}
    fixture = tmp_path / "apply-fixture"
    target = fixture / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(original)
    git = shutil.which("git")
    assert git is not None
    for name, expected in (("final.diff", replacement), ("rollback.patch", original)):
        result = subprocess.run(  # noqa: S603
            [git, "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"],
            cwd=fixture,
            input=downloads[name].content,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr.decode()
        assert target.read_bytes() == expected

    decision_url = f"{url}/decisions"
    headers = {**admin, "Idempotency-Key": "review-delivery"}
    body = {
        "decision": "accepted" if choice == "closed" else choice,
        "execution_binding_digest": manifest["execution_binding_digest"],
        "expected_diff_sha256": manifest["diff_sha256"],
    }
    assert (
        client.post(decision_url, headers={**viewer, "Idempotency-Key": "x"}, json=body).status_code
        == 403
    )
    assert (
        client.post(
            decision_url,
            headers={**outsider, "Idempotency-Key": "x"},
            json={**body, "reason": "Review complete"},
        ).status_code
        == 404
    )
    if choice == "rejected":
        assert client.post(decision_url, headers=headers, json=body).status_code == 422
        body["reason"] = "Revise implementation before delivery."
    assert (
        client.post(
            decision_url,
            headers=headers,
            json={**body, "expected_diff_sha256": "0" * 64},
        ).status_code
        == 409
    )
    with world["session_factory"]() as db:
        case = db.scalars(select(IntegrationCase)).one()
        case.status = "stale"
        if choice == "closed":
            plan = db.scalars(select(IntegrationPlan)).one()
            plan.status = "stale"
            plan.is_current = False
        db.commit()
    assert client.post(decision_url, headers=headers, json=body).status_code == 409
    assert client.get(f"{url}/progress", headers=viewer).json()["inputs_current"] is False
    post_url = decision_url
    if choice == "closed":
        post_url = f"{url}/closeout"
        body = {
            "execution_binding_digest": manifest["execution_binding_digest"],
            "reason": "The approval was superseded.",
        }
    else:
        with world["session_factory"]() as db:
            case = db.scalars(select(IntegrationCase)).one()
            case.status = "approved"
            db.commit()
    decision = client.post(post_url, headers=headers, json=body)
    assert decision.status_code == 201, decision.text
    assert decision.headers["idempotency-replayed"] == "false"
    assert decision.json()["decision"] == choice
    if choice == "closed":
        assert decision.json()["expected_diff_sha256"] is None
        evidence = decision.json()["closeout_evidence"]
        assert evidence["blocker_code"] == "execution_plan_stale"
        assert evidence["head_commit"] == manifest["head_commit"]
        assert evidence["validation_receipts"] == [validated.json()]
    replay = client.post(post_url, headers=headers, json=body)
    assert replay.json() == decision.json() and replay.headers["idempotency-replayed"] == "true"
    assert (
        client.post(
            post_url,
            headers=headers,
            json={**body, "reason": "Different decision"},
        ).status_code
        == 409
    )

    with world["session_factory"]() as db:
        case = db.scalars(select(IntegrationCase)).one()
        assert (
            case.status
            == {"accepted": "completed", "rejected": "approved", "closed": "stale"}[choice]
        )
        assert sweep_execution_workspaces(db, world["settings"]) == 0
    assert root.is_dir()
    for engine_name, expected_state in (("app_engine", "42501"), ("migrator_engine", "55000")):
        for statement in (
            "UPDATE execution_decisions SET reason = NULL",
            "DELETE FROM execution_decisions",
            "UPDATE execution_deliveries SET diff_sha256 = diff_sha256",
            "DELETE FROM execution_deliveries",
        ):
            with world[engine_name].begin() as connection, pytest.raises(DBAPIError) as blocked:
                connection.execute(text(statement))
            assert getattr(blocked.value.orig, "sqlstate", None) == expected_state

    sibling = root.parent / "unrelated"
    sibling.mkdir()
    (sibling / "keep").write_text("keep", encoding="utf-8")
    with world["session_factory"]() as db:
        db.execute(
            update(ExecutionRun)
            .where(ExecutionRun.id == run_id)
            .values(
                retention_until=func.now() - timedelta(seconds=1),
            )
        )
        db.commit()
    ExecutionWorker(
        settings=world["settings"], session_factory=world["session_factory"]
    ).run_forever(
        max_cycles=1,
    )
    assert not root.exists()
    assert (sibling / "keep").read_text(encoding="utf-8") == "keep"
    assert archive.read_bytes() == archive_bytes
    with world["session_factory"]() as db:
        assert sweep_execution_workspaces(db, world["settings"]) == 0
    run = client.get(url, headers=viewer).json()
    assert run["status"] == choice and run["cleaned_at"] is not None
    assert client.get(decision_url, headers=viewer).json() == decision.json()
    assert (
        client.get(f"{url}/artifacts/rollback.patch", headers=viewer).content
        == downloads["rollback.patch"].content
    )
    if choice == "accepted":
        with pytest.raises(
            DBAPIError, match="Cannot downgrade while execution review records exist"
        ):
            command.downgrade(
                _alembic_config(world["settings"].test_migration_database_url), "b5e1a7c49026"
            )
        assert client.get(decision_url, headers=viewer).json() == decision.json()
    elif choice == "rejected":
        retry = client.post(
            f"{prefix}/executions",
            headers={**dev, "Idempotency-Key": "replacement-run"},
            json={"plan_version": 1},
        )
        assert retry.status_code == 201 and retry.json()["id"] != str(run_id)


def test_failed_closeout_releases_slot_and_failed_cleanup_yields(
    p44_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = p44_world
    client, dev = world["client"], world["dev_headers"]
    prefix = _prepare(world)
    path = "routes/api.php"
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        step = {
            **plan.plan_json["api_integration_steps"][0],
            "affected_files": [path],
            "depends_on": [],
        }
        plan.plan_json = {**plan.plan_json, "api_integration_steps": [step]}
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        executions = archive.parent.parent / "executions"
        archive_bytes = archive.read_bytes()
        db.commit()
    _approve(world, prefix)

    def start(key: str) -> Any:
        return client.post(
            f"{prefix}/executions",
            headers={**dev, "Idempotency-Key": key},
            json={"plan_version": 1},
        )

    first = start("failed-run")
    assert first.status_code == 201, first.text
    run_id = UUID(first.json()["id"])
    run_url = f"{prefix}/executions/{run_id}"
    first_root = executions / str(run_id)
    close_url = f"{run_url}/closeout"
    headers = {**dev, "Idempotency-Key": "failed-closeout"}
    close_body = {
        "execution_binding_digest": first.json()["execution_binding_digest"],
        "reason": "Close the execution after the validation failure.",
    }
    assert client.post(close_url, headers=headers, json=close_body).status_code == 409
    assert start("blocked-replacement").status_code == 409

    original = (first_root / "source" / path).read_bytes()
    step_url = f"{run_url}/steps/{step['step_id']}"
    patched = client.post(
        f"{step_url}/patch",
        headers=dev,
        json={
            "patches": [
                {
                    "operation": "modify",
                    "file_path": path,
                    "expected_before_sha256": hashlib.sha256(original).hexdigest(),
                    "hunks": [
                        {
                            "search_block": original.decode(),
                            "replace_block": "<?php function broken( {",
                        }
                    ],
                }
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    validated = client.post(f"{step_url}/validate", headers=dev)
    assert validated.status_code == 200 and validated.json()["status"] == "failed", validated.text
    assert client.post(f"{run_url}/delivery", headers=dev).status_code == 409
    for actor, expected_status in (("viewer_headers", 403), ("outsider_headers", 404)):
        assert (
            client.post(
                close_url,
                headers={**world[actor], "Idempotency-Key": "unauthorized"},
                json=close_body,
            ).status_code
            == expected_status
        )
    assert (
        client.post(
            close_url,
            headers=headers,
            json={**close_body, "execution_binding_digest": "0" * 64},
        ).status_code
        == 409
    )
    closed = client.post(close_url, headers=headers, json=close_body)
    assert closed.status_code == 201, closed.text
    evidence = closed.json()["closeout_evidence"]
    assert evidence["blocker_code"] == "execution_validation_failed"
    assert evidence["validation_receipts"] == [validated.json()]
    assert client.get(run_url, headers=dev).json()["status"] == "closed"

    second = start("replacement-run")
    assert second.status_code == 201, second.text
    second_id = UUID(second.json()["id"])
    second_root = executions / str(second_id)
    with world["session_factory"]() as db:
        case = db.scalars(select(IntegrationCase)).one()
        assert case.status == "approved"
        plan = db.scalars(select(IntegrationPlan)).one()
        plan.status = "stale"
        plan.is_current = False
        case.status = "stale"
        db.commit()
    second_closed = client.post(
        f"{prefix}/executions/{second_id}/closeout",
        headers={**dev, "Idempotency-Key": "stale-closeout"},
        json={**close_body, "execution_binding_digest": second.json()["execution_binding_digest"]},
    )
    assert second_closed.status_code == 201, second_closed.text
    assert second_closed.json()["closeout_evidence"]["validation_receipts"] == []

    with world["session_factory"]() as db:
        first_row = db.get(ExecutionRun, run_id)
        second_row = db.get(ExecutionRun, second_id)
        now = db.scalar(select(func.now()))
        assert first_row is not None and second_row is not None
        first_row.retention_until = now - timedelta(minutes=2)
        second_row.retention_until = now - timedelta(minutes=1)
        db.commit()

    real_remove = shutil.rmtree

    def fail_first(root: Path, **kwargs: Any) -> None:
        if root == first_root.resolve():
            raise PermissionError("Fixture workspace is temporarily locked.")
        real_remove(root, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(shutil, "rmtree", fail_first)
        with world["session_factory"]() as db:
            assert sweep_execution_workspaces(db, world["settings"], limit=1) == 0
            db.expire_all()
            failed = db.get(ExecutionRun, run_id)
            assert failed is not None and failed.cleanup_retry_at > db.scalar(select(func.now()))
            assert failed.cleaned_at is None and first_root.exists()
        with world["session_factory"]() as db:
            assert sweep_execution_workspaces(db, world["settings"], limit=1) == 1
    assert first_root.exists() and not second_root.exists()

    with world["session_factory"]() as db:
        failed = db.get(ExecutionRun, run_id)
        assert failed is not None
        failed.cleanup_retry_at = db.scalar(select(func.now())) - timedelta(seconds=1)
        db.commit()
        assert sweep_execution_workspaces(db, world["settings"], limit=1) == 1
        db.expire_all()
        cleaned = db.get(ExecutionRun, run_id)
        assert cleaned is not None and cleaned.cleanup_retry_at is None and cleaned.cleaned_at
        close_events = db.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "execution.closed")
        ).all()
        assert len(close_events) == 2
    assert not first_root.exists() and archive.read_bytes() == archive_bytes
    assert client.get(f"{run_url}/decisions", headers=dev).json() == closed.json()
    replay = client.post(close_url, headers=headers, json=close_body)
    assert replay.status_code == 201 and replay.headers["idempotency-replayed"] == "true"
    assert replay.json() == closed.json()
