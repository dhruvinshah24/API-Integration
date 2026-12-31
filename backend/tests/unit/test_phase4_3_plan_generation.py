"""Unit tests for Phase 4.3 plan DAG validation, provenance, and prompt safety."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from app.schemas.ai import IntegrationPlanDraft
from app.services.ai import (
    AIProvenanceError,
    AIRequest,
    AIResponse,
    AISchemaValidationError,
    MockAIProvider,
    build_default_prompt_registry,
    build_secure_planning_context,
    validate_ai_plan_draft,
    validate_plan_draft_structure_and_provenance,
)
from tests.unit.test_phase4_2_ai_infrastructure import _build_test_artifacts


def _sample_context_and_draft(*, with_unknowns: bool = False) -> tuple[Any, dict[str, Any]]:
    spec, cap, matrix = _build_test_artifacts()
    if with_unknowns:
        spec = spec.model_copy(update={"unknown_fields": ["webhooks"]})
    ctx = build_secure_planning_context(
        integration_title="DemoPay Integration",
        integration_goal="Implement refunds alongside existing payments route",
        spec=spec,
        capability_map=cap,
        gap_matrix=matrix,
    )
    tpl = build_default_prompt_registry().get("integration_plan_draft")
    resp = MockAIProvider().generate_structured_json(
        AIRequest(
            model="mock-planner-v1",
            system_instructions=tpl.system_instructions,
            user_content=ctx.user_content,
            output_schema=tpl.output_json_schema(),
            timeout_seconds=10.0,
        )
    )
    assert resp.parsed_json is not None
    return ctx, resp.parsed_json


def _validate_dict(payload: dict[str, Any], ctx: Any) -> IntegrationPlanDraft:
    raw = json.dumps(payload)
    return validate_ai_plan_draft(
        response=AIResponse(
            raw_text=raw,
            parsed_json=payload,
            provider="mock",
            model="mock-planner-v1",
            latency_ms=1,
        ),
        context=ctx,
        max_response_bytes=524_288,
    )


def test_plan_draft_has_all_15_required_sections_and_valid_dag() -> None:
    ctx, draft_dict = _sample_context_and_draft(with_unknowns=True)
    draft = _validate_dict(draft_dict, ctx)

    expected_fields = {
        "executive_summary",
        "current_capabilities_summary",
        "identified_gaps_summary",
        "architecture_changes",
        "existing_files_to_reference",
        "proposed_file_changes",
        "api_integration_steps",
        "auth_and_security_requirements",
        "request_response_mappings",
        "error_handling_and_retries",
        "database_changes",
        "testing_strategy",
        "risks_and_dependencies",
        "open_questions",
        "complexity_estimate",
    }
    assert set(draft.model_dump()) == expected_fields
    assert len(draft.api_integration_steps) >= 1
    assert draft.complexity_estimate.is_estimate is True
    assert draft.open_questions, "Missing/unknown items should produce explicit open_questions"


def test_validator_rejects_duplicate_step_id_duplicate_order_and_dependency_cycles() -> None:
    ctx, base_draft = _sample_context_and_draft()
    step_template = copy.deepcopy(base_draft["api_integration_steps"][0])
    req_id = step_template["target_requirement_ids"][0]

    # Duplicate step_id rejected
    dup_id = copy.deepcopy(base_draft)
    step2 = copy.deepcopy(step_template)
    step2["step_order"] = 99
    dup_id["api_integration_steps"] = [step_template, step2]
    with pytest.raises(AIProvenanceError, match="duplicate step_id"):
        _validate_dict(dup_id, ctx)

    # Duplicate step_order rejected
    dup_order = copy.deepcopy(base_draft)
    step2_order = copy.deepcopy(step_template)
    step2_order["step_id"] = "STEP-99"
    dup_order["api_integration_steps"] = [step_template, step2_order]
    with pytest.raises(AIProvenanceError, match="duplicate step_order"):
        _validate_dict(dup_order, ctx)

    # Unknown dependency step_id rejected
    missing_dep = copy.deepcopy(base_draft)
    missing_dep["api_integration_steps"] = [
        {
            **step_template,
            "step_id": "STEP-01",
            "step_order": 1,
            "depends_on": ["STEP-NONEXISTENT"],
        }
    ]
    with pytest.raises(AIProvenanceError, match="unknown dependency"):
        _validate_dict(missing_dep, ctx)

    # Self-dependency rejected
    self_dep = copy.deepcopy(base_draft)
    self_dep["api_integration_steps"] = [
        {**step_template, "step_id": "STEP-01", "step_order": 1, "depends_on": ["STEP-01"]}
    ]
    with pytest.raises(AIProvenanceError, match="depend on itself"):
        _validate_dict(self_dep, ctx)

    # Multi-step dependency cycle rejected
    cyclic = copy.deepcopy(base_draft)
    cyclic["api_integration_steps"] = [
        {
            "step_id": "STEP-01",
            "step_order": 1,
            "title": "Step 1",
            "description": "First step",
            "depends_on": ["STEP-02"],
            "target_requirement_ids": [req_id],
            "affected_files": [],
            "acceptance_criteria": ["Check 1"],
            "doc_source_ids": [],
            "epistemic_status": "recommendation",
        },
        {
            "step_id": "STEP-02",
            "step_order": 2,
            "title": "Step 2",
            "description": "Second step",
            "depends_on": ["STEP-01"],
            "target_requirement_ids": [req_id],
            "affected_files": [],
            "acceptance_criteria": ["Check 2"],
            "doc_source_ids": [],
            "epistemic_status": "recommendation",
        },
    ]
    with pytest.raises(AIProvenanceError, match="cycle"):
        _validate_dict(cyclic, ctx)


def test_validator_rejects_excessive_nesting_duplicate_gap_summary_and_inline_secrets() -> None:
    ctx, base_draft = _sample_context_and_draft()

    # Duplicate requirement_id in identified_gaps_summary rejected
    dup_gap = copy.deepcopy(base_draft)
    first_item = copy.deepcopy(dup_gap["identified_gaps_summary"][0])
    dup_gap["identified_gaps_summary"].append(first_item)
    with pytest.raises(AIProvenanceError, match="duplicated requirement_id"):
        _validate_dict(dup_gap, ctx)

    # Inline Bearer secret rejected anywhere in draft
    bearer_leak = copy.deepcopy(base_draft)
    bearer_leak["executive_summary"] = (
        "Call API with Authorization: Bearer supersecrettokenvalue12345"
    )
    with pytest.raises(AIProvenanceError, match="credential|secret|private key"):
        _validate_dict(bearer_leak, ctx)

    # Inline api_key assignment rejected
    assignment_leak = copy.deepcopy(base_draft)
    assignment_leak["api_integration_steps"][0]["description"] = "Set api_key=myverysecretvalue9988"
    with pytest.raises(AIProvenanceError, match="credential|secret|private key"):
        _validate_dict(assignment_leak, ctx)

    # Excessive nesting depth rejected
    nested: dict[str, Any] = copy.deepcopy(base_draft)
    cursor: dict[str, Any] = nested
    for _ in range(12):
        child: dict[str, Any] = {}
        cursor["deep"] = child
        cursor = child
    with pytest.raises(AISchemaValidationError, match="nesting depth"):
        _validate_dict(nested, ctx)

    # Direct call to validate_plan_draft_structure_and_provenance validates cleanly
    validated_model = _validate_dict(base_draft, ctx)
    assert (
        validate_plan_draft_structure_and_provenance(
            draft=validated_model,
            valid_requirement_ids=ctx.valid_requirement_ids,
            expected_gap_statuses=ctx.expected_gap_statuses,
            valid_doc_source_ids=ctx.valid_doc_source_ids,
            valid_repo_files=ctx.valid_repo_files,
        )
        == validated_model
    )
