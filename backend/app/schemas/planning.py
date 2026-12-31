"""Strict Pydantic schemas for deterministic GapMatrix analysis and API contracts (Phase 4.1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.ai import (
    EpistemicStatus,
    GapStatus,
    GeneratePlanRequest,
    IntegrationPlanDraft,
    IntegrationPlanListResponse,
    IntegrationPlanResponse,
    IntegrationPlanSummary,
    PlanApprovalResponse,
    PlanDecisionListResponse,
    PlanDecisionRequest,
    PlanDecisionType,
    PlanStatus,
    PlanStepCommentRequest,
    PlanStepResponse,
    PlanSubmitRequest,
)
from app.schemas.capability_map import CodeEvidenceRef, ImplementationStatus
from app.schemas.capability_map import OutboundOperationEvidence as OutboundOperationEvidence
from app.schemas.documentation import ConflictRecord, EvidenceRef, FactConfidence

__all__ = [
    "EpistemicStatus",
    "GapAnalysisRequest",
    "GapAnalysisStatus",
    "GapEvidenceRef",
    "GapItem",
    "GapMatrix",
    "GapMatrixResponse",
    "GapStatus",
    "GapSummaryCounts",
    "GeneratePlanRequest",
    "IntegrationPlanDraft",
    "IntegrationPlanListResponse",
    "IntegrationPlanResponse",
    "IntegrationPlanSummary",
    "MatchedCapabilityRef",
    "PlanApprovalResponse",
    "PlanDecisionListResponse",
    "PlanDecisionRequest",
    "PlanDecisionType",
    "PlanStatus",
    "PlanStepCommentRequest",
    "PlanStepResponse",
    "PlanSubmitRequest",
    "RequirementCategory",
    "RiskLevel",
    "ServiceSpecFactRef",
]

RequirementCategory = Literal[
    "endpoint",
    "authentication",
    "request_payload",
    "http_header",
    "request_parameter",
    "response_handling",
    "rate_limit",
    "pagination",
    "error_handling",
    "webhook",
    "operational_constraint",
    "persistence_prereq",
    "configuration",
]

RiskLevel = Literal["low", "medium", "high", "critical"]
GapAnalysisStatus = Literal["valid", "stale", "invalid"]


class GapEvidenceRef(BaseModel):
    """Normalized traceability link referencing a documentation source or repository code span."""

    model_config = ConfigDict(extra="forbid")

    source_kind: Literal["documentation", "code"]
    source_id: str
    location: str
    symbol_or_path: str | None = None
    confidence: FactConfidence
    excerpt: str | None = Field(default=None, max_length=400)


class ServiceSpecFactRef(BaseModel):
    """Canonical ServiceSpec requirement fact derived from Phase 2 documentation."""

    model_config = ConfigDict(extra="forbid")

    spec_section: str
    fact_key: str
    summary: str
    details_json: dict[str, Any] = Field(default_factory=dict)
    confidence: FactConfidence


class MatchedCapabilityRef(BaseModel):
    """Reference to an observed CapabilityMap capability matched during gap analysis."""

    model_config = ConfigDict(extra="forbid")

    capability_id: str
    capability_section: str
    symbol_or_path: str
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    match_signals: list[str] = Field(default_factory=list)


class GapItem(BaseModel):
    """Single deterministic comparison record pairing a ServiceSpec requirement vs code."""

    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    requirement_description: str
    category: RequirementCategory
    service_spec_fact: ServiceSpecFactRef
    doc_evidence: list[EvidenceRef] = Field(default_factory=list)
    matched_capabilities: list[MatchedCapabilityRef] = Field(default_factory=list)
    code_evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    evidence_refs: list[GapEvidenceRef] = Field(default_factory=list)
    status: GapStatus
    confidence: FactConfidence
    explanation: str
    risk_level: RiskLevel
    risk_or_impact: str
    recommended_next_action: str
    uncertainty_notes: list[str] = Field(default_factory=list)
    matching_rule_id: str
    outbound_operations: list[OutboundOperationEvidence] = Field(default_factory=list)

    @property
    def actionable(self) -> bool:
        return self.status not in {"already_implemented", "optional_unselected"}


class GapSummaryCounts(BaseModel):
    """Exact counts of GapItems across every GapStatus classification."""

    model_config = ConfigDict(extra="forbid")

    total_requirements: int = Field(default=0, ge=0)
    optional_unselected: int = Field(default=0, ge=0, exclude_if=lambda n: n == 0)
    already_implemented: int = Field(default=0, ge=0)
    partially_implemented: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    conflicting_implementation: int = Field(default=0, ge=0)
    requires_investigation: int = Field(default=0, ge=0)
    undetermined: int = Field(default=0, ge=0)


class GapMatrix(BaseModel):
    """Complete deterministic, evidence-backed GapMatrix comparing ServiceSpec vs CapabilityMap."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    engine_version: str = "gap-engine-1.0"
    rules_version: str = "gap-rules-1.0"
    service_spec_id: str
    service_spec_version: int = Field(ge=1)
    doc_bundle_hash: str
    capability_map_id: str
    capability_map_version: int = Field(ge=1)
    snapshot_hash: str
    primary_framework: str
    input_fingerprint: str
    analysis_status: GapAnalysisStatus = "valid"
    generated_at: datetime
    summary: GapSummaryCounts
    items: list[GapItem] = Field(default_factory=list)
    unresolved_doc_conflicts: list[ConflictRecord] = Field(default_factory=list)
    unknown_spec_fields: list[str] = Field(default_factory=list)
    coverage_limitations: list[str] = Field(default_factory=list)


class GapAnalysisRequest(BaseModel):
    """Optional configuration payload for `POST /integrations/{case_id}/gap-analysis`."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=5)


class GapMatrixResponse(BaseModel):
    """Serialized GapMatrix record returned by `GET /integrations/{case_id}/gaps`."""

    saved_design_job_id: uuid.UUID | None = None
    review_notes: tuple[str, ...] = ()

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    case_id: uuid.UUID
    service_spec_id: uuid.UUID
    capability_map_id: uuid.UUID
    created_by_job_id: uuid.UUID | None
    version: int
    service_spec_version: int
    capability_map_version: int
    doc_bundle_hash: str
    snapshot_hash: str
    engine_version: str
    rules_version: str
    input_fingerprint: str
    analysis_status: GapAnalysisStatus
    is_current: bool
    primary_framework: str
    summary: GapSummaryCounts
    matrix_json: GapMatrix
    total_items: int
    limit: int
    offset: int
    created_at: datetime
