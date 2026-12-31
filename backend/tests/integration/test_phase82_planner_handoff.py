"""Evaluate planner scope against the committed operation controls."""

from __future__ import annotations

import sys
from typing import Any
from uuid import UUID

import pytest

from app.core.config import Settings
from app.schemas.ai import (
    ApprovedPlanDeferral,
    IntegrationPlanDraft,
    PlanStepDraft,
    ProviderDeferralProposal,
)
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import AuthSchemeSpec, ConflictRecord, EvidenceRef, ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai.base import AIProvenanceError
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import build_default_prompt_registry
from app.services.ai.review_coordinator import (
    ReviewStoppedError,
    coordinate_plan_review,
)
from app.services.ai.review_findings import inspect_packet, project_review
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts, validate_plan_review
from app.services.policy.approval_service import compute_plan_content_hash
from evaluation.run import replay
from tests.fixtures_typed import required
from tests.frozen_phase82 import run_evaluation
from tests.unit.test_plan_self_review import MemoryLedger


@pytest.fixture(scope="module")
def cases(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]]:
    reports = {}
    build = GapMatcher.build_gap_matrix
    output = tmp_path_factory.mktemp("planner-handoff") / "phase82.json"

    def capture(self: GapMatcher, **kwargs: Any) -> GapMatrix:
        matrix = build(self, **kwargs)
        reports[kwargs["capability_map_id"]] = (kwargs["spec"], kwargs["capability_map"], matrix)
        return matrix

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["measure", "--output", str(output)])
        patch.setattr(GapMatcher, "build_gap_matrix", capture)
        run_evaluation()
    return reports


def candidate() -> IntegrationPlanDraft:
    return IntegrationPlanDraft.model_validate({
        "executive_summary": "Plan fixture",
        "current_capabilities_summary": "Provider says everything works at runtime.",
        "api_integration_steps": [],
        "testing_strategy": {"framework_test_runner": "PHPUnit"},
        "complexity_estimate": {"level": "low", "estimated_person_days_range": "1"},
    }, context={"allow_investigation_only": True})


def sections(matrix: GapMatrix) -> dict[str, str]:
    return {row.service_spec_fact.spec_section: row.requirement_id for row in matrix.items}


def reviewed_generation(
    spec: ServiceSpec,
    cap: CapabilityMap,
    matrix: GapMatrix,
    paths: set[str],
    draft: IntegrationPlanDraft,
    ledger: MemoryLedger,
    *,
    trusted_deferrals: tuple[ApprovedPlanDeferral, ...] = (),
) -> IntegrationPlanDraft:
    facts = build_plan_facts(spec, matrix, cap, paths)
    context = build_secure_planning_context(
        integration_title="Planner regression", integration_goal="Integrate provider operations",
        spec=spec, capability_map=cap, gap_matrix=matrix, repo_manifest_files=paths,
        operation_evidence=facts.operation_evidence, human_decisions=facts.human_decisions,
    )
    provider = MockAIProvider(scripted_responses=[draft.model_dump_json(), '{"findings":[]}'])
    return coordinate_plan_review(
        provider=provider, settings=Settings(_env_file=None), facts=facts,
        compile_plan=lambda raw: compile_reviewed_plan(
            raw, facts, trusted_deferrals=trusted_deferrals,
        ),
        template=build_default_prompt_registry().get("integration_plan_draft"),
        context=context, check_abort=lambda: None, ledger=ledger,
    ).draft


def test_legacy_payments_review_rejects_related_post_scope_for_both_get_operations() -> None:
    row = next(x for x in replay("v1", "mock")[0]["cases"] if x["case"] == "payments")
    cap = CapabilityMap.model_validate(row["repository"]["capability_map"])
    spec = ServiceSpec.model_validate(row["documentation"]["spec"])
    matrix = GapMatrix.model_validate(row["gap_matrix"])
    historical = row["plan"]["draft"]
    loaded = IntegrationPlanDraft.model_validate(historical)
    assert compute_plan_content_hash(loaded.model_dump(mode="json")) == compute_plan_content_hash(
        historical
    )
    [post] = cap.external_http_clients
    assert post.call_site_id is None and required(post.caller_symbol).endswith("::create")
    ids = {
        item.service_spec_fact.fact_key: item.requirement_id for item in matrix.items
    }
    get_ids = {ids["GET /payments"], ids["GET /payments/{payment_id}"]}
    path = post.evidence[0].file_path
    raw = candidate().model_copy(update={"api_integration_steps": [
        PlanStepDraft(
            step_id=f"STEP-{num}", step_order=num, title="Use existing payment client",
            description="Candidate claims the same client can perform this operation.",
            target_requirement_ids=[rid], affected_files=[path],
            acceptance_criteria=["Capture the candidate GET."],
        )
        for num, rid in enumerate(sorted(get_ids), 1)
    ]})
    ledger = MemoryLedger()
    with pytest.raises(ReviewStoppedError, match="requires human investigation"):
        reviewed_generation(spec, cap, matrix, {path}, raw, ledger)
    assert len(ledger.calls) == 2
    critique = ledger.results[1]
    assert critique["raw_quality"]["unsupported_scope"] >= 2
    compiled = IntegrationPlanDraft.model_validate(critique["compiled_plan"])
    assert compiled.plan_review is not None
    assert not compiled.api_integration_steps
    for disposition in compiled.plan_review.dispositions:
        if disposition.requirement_id in get_ids:
            assert disposition.kind == "investigation" and disposition.step_id is None
            assert "effective HTTP method" in disposition.reason
            assert compiled.plan_review.operation_evidence[disposition.requirement_id].calls == []


def test_provider_generic_deferral_keeps_actionable_header_and_critic_reports_it(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, matrix = cases["31-header-on-other-endpoint"]
    rid = sections(matrix)["required_headers"]
    raw = candidate()
    raw.deferral_proposals = [
        ProviderDeferralProposal(requirement_id=rid, reason="Skip this technical change"),
    ]
    ledger = MemoryLedger()
    plan = reviewed_generation(spec, cap, matrix, {"Case.php"}, raw, ledger)
    assert plan.ai_review is not None and plan.plan_review is not None
    assert ledger.results[1]["raw_quality"]["unsupported_deferral"] == 1
    row = next(row for row in plan.plan_review.dispositions if row.requirement_id == rid)
    assert row.kind == "implementation"
    review = next(step for step in plan.plan_review.steps if step.step_id == row.step_id)
    scope = next(scope for scope in review.scope if scope.requirement_id == rid)
    [call] = plan.plan_review.operation_evidence[rid].calls
    assert scope.evidence_id == call.capability_id
    assert scope.symbol == call.call_source.symbol_name
    assert call.target == "https://orders.example.test/v2/orders"
    assert any("X-Store-ID" in check.expected_result for check in review.checks)
    packet = project_review(raw, plan, build_plan_facts(spec, matrix, cap, {"Case.php"}))
    packet.dispositions[rid] = "deferral_proposed"
    assert any(
        finding.kind == "unsupported_deferral" and finding.severity == "blocking"
        for finding in inspect_packet(packet)
    )


def test_conflicting_auth_contract_deferral_requires_pinned_choice_and_human(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, original = cases["31-header-on-other-endpoint"]
    docs = [
        EvidenceRef(source_id=source, filename=f"{source}.yaml", format="openapi_yaml")
        for source in ("contract", "policy")
    ]
    conflict = ConflictRecord(
        field_path="auth_schemes", fact_key="auth_scheme_mismatch",
        summary="Two policy versions disagree on authentication.",
        primary_value="Bearer", competing_values=["Basic"],
        resolution_status="unresolved_conflict", evidence=docs,
    )
    spec = spec.model_copy(update={
        "conflicts": [conflict],
        "auth_schemes": [AuthSchemeSpec(
            name="providerAuth", scheme_type="http", scheme="bearer", evidence=docs,
        )],
    })
    matrix = GapMatcher(
        engine_version=original.engine_version, rules_version=original.rules_version,
    ).build_gap_matrix(
        service_spec_id="policy", service_spec_version=1, doc_bundle_hash="c" * 64,
        spec=spec, capability_map_id="policy", capability_map_version=1,
        snapshot_hash=cap.snapshot_hash, capability_map=cap,
    )
    rid = sections(matrix)["auth_schemes"]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    raw = candidate()
    raw.deferral_proposals = [ProviderDeferralProposal(
        requirement_id=rid, reason="Choose the authoritative authentication contract.",
        decision_key=conflict.fact_key,
    )]
    ledger = MemoryLedger()
    with pytest.raises(ReviewStoppedError, match="proposed scope deferral"):
        reviewed_generation(spec, cap, matrix, {"Case.php"}, raw, ledger)
    audit = IntegrationPlanDraft.model_validate(ledger.results[1]["compiled_plan"])
    assert audit.plan_review is not None
    proposed = next(row for row in audit.plan_review.dispositions if row.requirement_id == rid)
    assert proposed.kind == "deferral_proposed" and proposed.step_id is None
    assert all(label in proposed.reason for label in ("Bearer", "Basic", "contract", "policy"))
    assert not audit.plan_review.approved_deferrals
    forged = audit.model_copy(deep=True)
    assert forged.plan_review is not None
    forged_row = next(row for row in forged.plan_review.dispositions if row.requirement_id == rid)
    forged_row.kind = "deferred"
    with pytest.raises(AIProvenanceError, match="authenticated scope decision"):
        validate_plan_review(forged, facts)
    decision = ApprovedPlanDeferral(
        requirement_id=rid, actor_id=UUID(int=7), reason="Contract owner deferred the choice.",
    )
    approved = reviewed_generation(
        spec, cap, matrix, {"Case.php"}, raw, MemoryLedger(), trusted_deferrals=(decision,),
    )
    assert approved.plan_review is not None
    assert approved.plan_review.approved_deferrals == [decision]
    approved_row = next(
        row for row in approved.plan_review.dispositions if row.requirement_id == rid
    )
    assert approved_row.kind == "deferred"


def test_openapi_operation_ids_survive_context_critic_and_plan_digest(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, original = cases["31-header-on-other-endpoint"]
    [orders] = spec.endpoints
    returns = orders.model_copy(update={
        "path": "/v2/returns", "operation_id": "submitReturn",
    })
    spec = spec.model_copy(update={"endpoints": [orders, returns]})
    matrix = GapMatcher(
        engine_version=original.engine_version, rules_version=original.rules_version,
    ).build_gap_matrix(
        service_spec_id="operations", service_spec_version=1, doc_bundle_hash="d" * 64,
        spec=spec, capability_map_id="operations", capability_map_version=1,
        snapshot_hash=cap.snapshot_hash, capability_map=cap,
    )
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    raw = candidate()
    plan = compile_reviewed_plan(raw, facts)
    assert plan.plan_review is not None
    ids = {
        row.service_spec_fact.fact_key: row.requirement_id for row in matrix.items
        if row.service_spec_fact.spec_section == "endpoints"
    }
    packet = project_review(raw, plan, facts)
    assert packet.operation_ids[ids["POST /v2/orders"]] == "submitOrder"
    assert packet.operation_ids[ids["POST /v2/returns"]] == "submitReturn"
    context = build_secure_planning_context(
        integration_title="Orders", integration_goal="Submit orders and returns", spec=spec,
        capability_map=cap, gap_matrix=matrix, operation_evidence=facts.operation_evidence,
    )
    assert all(f'"operation_id": "{value}"' in context.user_content for value in (
        "submitOrder", "submitReturn",
    ))
    initial = compute_plan_content_hash(plan.model_dump(mode="json"))
    plan.plan_review.operation_evidence[ids["POST /v2/returns"]].operation_id = "invented"
    assert initial != compute_plan_content_hash(plan.model_dump(mode="json"))
    with pytest.raises(AIProvenanceError, match="pinned GapMatrix"):
        validate_plan_review(plan, facts)


@pytest.mark.parametrize(("case", "section", "symbol"), [
    ("01-laravel-injected", "endpoints.request", r"Case01\Entry::run"),
    ("05-guzzle-transport", "endpoints.request", r"Case05\Entry::run"),
    ("10-separate-helpers", "required_headers", r"Case10\Entry::send"),
    ("31-header-on-other-endpoint", "required_headers", r"Case31\Entry::run"),
    ("35-guard-on-other-request", "endpoints.request", r"Case35\Entry::run"),
    ("36-nested-in-correct-body", "endpoints.request", r"Case36\Entry::run"),
])
def test_compiled_plan_pins_implementation_to_the_consuming_call(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
    case: str,
    section: str,
    symbol: str,
) -> None:
    spec, cap, matrix = cases[case]
    ids = sections(matrix)
    rid = ids[section]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    assert plan == compile_reviewed_plan(candidate(), facts)
    review = plan.plan_review
    assert review is not None
    disposition = next(row for row in review.dispositions if row.requirement_id == rid)
    assert disposition.kind == "implementation"
    step = next(row for row in review.steps if row.step_id == disposition.step_id)
    scope = next(row for row in step.scope if row.requirement_id == rid)
    handoff = review.operation_evidence[rid]
    [call] = handoff.calls
    assert scope.file_path == call.call_source.file_path == "Case.php"
    assert scope.symbol.endswith(symbol)
    assert scope.symbol == call.call_source.symbol_name
    assert scope.evidence_id == call.capability_id
    assert call.target == "https://orders.example.test/v2/orders"
    assert handoff.operation == "POST /v2/orders"
    assert call.behavioral_verification == "unverified"
    if case == "35-guard-on-other-request":
        assert call.validation_guards == []
    if section == "required_headers":
        assert any("X-Store-ID" in check.expected_result for check in step.checks)
    else:
        assert any("documented constraints" in check.expected_result for check in step.checks)
    covered_ids = {
        row.requirement_id for row in matrix.items if row.status == "already_implemented"
    }
    assert not covered_ids & {row.requirement_id for row in review.dispositions}
    assert "Runtime behavior remains unverified" in plan.current_capabilities_summary


@pytest.mark.parametrize("case", [
    "06-unknown-receiver", "12-public-no-verified-caller", "14-dynamic-helper-method",
    "17-two-local-helpers", "20-conditional-host", "22-operation-in-one-branch",
    "32-header-only-one-matching-call", "38-guard-only-first-call",
])
def test_unresolved_operation_cannot_enter_a_patch_step(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]], case: str
) -> None:
    spec, cap, matrix = cases[case]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    assert plan.plan_review is not None
    assert not plan.api_integration_steps
    assert all(
        row.kind == "investigation" and not row.step_id
        for row in plan.plan_review.dispositions
    )
    assert all(row.reason for row in plan.plan_review.dispositions)


def _wrong_method_matrix(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]], rules_version: str
) -> tuple[ServiceSpec, CapabilityMap, GapMatrix]:
    """Replay the same parsed fixture under an explicit response-evidence policy."""
    spec, cap, original = cases["33-payload-on-wrong-method"]
    matrix = GapMatcher(
        engine_version=original.engine_version, rules_version=rules_version,
    ).build_gap_matrix(
        service_spec_id=original.service_spec_id, service_spec_version=1,
        doc_bundle_hash=spec.doc_bundle_hash, spec=spec,
        capability_map_id=original.capability_map_id, capability_map_version=1,
        snapshot_hash=cap.snapshot_hash, capability_map=cap,
    )
    return spec, cap, matrix


def test_payload_uncertainty_does_not_remove_independent_response_scope(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    # 1.9 treated an unobserved status as a partial implementation.
    spec, cap, matrix = _wrong_method_matrix(cases, "gap-rules-1.9")
    response = next(row for row in matrix.items if row.category == "response_handling")
    assert (response.matching_rule_id, response.status) == (
        "RULE-RESP-UNOBSERVED", "partially_implemented",
    )
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    ids = sections(matrix)
    assert plan.plan_review is not None
    dispositions = {row.requirement_id: row for row in plan.plan_review.dispositions}
    assert dispositions[ids["endpoints.request"]].kind == "investigation"
    assert dispositions[ids["endpoints.responses"]].kind == "implementation"
    [step] = plan.api_integration_steps
    assert step.target_requirement_ids == [ids["endpoints.responses"]]


def test_rules_1_11_unverified_response_caller_requires_investigation(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    # Entry::run returns the POST response unchanged. The fixture has no consuming
    # caller, so neither a response edit nor a human deferral has supporting evidence.
    spec, cap, matrix = _wrong_method_matrix(cases, "gap-rules-1.11")
    response = next(row for row in matrix.items if row.category == "response_handling")
    assert (response.matching_rule_id, response.status) == (
        "RULE-RESP-CALLER-UNVERIFIED", "requires_investigation",
    )
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    ids = sections(matrix)
    assert plan.plan_review is not None
    dispositions = {row.requirement_id: row for row in plan.plan_review.dispositions}
    assert set(dispositions) == {ids["endpoints.request"], ids["endpoints.responses"]}
    assert all(row.kind == "investigation" and row.step_id is None for row in dispositions.values())
    reason = dispositions[response.requirement_id].reason
    assert "POST /v2/orders" in reason and "HTTP 201" in reason
    assert not plan.api_integration_steps and not plan.plan_review.steps
    assert not plan.plan_review.approved_deferrals


def test_missing_nested_fields_remain_distinct_from_call_mapping(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, matrix = cases["37-nested-in-unrelated-data"]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    rid = sections(matrix)["endpoints.request"]
    assert plan.plan_review is not None
    evidence = plan.plan_review.operation_evidence[rid]
    assert evidence.missing_payload_fields == ["item.quantity", "item.sku"]
    [call] = evidence.calls
    assert call.mapping == "verified" and call.payload_paths == ["item"]
    assert any("item.quantity" in rule for rule in evidence.documented_constraints)


def test_fully_mapped_documented_operation_does_not_create_work(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, original = cases["01-laravel-injected"]
    [endpoint] = spec.endpoints
    # This contract requires the mapped method and header only.
    spec = spec.model_copy(update={
        "endpoints": [endpoint.model_copy(update={"request_body": None, "responses": []})],
    })
    matrix = GapMatcher(
        engine_version=original.engine_version, rules_version=original.rules_version,
    ).build_gap_matrix(
        service_spec_id="transport-only", service_spec_version=1, doc_bundle_hash="b" * 64,
        spec=spec, capability_map_id="transport-only", capability_map_version=1,
        snapshot_hash=cap.snapshot_hash, capability_map=cap,
    )
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    plan = compile_reviewed_plan(candidate(), facts)
    assert plan.plan_review is not None
    assert not plan.api_integration_steps
    ids = sections(matrix)
    assert all(
        plan.plan_review.operation_evidence[ids[section]].gap_status == "already_implemented"
        for section in ("endpoints", "required_headers")
    )
    assert all(
        call.behavioral_verification == "unverified"
        for row in plan.plan_review.operation_evidence.values() for call in row.calls
    )


def test_review_loop_records_investigations_and_stops_without_patchable_work(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, matrix = cases["17-two-local-helpers"]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    context = build_secure_planning_context(
        integration_title="Orders", integration_goal="Integrate orders", spec=spec,
        capability_map=cap, gap_matrix=matrix, repo_manifest_files=["Case.php"],
    )
    ungrounded_step = PlanStepDraft(
        step_id="STEP-01", step_order=1, title="Patch the first helper",
        description="Choose a helper before its dispatch has been verified.",
        target_requirement_ids=[sections(matrix)["endpoints"]],
        affected_files=["Case.php"], acceptance_criteria=["Run the order test."],
    )
    for steps in ([], [ungrounded_step]):
        ledger = MemoryLedger()
        draft = candidate().model_copy(update={
            "api_integration_steps": steps,
            "deferral_proposals": [ProviderDeferralProposal(
                requirement_id=sections(matrix)["endpoints"],
                reason="Defer the unknown dispatch.",
                decision_key="auth_scheme_mismatch",
            )],
        })
        provider = MockAIProvider(scripted_responses=[draft.model_dump_json(), '{"findings":[]}'])
        with pytest.raises(ReviewStoppedError, match="requires human investigation"):
            coordinate_plan_review(
                provider=provider, settings=Settings(_env_file=None), facts=facts,
                compile_plan=lambda raw: compile_reviewed_plan(raw, facts),
                template=build_default_prompt_registry().get("integration_plan_draft"),
                context=context, check_abort=lambda: None, ledger=ledger,
            )
        assert len(ledger.calls) == 2
        recorded = IntegrationPlanDraft.model_validate(ledger.results[1]["compiled_plan"])
        assert recorded.plan_review is not None and not recorded.api_integration_steps
        assert all(row.kind == "investigation" for row in recorded.plan_review.dispositions)
        assert ledger.results[1]["raw_quality"]["unsupported_deferral"] == 1
        if steps:
            assert ledger.results[1]["raw_quality"]["unsupported_scope"] >= 1


def test_critic_and_digest_bind_call_evidence_and_authenticated_deferral(
    cases: dict[str, tuple[ServiceSpec, CapabilityMap, GapMatrix]],
) -> None:
    spec, cap, matrix = cases["12-public-no-verified-caller"]
    facts = build_plan_facts(spec, matrix, cap, {"Case.php"})
    rid = sections(matrix)["endpoints"]
    decision = ApprovedPlanDeferral(
        requirement_id=rid, actor_id=UUID(int=1), reason="Product owner deferred this feature.",
    )
    plan = compile_reviewed_plan(candidate(), facts, trusted_deferrals=(decision,))
    assert plan.plan_review is not None
    assert next(row for row in plan.plan_review.dispositions if row.requirement_id == rid).kind == (
        "deferred"
    )
    assert not plan.api_integration_steps
    packet = project_review(candidate(), plan, facts)
    assert rid in packet.unresolved_operations
    forged = packet.model_copy(
        update={"dispositions": {**packet.dispositions, rid: "implementation"}}
    )
    assert any(
        row.kind == "unsupported_scope" and row.severity == "blocking" and row.requirement_id == rid
        for row in inspect_packet(forged)
    )
    changed = plan.model_copy(deep=True)
    assert changed.plan_review is not None
    changed.plan_review.operation_evidence[rid].calls[0].mapping = "verified"
    assert compute_plan_content_hash(changed.model_dump(mode="json")) != compute_plan_content_hash(
        plan.model_dump(mode="json")
    )
    with pytest.raises(AIProvenanceError, match="pinned GapMatrix"):
        validate_plan_review(changed, facts, trusted_deferrals=(decision,))
    context = build_secure_planning_context(
        integration_title="Probe", integration_goal="Create order",
        spec=spec, capability_map=cap, gap_matrix=matrix, repo_manifest_files=["Case.php"],
    )
    call = plan.plan_review.operation_evidence[rid].calls[0]
    assert call.call_site_id in context.user_content
    assert '"behavioral_verification": "unverified"' in context.user_content
