# Product Experience Refinement — Insight-First UI, Unified Intelligence & Guided Integration Workflow

**Status:** Gate A — Audit & Technical Implementation Plan (Pending Explicit Human Approval)  
**Branch Baseline:** `feature/phase-2-doc-ingestion` (`1ac3f75`)  
**Scope:** Transform the Phases 1–4 platform UI from a developer-oriented diagnostic console into a clean, dual-audience engineering & product assistant — without inventing metrics, hiding uncertainty, altering deterministic GapMatrix classifications, or exposing unbacked Phase 5 execution controls.

---

## 1. Current UI & Integration Audit (Screen-by-Screen)

Inspecting every live component and backend payload across `frontend/src/` and `backend/app/` identifies exact clutter sources, duplicated information, raw debug exposure, and missing decision-oriented insights.

| Screen / Component | Observed Current Behavior | Clutter, Duplication & Missing Insights |
| :--- | :--- | :--- |
| **Shell & Stepper**<br>`IntegrationDetailPage.tsx`<br>`WorkflowPipelineStepper.tsx` | 8 top tabs (`Overview`, `Documentation & Spec`, `PHP Repo & Code Map`, `Gap Analysis`, `Plan Review`, `Workflow`, `Jobs`, `Audit`). Header repeats UUID subtitle and raw stage counters (`Stage X / 10`). Stepper renders 10 uniform dots including Stages 8–10 (`Execute`, `Verify`, `Deliver`) without indicating Phase 5 is not yet active. | Primary engineering workflow tabs compete equally with operational logs (`Workflow`, `Jobs`, `Audit`). No clear visual separation between completed analysis/governance steps vs. upcoming Phase 5 execution steps. |
| **Overview**<br>`IntegrationDetailPage.tsx` | Renders a 3-card `Pipeline Readiness Summary` (`Documentation Pipeline`, `PHP Repository Pipeline`, `Comparison Gate`), `Case Metadata` containing a raw `<SafeJsonBlock data={item.constraints_json} />`, and an always-visible `Edit Integration Metadata` form. | **Raw JSON & edit form dominate primary overview real estate.** Fails to answer business stakeholder questions at a glance: *What API is being integrated? What already exists in PHP? What can be reused? What is the #1 blocker?* |
| **Documentation & Spec**<br>`DocumentationTab.tsx`<br>`ServiceSpecViewer.tsx`<br>`SourceExtractionList.tsx`<br>`EvidenceTrail.tsx` | `ServiceSpecViewer` renders `EvidenceTrail` chips permanently under every Base URL, Auth Scheme, Rate Limit, Pagination, Constraint, and Error Format AND repeats all citations in `Supporting Documentation References` at the bottom. Conflicts only say *"Resolved by source precedence"* generically without naming the rule or per-source winner. `SourceExtractionList` shows only section counts (`"N extracted sections"`) and raw text blocks. | 1. **Per-source insight missing:** Users must expand raw extracted sections to learn what each uploaded file contributed (`endpoints`, `auth`, `headers`, `warnings`).<br>2. **Precedence rule opaque:** `ConflictRecord` lacks explicit precedence rule text and source-to-competing-value mapping.<br>3. **Permanent evidence pill noise:** Repeats identical filename badges 10+ times on screen. |
| **PHP Repository**<br>`RepositoryTab.tsx` | Uploaded archives table shows full SHA-256 slices. `CapabilityMap` places 8 sub-tabs across raw AST categories; **four sub-tabs dump raw JSON (`SafeJsonBlock`) directly**: `Auth & Validation` dumps `validation_rules`, `Responses & Config` is 100% raw JSON, `Coverage & Relations` dumps `coverage` + `relationships`, and `Raw JSON` sits as a peer tab. Every row embeds `<EvidenceList>` file:line chips inline. | **Worst developer-console offender.** Users cannot read *how a request flows* (`Route -> Controller -> Service -> HTTP Client / DB Model`), what validation rules exist in plain tables, or *which existing classes are candidates for reuse vs. extension* without reading JSON dumps. |
| **Gap Analysis**<br>`GapMatrixTab.tsx` | Renders 6 KPI cards followed by a flat list of 26+ requirement cards (`REQ-EP-...`). Every card permanently renders a `GapItem` header (5 badges), full `Impact` / `Next action` line, AND two side-by-side `<pre>` code/doc excerpt boxes simultaneously. | **No decision hierarchy:** Missing/conflicting blockers are mixed uniformly with `already_implemented` items and `requires_investigation` noise. Excerpts and internal metadata (`matching_rule_id`) crowd scannability. Missing explicit **Reuse vs. Extend vs. Create New vs. Fix vs. Investigate** decision framing. |
| **Plan Review**<br>`PlanReviewTab.tsx` | Displays internal hashes (`plan_content_hash`, `gap_input_fingerprint`), template/model strings (`integration_plan_draft@v1.0.0`), 4 KPI boxes, and **renders all 15 `IntegrationPlanDraft` sections expanded simultaneously (`<details open>`)** stacked vertically in one long scroll. | Decision-makers struggle to immediately see **what changes**, **what existing PHP modules get reused**, **ordered steps**, and **which Open Questions block approval** without scrolling past 15 open blocks and internal cryptographic hashes. Governance controls are also decoupled visually from the 6-stage Approval-vs-Execution boundary. |
| **Workflow & Future Execution**<br>`WorkflowTab.tsx` | Exposes generic state transitions (`ALLOWED_TRANSITIONS`) alongside `audit_events` JSON payloads. | Does not communicate the critical platform rule: *Approving a plan (`Stage 7`) authorizes the proposed approach only — not code execution (`Stage 8`).* |

---

## 2. Information Classification Policy (Default View vs. Technical Details)

Every data element across the platform is classified into one of three progressive-disclosure tiers:

| Tier | Displayed Where | Exact Elements Included |
| :--- | :--- | :--- |
| **Tier 1: Essential (Default View)** | Main Overview, Tab Hero & Primary Cards | - Outcome summaries (`ServiceSpec` title, base URL, auth type, endpoint count, framework detected)<br>- Decision-first groupings (`Reuse`, `Extend`, `Create New`, `Fix / Conflict`, `Investigate`)<br>- Concise gap summaries & missing behavior<br>- Ordered plan steps, confirmed vs. proposed file paths, risks, blocking open questions<br>- Plain-language conflict explanations & precedence winner<br>- Explicit approval/stale statuses & clear next human action<br>- Top 3–5 factual **Key Findings** & primary blocker |
| **Tier 2: Useful on Demand (Progressive Disclosure / "Technical Details")** | Expandable Drawers, Inspect Modals/Panels & `<details>` Toggles | - Individual `DocumentationSection` chunks & OCR warnings<br>- Full grouped `DocEvidenceRef` & `CodeEvidenceRef` (`file_path:line_start-line_end`, `schema_path`, scrubbed code/doc excerpts)<br>- Deterministic `matching_rule_id`, `match_signals`, and `ServiceSpecFactRef.details_json`<br>- Full `ValidationCapability` field rules, `ResponseErrorCapability` & `ConfigReferenceCapability` tables<br>- `CapabilityMap.coverage` (syntax errors, excluded files, dynamic constructs)<br>- Plan metadata (`provider`, `model_name`, `prompt_template_version`, `ai_plan_run_id`) & full 15 appendices |
| **Tier 3: Internal Diagnostics (Hidden Behind Opt-In Developer Toggle / Secondary Tab)** | `Technical Details` Raw Inspector & `Audit`/`Jobs` Tabs | - Raw `SafeJsonBlock` dumps (`constraints_json`, `spec_json`, `map_json`, `matrix_json`, `plan_json`)<br>- Full 64-char SHA-256 digests (`doc_bundle_hash`, `snapshot_hash`, `input_fingerprint`, `plan_content_hash`, `approval_digest`)<br>- UUIDs (`case_id`, `source_id`, `job_id`, `plan_id`) as secondary tooltips/monospace copy fields instead of primary titles |

---

## 3. Target Information Architecture & Visual Design Philosophy

```text
Integration Case Workspace Header
  Title + Case Status Badge + Plain-English Phase Context (e.g. "Plan Ready for Human Review")
  Primary Tabs:
    1. Overview            (Executive Insights, Key Findings, Blocker Callout, Readiness & Stage Map)
    2. Documentation       (Multi-Doc Upload -> Unified ServiceSpec + Field Precedence & On-Demand Sources)
    3. PHP Codebase        (Framework Summary + Application Flow Map + Reusable Modules + Structured Tables)
    4. Gap & Reuse         (Decision-First Grouping: Blockers -> Extend -> Investigate -> Reusable)
    5. Plan & Governance   (Work Proposal -> 6-Stage Decision/Execution Boundary -> Approval Ledger)
  Secondary Operational Tabs (Right-aligned / Grouped):
    6. Activity & Audit    (Workflow History + Jobs + Append-Only Audit Events, preserving deep links)
```

> **Note on Backward Compatibility:** Existing URLs (`?tab=workflow`, `?tab=jobs`, `?tab=audit`, `?tab=gaps`, `?tab=plans`, `?tab=documentation&sourceId=...`, `?tab=repository`) continue to resolve cleanly so bookmarks and existing deep links never break. `Workflow`, `Jobs`, and `Audit` remain accessible (visually grouped as secondary operational tabs or concise sub-views).

### Design System Refinement (`tokens.css` & `global.css`)
- **Reuse existing light palette (`tokens.css`):** Keep `#f8fafc` canvas, `#ffffff` elevated surfaces, subtle `#e2e8f0` hairlines, restrained indigo `#4f46e5` primary actions, and semantic `--success`/`--warn`/`--danger`/`--info` tones.
- **Reduce badge proliferation:** Replace repeated neutral grey pills in list rows with crisp **key-value metadata text (`•` separated)**, reserving semantic `StatusBadge` pills strictly for **state**, **epistemic status**, and **risk/blocking** indicators.
- **Shared Disclosure Primitive (`TechnicalDetailsDrawer` / `ViewModeSwitch`):** One clean segmented control (`Summary` vs. `Technical Details`) or expandable drawer per screen, preventing two disconnected UIs while serving both non-technical stakeholders and developers.

---

## 4. Screen-by-Screen Redesign & Backend Contract Enhancements

### 4.1 Executive Overview (`IntegrationDetailPage.tsx`) — *Part 8*
- **Hero Summary Strip (4 concise factual KPI cards, replacing internal-heavy cards):**
  1. **Documentation:** e.g. `1 source` • `Acme Payments API` (`5` endpoints, `BearerAuth`) or `Pending upload`
  2. **PHP Application:** e.g. `Laravel` detected (`7` files, `3` routes, `1` DB model, `1` HTTP client)
  3. **Requirements & Reuse:** e.g. `26` requirements • **`4` reusable**, **`8` extendable**, **`2` blockers** (only shown once `GapMatrix` exists)
  4. **Plan & Governance:** e.g. `Plan v1 Approved` / `Plan v1 Stale` · **Execution: Phase 5 Pending**
- **Key Findings Card (Max 3–5 deterministic priority bullets computed cleanly from real backend payloads):**
  - Priority 1 (Blocker / Stale): e.g. *"Conflicting endpoint `GET /v1/payments` vs PHP `POST /v1/payments` (`REQ-EP-3DC0A366F1`)"* OR *"Plan v1 invalidated by newer documentation — re-run gap analysis before approval."*
  - Priority 2 (Blocking Open Question / Missing Auth): e.g. *"`1` blocking open question (`Q-01`) requires clarification before implementation."* or *"`REQ-EPAUTH-445E0F8CE7`: `GET /v1/payments` lacks `BearerAuth` guard."*
  - Priority 3 (Reusable Code): e.g. *"`4` API behaviors already match existing Laravel modules (`PaymentController`, `WebhookController`, `PaymentGateway`) and can be reused or extended."*
  - Priority 4 (Unresolved Doc Conflicts / Analysis Coverage): Surfaced only when `conflicts.length > 0` or `coverage.syntax_error_files.length > 0`.
- **Collapsible Case Settings (`Technical & Metadata` `<details>`):** Moves `Edit Integration Metadata` form and `constraints_json` off the default Overview fold. Zero fake ROI/savings/completion percentage claims.

### 4.2 Documentation Experience & Source Precedence (`DocumentationTab.tsx`, `ServiceSpecViewer.tsx`, `SourceExtractionList.tsx`) — *Part 3*
- **Multi-Document Processing & Per-Source Concise Summary (`Part 3A`):**
  - Keep existing independent upload, partial-failure resilience, and `analyse_docs` job polling intact.
  - Under **Unified Service Specification** (primary card), display a clean expandable section: **Uploaded Sources & Individual Contributions (N)** showing for *each* document its concise real extraction summary (`Endpoints discovered`, `Auth schemes`, `Required headers`, `Errors/Schemas`, `Warnings/Status`) without expanding full raw extracted prose.
  - Clicking `"View Source Details"` opens only that document's sections/warnings in an on-demand drawer or scrolled highlight (`doc-source-{id}`).
- **Clean Unified ServiceSpec (`Part 3B`):**
  - Organize strictly into clean expandable sections: **API Overview & Environments**, **Authentication & Headers**, **Endpoints (`N` expandable cards)**, **Rate Limits, Pagination & Constraints**, **Error Handling**, and **Missing / Unknown Documentation**.
  - Inside each endpoint row: show `METHOD`, `path`, `summary`, auth lock icon/label, and source origin tag by default; expand on click for full parameter table, request/response field schemas, and error status codes.
  - Remove inline `EvidenceTrail` repetition from every card face and remove the duplicate `Supporting Documentation References` bottom wall; replace with a clean `"Evidence (N)"` button per field/endpoint that opens a focused Evidence Popover/Drawer (preserving exact `source_id`, `schema_path`, `page_number`, `line_start-line_end`, `#anchor`, and `origin_url`).
- **Field-Level Source Precedence & Conflict Explanation (`Part 3C`):**
  - Replace generic *"Resolved by source precedence"* text with a crisp provenance layout populated from authoritative backend fields:
    - **Selected Value:** e.g. `BearerAuth` (Source: `payments-openapi.yaml` · `OpenAPI 3.x`)
    - **Alternative Found:** e.g. `X-Api-Key` (Source: `integration-notes.md` · `Markdown`)
    - **Precedence Rule Applied:** *"OpenAPI specification takes precedence over Postman, Markdown, HTML, and PDF sources."*
    - **Status:** `Resolved by source precedence` vs. `Unresolved conflict — review required` (e.g., competing OpenAPI/Markdown base URLs).
- **Minimal Justified Backend Enhancement (`Part 10`):**
  - In `backend/app/worker/handlers/analyse_docs.py` & `backend/app/services/spec/normalizer.py` & `backend/app/schemas/documentation.py`:
    1. Populate optional additive per-source extraction counts on `ServiceSpec.source_summary[]` (`endpoints_count`, `auth_schemes_count`, `required_headers_count`, `error_formats_count`, `base_urls_count`, `rate_limits_count`, `pagination_count`, `constraints_count`, `warnings_count`) from the actual `OpenApiParseResult` / `PostmanParseResult` / `EnrichedTextDocResult` objects prior to merging. Zero frontend metric fabrication!
    2. Add optional backward-compatible fields on `ConflictRecord` (`primary_source_id: str | None = None`, `primary_source_filename: str | None = None`, `precedence_rule: str | None = None`, `resolution_reason: str | None = None`, `competing_entries: list[ConflictAlternativeRef] = Field(default_factory=list)`) populated inside `build_service_spec_bundle()`. Older `ServiceSpecification` rows deserialize seamlessly with defaults.

### 4.3 PHP Repository Intelligence & Code Map (`RepositoryTab.tsx`) — *Part 4*
- **Repository Overview First:**
  - Concise summary banner: Primary framework (`Laravel` / `Symfony` / `Generic PHP`), framework detection evidence (`composer.json` constraint & target PHP version), analyzed vs. excluded files count, unresolved limitations (`syntax_error_files`, `unresolved_dynamic_constructs`) in plain English, and discovered capability summary.
- **Eliminate All 4 Raw JSON Dumps From Primary Sub-Tabs:**
  - Replace raw `<SafeJsonBlock>` dumps in `Auth & Validation`, `Responses & Config`, and `Coverage & Relations` with crisp structured UI tables/lists:
    - **Application Flows (`CapabilityMap.relationships`):** Stitch actual backend `ComponentRelationship` edges (`routes_to`, `protected_by`, `injects`, `calls`, `persists`) into readable flow chains:  
      `POST /v1/payments` -> `PaymentController::store` -> `PaymentGateway` -> `HttpClient (POST /v1/payments)` / `Model::Payment (payments)` — each node linked on-demand to exact `file_path:line_start-line_end`. Zero invented call edges where AST evidence lacks a relationship link!
    - **Validation & Security Table:** Render `validation_rules` (`target_symbol`, field -> rule chips) and `auth_and_middleware` cleanly in tables instead of JSON.
    - **Responses & Env Config Keys Table:** Render `responses_and_errors` (status codes, exception classes, payload keys) and `config_references` (`config_key` names only, `access_pattern`, `source_file`) cleanly.
    - **Technical Details / Raw Inspector:** Tuck raw `map_json` & excluded-file manifests behind a single collapsed `"Technical Diagnostics & Raw JSON"` toggle at the bottom.
- **Reusable Component Lens (`Part 4D`):**
  - Cross-reference current `GapMatrix` `matched_capabilities` (when available on the case) onto PHP components, tagging classes/methods with factual badges like `Used cleanly (REQ-...)` or `Partial candidate to extend` rather than listing isolated classes blindly.

### 4.4 Unified Comparison & Decision-First Gap Analysis (`GapMatrixTab.tsx`) — *Part 5*
- **Decision-Oriented Grouping & Filtering:**
  - Group / default-sort requirements by actionable engineering decision using a pure deterministic UI adapter (`gapDecisionAdapter.ts`) over backend `GapItem` fields (never altering backend `GapStatus`):
    1. **Fix / Conflicting (`conflicting_implementation`)** & **Create New (`missing`)** — surfaced first as action blockers.
    2. **Extend Existing (`partially_implemented`)** — existing PHP logic partially covers the requirement.
    3. **Investigate (`requires_investigation`, `undetermined`)** — explicit uncertainty preserved; never disguised as "missing" or "done".
    4. **Reuse Confirmed (`already_implemented`)** — collapsed or cleanly grouped as verified reusable capabilities.
- **Scannable Card Density:**
  - Default card state displays: `Requirement Description`, Decision Tag (`Reuse` / `Extend` / `Create New` / `Fix Conflict` / `Investigate`) + Authoritative `StatusBadge`, **What exists vs. What is missing** (concise 1–2 line summary), and **Recommended Next Action**.
  - On-demand `<details>` toggle (`"Evidence & Matching Details"`) expands side-by-side **Documentation Evidence** (with `"Inspect Source in Documentation"` jump) + **PHP Code Evidence** (`file:line` excerpt) + `matching_rule_id` + `uncertainty_notes` + confidence level.

### 4.5 Work-Proposal IntegrationPlan Review (`PlanReviewTab.tsx`) — *Part 6*
- **Work-Proposal Hierarchy (Replacing 15-section wall of scroll):**
  1. **Governance & Stale Status Banner + Version Selector** (clean version dropdown; historical versions clearly locked).
  2. **Proposal Overview Card:** Executive Summary + Current Capabilities to Reuse + Complexity Estimate badge (`Advisory Estimate Only`, `medium · 2–4 days`).
  3. **Actionable Decisions First — Blocking Open Questions (`Q-01`...) & Top Risks:** Promoted immediately below Summary so reviewers see blockers before reading implementation details.
  4. **What Changes (Files & Architecture):** Explicitly splits **Existing PHP Files to Reference / Modify** (verified in `CapabilityMap` / snapshot) vs. **Proposed New Files to Create** (AI proposal paths clearly badged `Proposed New File`).
  5. **Ordered Implementation Steps (DAG):** Clean vertical stepper/cards (`STEP-01`..`STEP-10`) showing `depends_on`, target requirements, affected files, acceptance criteria, and epistemic tag (`Verified fact`, `Inferred`, `Assumption`, `Recommendation`).
  6. **Technical Specification Appendices (Collapsed `<details>` by default):** Auth & Security keys, Request/Response Mappings, Error Handling & Retries, Database Changes, Testing Strategy, and Full Plan Metadata (`provider`, `model_name`, hashes, `ai_plan_run_id`).

### 4.6 Decision Lifecycle & Future Phase 5 Execution Experience (`PlanReviewTab.tsx`, `WorkflowTab.tsx`) — *Part 7*
- **6-Stage Governance Stepper inside `Plan & Governance` (and aligned in `IntegrationDetailPage`):**
  1. `Stage 1 — AI Proposal` (Complete when `IntegrationPlan` generated; code untouched)
  2. `Stage 2 — Human Plan Approval` (`Submit for Review` -> `Approve` / `Request Changes` / `Reject` + immutable ledger; **explicit copy: "Approving this plan authorizes the architectural approach only — no source code is modified."**)
  3. `Stage 3 — Execution Authorization` *(Phase 5 — Not Yet Available)*: Honest disabled panel explaining execution will require separate authorization bound to approved `plan_version`, `approval_digest`, `snapshot_hash`, and `gap_input_fingerprint`.
  4. `Stage 4 — Isolated Sandbox Implementation` *(Phase 5 — Planned)*
  5. `Stage 5 — Automated Validation & Tests` *(Phase 5 — Planned)*
  6. `Stage 6 — Human Diff Acceptance` *(Phase 5 — Planned)*
- **Zero Fake Interactive Buttons:** Phase 5 stage cards clearly state *"Available in Phase 5 (Execution Engine)"* cleanly without calling unimplemented APIs or enabling dead action triggers.

---

## 5. Phased Implementation Milestones (Gate B Roadmap)

| Milestone | Scope & Components Affected | Backend / Schema / Adapter Work | Security, Acceptance Criteria & Regression Tests | Relative Complexity |
| :--- | :--- | :--- | :--- | :---: |
| **M1 — Information Hierarchy & Progressive Disclosure Primitives** | `StatusBadge.tsx`, `global.css`, `tokens.css`, new `TechnicalDetailsToggle.tsx`, `KeyValueRow.tsx`, `IntegrationDetailPage.tsx` tab ordering & header cleanup | Fix minor TS type sync verified earlier (`RequirementCategory`, `GapEvidenceRef` already synced in `a118e76`). Zero backend changes. | Maintain all URL `?tab=` routes & workspace-scoped query keys; no visual clutter regressions; pass `tsc`, `eslint --max-warnings=0`, `vitest`, `vite build`. | **Low** |
| **M2 — Documentation Summary, Source Precedence & Evidence On-Demand** | Backend: `schemas/documentation.py`, `spec/normalizer.py`, `worker/handlers/analyse_docs.py`<br>Frontend: `types/api.ts`, `DocumentationTab.tsx`, `ServiceSpecViewer.tsx`, `SourceExtractionList.tsx`, `EvidenceTrail.tsx` | **Additive optional fields** on `ServiceSpec.source_summary[]` (per-source counts) and `ConflictRecord` (`primary_source_id`, `primary_source_filename`, `precedence_rule`, `resolution_reason`, `competing_entries`). | Backward-compatible deserialization for existing JSONB rows; secret redaction preserved; backend unit+integration test verifying precedence metadata & per-source counts; frontend Vitest tests verifying default hidden prose/JSON, source contribution summaries, and conflict precedence card. | **Medium** |
| **M3 — PHP Repository Code Map & Application Flow Visualizer** | `RepositoryTab.tsx`, new `CodeFlowVisualizer.tsx`, `ReuseCandidateList.tsx` | Zero backend changes required (uses `CapabilityMap.relationships`, `validation_rules`, `responses_and_errors`, `config_references`). | Eliminate all 4 raw JSON blocks from primary tabs (`Auth & Validation`, `Responses & Config`, `Coverage & Relations`, `Raw JSON`); flow diagram shows ONLY backend-verified relationships; Vitest checks verify flow rendering & secret-safe config-key-only display. | **Medium** |
| **M4 — Decision-First Gap Analysis & Reuse Adapter** | `GapMatrixTab.tsx`, new `gapDecisionAdapter.ts` | Zero backend changes (`GapMatrix` deterministic engine remains untouched authoritative truth). | Pure deterministic UI adapter projects `GapStatus` into `Reuse`, `Extend`, `Create New`, `Fix Conflict`, `Investigate` without disguising `requires_investigation`/`undetermined`; evidence boxes collapsed by default with on-demand expand & Docs source jump; Vitest verification. | **Medium** |
| **M5 — Work-Proposal Plan Review Experience** | `PlanReviewTab.tsx`, new `PlanSectionAccordion.tsx` | Zero backend changes. | Foreground Executive Summary, Reuse vs. New Files distinction, DAG Steps, Risks, Open Questions; collapse 6 technical appendices & internal hashes cleanly; preserve epistemic badges (`Verified fact`, `Inference`, `Assumption`, `Recommendation`) and all existing submit/approve/reject/409 flows. | **Medium** |
| **M6 — 6-Stage Decision & Honest Future Execution Experience** | `PlanReviewTab.tsx`, `WorkflowPipelineStepper.tsx`, `WorkflowTab.tsx`, new `ExecutionBoundaryRoadmap.tsx` | Zero backend changes (`workflow/service.py` manual transition guard already locked in `a118e76`). | Clear Stage 1–2 live governance vs. Stage 3–6 honest Phase 5 planned preview; explicit copy confirming plan approval does not alter PHP files; zero dead buttons; Vitest assertions for all 6 stages & `viewer` read-only state. | **Low** |
| **M7 — Executive Overview, Key Findings & Final Polish** | `IntegrationDetailPage.tsx` (Overview view), new `ExecutiveKeyFindings.tsx`, E2E regression refresh | Zero backend changes (aggregates real API responses cleanly). | Factual 4-card overview + 3–5 priority Key Findings + top risk/blocker callout + collapsible case metadata/JSON; zero invented percentages/ROI; full `pytest`, `tsc`, `eslint --max-warnings=0`, `vitest`, `vite build`, and live browser smoke pass. | **Low–Medium** |

---

## 6. Technical Risks & Guardrails

1. **Risk — Over-simplification Hiding Uncertainty (`GapStatus` integrity):** Collapsing details must never transform `requires_investigation` or `undetermined` requirements into `"missing"` or `"implemented"`. *Mitigation:* Unit tests strictly assert `gapDecisionAdapter` maps both uncertain statuses exclusively to `"Investigate"` with original `StatusBadge` preserved.
2. **Risk — Fabricating Architectural Flow Links or Per-Source Summaries in Frontend:** Guessing which OpenAPI endpoint came from which file or guessing PHP call chains breaks provenance. *Mitigation:* Implement additive backend metadata for M2 (`source_summary` & `ConflictRecord`) and bind M3 flow chains strictly to `CapabilityMap.relationships`.
3. **Risk — Breaking Existing Tests & Deep Links:** 38 frontend Vitest assertions and `?tab=` deep links depend on existing labels and routes. *Mitigation:* Preserve all existing tab URL slugs and test contracts cleanly across milestones, updating tests alongside each reviewed milestone.
4. **Risk — Presenting Phase 5 Execution Controls Prematurely:** Enabling "Execute Plan" buttons before Milestone 5.1+ backend exists would create dead UI buttons. *Mitigation:* Render Stage 3–6 as explicit read-only Phase 5 readiness steps locked behind an honest unavailable notice.
