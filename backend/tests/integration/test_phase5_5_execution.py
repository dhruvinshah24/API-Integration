"""Exercise independent-step sequencing and closeout for a blocked active run."""

import hashlib
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import IntegrationPlan, RepositorySource
from tests.integration.test_phase5_1_execution import _approve, _prepare
from tests.integration.test_phase5_1_execution import p44_world as p44_world

pytestmark = pytest.mark.integration


def test_independent_step_waits_and_missing_archive_allows_closeout(
    p44_world: dict[str, Any],
) -> None:
    world = p44_world
    client, dev, viewer = world["client"], world["dev_headers"], world["viewer_headers"]
    case = _prepare(world)
    file_path = "routes/api.php"
    with world["session_factory"]() as db:
        plan = db.scalars(select(IntegrationPlan)).one()
        steps = [
            {**step, "depends_on": [], "affected_files": [file_path]}
            for step in plan.plan_json["api_integration_steps"][:2]
        ]
        assert len(steps) == 2
        plan.plan_json = {**plan.plan_json, "api_integration_steps": steps}
        repo = db.scalars(select(RepositorySource)).one()
        archive = world["settings"].storage_root / repo.storage_rel_path
        archive_bytes = archive.read_bytes()
        db.commit()
    _approve(world, case)
    started = client.post(
        f"{case}/executions",
        headers={**dev, "Idempotency-Key": "independent-steps"},
        json={"plan_version": 1},
    )
    assert started.status_code == 201, started.text
    run = started.json()
    url = f"{case}/executions/{run['id']}"
    src = archive.parent.parent / "executions" / run["id"] / "source" / file_path
    original = src.read_bytes()
    broken = b"<?php function first_step( {"
    repaired = b"<?php function first_step(): int { return 7; }\n"
    next_source = b"<?php function first_step(): int { return 8; }\n"
    first, independent = (f"{url}/steps/{step['step_id']}" for step in steps)

    def submit(step_url: str, before: bytes, after: bytes, **payload: str) -> Any:
        return client.post(
            f"{step_url}/patch",
            headers=dev,
            json={
                **payload,
                "patches": [
                    {
                        "operation": "modify",
                        "file_path": file_path,
                        "expected_before_sha256": hashlib.sha256(before).hexdigest(),
                        "hunks": [
                            {"search_block": before.decode(), "replace_block": after.decode()}
                        ],
                    }
                ],
            },
        )

    def progress() -> dict[str, Any]:
        response = client.get(f"{url}/progress", headers=viewer)
        assert response.status_code == 200, response.text
        result = response.json()
        assert isinstance(result, dict)
        return result

    assert progress()["can_apply_next_step"] is True
    patched = submit(first, original, broken)
    assert patched.status_code == 200, patched.text
    first_commit = patched.json()["step_commit"]
    for validate_first in (False, True):
        if validate_first:
            receipt = client.post(f"{first}/validate", headers=dev)
            assert receipt.status_code == 200 and receipt.json()["status"] == "failed", receipt.text
        blocked = submit(independent, broken, next_source)
        assert blocked.status_code == 409 and "current execution head" in blocked.json()["detail"]
        state = progress()
        assert state["head_commit"] == first_commit
        assert state["can_apply_next_step"] is False
        assert state["preflight_blocker"] is None
    assert submit(first, original, broken).json()["replayed"] is True

    repair = submit(first, broken, repaired, repair_of=first_commit)
    assert repair.status_code == 200, repair.text
    assert progress()["can_apply_next_step"] is False
    receipt = client.post(f"{first}/validate", headers=dev)
    assert receipt.status_code == 200 and receipt.json()["status"] == "passed", receipt.text
    assert progress()["can_apply_next_step"] is True
    second = submit(independent, repaired, next_source)
    assert second.status_code == 200, second.text
    assert progress()["can_apply_next_step"] is False

    # Move the fixture's copy aside so the real preflight detects the missing archive.
    staged_archive = archive.with_suffix(".fixture-backup")
    archive.rename(staged_archive)
    try:
        state = progress()
        assert state["inputs_current"] is False and state["can_apply_next_step"] is False
        assert state["head_commit"] == second.json()["step_commit"]
        assert state["preflight_blocker"] == {
            "error_code": "execution_repository_missing",
            "detail": "Restore or upload the approved repository archive.",
        }
        blocked = client.post(f"{independent}/validate", headers=dev)
        assert blocked.status_code == 409
        assert blocked.json()["error_code"] == state["preflight_blocker"]["error_code"]
        closed = client.post(
            f"{url}/closeout",
            headers={**dev, "Idempotency-Key": "missing-archive"},
            json={
                "execution_binding_digest": run["execution_binding_digest"],
                "reason": "The saved archive is unavailable.",
            },
        )
        assert closed.status_code == 201, closed.text
        evidence = closed.json()["closeout_evidence"]
        assert evidence["blocker_code"] == state["preflight_blocker"]["error_code"]
        assert {item["status"] for item in evidence["validation_receipts"]} == {"passed", "failed"}
    finally:
        staged_archive.rename(archive)
    assert archive.read_bytes() == archive_bytes and src.read_bytes() == original
    assert client.get(url, headers=viewer).json()["status"] == "closed"
    assert client.get(f"{url}/decisions", headers=viewer).json() == closed.json()
