"""Advisory claim plans for unrelated upload and billing applications."""

from __future__ import annotations

import pytest

from app.core.errors import ValidationDomainError
from app.services.planning.developer_review import ReviewRequest, compile_revision, prompts
from app.services.planning.first_pass import first_pass
from tests.unit.test_laravel_layout import COMPOSER, project


@pytest.mark.parametrize("root", ["", "BillingDesk/", "Vendor/"])
def test_persistent_claim_order_and_manual_reconciliation(root: str) -> None:
    _, spec, cap, gap, files = project(root)
    goal = "Create a billing submission. Prevent duplicate writes."
    design = first_pass(
        gap,
        spec,
        cap,
        files,
        goal,
        root + "composer.json",
        COMPOSER,
        sources={root + "composer.json": COMPOSER},
    )
    parts = {p.role: p for p in design.proposals}
    if root == "Vendor/":
        assert not parts and "Storage blocker" in str(design.questions)
        return
    assert parts["model"].path == "app/Models/CopperlineSubmissionAttempt.php"
    assert parts["migration"].path.endswith("create_copperline_submission_attempts_table.php")
    assert "migration" in parts["migration"].path
    flow = design.sections[-1]
    assert "Design durable submission storage" in flow.after
    text = " ".join(line for s in design.sections for line in s.actions)
    for phrase in [
        "UNIQUE (provider_id, operation, application_id, snapshot_sha256)",
        "complete immutable approved request snapshot",
        "content digests",
        "Exclude secrets",
        "transient attempt IDs",
        "material nested request fields",
        "confirmed non-creation",
        "retry_authorized",
        "attempt UUID",
        "manual reconciliation",
        "Inconclusive evidence",
        "Never automatically retry",
        "after rollback",
    ]:
        assert phrase in text
    payload = ReviewRequest.model_validate(
        {
            "digest": design.digest(),
            "revision": 0,
            "action": "generate",
            "components": [
                dict(
                    role=p.role,
                    path=p.path,
                    responsibility=p.purpose,
                    decision="confirmed",
                    comment="",
                )
                for p in design.proposals
            ],
            "questions": [
                dict(key=q["key"], answer="", decision="unresolved", comment="")
                for q in prompts(design)
            ],
        }
    )
    plan = compile_revision(design, gap, cap, files, payload, [])["plan"]
    assert not plan["executable"] and not plan["approved"]
    assert (
        plan["order"].index("migration")
        < plan["order"].index("model")
        < plan["order"].index("service")
    )
    migration = next(c for c in payload.components if c.role == "migration")
    migration.decision = "rejected"
    blocked = compile_revision(design, gap, cap, files, payload, [])["plan"]
    assert "service" not in blocked["order"]
    migration.path = "app/Models/" + migration.path.split("/")[-1]
    with pytest.raises(ValidationDomainError):
        compile_revision(design, gap, cap, files, payload, [])


def test_claim_collision_is_not_authorization() -> None:
    _, spec, cap, gap, files = project()
    files.add(
        "database/migrations/2024_01_01_000000_create_copperline_submission_attempts_table.php"
    )
    design = first_pass(
        gap,
        spec,
        cap,
        files,
        "Create submission",
        "composer.json",
        COMPOSER,
        sources={"composer.json": COMPOSER},
    )
    assert "Storage blocker" in str(design.questions)
    assert not {"model", "migration"} & {p.role for p in design.proposals}
