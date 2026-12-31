"""Strict Pydantic schemas for bounded AI structured outputs and run telemetry (Phase 4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

from app.schemas.capability_map import OutboundFlowAnchor, OutboundOperationEvidence

GapStatus = Literal[
    "optional_unselected",
    "already_implemented",
    "partially_implemented",
    "missing",
    "conflicting_implementation",
    "requires_investigation",
    "undetermined",
]

PlanStatus = Literal[
    "ready_for_review",
    "superseded",
    "stale",
    "invalid",
    "awaiting_approval",
    "approved",
    "rejected",
    "changes_requested",
]

PlanDecisionType = Literal["approved", "rejected", "changes_requested"]

EpistemicStatus = Literal[
    "verified_fact",
    "inferred_from_evidence",
    "assumption",
    "recommendation",
]


class GapSummaryAlignment(BaseModel):
    """Plan reference to a deterministic GapItem (cannot alter authoritative GapStatus)."""

    model_config = ConfigDict(extra="forbid")

    requirement_id: str = Field(min_length=1, max_length=64)
    deterministic_status: GapStatus
    planning_note: str = Field(min_length=1, max_length=600)
    epistemic_status: EpistemicStatus = "verified_fact"


class ArchitectureChangeDraft(BaseModel):
    """Proposed architectural modification traced to requirements and source evidence."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=1000)
    requirement_ids: list[str] = Field(min_length=1)
    doc_source_ids: list[str] = Field(default_factory=list)
    code_files: list[str] = Field(default_factory=list)
    epistemic_status: EpistemicStatus = "recommendation"


class ReferencedFileDraft(BaseModel):
    """Existing PHP repository file inspected and referenced by the plan."""

    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1, max_length=500)
    role: str = Field(min_length=1, max_length=300)
    reason: str = Field(min_length=1, max_length=600)


class ProposedFileChangeDraft(BaseModel):
    """Proposed file creation or modification inside the integration plan."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["create", "modify"]
    file_path: str = Field(min_length=1, max_length=500)
    component_role: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1, max_length=800)
    requirement_ids: list[str] = Field(min_length=1)
    epistemic_status: EpistemicStatus = "recommendation"


class PlanStepDraft(BaseModel):
    """Single dependency-ordered implementation step inside the AI plan draft."""

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(min_length=1, max_length=64)
    step_order: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=1200)
    depends_on: list[str] = Field(default_factory=list)
    target_requirement_ids: list[str] = Field(min_length=1)
    affected_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    doc_source_ids: list[str] = Field(default_factory=list)
    epistemic_status: EpistemicStatus = "recommendation"


class AuthSecurityDraft(BaseModel):
    """Authentication and secret-handling requirement (config key names only; never values)."""

    model_config = ConfigDict(extra="forbid")

    requirement_id: str = Field(min_length=1, max_length=64)
    mechanism: str = Field(min_length=1, max_length=200)
    config_keys_only: list[str] = Field(default_factory=list)
    implementation_notes: str = Field(min_length=1, max_length=800)
    epistemic_status: EpistemicStatus = "verified_fact"


class EndpointMappingDraft(BaseModel):
    """Structured request/response mapping entry anchored to a GapItem requirement."""

    model_config = ConfigDict(extra="forbid")

    requirement_id: str = Field(min_length=1, max_length=64)
    method: str = Field(min_length=1, max_length=16)
    path: str = Field(min_length=1, max_length=400)
    request_fields: list[str] = Field(default_factory=list)
    response_fields: list[str] = Field(default_factory=list)
    mapping_notes: str = Field(min_length=1, max_length=800)
    epistemic_status: EpistemicStatus = "inferred_from_evidence"


class ErrorRetryDraft(BaseModel):
    """Error mapping, retry policy, and idempotency recommendation."""

    model_config = ConfigDict(extra="forbid")

    scope: str = Field(min_length=1, max_length=200)
    status_codes: list[str] = Field(default_factory=list)
    retry_policy: str = Field(min_length=1, max_length=500)
    idempotency_strategy: str = Field(min_length=1, max_length=500)
    requirement_ids: list[str] = Field(default_factory=list)
    epistemic_status: EpistemicStatus = "recommendation"


class DatabaseChangeDraft(BaseModel):
    """Explicit database or persistence migration proposal (or none_required)."""

    model_config = ConfigDict(extra="forbid")

    change_type: Literal["none_required", "migration", "model_update"]
    target: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=600)
    epistemic_status: EpistemicStatus = "recommendation"


class TestingStrategyDraft(BaseModel):
    """Verification plan for unit, mock integration, contract, and regression checks."""

    model_config = ConfigDict(extra="forbid")

    framework_test_runner: str = Field(min_length=1, max_length=100)
    unit_tests: list[str] = Field(default_factory=list)
    mock_integration_tests: list[str] = Field(default_factory=list)
    contract_checks: list[str] = Field(default_factory=list)
    regression_scope: list[str] = Field(default_factory=list)


class RiskDependencyDraft(BaseModel):
    """Identified technical risk or external dependency."""

    model_config = ConfigDict(extra="forbid")

    risk: str = Field(min_length=1, max_length=400)
    severity: Literal["low", "medium", "high", "critical"]
    mitigation: str = Field(min_length=1, max_length=600)
    related_requirement_ids: list[str] = Field(default_factory=list)


class OpenQuestionDraft(BaseModel):
    """Explicit clarification request raised when evidence is ambiguous or missing."""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=600)
    why_needed: str = Field(min_length=1, max_length=600)
    related_requirement_id: str | None = Field(default=None, max_length=64)
    blocking: bool = True


class ComplexityEstimateDraft(BaseModel):
    """Qualified implementation complexity estimate."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["low", "medium", "high", "very_high"]
    estimated_person_days_range: str = Field(min_length=1, max_length=64)
    is_estimate: Literal[True] = True
    estimate_disclaimer: str = Field(
        default=(
            "Advisory estimate only; subject to developer verification and environment constraints."
        ),
        min_length=10,
        max_length=400,
    )


class RequirementDisposition(BaseModel):
    """One authoritative outcome per actionable requirement."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    kind: Literal["implementation", "investigation", "deferral_proposed", "deferred"]
    step_id: str | None = Field(default=None, min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=1000)


class ApprovedPlanDeferral(BaseModel):
    """Server-owned record of an explicit human scope decision."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    actor_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=1000)


class PlanDeferralRequest(BaseModel):
    """A reasoned deferral request, without any claimed actor identity."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=1000)


class ProviderDeferralProposal(PlanDeferralRequest):
    """A provider can cite a pinned decision but cannot supply decision evidence."""

    decision_key: str | None = Field(default=None, max_length=128, exclude_if=lambda v: v is None)


class PlanFileScope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    file_path: str = Field(min_length=1, max_length=500)
    action: Literal["modify", "create"]
    symbol: str = Field(min_length=1, max_length=320)
    evidence_id: str = Field(min_length=1, max_length=500)


class PlanBehaviorCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    assertions: list[str] = Field(min_length=1, max_length=300)
    scenario: str = Field(min_length=1, max_length=1000)
    expected_result: str = Field(min_length=1, max_length=1000)


class SupportingTestScope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: str = Field(min_length=1, max_length=64)
    file_path: str = Field(min_length=1, max_length=240)
    action: Literal["modify", "create"]
    test_class: str = Field(min_length=1, max_length=240)
    test_methods: list[str] = Field(min_length=1, max_length=50)
    acceptance_by_method: dict[str, Annotated[str, Field(min_length=1, max_length=1000)]] = Field(
        min_length=1, max_length=50
    )
    reason: str = Field(min_length=1, max_length=600)


class DeveloperGuidance(BaseModel):
    """Server-derived instructions. Related files and examples confer no patch authority."""

    model_config = ConfigDict(extra="forbid")
    operation: str
    current: list[str]
    source_lines: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    request_examples: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    related: list[str]
    instructions: list[str]
    examples: list[str]
    responses: list[str]
    authentication: str
    testing: list[str]


class PlanStepReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    step_id: str = Field(min_length=1, max_length=64)
    scope: list[PlanFileScope] = Field(min_length=1)
    checks: list[PlanBehaviorCheck] = Field(min_length=1)
    guidance: dict[str, DeveloperGuidance] = Field(default_factory=dict, exclude_if=lambda x: not x)
    supporting_tests: list[SupportingTestScope] = Field(
        default_factory=list, exclude_if=lambda scopes: not scopes
    )


class PlanRequirementEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    prerequisite_id: str
    basis: Literal["outbound_operation", "response_status", "success_continuation"]


class PlanOperationHandoff(BaseModel):
    """Pinned operation evidence and outstanding contract work for one requirement."""

    model_config = ConfigDict(extra="forbid")

    operation: str
    operation_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    gap_status: GapStatus
    calls: list[OutboundOperationEvidence]
    missing_payload_fields: list[str] = Field(default_factory=list)
    payload_sources: dict[str, dict[str, list[OutboundFlowAnchor]]] = Field(default_factory=dict)
    documented_constraints: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)


class PlanReviewRecord(BaseModel):
    """Deterministically validated review data stored inside the hashed plan JSON."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    dispositions: list[RequirementDisposition]
    steps: list[PlanStepReview]
    prerequisites: list[PlanRequirementEdge]
    approved_deferrals: list[ApprovedPlanDeferral] = Field(default_factory=list)
    analysis_notes: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    operation_evidence: dict[str, PlanOperationHandoff] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class AIPlanReviewSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["passed"]
    calls: int = Field(ge=2, le=6)
    refinements: int = Field(ge=0, le=2)
    reserved_tokens: int = Field(ge=1)
    suggestions: int = Field(ge=0)
    blocking_findings: Literal[0] = 0
    critic_prompt_version: str


class IntegrationPlanDraft(BaseModel):
    """Strict 15-section structured output schema validated from AI providers."""

    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(min_length=1, max_length=2000)
    current_capabilities_summary: str = Field(min_length=1, max_length=2000)
    identified_gaps_summary: list[GapSummaryAlignment] = Field(default_factory=list)
    architecture_changes: list[ArchitectureChangeDraft] = Field(default_factory=list)
    existing_files_to_reference: list[ReferencedFileDraft] = Field(default_factory=list)
    proposed_file_changes: list[ProposedFileChangeDraft] = Field(default_factory=list)
    api_integration_steps: list[PlanStepDraft]
    auth_and_security_requirements: list[AuthSecurityDraft] = Field(default_factory=list)
    request_response_mappings: list[EndpointMappingDraft] = Field(default_factory=list)
    error_handling_and_retries: list[ErrorRetryDraft] = Field(default_factory=list)
    database_changes: list[DatabaseChangeDraft] = Field(default_factory=list)
    testing_strategy: TestingStrategyDraft
    risks_and_dependencies: list[RiskDependencyDraft] = Field(default_factory=list)
    open_questions: list[OpenQuestionDraft] = Field(default_factory=list)
    complexity_estimate: ComplexityEstimateDraft
    deferral_proposals: list[ProviderDeferralProposal] = Field(
        default_factory=list, max_length=100, exclude_if=lambda value: not value
    )
    plan_review: PlanReviewRecord | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    ai_review: AIPlanReviewSummary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def require_steps_for_legacy_draft(self, info: ValidationInfo) -> Self:
        operation_aware = bool(info.context and info.context.get("allow_investigation_only"))
        if self.plan_review is None and not self.api_integration_steps and not operation_aware:
            raise ValueError("A legacy plan draft requires at least one implementation step.")
        return self


class AiPlanRunSummary(BaseModel):
    """Serialized safe observability metadata for an `ai_plan_runs` record."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    workspace_id: uuid.UUID
    case_id: uuid.UUID
    gap_matrix_id: uuid.UUID
    gap_matrix_version: int
    gap_input_fingerprint: str
    created_by_job_id: uuid.UUID | None
    provider: str
    model_name: str
    prompt_template_id: str
    prompt_template_version: str
    status: Literal["started", "succeeded", "failed"]
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: Decimal | None
    latency_ms: int
    validation_attempts: int
    context_truncated: bool
    error_category: str | None
    error_message_safe: str | None
    integration_plan_id: uuid.UUID | None = None
    integration_plan_version: int | None = None
    created_at: datetime
    completed_at: datetime | None


class GeneratePlanRequest(BaseModel):
    """Optional configuration payload for `POST /integrations/{case_id}/plans`."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=5)
    prompt_template_version: str | None = Field(default=None, max_length=32)
    human_deferrals: list[PlanDeferralRequest] = Field(default_factory=list, max_length=100)
    expected_gap_input_fingerprint: str | None = Field(default=None, min_length=64, max_length=64)
    implementation_targets: list[str] = Field(default_factory=list, max_length=50)
    supporting_tests: list[SupportingTestScope] = Field(default_factory=list, max_length=25)


class PlanStepResponse(BaseModel):
    """Serialized normalized step inside a persisted IntegrationPlan."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    plan_id: uuid.UUID
    case_id: uuid.UUID
    step_id: str
    step_order: int
    title: str
    description: str
    depends_on_json: list[str]
    target_requirement_ids_json: list[str]
    affected_files_json: list[str]
    acceptance_criteria_json: list[str]
    doc_source_ids_json: list[str]
    epistemic_status: EpistemicStatus
    created_at: datetime


class PlanStepCommentRequest(BaseModel):
    """Structured per-step reviewer comment recorded inside a PlanApproval ledger entry."""

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(min_length=1, max_length=64)
    comment: str = Field(min_length=1, max_length=1000)


class PlanSubmitRequest(BaseModel):
    """Optional metadata for `POST /integrations/{case_id}/plans/{version}/submit`."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=600)


class PlanDecisionRequest(BaseModel):
    """Human review payload for `POST /integrations/{case_id}/plans/{version}/decisions`."""

    model_config = ConfigDict(extra="forbid")

    decision: PlanDecisionType
    reason: str | None = Field(default=None, max_length=2000)
    step_comments: list[PlanStepCommentRequest] = Field(default_factory=list, max_length=50)
    expected_plan_content_hash: str | None = Field(default=None, max_length=64)


class PlanApprovalResponse(BaseModel):
    """Immutable PlanApproval ledger entry with current-input applicability flag."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    workspace_id: uuid.UUID
    case_id: uuid.UUID
    plan_id: uuid.UUID
    plan_version: int
    plan_content_hash: str
    gap_matrix_id: uuid.UUID
    gap_matrix_version: int
    gap_input_fingerprint: str
    service_spec_fingerprint: str
    doc_bundle_hash: str
    snapshot_hash: str
    approval_digest: str
    decision: PlanDecisionType
    decided_by: uuid.UUID
    decision_reason: str | None
    step_comments_json: list[dict[str, str]]
    submitted_by: uuid.UUID | None
    submitted_at: datetime | None
    submission_correlation_id: str | None
    decision_correlation_id: str | None
    idempotency_key: str | None
    decided_at: datetime
    applicable_to_current_inputs: bool = False


class PlanDecisionListResponse(BaseModel):
    """Chronological immutable approval decision history for a plan version."""

    model_config = ConfigDict(extra="forbid")

    items: list[PlanApprovalResponse]
    total: int
    plan_version: int
    plan_status: PlanStatus
    approval_applicable_to_current_inputs: bool


class IntegrationPlanSummary(BaseModel):
    """Metadata summary returned for `GET /integrations/{case_id}/plans`."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    workspace_id: uuid.UUID
    case_id: uuid.UUID
    version: int
    gap_matrix_id: uuid.UUID
    gap_matrix_version: int
    service_spec_id: uuid.UUID
    service_spec_version: int
    capability_map_id: uuid.UUID
    capability_map_version: int
    gap_input_fingerprint: str
    service_spec_fingerprint: str
    doc_bundle_hash: str
    snapshot_hash: str
    ai_plan_run_id: uuid.UUID | None
    created_by_job_id: uuid.UUID | None
    provider: str
    model_name: str
    prompt_template_id: str
    prompt_template_version: str
    primary_framework: str
    status: PlanStatus
    is_current: bool
    is_stale: bool = False
    submitted_by: uuid.UUID | None = None
    submitted_at: datetime | None = None
    submission_correlation_id: str | None = None
    latest_decision: PlanDecisionType | None = None
    latest_decision_by: uuid.UUID | None = None
    latest_decision_at: datetime | None = None
    latest_decision_reason: str | None = None
    approval_applicable_to_current_inputs: bool = False
    executive_summary: str
    steps_count: int
    open_questions_count: int
    generated_at: datetime
    created_at: datetime
    updated_at: datetime


class IntegrationPlanListResponse(BaseModel):
    """Paginated version history for IntegrationPlans on a case."""

    model_config = ConfigDict(extra="forbid")

    items: list[IntegrationPlanSummary]
    total: int
    limit: int
    offset: int
    current_version: int | None = None


class IntegrationPlanResponse(BaseModel):
    """Full versioned IntegrationPlan returned by `GET /integrations/{case_id}/plans/{version}`."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    workspace_id: uuid.UUID
    case_id: uuid.UUID
    version: int
    gap_matrix_id: uuid.UUID
    gap_matrix_version: int
    service_spec_id: uuid.UUID
    service_spec_version: int
    capability_map_id: uuid.UUID
    capability_map_version: int
    gap_input_fingerprint: str
    service_spec_fingerprint: str
    doc_bundle_hash: str
    snapshot_hash: str
    plan_content_hash: str
    ai_plan_run_id: uuid.UUID | None
    created_by_job_id: uuid.UUID | None
    provider: str
    model_name: str
    prompt_template_id: str
    prompt_template_version: str
    primary_framework: str
    status: PlanStatus
    is_current: bool
    is_stale: bool = False
    submitted_by: uuid.UUID | None = None
    submitted_at: datetime | None = None
    submission_correlation_id: str | None = None
    latest_decision: PlanDecisionType | None = None
    latest_decision_by: uuid.UUID | None = None
    latest_decision_at: datetime | None = None
    latest_decision_reason: str | None = None
    approval_applicable_to_current_inputs: bool = False
    plan_json: IntegrationPlanDraft
    steps: list[PlanStepResponse]
    approvals: list[PlanApprovalResponse] = Field(default_factory=list)
    generated_at: datetime
    created_at: datetime
    updated_at: datetime
