"""Phase 5.2 workflow with the real Phase 5.1 authorization and an isolated Git repository."""

import hashlib
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import IntegrationPlan, RepositorySource
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, ExecutionGit
from tests.integration.test_phase4_4_plan_approval_integration import (
    p44_world as p44_world,
)
from tests.integration.test_phase5_1_execution import _approve, _prepare

pytestmark = pytest.mark.integration


def test_approved_step_publishes_one_git_commit_without_touching_source(
    p44_world: dict[str, Any],
) -> None:
    world = p44_world
    prefix = _prepare(world)
    path = "routes/api.php"
    controller = "app/Http/Controllers/OrderController.php"
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        steps = plan.plan_json["api_integration_steps"]
        step = {**steps[0], "affected_files": [path, controller], "depends_on": []}
        dependent = {**steps[1], "depends_on": [step["step_id"]], "affected_files": [path]}
        plan.plan_json = {
            **plan.plan_json,
            "api_integration_steps": [step, dependent, *steps[2:]],
        }
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        original_zip = archive.read_bytes()
        db.commit()
    _approve(world, prefix)

    client = world["client"]
    dev = world["dev_headers"]
    started = client.post(
        f"{prefix}/executions",
        headers={**dev, "Idempotency-Key": "patch-run"},
        json={"plan_version": 1},
    )
    assert started.status_code == 201, started.text
    run = started.json()
    root = archive.parent.parent / "executions" / run["id"]
    source = root / "source" / path
    before = source.read_bytes()
    after = b"<?php function route_path(): string { return '/v1/orders-v2'; }\n"
    endpoint = f"{prefix}/executions/{run['id']}/steps/{step['step_id']}/patch"
    patch = {
        "operation": "modify",
        "file_path": path,
        "expected_before_sha256": hashlib.sha256(before).hexdigest(),
        "hunks": [{"search_block": before.decode(), "replace_block": after.decode()}],
    }
    body = {"patches": [patch]}
    assert client.post(endpoint, headers=world["viewer_headers"], json=body).status_code == 403
    assert client.post(endpoint, headers=world["outsider_headers"], json=body).status_code == 404
    dependent_url = f"{prefix}/executions/{run['id']}/steps/{dependent['step_id']}/patch"
    blocked = client.post(dependent_url, headers=dev, json=body)
    assert blocked.status_code == 409 and "dependencies" in blocked.json()["detail"]
    bad = {**patch, "expected_before_sha256": "0" * 64}
    rejected = client.post(
        endpoint, headers=dev, json={"patches": [patch, {**bad, "file_path": controller}]}
    )
    assert rejected.status_code == 422, rejected.text
    git = ExecutionGit(root / "git")
    baseline = git.ref(BASELINE_REF)
    assert baseline and git.ref(EXECUTION_REF) == baseline
    assert git.blob(git.tree(baseline)[path]) == before

    response = client.post(endpoint, headers=dev, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["baseline_commit"] == baseline
    assert result["changed_files"] == [path]
    assert result["replayed"] is False
    step_commit = result["step_commit"]
    assert git.ref(EXECUTION_REF) == step_commit
    assert git.blob(git.tree(step_commit)[path]) == after
    replay = client.post(endpoint, headers=dev, json=body)
    assert replay.status_code == 200 and replay.json() == {**result, "replayed": True}
    assert client.post(endpoint, headers=dev, json={"patches": [bad]}).status_code == 409
    assert git.ref(EXECUTION_REF) == step_commit
    updated = git.blob(git.tree(step_commit)[path])
    dependent_patch = {
        **patch,
        "expected_before_sha256": hashlib.sha256(updated).hexdigest(),
        "hunks": [{"search_block": "orders-v2", "replace_block": "orders-v3"}],
    }
    unvalidated = client.post(dependent_url, headers=dev, json={"patches": [dependent_patch]})
    assert unvalidated.status_code == 409
    assert git.ref(EXECUTION_REF) == step_commit
    checked = client.post(endpoint.removesuffix("/patch") + "/validate", headers=dev)
    assert checked.status_code == 200 and checked.json()["status"] == "passed", checked.text
    next_result = client.post(dependent_url, headers=dev, json={"patches": [dependent_patch]})
    assert next_result.status_code == 200, next_result.text
    final_commit = next_result.json()["step_commit"]
    assert git.ref(EXECUTION_REF) == final_commit
    assert git.blob(git.tree(final_commit)[path]) == updated.replace(b"orders-v2", b"orders-v3")
    assert source.read_bytes() == before
    assert archive.read_bytes() == original_zip
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        plan.plan_json = {**plan.plan_json, "executive_summary": "Changed after approval"}
        db.commit()
    stale = client.post(endpoint, headers=dev, json=body)
    assert stale.status_code == 409 and stale.json()["error_code"] == "execution_approval_digest"
    assert git.ref(EXECUTION_REF) == final_commit
