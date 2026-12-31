"""Unit tests for Phase 4.4 canonical approval digest, content hashing, and schemas."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.planning import PlanDecisionRequest, PlanStepCommentRequest
from app.services.policy import compute_approval_digest, compute_plan_content_hash


def test_plan_content_hash_is_key_order_independent() -> None:
    payload_a = {
        "executive_summary": "Add DemoPay refunds",
        "complexity_estimate": {"level": "medium", "is_estimate": True},
        "api_integration_steps": [
            {"step_id": "STEP-01", "step_order": 1, "depends_on": []},
            {"step_id": "STEP-02", "step_order": 2, "depends_on": ["STEP-01"]},
        ],
    }
    payload_b = {
        "api_integration_steps": [
            {"depends_on": [], "step_order": 1, "step_id": "STEP-01"},
            {"step_order": 2, "depends_on": ["STEP-01"], "step_id": "STEP-02"},
        ],
        "complexity_estimate": {"is_estimate": True, "level": "medium"},
        "executive_summary": "Add DemoPay refunds",
    }

    hash_a = compute_plan_content_hash(payload_a)
    hash_b = compute_plan_content_hash(payload_b)
    assert hash_a == hash_b
    assert len(hash_a) == 64

    payload_modified = {**payload_a, "executive_summary": "Modified summary"}
    assert compute_plan_content_hash(payload_modified) != hash_a


def _digest(
    *,
    plan_version: int = 1,
    plan_content_hash: str = "a" * 64,
    gap_matrix_version: int = 2,
    gap_input_fingerprint: str = "b" * 64,
    service_spec_fingerprint: str = "c" * 64,
    doc_bundle_hash: str = "d" * 64,
    snapshot_hash: str = "e" * 64,
) -> str:
    return compute_approval_digest(
        case_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        workspace_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        plan_id=uuid.UUID("33333333-3333-3333-3333-333333333333"),
        plan_version=plan_version,
        plan_content_hash=plan_content_hash,
        gap_matrix_id=uuid.UUID("44444444-4444-4444-4444-444444444444"),
        gap_matrix_version=gap_matrix_version,
        gap_input_fingerprint=gap_input_fingerprint,
        service_spec_version=1,
        service_spec_fingerprint=service_spec_fingerprint,
        doc_bundle_hash=doc_bundle_hash,
        capability_map_version=1,
        snapshot_hash=snapshot_hash,
    )


def test_approval_digest_binds_all_versions_and_hashes_deterministically() -> None:
    d1 = _digest()
    d2 = _digest()
    assert d1 == d2
    assert len(d1) == 64

    mutated_cases: list[dict[str, Any]] = [
        {"plan_version": 2},
        {"plan_content_hash": "f" * 64},
        {"gap_matrix_version": 3},
        {"gap_input_fingerprint": "9" * 64},
        {"service_spec_fingerprint": "8" * 64},
        {"doc_bundle_hash": "7" * 64},
        {"snapshot_hash": "6" * 64},
    ]
    for patch in mutated_cases:
        assert _digest(**patch) != d1


def test_plan_decision_request_schema_strictness() -> None:
    ok = PlanDecisionRequest(
        decision="changes_requested",
        reason="Clarify idempotency header format.",
        step_comments=[PlanStepCommentRequest(step_id="STEP-01", comment="Check docs")],
    )
    assert ok.decision == "changes_requested"

    with pytest.raises(ValidationError):
        PlanDecisionRequest.model_validate(
            {"decision": "approved", "unexpected": "forbidden"}
        )

    with pytest.raises(ValidationError):
        PlanDecisionRequest.model_validate({"decision": "auto_execute"})
