from __future__ import annotations

from types import SimpleNamespace as Obj

import pytest

from app.services.ai.review_findings import CriticReply, ReviewPacket, verify_critique
from app.services.planning.error_contracts import error_contract, runtime_question
from app.services.planning.plan_review import PlanFacts, declared_runner
from tests.fixtures_typed import sparse


def test_runner_requires_unambiguous_declaration() -> None:
    assert declared_runner({"phpunit/phpunit"}) == "PHPUnit"
    assert declared_runner({"phpunit/phpunit", "pestphp/pest"}) is None
    assert declared_runner({"laravel/framework"}) is None


def contract() -> PlanFacts:
    op = ("GET", "/files/{*}")
    schema = {
        "type": "object",
        "required": ["reason"],
        "properties": {"reason": {"type": "string"}},
    }
    fact = Obj(
        spec_section="endpoints.responses.schemas",
        details_json=dict(
            method=op[0],
            norm_path=op[1],
            status_code="404",
            media_type="application/json",
            schema=schema,
        ),
    )
    response = Obj(
        status_code="404", is_error=True, schemas_by_content_type={"application/json": schema}
    )
    return sparse(PlanFacts,
        operation_keys={"R": op},
        human_decisions={},
        actionable={"R": Obj(service_spec_fact=fact)},
        documented_endpoints={op: Obj(path="/files/{file_id}", responses=[response])},
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("method", "POST"),
        ("status_code", "403"),
        ("media_type", "text/plain"),
        ("schema", {}),
        ("norm_path", "/different"),
    ],
)
def test_schema_must_match_operation_status_and_media(key: str, value: object) -> None:
    facts = contract()
    facts.actionable["R"].service_spec_fact.details_json[key] = value
    assert error_contract(facts, "R") is None


def test_preserve_specific_question_and_undocumented_uncertainty() -> None:
    facts = contract()
    known = error_contract(facts, "R")
    assert known is not None
    assert "GET /files/{file_id} HTTP 404" in known and "reason (string)" in known
    specific = "Does the caller preserve the previous file state?"
    assert runtime_question(known, specific).endswith(specific)
    facts.human_decisions["R"] = {"provider": "conflicting"}
    assert error_contract(facts, "R") is None


def test_empty_critic_cannot_clear_known_schema_or_unverified_runner() -> None:
    known = error_contract(contract(), "R")
    bad = "What exact error structure is returned on 404?"
    packet = ReviewPacket(
        scope={},
        dispositions={"R": "investigation"},
        steps={},
        files={},
        dependencies={},
        order={},
        specific_checks={},
        prerequisites=[],
        questions=["R"],
        blocked_steps={},
        unbound_blocking_question=False,
        pinned_symbols={},
        compiled_symbols=[],
        error_contracts={"R": known},
        draft_questions={"R": [bad]},
        final_questions={"R": [bad]},
        plan_runner="Repository test suite",
        declared_runner="PHPUnit",
        existing_targets={"S": ["app/File.php"]},
    )
    silent = CriticReply(findings=[])
    issues, _ = verify_critique(packet, silent)
    assert {i.kind for i in issues if i.severity == "blocking"} == {
        "known_error_schema",
        "runner_mismatch",
    }
    assert any(i.kind == "missing_reference" for i in issues)
    assert known is not None
    fixed = runtime_question(known, bad)
    assert "reason (string)" in fixed and "malformed" in fixed and bad not in fixed
    packet.final_questions["R"] = [fixed]
    packet.plan_runner = "phpunit"
    packet.referenced_targets = ["app/File.php"]
    issues, _ = verify_critique(packet, silent)
    assert [(i.kind, i.resolution) for i in issues] == [("known_error_schema", "compiler_resolved")]
