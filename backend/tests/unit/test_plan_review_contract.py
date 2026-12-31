"""Regression coverage for server-owned executable plan review."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

import pytest

from app.schemas.ai import (
    ApprovedPlanDeferral,
    IntegrationPlanDraft,
    PlanFileScope,
    PlanRequirementEdge,
    PlanReviewRecord,
    PlanStepDraft,
    PlanStepReview,
    ProposedFileChangeDraft,
    RequirementDisposition,
)
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai.base import AIProvenanceError
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import (
    PlanFacts,
    ScopeAnchor,
    build_plan_facts,
    planned_behavior_check,
    validate_plan_review,
)
from app.services.policy.approval_service import compute_plan_content_hash
from evaluation.run import replay
from tests.fixtures_typed import required


@pytest.fixture(scope="module")
def payments() -> dict[str, Any]:
    return next(case for case in replay("v1", "mock")[0]["cases"] if case["case"] == "payments")


@pytest.fixture
def reviewed(payments: dict[str, Any]) -> tuple[IntegrationPlanDraft, PlanFacts]:
    draft = IntegrationPlanDraft.model_validate(payments["plan"]["draft"])
    cap = CapabilityMap.model_validate(payments["repository"]["capability_map"])
    matrix = GapMatrix.model_validate(payments["gap_matrix"])
    paths = {ev.file_path for row in matrix.items for ev in row.code_evidence}
    paths.add("sample-php-app/routes/api.php")
    spec = ServiceSpec.model_validate(payments["documentation"]["spec"])
    facts = build_plan_facts(spec, matrix, cap, paths)
    ready = {row.service_spec_fact.fact_key: rid for rid, row in facts.actionable.items()}
    endpoint, response = ready["POST /payments request"], ready["POST /payments responses"]
    # Isolate contract validation from planner scope inference. Both entries refer to the
    # POST; the fixture explicitly supplies the scope and dependency under validation.
    (post,) = cap.external_http_clients
    anchor = ScopeAnchor(
        post.evidence[0].file_path, required(post.caller_symbol), "fixture-post-evidence"
    )
    facts = replace(
        facts,
        scope_by_requirement={endpoint: (anchor,), response: (anchor,)},
        prerequisites=(
            PlanRequirementEdge(
                requirement_id=response, prerequisite_id=endpoint, basis="outbound_operation",
            ),
        ),
    )
    draft.proposed_file_changes = []
    draft.api_integration_steps = []
    draft.plan_review = PlanReviewRecord(
        dispositions=[],
        steps=[],
        prerequisites=list(facts.prerequisites),
        operation_evidence=facts.operation_evidence,
    )
    for rid, sid, deps in ((endpoint, "GET", []), (response, "RESPONSE", ["GET"])):
        anchor = facts.scope_by_requirement[rid][0]
        check = planned_behavior_check(rid, facts)
        draft.api_integration_steps.append(
            PlanStepDraft(
                step_id=sid,
                step_order=len(draft.api_integration_steps) + 1,
                title=facts.actionable[rid].requirement_description,
                description="Use the verified payment client.",
                depends_on=deps,
                target_requirement_ids=[rid],
                affected_files=[anchor.file_path],
                acceptance_criteria=[check.expected_result],
            )
        )
        draft.plan_review.steps.append(
            PlanStepReview(
                step_id=sid,
                checks=[check],
                scope=[
                    PlanFileScope(
                        requirement_id=rid,
                        file_path=anchor.file_path,
                        symbol=anchor.symbol,
                        evidence_id=anchor.evidence_id,
                        action="modify",
                    )
                ],
            )
        )
    draft.plan_review.dispositions = [
        RequirementDisposition(
            requirement_id=rid,
            kind="implementation" if rid in {endpoint, response} else "investigation",
            step_id="GET" if rid == endpoint else "RESPONSE" if rid == response else None,
            reason="Verify the documented change or resolve the remaining uncertainty.",
        )
        for rid in facts.actionable
    ]
    validate_plan_review(draft, facts)
    return draft, facts


@pytest.mark.parametrize("mutation", ["omitted", "duplicate", "invented"])
def test_every_actionable_requirement_has_exactly_one_disposition(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts], mutation: str
) -> None:
    draft, facts = reviewed
    assert draft.plan_review is not None
    rows = draft.plan_review.dispositions
    if mutation == "omitted":
        rows.pop()
    elif mutation == "duplicate":
        rows.append(rows[0])
    else:
        rows[0] = rows[0].model_copy(update={"requirement_id": "INVENTED"})

    with pytest.raises(AIProvenanceError, match="exactly one disposition"):
        validate_plan_review(draft, facts)


@pytest.mark.parametrize("mutation", ["file", "symbol"])
def test_existing_scope_must_be_relevant_and_exact(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts], mutation: str
) -> None:
    draft, facts = reviewed
    assert draft.plan_review is not None
    scope = draft.plan_review.steps[0].scope[0]
    if mutation == "file":
        scope.file_path = "sample-php-app/routes/api.php"
        draft.api_integration_steps[0].affected_files = [scope.file_path]
    else:
        scope.symbol = "App\\Services\\PaymentClient::unrelated"
    with pytest.raises(AIProvenanceError, match="PHP file/symbol"):
        validate_plan_review(draft, facts)


def test_prerequisite_cannot_be_missing_or_reversed(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts],
) -> None:
    draft, facts = reviewed
    draft.api_integration_steps[1].depends_on = []
    with pytest.raises(AIProvenanceError, match="required prerequisite"):
        validate_plan_review(draft, facts)
    draft.api_integration_steps[1].depends_on = ["GET"]
    draft.api_integration_steps[0].step_order = 3
    with pytest.raises(AIProvenanceError, match="reversed"):
        validate_plan_review(draft, facts)


def test_new_file_cannot_replace_a_verified_reuse_candidate(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts],
) -> None:
    draft, facts = reviewed
    assert draft.plan_review is not None
    scope = draft.plan_review.steps[0].scope[0]
    scope.file_path = "sample-php-app/app/Services/NewClient.php"
    scope.symbol = "App\\Services\\NewClient"
    scope.action = "create"
    draft.api_integration_steps[0].affected_files = [scope.file_path]
    draft.proposed_file_changes = [
        ProposedFileChangeDraft(
            action="create",
            file_path=scope.file_path,
            component_role="client",
            summary="Introduce a new client.",
            requirement_ids=[scope.requirement_id],
        )
    ]
    with pytest.raises(AIProvenanceError, match="Unjustified new PHP file"):
        validate_plan_review(draft, facts)


@pytest.mark.parametrize("mutation", ["generic", "missing_status"])
def test_acceptance_criteria_must_cover_the_requirement(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts], mutation: str
) -> None:
    draft, facts = reviewed
    assert draft.plan_review is not None
    if mutation == "generic":
        draft.api_integration_steps[1].acceptance_criteria = ["Run tests."]
    else:
        draft.plan_review.steps[1].checks[0].assertions = ["request:GET /payments"]
    with pytest.raises(AIProvenanceError, match="acceptance criteria"):
        validate_plan_review(draft, facts)


def test_investigation_and_deferral_cannot_authorize_patch(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts],
) -> None:
    draft, facts = reviewed
    assert draft.plan_review is not None
    row = next(row for row in draft.plan_review.dispositions if row.kind == "investigation")
    row.kind = "deferral_proposed"
    with pytest.raises(AIProvenanceError, match="lacks a pinned human decision"):
        validate_plan_review(draft, facts)
    row.kind = "investigation"
    row.step_id = "GET"
    with pytest.raises(AIProvenanceError, match="cannot authorize a patch"):
        validate_plan_review(draft, facts)
    row.step_id = None
    row.kind = "deferred"
    with pytest.raises(AIProvenanceError, match="authenticated scope decision"):
        validate_plan_review(draft, facts)
    trusted = ApprovedPlanDeferral(
        requirement_id=row.requirement_id, actor_id=uuid.uuid4(), reason=row.reason
    )
    draft.plan_review.approved_deferrals = [trusted]
    validate_plan_review(draft, facts, trusted_deferrals=(trusted,))


def test_review_records_are_part_of_the_existing_plan_hash(
    reviewed: tuple[IntegrationPlanDraft, PlanFacts],
) -> None:
    draft, _ = reviewed
    assert draft.plan_review is not None
    original = compute_plan_content_hash(draft.model_dump(mode="json"))
    draft.plan_review.dispositions[0].reason = "Changed after approval."
    assert compute_plan_content_hash(draft.model_dump(mode="json")) != original


def test_compiler_repairs_omitted_dispositions_using_full_authoritative_matrix(
    payments: dict[str, Any],
    reviewed: tuple[IntegrationPlanDraft, PlanFacts],
) -> None:
    _, facts = reviewed
    candidate = IntegrationPlanDraft.model_validate(payments["plan"]["draft"])
    candidate.api_integration_steps = candidate.api_integration_steps[:1]
    candidate.identified_gaps_summary = []
    compiled = compile_reviewed_plan(candidate, facts)
    assert compiled.plan_review is not None
    assert {
        row.requirement_id for row in compiled.plan_review.dispositions
    } == facts.actionable.keys()
    assert compiled.api_integration_steps
    assert any(step.depends_on for step in compiled.api_integration_steps)
    assert all(step.affected_files for step in compiled.api_integration_steps)
