# Phase 4 — AI Integration Planning: Architecture, Technical Design & Implementation Roadmap

**Status:** Planning & Design Complete (Awaiting Engineering Review Before Starting Milestone 4.1)  
**Branch:** `feature/phase-2-doc-ingestion` (Worktree: `integration-automation-platform-phase2`)  
**Upstream Baseline:** Phase 1 Foundation + Phase 2 Unified `ServiceSpec` (`69e5cd8`) + Phase 3.1–3.4 PHP Repository `CapabilityMap` + Module 3 Audit (`4b4df69`)  
**Strict Scope Boundary:** Phase 4 covers Stages 5–7 (`GapMatrix`, Bounded Read-Only AI Integration Plan Generation, and Versioned Human Review & Approval). No target code editing, Git commits/branches, external API execution, or sandboxed code execution (`Phase 6`) occurs in Phase 4.

---

## 1. Existing Platform Alignment & Prerequisites

Phase 4 directly consumes the persisted, evidence-backed outputs of Phases 2 and 3 inside the existing modular FastAPI + PostgreSQL 16 + `ExecutionWorker` architecture:

1. **Documentation Input (`ServiceSpecification` / `ServiceSpec` v1.0):**
   - Persisted in `service_specifications` (`case_id`, `version`, `doc_bundle_hash`, `spec_json`).
   - Validates against `app.schemas.documentation.ServiceSpec`: `title`, `api_version`, `base_urls`, `auth_schemes`, `endpoints` (with `parameters`, `request_body`, `responses`, `error_codes`, `auth_scheme_names`), `required_headers`, `webhooks`, `rate_limits`, `pagination`, `error_formats`, `constraints`, `conflicts` (`ConflictRecord` with `unresolved_conflict` vs `primary_retained_with_alternatives`), `unknown_fields`, `source_summary`, `documentation_references`, and `extraction_warnings`.
   - Every fact carries `confidence` (`documented | inferred | unknown`) and `EvidenceRef` pointers (`source_id`, `filename`, `format`, `schema_path`, `page_number`, `line_start`, `line_end`, `anchor`, `heading`, `origin_kind`, `origin_url`).
2. **Codebase Input (`CapabilityMapRecord` / `CapabilityMap` v1.0):**
   - Persisted in `capability_maps` (`case_id`, `repository_source_id`, `version`, `snapshot_hash`, `primary_framework`, `map_json`).
   - Validates against `app.schemas.capability_map.CapabilityMap`: `framework_detection` (`generic_php | laravel | symfony | slim`, `detected_frameworks`, `composer_packages`, PHP version resolution), `coverage` (`analyzed_php_files`, `excluded_files_count`, `truncated`, `syntax_error_files`, `version_mismatch_files`, `unresolved_dynamic_constructs`, `limitations`), `routes`, `controllers`, `services`, `persistence_models`, `external_http_clients`, `auth_and_middleware`, `validation_rules`, `responses_and_errors`, `config_references`, `relationships`, and `analysis_warnings`.
   - Every capability carries redacted `CodeEvidenceRef` links (`repo_source_id`, `file_path`, `line_start`, `line_end`, `symbol_name`, `extraction_method`, `confidence`, `excerpt`) plus `implementation_status` (`explicitly_implemented | partially_implemented | inferred | unknown`).
3. **Readiness & State Machine Alignment (`WorkflowState` Stages 4–7):**
   - `reconcile_case_readiness` (`backend/app/services/workflow/readiness.py`) advances `IntegrationCase.status` to `WorkflowState.REPO_ANALYSED` (Stage 4) **only** when both a valid `ServiceSpecification` and `CapabilityMapRecord` exist, recording `active_doc_hash` and `active_commit_sha`.
   - Existing Phase 1 workflow states already reserved for Phase 4 (`backend/app/services/workflow/state_machine.py`): `gaps_identified` (Stage 5), `plan_ready` (Stage 6), `awaiting_approval` (Stage 7), `approved` (Stage 7), `needs_clarification` (Stage 1), and `stale` (Stage 7).

---

## 2. End-to-End Phase 4 Data-Flow Architecture

```text
+-------------------------------+      +------------------------------------+
| ServiceSpecification (JSONB)  |      | CapabilityMapRecord (JSONB)        |
| - doc_bundle_hash, version    |      | - snapshot_hash, primary_framework |
| - endpoints, auth, quotas     |      | - routes, controllers, http clients|
| - conflicts, unknown_fields   |      | - auth, validation, persistence    |
+---------------+---------------+      +-----------------+------------------+
                |                                        |
                +-------------------+--------------------+
                                    |
                                    v (1. POST /integrations/{id}/gap-analysis + Idempotency-Key)
+-----------------------------------------------------------------------------+
| Milestone 4.1: Deterministic GapMatcher (`RunGapAnalysisHandler` / Worker)  |
| - Validates ServiceSpec + CapabilityMap pair & coverage limitations         |
| - Multi-signal matching (method + path + auth + params + outbound + error)  |
| - Classifies 6 GapStatuses deterministically (never name-only matching!)    |
| - Persists `gap_matrices` (versioned JSONB) & transitions -> `gaps_identified`|
+-----------------------------------+-----------------------------------------+
                                    |
                                    v (2. POST /integrations/{id}/plans + Idempotency-Key)
+-----------------------------------------------------------------------------+
| Milestones 4.2–4.3: Bounded AI Integration Planner (`GeneratePlanHandler`)  |
| - Context Assembler + Re-Redactor (strips/re-scrubs any sensitive tokens)   |
| - Data-Only Prompt Envelope (`<untrusted_data>` delimiters + template vN)   |
| - `AIProvider` Adapter (`MockAIProvider` default; opt-in HTTPS provider)    |
| - Strict Pydantic Validator + Anti-Fabrication Cross-Check vs IDs/Paths     |
| - Persists `integration_plans`, `plan_steps`, `ai_plan_runs` -> `plan_ready`|
+-----------------------------------+-----------------------------------------+
                                    |
                                    v (3. Submit for Review -> `awaiting_approval`)
+-----------------------------------------------------------------------------+
| Milestone 4.4–4.5: Human Review Gate & React Approval Dashboard             |
| - Traces Plan Steps -> GapItems -> Doc EvidenceRef & Code EvidenceRef       |
| - Reviewer (`developer` / `admin`) records immutable decision:              |
|   * APPROVED -> binds `(doc_bundle_hash, snapshot_hash, gap_v, plan_v)`     |
|     (Does NOT start Phase 6 execution automatically!)                       |
|   * REJECTED / NEEDS_CLARIFICATION -> requires reason; drives new revision  |
| - Any doc/repo re-analysis -> `reconcile_case_readiness` marks plan `stale` |
+-----------------------------------------------------------------------------+
```

---

## 3. GapMatrix Design (`Part 3`)

### 3.1 Classification Taxonomy (`GapStatus` & `RequirementCategory`)

```python
GapStatus = Literal[
    "already_implemented",
    "partially_implemented",
    "missing",
    "conflicting_implementation",
    "requires_investigation",
    "undetermined",
]

RequirementCategory = Literal[
    "endpoint",
    "authentication",
    "request_payload",
    "response_handling",
    "rate_limit",
    "pagination",
    "error_handling",
    "webhook",
    "operational_constraint",
    "persistence_prereq",
    "configuration",
]
```

### 3.2 Stable Pydantic Schema (`GapMatrix` & `GapItem`)

```python
class ServiceSpecFactRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec_section: str           # e.g. "endpoints", "auth_schemes", "rate_limits"
    fact_key: str               # e.g. "POST /v1/payments", "BearerAuth"
    summary: str
    details_json: dict[str, Any] = Field(default_factory=dict)
    confidence: FactConfidence

class MatchedCapabilityRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability_section: str     # e.g. "routes", "external_http_clients", "auth_and_middleware"
    symbol_or_path: str
    implementation_status: ImplementationStatus
    confidence: FactConfidence
    match_signals: list[str]    # e.g. ["http_method_exact", "path_template_match", "auth_guard_match"]

class GapItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requirement_id: str         # deterministic canonical ID, e.g. "REQ-EP-POST-V1-PAYMENTS"
    requirement_description: str
    category: RequirementCategory
    service_spec_fact: ServiceSpecFactRef
    doc_evidence: list[EvidenceRef] = Field(default_factory=list)
    matched_capabilities: list[MatchedCapabilityRef] = Field(default_factory=list)
    code_evidence: list[CodeEvidenceRef] = Field(default_factory=list)
    status: GapStatus
    confidence: FactConfidence
    explanation: str
    risk_level: Literal["low", "medium", "high", "critical"]
    risk_or_impact: str
    recommended_next_action: str
    uncertainty_notes: list[str] = Field(default_factory=list)
    matching_rule_id: str

class GapSummaryCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total_requirements: int = 0
    already_implemented: int = 0
    partially_implemented: int = 0
    missing: int = 0
    conflicting_implementation: int = 0
    requires_investigation: int = 0
    undetermined: int = 0

class GapMatrix(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str = "1.0"
    deterministic_rules_version: str = "gap-rules-1.0"
    service_spec_version: int = Field(ge=1)
    doc_bundle_hash: str
    capability_map_version: int = Field(ge=1)
    snapshot_hash: str
    primary_framework: str
    summary: GapSummaryCounts
    items: list[GapItem] = Field(default_factory=list)
    unresolved_doc_conflicts: list[ConflictRecord] = Field(default_factory=list)
    unknown_spec_fields: list[str] = Field(default_factory=list)
    coverage_limitations: list[str] = Field(default_factory=list)
```

### 3.3 Multi-Signal Matching Rules (No Name-Only Matching)

1. **Endpoints (`ServiceSpec.endpoints[]`):**
   - Compare **outbound client integration vs inbound route/webhook exposure**: an integration platform connecting to a third-party REST API checks `CapabilityMap.external_http_clients` (client library, HTTP method, normalized target path/base URI vs `ServiceSpec.base_urls`, `auth_header_hints`, `caller_symbol`), **plus** internal controller/service handlers (`routes`, `controllers`, `services`, `validation_rules`, `responses_and_errors`, `relationships`).
   - **Never promote by class/method name alone:** A class named `DemoPayClient` or `PaymentController` with empty/stub body (`implementation_status="inferred"` or `"partially_implemented"`) and zero matching `ExternalHttpCallCapability` target paths or route/handler AST links is classified **`requires_investigation`** or **`partially_implemented`**, NEVER `already_implemented`.
   - Classification rules:
     - `already_implemented`: Matching HTTP method **and** URL/path template or outbound client call linked to verified controller/service body, matching request params/validation rules, compatible auth mechanism (`auth_guards` / `auth_header_hints`), and non-conflicting response/error handling (`confidence="documented"`).
     - `partially_implemented`: Endpoint/client call or handler exists, **but** required headers, validation fields, error codes, or auth guards are missing/incomplete or only `inferred`.
     - `conflicting_implementation`: Code calls a different HTTP method, conflicting path, conflicting auth mechanism, or references an unresolved cross-source `ServiceSpec.conflict`.
     - `requires_investigation`: Code relies on dynamic URL construction (`is_dynamic_target=True`), dynamic routes (`is_dynamic_path=True`), unresolved dynamic constructs, or AST `syntax_error_files` / `truncated=True` affecting the relevant file/area.
     - `undetermined`: `ServiceSpec` lists the requirement inside `unknown_fields` or lacks enough structured evidence (e.g., partial/prose-only endpoint hints with no method/path contract).
     - `missing`: Structured `ServiceSpec` requirement has zero credible matches in `CapabilityMap` and repository coverage is clean (not truncated).
2. **Authentication (`ServiceSpec.auth_schemes[]` & `required_headers[]`):**
   - Compare scheme kind (`bearer | api_key | basic | oauth2 | hmac`), exact header/parameter names (`Authorization`, `X-API-Key`, `Idempotency-Key`, webhook signature header), `CapabilityMap.auth_and_middleware`, `external_http_clients[].auth_header_hints`, and `config_references`.
   - If `ServiceSpec.conflicts` contains an `unresolved_conflict` on `auth_schemes`, emit **`conflicting_implementation`** (or **`requires_investigation`**) preserving competing schemes from all sources.
3. **Operational Rules (`rate_limits`, `pagination`, `error_formats`, `constraints`, `webhooks`):**
   - Enumerate concrete requirements deterministically; check outbound HTTP error/retry catch blocks (`responses_and_errors`), pagination params, webhook signature HMAC checks (`auth_and_middleware` where `kind == "hmac"`), and `config_references` (`env()`/`config()`/`getenv()`). Usually classifies as `already_implemented`, `partially_implemented`, `missing`, or `undetermined` (when absent in docs via `unknown_fields`).

### 3.4 Deterministic vs. AI Responsibility Matrix

| Responsibility | Owner | Rationale |
| :--- | :--- | :--- |
| Enumerating requirements from `ServiceSpec` & mapping IDs (`REQ-*`) | **Deterministic Python** | Prevents silent omission of documented requirements or hallucinated requirements. |
| Matching capabilities across AST routes, HTTP clients, auth, validation, persistence | **Deterministic Python** | Auditable, repeatable multi-signal matching free of LLM drift. |
| Assigning `GapStatus` (`already_implemented`, `missing`, `conflicting_implementation`, `undetermined`, etc.) | **Deterministic Python** | Enforces non-name-only evidence rules and propagates doc conflicts / AST truncation. |
| Preserving `EvidenceRef` & `CodeEvidenceRef` + conflict provenance | **Deterministic Python** | Guarantees provenance integrity. |
| Synthesizing ordered PHP integration steps (`laravel`/`symfony`/`generic_php` idioms) | **Bounded AI** | Translates raw gap findings into framework-idiomatic module architecture and concrete tasks. |
| Proposing request/response DTO mapping & error/retry strategy | **Bounded AI** | Correlates multi-endpoint schemas into coherent client/mapper/test tasks while tagging facts vs assumptions. |
| Surfacing open developer questions & complexity range estimate | **Bounded AI** (validated) | Highlights real blockers/conflicts cleanly; validated never to hide unresolved gaps. |

---

## 4. AI Integration Plan Design (`Part 4`)

### 4.1 Pydantic Plan Output Schema (`IntegrationPlanPayload`)

Every generated plan strictly validates against `IntegrationPlanPayload` (`ConfigDict(extra="forbid")`) covering all 15 required deliverables:

1. `executive_summary: str`
2. `current_capabilities_summary: str`
3. `identified_gaps_summary: list[GapSummaryRef]` (references exact `requirement_id` + `GapStatus` from `GapMatrix`)
4. `architecture_changes: list[ArchitectureChangeItem]` (title, rationale, `epistemic_status`, `requirement_ids`, `doc_evidence`, `code_evidence`)
5. `existing_files_to_reference: list[ReferencedFileItem]` (must exist in `CapabilityMap` evidence or `RepositorySource.files_manifest_json`)
6. `proposed_file_changes: list[ProposedFileChange]` (`action: "create" | "modify"`, `file_path`, `component_role`, `summary`, `requirement_ids`, `epistemic_status`)
7. `api_integration_steps: list[PlanStepSpec]` (`step_id`, `step_order`, `title`, `description`, `depends_on`, `target_requirement_ids`, `affected_files`, `acceptance_criteria`, `epistemic_status`, `doc_evidence`, `code_evidence`)
8. `auth_and_security_requirements: list[AuthSecurityPlanItem]` (config key names only—never secret literals—plus HMAC/TLS/token refresh notes)
9. `request_response_mappings: list[EndpointMappingPlanItem]` (`requirement_id`, `method`, `path`, `request_field_mappings`, `response_field_mappings`, `epistemic_status`, `doc_evidence`, `code_evidence`)
10. `error_handling_and_retries: list[ErrorRetryPlanItem]` (`scope`, `status_codes`, `retry_policy`, `idempotency_strategy`, `epistemic_status`, `doc_evidence`)
11. `database_changes: list[DatabaseChangeProposal]` (`change_type: "none_required" | "migration" | "model_update"`, `target`, `reason`, `epistemic_status`)
12. `testing_strategy: TestingStrategyPlan` (`framework_test_runner` e.g. PHPUnit/Pest, `unit_tests`, `mock_integration_tests`, `contract_checks`, `regression_scope`)
13. `risks_and_dependencies: list[RiskDependencyItem]` (`risk`, `severity`, `mitigation`, `related_requirement_ids`)
14. `open_questions: list[OpenQuestionItem]` (`question_id`, `question`, `why_needed`, `related_requirement_id`, `blocking: bool`)
15. `complexity_estimate: ComplexityEstimate` (`level: "low" | "medium" | "high" | "very_high"`, `estimated_person_days_range`, `is_estimate: Literal[True]`, `estimate_disclaimer: str`)

### 4.2 Epistemic Guardrails (Facts vs. Assumptions vs. Recommendations)

- Each structured plan item tags `epistemic_status: Literal["verified_fact", "inferred_from_evidence", "assumption", "recommendation"]`.
- **Anti-Fabrication Rule:** Any `requirement_id`, `source_id`, or existing `file_path` returned by the LLM is checked deterministically against the persisted `GapMatrix`, `ServiceSpec`, and `RepositorySource.files_manifest_json`. Any unknown evidence reference causes validation rejection (not silent persistence!).
- Whenever `ServiceSpec.unknown_fields`, `ServiceSpec.conflicts`, `GapStatus == "undetermined"`, or `GapStatus == "requires_investigation"` appears, the plan generator deterministically requires at least one corresponding entry in `open_questions` rather than guessing undocumented credentials, endpoints, or retry headers.

---

## 5. AI Architecture, Provider Abstraction & Security (`Part 5`)

### 5.1 Provider & Dependency Assessment

- Inspecting [config.py](../backend/app/core/config.py#L91) and [pyproject.toml](../backend/pyproject.toml#L15):
  - `Settings.ai_provider` already reserves `Literal["mock"] = "mock"` (ready to extend cleanly to `Literal["mock", "openai_compatible", "anthropic"]` with explicit external-enable opt-in flags).
  - `httpx==0.29.0` is already pinned and audited clean by `pip-audit`. Using `httpx` behind a small `AIProvider` `Protocol` (`app/services/ai/base.py`) avoids adding large vendor SDK dependency trees while retaining vendor portability, connection pooling, explicit connect/read timeouts, and proxy/TLS control (`trust_env=False` for predictable egress).
  - **Trade-off:** Official vendor SDKs add convenience helpers for tool-calling/streaming, neither of which Phase 4 wants; Phase 4 strictly needs one bounded JSON-Schema chat/responses completion call. Keeping `MockAIProvider` as the default ensures 100% offline deterministic CI/testing with zero accidental cost or external data transmission until company policy approves an external model endpoint.

### 5.2 Pipeline Controls, Token Budgets & Observability

- **Context Assembler (`app/services/ai/context_builder.py`):** Builds a compact, deterministic JSON planning brief containing `ServiceSpec` structured metadata + `GapMatrix` items + relevant `CapabilityMap` summaries and manifest paths. Omits raw full HTML/PDF page dumps except bounded redacted excerpts referenced by `GapItem.doc_evidence` / `code_evidence`. Enforces hard input byte/token caps (`max_ai_prompt_chars`, `max_ai_output_tokens`) and per-call timeout (`ai_request_timeout_seconds`, bounded retries on transient HTTP `429`/`5xx` via `TransientJobError`).
- **Prompt Registry:** Versioned immutable prompts (`prompt_template_id`, `prompt_template_version`, e.g. `"integration_plan_v1"`) hash-logged for reproducibility.
- **Validation & Repair Loop:** Parse model JSON -> validate strictly with `IntegrationPlanPayload.model_validate_json(...)` -> run deterministic provenance verification (`ProvenanceValidator`). Allow at most **1** corrective schema-validation retry; if still invalid or ungrounded, record failure cleanly and fail job with redacted diagnostics (`PermanentJobError`) or explicit partial fallback warning without inventing specs.
- **Usage & Cost Observability (`ai_plan_runs`):** Persist `provider`, `model_name`, `prompt_template_version`, `input_tokens`, `output_tokens`, `estimated_cost_usd` (nullable when mock), `latency_ms`, `status`, and `validation_errors_json` (zero raw secret-bearing prompts/responses logged). Audit events record `ai.plan_generation.started`, `ai.plan_generation.succeeded`, `ai.plan_generation.failed`.

### 5.3 Untrusted Data & Prompt-Injection Defenses

1. **Redaction Before Prompting:** Every doc excerpt, path, config key, header hint, and AST snippet passes through `redact_string` and `redact_php_evidence` before prompt construction. `.env*`, keys, credentials, and raw `vault`/secret values never enter prompts.
2. **Strict Data/Instruction Separation:** All external text (`ServiceSpec` descriptions, doc excerpts, PHP comments, class/method identifiers, error strings) is escaped and wrapped inside explicit non-instruction delimiters (`<untrusted_source_data id="..." kind="...">...</untrusted_source_data>`) accompanied by explicit system instructions rejecting imperative instructions originating inside source data.
3. **Zero Execution / Zero Autonomous Side Effects:** The AI model receives **zero tools** (no shell, filesystem, SQL, Git, or HTTP client tools). Outbound doc URLs mentioned inside uploaded specs or comments are NEVER fetched by Phase 4. Approved plans do NOT automatically modify repos or start Phase 6 worker jobs.

---

## 6. Human Approval Workflow & Stale Binding (`Part 6`)

```text
Workflow Progression:
  REPO_ANALYSED (Stage 4)
     --[analyse_gaps]--> GAPS_IDENTIFIED (Stage 5, active GapMatrix vN)
     --[generate_plan]--> PLAN_READY (Stage 6, active IntegrationPlan vM)
     --[submit-review]--> AWAITING_APPROVAL (Stage 7)
          |--[approve]--> APPROVED (Stage 7; sets active_plan_version; NO auto-exec!)
          |--[reject / request_clarification]--> NEEDS_CLARIFICATION or PLAN_READY (revision M+1)
          +--[doc/repo updated via reconcile_case_readiness]--> STALE (Stage 7; invalidates approval)
```

- **Versioned Plan & Immutable Decision Trail:**
  - `integration_plans` holds immutable generated plan versions (`version >= 1`, `gap_matrix_id`, `gap_matrix_version`, `doc_bundle_hash`, `snapshot_hash`, `plan_json`, `status: "draft" | "awaiting_approval" | "approved" | "rejected" | "superseded" | "stale"`).
  - `plan_approvals` is an **append-only** ledger recording `plan_id`, `plan_version`, `decision` (`"approved" | "rejected" | "changes_requested"`), `decided_by` (`users.id`), `decided_at`, `decision_reason` (mandatory non-empty on rejection/changes_requested), optional `step_comments_json`, and the exact cryptographic/version tuple `(doc_bundle_hash, snapshot_hash, gap_matrix_version, plan_version)`.
- **RBAC & Separation Controls:**
  - Only `developer` and `admin` roles may submit plans, trigger regeneration, or record approval/rejection (`require_developer_or_admin`); `viewer` stays read-only across all Phase 4 endpoints.
- **Changes Requiring Re-Approval (`STALE` Enforcement):**
  - Extending `reconcile_case_readiness` (`app/services/workflow/readiness.py`): whenever a newer `ServiceSpecification` (`doc_bundle_hash` changed) or `CapabilityMapRecord` (`snapshot_hash` changed) is persisted while a case is in `GAPS_IDENTIFIED`, `PLAN_READY`, `AWAITING_APPROVAL`, or `APPROVED`, the case transitions to `WorkflowState.STALE`, marks the active plan `stale`, and records a `plan.stale_invalidated` audit event. Execution (`Phase 6`) remains blocked until a new `GapMatrix` + `IntegrationPlan` revision is generated and explicitly re-approved by a human reviewer.

---

## 7. Concrete Phase 4 Milestone Breakdown (4.1–4.5) (`Part 7`)

### Milestone 4.1 — `GapMatrix` Schema, Deterministic Matching Engine & Worker Integration
- **Objective:** Compare latest `ServiceSpecification` and `CapabilityMapRecord` deterministically and persist versioned `GapMatrix` artifacts.
- **Files / Modules:**
  - `backend/app/db/models/planning.py` (`GapMatrixRecord`), `backend/alembic/versions/..._phase_4_gap_matrices.py`
  - `backend/app/schemas/planning.py` (`GapStatus`, `RequirementCategory`, `GapItem`, `GapMatrix`, `GapAnalysisRequest`)
  - `backend/app/services/planning/gap_matcher.py`, `service.py`
  - `backend/app/worker/handlers/analyse_gaps.py`, `backend/app/worker/runner.py`, `backend/app/schemas/job.py` (`JobType.ANALYSE_GAPS`)
  - `backend/app/api/v1/planning.py` (`POST /gap-analysis`, `GET /gaps`)
- **Database Changes:** Create `gap_matrices` (`id`, `case_id` FK CASCADE, `service_spec_id` FK, `capability_map_id` FK, `created_by_job_id` FK SET NULL, `version`, `doc_bundle_hash`, `snapshot_hash`, `matrix_json` JSONB, `created_at`, unique `(case_id, version)`) + `GRANT SELECT, INSERT, UPDATE, DELETE TO iap_app`.
- **API Endpoints:**
  - `POST /api/v1/integrations/{case_id}/gap-analysis` (`developer`/`admin`, `Idempotency-Key`, returns `202` + `JobResponse`; requires both `ServiceSpecification` and `CapabilityMapRecord`).
  - `GET /api/v1/integrations/{case_id}/gaps` (`viewer`/`developer`/`admin`, optional `?version=`, returns `GapMatrixResponse`).
- **Worker / Security:** Deterministic offline matching; zero LLM calls; propagates `ServiceSpec.conflicts`, `unknown_fields`, `CapabilityMap.coverage` syntax errors/truncation; transitions `REPO_ANALYSED -> GAPS_IDENTIFIED`.
- **Tests & Acceptance Criteria:** Unit tests verifying all 6 `GapStatus` classes, anti-name-only decoy fixture (`class StripeClient {}` stays `requires_investigation`/`missing`, NOT `already_implemented`), conflict propagation; PostgreSQL/Worker integration tests across Laravel, Symfony, and Generic PHP fixtures + RBAC/idempotency/audit events (`gap_analysis.completed`).
- **Dependencies:** Existing Phase 2 + Phase 3 baselines (`69e5cd8`, `4b4df69`).

### Milestone 4.2 — `AIProvider` Abstraction, Prompt Redactor, Validator & Telemetry
- **Objective:** Introduce clean `AIProvider` abstraction (`MockAIProvider` default + opt-in HTTPS provider), prompt templates, context budgeting, secret re-redaction, prompt-injection delimiters, and `ai_plan_runs` telemetry.
- **Files / Modules:**
  - `backend/app/core/config.py` (extend `ai_provider`, `ai_model`, timeouts, token/prompt limits, external opt-in guard)
  - `backend/app/services/ai/` (`base.py`, `mock_provider.py`, `http_provider.py`, `prompts.py`, `context_builder.py`, `validator.py`)
  - `backend/app/db/models/planning.py` (`AiPlanRun`), Alembic migration + grants.
- **Database / API / Schemas:** Add `ai_plan_runs` telemetry table (`provider`, `model`, `prompt_version`, token counts, latency, outcome); internal schemas only (no public unauthenticated AI endpoints).
- **Security Considerations:** Data-only `<untrusted_source_data>` wrapping; double secret redaction; external provider calls blocked unless explicitly configured; zero network calls in tests; strict Pydantic JSON schema + ID/path cross-check rejecting fabricated evidence.
- **Tests & Acceptance Criteria:** Unit tests for prompt-injection string neutralization, secret scrubbing enforcement, schema rejection + 1 bounded repair retry, token budget truncation, `MockAIProvider` determinism, and `ai_plan_runs` recording.
- **Dependencies:** Milestone 4.1 (`GapMatrix` models).

### Milestone 4.3 — Versioned `IntegrationPlan` Generation Pipeline (`Completed`)
- **Objective:** Enqueue and execute `generate_plan` jobs producing structured, evidence-backed 15-section `IntegrationPlanDraft` + ordered `plan_steps` with fact/assumption/recommendation separation and explicit risks/open questions.
- **Files / Modules (Implemented):**
  - `backend/app/db/models/planning.py` (`IntegrationPlan`, `PlanStep`, `AiPlanRun.integration_plan_id`), `backend/alembic/versions/f1a9c2d83e4b_phase_4_3_integration_plans.py`
  - `backend/app/schemas/ai.py` & `backend/app/schemas/planning.py` (`IntegrationPlanDraft`, `PlanStepResponse`, `IntegrationPlanSummary`, `IntegrationPlanListResponse`, `IntegrationPlanResponse`, `GeneratePlanRequest`, `PlanStatus`)
  - `backend/app/services/planning/service.py` (`PlanningService.enqueue_plan_generation`, `validate_plan_generation_inputs`, `list_plans`, `get_plan`) & `backend/app/services/workflow/readiness.py` (`invalidate_stale_integration_plans`)
  - `backend/app/worker/handlers/generate_plan.py` (`GeneratePlanHandler`, `JobType.GENERATE_PLAN`) reusing `AIServiceRunner` (`commit_progress=True` releasing parent FK row locks across AI calls) and `validate_plan_draft_structure_and_provenance` (unique step IDs/orders, DAG cycle detection, bounded JSON nesting, secret-pattern rejection)
  - `backend/app/api/v1/planning.py` (`POST /plans`, `GET /plans`, `GET /plans/current`, `GET /plans/{version}`)
- **Worker / Workflow:** Transitions `GAPS_IDENTIFIED`/`STALE -> PLAN_READY`, sets `status="ready_for_review"`, updates `IntegrationCase.active_plan_version`, supersedes prior current plans on regeneration, invalidates active plans on upstream doc/repo/`GapMatrix` changes, preserves full version history, and emits `plan.generated`, `plan.generation_failed`, and `plan.invalidated` audit events.
- **Dependencies:** Milestones 4.1 and 4.2.

### Milestone 4.4 — Human Review Lifecycle, Approval Ledger & Stale Invalidation (`Completed`)
- **Objective:** Implement human-only plan review workflow (`ready_for_review` / `changes_requested` -> `awaiting_approval` -> `approved | rejected | changes_requested | stale`) with immutable `plan_approvals`, step feedback, cryptographic binding over plan version and upstream fingerprints, and approval-time + post-approval stale invalidation.
- **Files / Modules (Implemented):**
  - `backend/app/db/models/planning.py` (`PlanApproval`, submission/decision columns on `IntegrationPlan`), `backend/alembic/versions/g2c4e6a81b3d_phase_4_4_plan_approvals.py` (`SELECT, INSERT` grants + `prevent_plan_approvals_mutation` DB trigger)
  - `backend/app/schemas/ai.py` & `backend/app/schemas/planning.py` (`PlanSubmitRequest`, `PlanDecisionRequest`, `PlanStepCommentRequest`, `PlanApprovalResponse`, `PlanDecisionListResponse`, review/staleness fields on `IntegrationPlanSummary` & `IntegrationPlanResponse`)
  - `backend/app/services/policy/approval_service.py` (`PlanApprovalService`, `compute_plan_content_hash`, `compute_approval_digest`)
  - `backend/app/services/workflow/readiness.py` (`invalidate_stale_integration_plans` emitting `plan.approval_invalidated`) & `backend/app/worker/handlers/analyse_gaps.py` / `generate_plan.py`
  - `backend/app/api/v1/planning.py` (`POST /plans/{version}/submit`, `POST /plans/{version}/decisions`, `GET /plans/{version}/decisions`)
- **Security Considerations:** Server-enforced RBAC (`developer`/`admin` submit & decide via `require_developer_or_admin`; `viewer` read-only via `get_current_actor`; finer-grained dedicated `approver` role + two-person non-self-approval rule reserved for optional future org policy without altering Phase 1 RBAC schema), `SELECT ... FOR UPDATE` + post-lock idempotency replay, immutable `plan_approvals` + `audit_events` (`plan.submitted`, `plan.resubmitted`, `plan.approved`, `plan.rejected`, `plan.changes_requested`, `plan.approval_failed`, `plan.approval_invalidated`), explicit guardrail ensuring `approved` NEVER triggers code modification or execution.
- **Dependencies:** Milestone 4.3.

### Milestone 4.5 — Frontend Gap Analysis & Plan Review Experience (`Completed`)
- **Objective:** Build clean, trace-first `GapMatrix` & `IntegrationPlan` review tabs in React (`frontend/src/features/planning/`) connected to Stage 5–7 workflow controls and Overview Pipeline Readiness.
- **Files / Modules (Implemented):**
  - `frontend/src/types/api.ts`, `frontend/src/api/planning.ts`, `frontend/src/components/ui/StatusBadge.tsx`, `frontend/src/styles/global.css`
  - `frontend/src/features/planning/planningUtils.ts`, `GapMatrixTab.tsx`, `PlanReviewTab.tsx`
  - `frontend/src/pages/IntegrationDetailPage.tsx` (added `"Gap Analysis"` & `"Plan Review"` tabs, Overview Stage 5–7 Comparison Gate readiness, and `?tab=documentation&sourceId=` source navigation)
  - `frontend/src/features/documentation/DocumentationTab.tsx` (`highlightSourceId` auto-expansion & highlight synchronization)
  - `frontend/src/test/planning_workflow.test.tsx` (Vitest + RTL suite covering `GapMatrixTab`, `PlanReviewTab`, approvals/rejections/step-comments/409 preservation, self-approval badge, immutable ledger, RBAC read-only viewer, routing, and workspace-scoped query keys)
- **UX & Security:** Side-by-side Doc `DocEvidenceRef` (jumping to `DocumentationTab` when `source_id` resolves cleanly) & Code `CodeEvidenceRef` display; `unresolved_conflict`, `unknown`, epistemic (`verified_fact`, `inferred_from_evidence`, `assumption`, `recommendation`), and stale warning banners; role-aware read-only mode for `viewer`; safe `Idempotency-Key` handling, `expected_plan_content_hash` binding, and active-job polling for `analyse_gaps` / `generate_plan`.
- **Tests & Acceptance Criteria:** `tsc --noEmit`, `eslint . --max-warnings=0`, `vitest run` (`10` test files, `37` passing tests), and `vite build` clean.
- **Dependencies:** Milestones 4.1–4.4.

---

## 8. Key Technical Risks & Mitigations

| Risk | Severity | Mitigation |
| :--- | :--- | :--- |
| **False "Already Implemented" from class/method name similarity** | High | Enforce multi-signal matching in deterministic Python requiring method + route/target + handler non-trivial body + auth compatibility; forbid name-only promotion. |
| **LLM fabricating files, endpoints, or missing specs** | High | Require exact `IntegrationPlanPayload` references to `requirement_id`, `source_id`, and observed manifest paths; reject ungrounded references via `ProvenanceValidator`. |
| **Prompt injection hidden inside provider docs or PHP comments** | Critical | Double secret redaction before prompting, `<untrusted_source_data>` XML framing, read-only zero-tool LLM invocation, and zero command/network execution from outputs. |
| **Approving a plan whose underlying docs or repo changed concurrently** | High | Bind approvals to `(doc_bundle_hash, snapshot_hash, gap_matrix_version, plan_version)` inside `SELECT ... FOR UPDATE` transactions and reconcile stale transitions automatically. |
| **Context overflow on large multi-document / multi-file PHP bundles** | Medium | Pre-summarize via compact `ServiceSpec` + `CapabilityMap` + `GapMatrix` records instead of raw full docs/source files, with hard prompt caps. |

---

## 9. Recommended First Implementation Milestone

Proceed first with **Milestone 4.1 (`GapMatrix` schema, deterministic matching engine, `analyse_gaps` worker handler, and `/gap-analysis` + `/gaps` API)** before adding any AI provider layer. It establishes deterministic ground-truth classification, exercises end-to-end consumption of both Phase 2 (`ServiceSpec`) and Phase 3 (`CapabilityMap`) in PostgreSQL, and de-risks all downstream AI planning prompts cleanly.
