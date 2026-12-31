"""Pydantic schemas for documentation intake, parsed sections, and ServiceSpec."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DocSourceType = Literal[
    "openapi_json",
    "openapi_yaml",
    "pdf",
    "postman_collection",
    "markdown",
    "html",
]
DocParseStatus = Literal[
    "uploaded",
    "parsing",
    "parsed",
    "needs_ocr_or_manual_review",
    "failed",
]
FactConfidence = Literal["documented", "inferred", "unknown"]


class EvidenceRef(BaseModel):
    """Source pointer tracing a ServiceSpec fact back to an uploaded or fetched artifact."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    filename: str
    format: DocSourceType
    schema_path: str | None = None
    page_number: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    anchor: str | None = None
    heading: str | None = None
    origin_kind: str | None = None
    origin_url: str | None = None
    extraction_method: str | None = None
    confidence: FactConfidence | None = None
    excerpt: str | None = Field(default=None, max_length=400)


class BaseUrlSpec(BaseModel):
    """Server base URL extracted from OpenAPI servers."""

    model_config = ConfigDict(extra="forbid")

    url: str
    description: str | None = None
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class AuthSchemeSpec(BaseModel):
    """Normalized API authentication scheme with source evidence."""

    model_config = ConfigDict(extra="forbid")

    name: str
    scheme_type: str
    location: str | None = None
    header_or_param_name: str | None = None
    scheme: str | None = None
    bearer_format: str | None = None
    description: str | None = None
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ParameterSpec(BaseModel):
    """Endpoint parameter (path, query, header, cookie)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    location: str
    form_csv: bool | None = Field(None, exclude_if=lambda x: x is None)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    required: bool = False
    schema_def: dict[str, Any] = Field(default_factory=dict)
    description: str | None = None
    confidence: FactConfidence = "documented"


class RequestBodySpec(BaseModel):
    """Request payload specification keyed by content type."""

    model_config = ConfigDict(extra="forbid")

    required: bool = False
    content_types: list[str] = Field(default_factory=list)
    schemas_by_content_type: dict[str, dict[str, Any]] = Field(default_factory=dict)
    description: str | None = None
    confidence: FactConfidence = "documented"


class ResponseSpec(BaseModel):
    """HTTP response definition for a status code."""

    model_config = ConfigDict(extra="forbid")

    status_code: str
    description: str | None = None
    content_types: list[str] = Field(default_factory=list)
    schemas_by_content_type: dict[str, dict[str, Any]] = Field(default_factory=dict)
    is_error: bool = False
    confidence: FactConfidence = "documented"


class EndpointSpec(BaseModel):
    """Normalized REST API endpoint definition."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str | None = None
    server_urls: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    method: str
    path: str
    summary: str | None = None
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    auth_scheme_names: list[str] = Field(default_factory=list)
    parameters: list[ParameterSpec] = Field(default_factory=list)
    request_body: RequestBodySpec | None = None
    responses: list[ResponseSpec] = Field(default_factory=list)
    error_codes: list[str] = Field(default_factory=list)
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class RateLimitSpec(BaseModel):
    """Rate limit or quota rule extracted from provider documentation."""

    model_config = ConfigDict(extra="forbid")

    scope: str = "global"
    requests: int | None = None
    window: str | None = None
    limit_header: str | None = None
    retry_after_header: str | None = None
    description: str
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class PaginationSpec(BaseModel):
    """Pagination convention documented by the API provider."""

    model_config = ConfigDict(extra="forbid")

    style: str
    page_param: str | None = None
    limit_param: str | None = None
    cursor_param: str | None = None
    next_field: str | None = None
    description: str
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ErrorFormatSpec(BaseModel):
    """Documented HTTP error structure and status codes."""

    model_config = ConfigDict(extra="forbid")

    status_codes: list[str] = Field(default_factory=list)
    format_type: str | None = None
    fields: list[str] = Field(default_factory=list)
    description: str | None = None
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ApiConstraintSpec(BaseModel):
    """Explicit operational constraint (idempotency, TLS, signatures, timeouts, versioning)."""

    model_config = ConfigDict(extra="forbid")

    category: str
    summary: str
    confidence: FactConfidence = "documented"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ConflictAlternativeEntry(BaseModel):
    """Structured source attribution for a competing candidate value."""

    model_config = ConfigDict(extra="forbid")

    value: str
    source_id: str | None = None
    filename: str | None = None
    format: DocSourceType | None = None


class ConflictRecord(BaseModel):
    """Explicitly recorded disagreement between multiple documentation sources."""

    model_config = ConfigDict(extra="forbid")

    field_path: str
    fact_key: str
    summary: str
    primary_value: str
    competing_values: list[str] = Field(default_factory=list)
    primary_format: DocSourceType | None = None
    primary_source_id: str | None = None
    primary_source_filename: str | None = None
    precedence_rule: str | None = None
    resolution_reason: str | None = None
    competing_entries: list[ConflictAlternativeEntry] = Field(default_factory=list)
    resolution_status: Literal[
        "unresolved_conflict",
        "primary_retained_with_alternatives",
    ] = "primary_retained_with_alternatives"
    evidence: list[EvidenceRef] = Field(default_factory=list)


class ServiceSpec(BaseModel):
    """Structured, versioned Service Specification produced from provider documentation."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    title: str
    api_version: str
    description: str | None = None
    doc_bundle_hash: str
    precedence_rule: str | None = None
    base_urls: list[BaseUrlSpec] = Field(default_factory=list)
    auth_schemes: list[AuthSchemeSpec] = Field(default_factory=list)
    endpoints: list[EndpointSpec] = Field(default_factory=list)
    required_headers: list[ParameterSpec] = Field(default_factory=list)
    webhooks: list[dict[str, Any]] = Field(default_factory=list)
    rate_limits: list[RateLimitSpec] = Field(default_factory=list)
    pagination: list[PaginationSpec] = Field(default_factory=list)
    error_formats: list[ErrorFormatSpec] = Field(default_factory=list)
    constraints: list[ApiConstraintSpec] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    unknown_fields: list[str] = Field(default_factory=list)
    source_summary: list[dict[str, Any]] = Field(default_factory=list)
    documentation_references: list[EvidenceRef] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)


class DocumentationSourceResponse(BaseModel):
    """Serialized metadata for a stored documentation source (internal paths omitted)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID
    created_by: uuid.UUID
    source_type: str
    origin_kind: str
    origin_url: str | None = None
    original_filename: str
    content_sha256: str
    byte_size: int
    parser_version: str
    parse_status: str
    warnings_json: list[str]
    parse_error_json: dict[str, Any] | None
    created_at: datetime


class DocumentationUrlRequest(BaseModel):
    """Request body for ingesting public HTTPS documentation by URL."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=8, max_length=2048)


class DocumentationSectionResponse(BaseModel):
    """Serialized documentation section with source pointer."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    case_id: uuid.UUID
    section_order: int
    section_key: str
    heading: str
    page_number: int | None
    source_pointer_json: dict[str, Any]
    content_text: str
    created_at: datetime


class DocumentationListResponse(BaseModel):
    """Combined listing of stored documentation sources and matching parsed sections."""

    sources: list[DocumentationSourceResponse]
    sections: list[DocumentationSectionResponse]
    total_sections: int


class AnalyseDocsRequest(BaseModel):
    """Optional parameters when triggering asynchronous documentation analysis."""

    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=5)


class ServiceSpecificationResponse(BaseModel):
    """Serialized versioned ServiceSpecification record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID
    created_by_job_id: uuid.UUID | None
    version: int
    doc_bundle_hash: str
    spec_json: ServiceSpec
    created_at: datetime
