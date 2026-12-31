import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GapMatrixTab } from "../features/planning/GapMatrixTab";
import { PlanReviewTab } from "../features/planning/PlanReviewTab";
import { IntegrationDetailPage } from "../pages/IntegrationDetailPage";
import type {
  CapabilityMapResponse,
  DocumentationListResponse,
  GapMatrixResponse,
  IntegrationCase,
  IntegrationPlanListResponse,
  IntegrationPlanResponse,
  Job,
  PlanApprovalResponse,
  PlanDecisionListResponse,
  ServiceSpecificationResponse,
} from "../types/api";

const mockUseAuth = vi.fn();

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => mockUseAuth(),
}));

const CASE_ID = "case-4500-0001";
const DOC_SRC_ID = "doc-src-1001";
const USER_ID_A = "user-dev-1001";
const USER_ID_B = "user-rev-2002";

function makeCase(overrides: Partial<IntegrationCase> = {}): IntegrationCase {
  return {
    id: CASE_ID,
    workspace_id: "ws-1",
    created_by: USER_ID_A,
    title: "Stripe Billing PHP Sync",
    goal: "Integrate Stripe Invoices API into Laravel billing service",
    status: "gaps_identified",
    current_stage: 5,
    repo_source_path: null,
    active_doc_hash: "doc-hash-0001",
    active_commit_sha: null,
    active_plan_version: 2,
    constraints_json: { php: "8.2" },
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-08T10:00:00Z",
    ...overrides,
  };
}

function makeDocsList(): DocumentationListResponse {
  return {
    sources: [
      {
        id: DOC_SRC_ID,
        case_id: CASE_ID,
        created_by: USER_ID_A,
        source_type: "openapi",
        origin_kind: "upload",
        origin_url: null,
        original_filename: "stripe-openapi.yaml",
        content_sha256: "abc123def456",
        byte_size: 4096,
        parser_version: "1.0.0",
        parse_status: "parsed",
        warnings_json: [],
        parse_error_json: null,
        created_at: "2026-12-01T10:01:00Z",
      },
    ],
    sections: [
      {
        id: "sec-1",
        source_id: DOC_SRC_ID,
        case_id: CASE_ID,
        section_order: 1,
        section_key: "invoices",
        heading: "Create Invoice Endpoint",
        page_number: null,
        source_pointer_json: { path: "/v1/invoices" },
        content_text: "POST /v1/invoices requires Idempotency-Key and Bearer token",
        created_at: "2026-12-01T10:01:00Z",
      },
    ],
    total_sections: 1,
  };
}

function makeServiceSpec(): ServiceSpecificationResponse {
  return {
    id: "spec-1",
    case_id: CASE_ID,
    created_by_job_id: "job-doc-1",
    version: 1,
    doc_bundle_hash: "doc-hash-0001",
    spec_json: {
      title: "Stripe Invoices API",
      api_version: "2026-01",
      doc_bundle_hash: "doc-hash-0001",
      base_urls: [],
      auth_schemes: [],
      endpoints: [
        {
          method: "POST",
          path: "/v1/invoices",
          summary: "Create invoice",
          tags: [],
          auth_scheme_names: ["bearerAuth"],
          parameters: [],
          responses: [],
          error_codes: ["409"],
          confidence: "documented",
          evidence: [],
        },
      ],
      required_headers: [],
      webhooks: [],
      rate_limits: [],
      pagination: [],
      error_formats: [],
      constraints: [],
      conflicts: [],
      unknown_fields: [],
      source_summary: [],
      documentation_references: [],
      extraction_warnings: [],
    },
    created_at: "2026-12-01T10:02:00Z",
  };
}

function makeCapabilityMap(): CapabilityMapResponse {
  return {
    id: "cap-1",
    case_id: CASE_ID,
    repository_source_id: "repo-1",
    created_by_job_id: "job-repo-1",
    version: 1,
    snapshot_hash: "repo-snap-0001",
    primary_framework: "laravel",
    map_json: {
      schema_version: "1.0",
      repo_source_id: "repo-1",
      snapshot_hash: "repo-snap-0001",
      commit_sha: null,
      framework_detection: {
        primary_framework: "laravel",
        php_version_constraint: "^8.2",
        parser_target_php_version: "8.2",
        parser_runtime_php_version: "8.2",
        nikic_parser_version: "5.0",
        php_version_resolution_status: "exact",
        detected_frameworks: [{ name: "laravel", version_constraint: "^11.0", confidence: "documented" }],
        composer_packages: [],
      },
      coverage: {
        total_files_in_archive: 10,
        analyzed_php_files: 10,
        excluded_files_count: 0,
        truncated: false,
        syntax_error_files: [],
        version_mismatch_files: [],
        unresolved_dynamic_constructs: [],
        limitations: [],
      },
      routes: [],
      controllers: [],
      services: [],
      persistence_models: [],
      external_http_clients: [],
      auth_and_middleware: [],
      validation_rules: [],
      responses_and_errors: [],
      config_references: [],
      relationships: [],
      analysis_warnings: [],
    },
    created_at: "2026-12-01T10:03:00Z",
  };
}

function makeGapMatrix(overrides: Partial<GapMatrixResponse> = {}): GapMatrixResponse {
  const base: GapMatrixResponse = {
    id: "gm-1",
    case_id: CASE_ID,
    service_spec_id: "spec-1",
    capability_map_id: "cap-1",
    created_by_job_id: "job-gap-1",
    version: 1,
    service_spec_version: 1,
    capability_map_version: 1,
    doc_bundle_hash: "doc-hash-0001",
    snapshot_hash: "repo-snap-0001",
    engine_version: "1.0.0",
    rules_version: "1.0.0",
    input_fingerprint: "gap-fp-aaaa111122223333",
    analysis_status: "valid",
    is_current: true,
    primary_framework: "laravel",
    summary: {
      total_requirements: 2,
      already_implemented: 0,
      partially_implemented: 1,
      missing: 1,
      conflicting_implementation: 0,
      requires_investigation: 0,
      undetermined: 0,
    },
    matrix_json: {
      schema_version: "1.0",
      engine_version: "1.0.0",
      rules_version: "1.0.0",
      service_spec_id: "spec-1",
      service_spec_version: 1,
      doc_bundle_hash: "doc-hash-0001",
      capability_map_id: "cap-1",
      capability_map_version: 1,
      snapshot_hash: "repo-snap-0001",
      primary_framework: "laravel",
      input_fingerprint: "gap-fp-aaaa111122223333",
      analysis_status: "valid",
      generated_at: "2026-12-08T09:00:00Z",
      summary: {
        total_requirements: 2,
        already_implemented: 0,
        partially_implemented: 1,
        missing: 1,
        conflicting_implementation: 0,
        requires_investigation: 0,
        undetermined: 0,
      },
      items: [
        {
          requirement_id: "REQ-EP-001",
          requirement_description: "Implement POST /v1/invoices sync client",
          category: "endpoint",
          service_spec_fact: {
            spec_section: "endpoints",
            fact_key: "POST /v1/invoices",
            summary: "POST /v1/invoices requires JSON invoice payload",
            details_json: {},
            confidence: "documented",
          },
          doc_evidence: [
            {
              source_id: DOC_SRC_ID,
              filename: "stripe-openapi.yaml",
              format: "openapi",
              heading: "Invoices API",
              schema_path: "paths./v1/invoices.post",
              extraction_method: "openapi_parser",
              confidence: "documented",
              excerpt: "POST /v1/invoices creates a finalized invoice.",
            },
          ],
          matched_capabilities: [],
          code_evidence: [],
          evidence_refs: [
            {
              source_kind: "documentation",
              source_id: DOC_SRC_ID,
              location: "paths./v1/invoices.post",
              symbol_or_path: "stripe-openapi.yaml",
              confidence: "documented",
              excerpt: "POST /v1/invoices creates a finalized invoice.",
            },
          ],
          status: "missing",
          confidence: "documented",
          explanation: "No outbound HTTP call targets /v1/invoices.",
          risk_level: "high",
          risk_or_impact: "Invoice syncing is blocked.",
          recommended_next_action: "Add BillingInvoiceClient method.",
          uncertainty_notes: [],
          matching_rule_id: "RULE-ENDPOINT-MISSING",
        },
        {
          requirement_id: "REQ-AUTH-001",
          requirement_description: "Send Bearer API key header",
          category: "authentication",
          service_spec_fact: {
            spec_section: "auth_schemes",
            fact_key: "bearerAuth",
            summary: "Authorization Bearer header",
            details_json: {},
            confidence: "inferred",
          },
          doc_evidence: [
            {
              source_id: "missing-doc-src",
              filename: "notes.md",
              format: "markdown",
              heading: "Auth section",
              confidence: "inferred",
              excerpt: "Use Bearer token from config.",
            },
          ],
          matched_capabilities: [
            {
              capability_id: "cap-auth-1",
              capability_section: "auth_mechanisms",
              symbol_or_path: "App\\Services\\BillingGateway",
              implementation_status: "inferred",
              confidence: "inferred",
              match_signals: ["token_header"],
            },
          ],
          code_evidence: [
            {
              repo_source_id: "repo-1",
              file_path: "app/Services/BillingGateway.php",
              line_start: 14,
              line_end: 24,
              symbol_name: "BillingGateway::headers",
              extraction_method: "php_ast",
              confidence: "inferred",
              excerpt: "$headers['Authorization'] = 'Bearer ' . $key;",
            },
          ],
          evidence_refs: [
            {
              source_kind: "code",
              source_id: "repo-1",
              location: "app/Services/BillingGateway.php:14-24",
              symbol_or_path: "BillingGateway::headers",
              confidence: "inferred",
              excerpt: "$headers['Authorization'] = 'Bearer ' . $key;",
            },
          ],
          status: "partially_implemented",
          confidence: "inferred",
          explanation: "Auth header helper exists but lacks key rotation config.",
          risk_level: "medium",
          risk_or_impact: "Key management gap.",
          recommended_next_action: "Bind config key name stripe.secret_key.",
          uncertainty_notes: ["Webhook signature secret unconfirmed."],
          matching_rule_id: "RULE-AUTH-PARTIAL",
        },
      ],
      unresolved_doc_conflicts: [],
      unknown_spec_fields: ["webhooks.retry_backoff"],
      coverage_limitations: ["Dynamic container bindings were not executed."],
    },
    total_items: 2,
    limit: 200,
    offset: 0,
    created_at: "2026-12-08T09:00:00Z",
  };
  return { ...base, ...overrides };
}

function makePlanResponse(
  overrides: Partial<IntegrationPlanResponse> = {},
): IntegrationPlanResponse {
  const base: IntegrationPlanResponse = {
    id: "plan-2",
    workspace_id: "ws-1",
    case_id: CASE_ID,
    version: 2,
    gap_matrix_id: "gm-1",
    gap_matrix_version: 1,
    service_spec_id: "spec-1",
    service_spec_version: 1,
    capability_map_id: "cap-1",
    capability_map_version: 1,
    gap_input_fingerprint: "gap-fp-aaaa111122223333",
    service_spec_fingerprint: "spec-fp-1",
    doc_bundle_hash: "doc-hash-0001",
    snapshot_hash: "repo-snap-0001",
    plan_content_hash: "plan-hash-bbbb44445555",
    ai_plan_run_id: "run-1",
    created_by_job_id: "job-plan-1",
    provider: "deterministic_mock",
    model_name: "mock-architect-v1",
    prompt_template_id: "integration_plan",
    prompt_template_version: "v1.2",
    primary_framework: "laravel",
    status: "awaiting_approval",
    is_current: true,
    is_stale: false,
    submitted_by: USER_ID_A,
    submitted_at: "2026-12-08T09:15:00Z",
    submission_correlation_id: "corr-sub-1",
    latest_decision: null,
    latest_decision_by: null,
    latest_decision_at: null,
    latest_decision_reason: null,
    approval_applicable_to_current_inputs: false,
    plan_json: {
      executive_summary: "Implement Laravel BillingInvoiceClient and config bindings cleanly.",
      current_capabilities_summary: "Laravel app uses Guzzle HTTP client via BillingGateway.",
      identified_gaps_summary: [
        {
          requirement_id: "REQ-EP-001",
          deterministic_status: "missing",
          planning_note: "Create invoice sync action.",
          epistemic_status: "verified_fact",
        },
      ],
      architecture_changes: [
        {
          title: "Introduce BillingInvoiceClient",
          rationale: "Isolate outbound HTTP mapping cleanly.",
          requirement_ids: ["REQ-EP-001"],
          doc_source_ids: [DOC_SRC_ID],
          code_files: ["app/Services/BillingGateway.php"],
          epistemic_status: "recommendation",
        },
      ],
      existing_files_to_reference: [
        {
          file_path: "app/Services/BillingGateway.php",
          role: "HTTP client wrapper",
          reason: "Reuses configured HTTP transport.",
        },
      ],
      proposed_file_changes: [
        {
          action: "create",
          file_path: "app/Services/BillingInvoiceClient.php",
          component_role: "Service Client",
          summary: "Implements POST /v1/invoices sync.",
          requirement_ids: ["REQ-EP-001"],
          epistemic_status: "recommendation",
        },
      ],
      api_integration_steps: [
        {
          step_id: "STEP-1",
          step_order: 1,
          title: "Bind Stripe config keys",
          description: "Declare STRIPE_API_KEY config key without hardcoding values.",
          depends_on: [],
          target_requirement_ids: ["REQ-AUTH-001"],
          affected_files: ["config/services.php"],
          acceptance_criteria: ["Config key resolved via env"],
          doc_source_ids: [DOC_SRC_ID],
          epistemic_status: "recommendation",
        },
        {
          step_id: "STEP-2",
          step_order: 2,
          title: "Implement invoice creation call",
          description: "Add createInvoice method targeting /v1/invoices.",
          depends_on: ["STEP-1"],
          target_requirement_ids: ["REQ-EP-001"],
          affected_files: ["app/Services/BillingInvoiceClient.php"],
          acceptance_criteria: ["Idempotency-Key attached on POST"],
          doc_source_ids: [DOC_SRC_ID],
          epistemic_status: "inferred_from_evidence",
        },
      ],
      auth_and_security_requirements: [
        {
          requirement_id: "REQ-AUTH-001",
          mechanism: "Bearer Token",
          config_keys_only: ["SERVICES_STRIPE_SECRET_KEY"],
          implementation_notes: "Read secret via Laravel config only.",
          epistemic_status: "verified_fact",
        },
      ],
      request_response_mappings: [
        {
          requirement_id: "REQ-EP-001",
          method: "POST",
          path: "/v1/invoices",
          request_fields: ["customer_id", "amount_due"],
          response_fields: ["invoice_id", "status"],
          mapping_notes: "Map amount_due in integer cents.",
          epistemic_status: "inferred_from_evidence",
        },
      ],
      error_handling_and_retries: [
        {
          scope: "Invoice creation 429/5xx",
          status_codes: ["429", "503"],
          retry_policy: "Exponential backoff max 3 attempts",
          idempotency_strategy: "UUIDv4 Idempotency-Key per attempt",
          requirement_ids: ["REQ-EP-001"],
          epistemic_status: "recommendation",
        },
      ],
      database_changes: [
        {
          change_type: "none_required",
          target: "invoices",
          reason: "Existing external_invoice_id column sufficient.",
          epistemic_status: "assumption",
        },
      ],
      testing_strategy: {
        framework_test_runner: "phpunit",
        unit_tests: ["BillingInvoiceClientTest"],
        mock_integration_tests: ["HttpFakeInvoiceSyncTest"],
        contract_checks: ["Validate request fields match OpenAPI"],
        regression_scope: ["Existing BillingGateway tests"],
      },
      risks_and_dependencies: [
        {
          risk: "Rate limit burst on batch invoice sync",
          severity: "medium",
          mitigation: "Queue batch requests with backoff",
          related_requirement_ids: ["REQ-EP-001"],
        },
      ],
      open_questions: [
        {
          question_id: "OQ-1",
          question: "Should failed invoice webhooks auto-void drafts?",
          why_needed: "Determines compensation flow",
          related_requirement_id: "REQ-EP-001",
          blocking: true,
        },
      ],
      complexity_estimate: {
        level: "medium",
        estimated_person_days_range: "2-4",
        is_estimate: true,
        estimate_disclaimer:
          "Advisory estimate only; subject to developer verification and environment constraints.",
      },
    },
    steps: [
      {
        id: "step-row-1",
        plan_id: "plan-2",
        case_id: CASE_ID,
        step_id: "STEP-1",
        step_order: 1,
        title: "Bind Stripe config keys",
        description: "Declare STRIPE_API_KEY config key without hardcoding values.",
        depends_on_json: [],
        target_requirement_ids_json: ["REQ-AUTH-001"],
        affected_files_json: ["config/services.php"],
        acceptance_criteria_json: ["Config key resolved via env"],
        doc_source_ids_json: [DOC_SRC_ID],
        epistemic_status: "recommendation",
        created_at: "2026-12-08T09:10:00Z",
      },
      {
        id: "step-row-2",
        plan_id: "plan-2",
        case_id: CASE_ID,
        step_id: "STEP-2",
        step_order: 2,
        title: "Implement invoice creation call",
        description: "Add createInvoice method targeting /v1/invoices.",
        depends_on_json: ["STEP-1"],
        target_requirement_ids_json: ["REQ-EP-001"],
        affected_files_json: ["app/Services/BillingInvoiceClient.php"],
        acceptance_criteria_json: ["Idempotency-Key attached on POST"],
        doc_source_ids_json: [DOC_SRC_ID],
        epistemic_status: "inferred_from_evidence",
        created_at: "2026-12-08T09:10:00Z",
      },
    ],
    approvals: [],
    generated_at: "2026-12-08T09:10:00Z",
    created_at: "2026-12-08T09:10:00Z",
    updated_at: "2026-12-08T09:15:00Z",
  };
  return { ...base, ...overrides };
}

function makePlanList(current = 2): IntegrationPlanListResponse {
  return {
    items: [
      {
        id: "plan-2",
        workspace_id: "ws-1",
        case_id: CASE_ID,
        version: 2,
        gap_matrix_id: "gm-1",
        gap_matrix_version: 1,
        service_spec_id: "spec-1",
        service_spec_version: 1,
        capability_map_id: "cap-1",
        capability_map_version: 1,
        gap_input_fingerprint: "gap-fp-aaaa111122223333",
        service_spec_fingerprint: "spec-fp-1",
        doc_bundle_hash: "doc-hash-0001",
        snapshot_hash: "repo-snap-0001",
        ai_plan_run_id: "run-1",
        created_by_job_id: "job-plan-1",
        provider: "deterministic_mock",
        model_name: "mock-architect-v1",
        prompt_template_id: "integration_plan",
        prompt_template_version: "v1.2",
        primary_framework: "laravel",
        status: "awaiting_approval",
        is_current: true,
        is_stale: false,
        submitted_by: USER_ID_A,
        submitted_at: "2026-12-08T09:15:00Z",
        submission_correlation_id: "corr-sub-1",
        latest_decision: null,
        latest_decision_by: null,
        latest_decision_at: null,
        latest_decision_reason: null,
        approval_applicable_to_current_inputs: false,
        executive_summary: "v2 summary",
        steps_count: 2,
        open_questions_count: 1,
        generated_at: "2026-12-08T09:10:00Z",
        created_at: "2026-12-08T09:10:00Z",
        updated_at: "2026-12-08T09:15:00Z",
      },
      {
        id: "plan-1",
        workspace_id: "ws-1",
        case_id: CASE_ID,
        version: 1,
        gap_matrix_id: "gm-1",
        gap_matrix_version: 1,
        service_spec_id: "spec-1",
        service_spec_version: 1,
        capability_map_id: "cap-1",
        capability_map_version: 1,
        gap_input_fingerprint: "gap-fp-old0000",
        service_spec_fingerprint: "spec-fp-0",
        doc_bundle_hash: "doc-hash-0000",
        snapshot_hash: "repo-snap-0000",
        ai_plan_run_id: "run-0",
        created_by_job_id: "job-plan-0",
        provider: "deterministic_mock",
        model_name: "mock-architect-v1",
        prompt_template_id: "integration_plan",
        prompt_template_version: "v1.0",
        primary_framework: "laravel",
        status: "superseded",
        is_current: false,
        is_stale: false,
        submitted_by: USER_ID_A,
        submitted_at: "2026-12-07T09:15:00Z",
        submission_correlation_id: null,
        latest_decision: "changes_requested",
        latest_decision_by: USER_ID_B,
        latest_decision_at: "2026-12-07T10:00:00Z",
        latest_decision_reason: "Add idempotency key step",
        approval_applicable_to_current_inputs: false,
        executive_summary: "v1 summary",
        steps_count: 1,
        open_questions_count: 0,
        generated_at: "2026-12-07T09:10:00Z",
        created_at: "2026-12-07T09:10:00Z",
        updated_at: "2026-12-07T10:00:00Z",
      },
    ],
    total: 2,
    limit: 100,
    offset: 0,
    current_version: current,
  };
}

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderWithQuery(ui: React.ReactElement, route = `/integrations/${CASE_ID}`) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[route]}>
          <Routes>
            <Route path="/integrations/:caseId" element={ui} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}

describe("Phase 4.5 Frontend GapMatrix & Plan Review Workflow", () => {
  beforeEach(() => {
    mockUseAuth.mockReturnValue({
      isAuthenticated: true,
      user: { id: USER_ID_A, email: "dev@example.com", full_name: "Dev", is_active: true },
      workspaces: [],
      selectedWorkspace: null,
      selectedWorkspaceId: "ws-1",
      currentRole: "developer",
      canWrite: true,
      login: vi.fn(),
      logout: vi.fn(),
      selectWorkspace: vi.fn(),
      refreshSession: vi.fn(),
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each(["succeeded", "failed"])("chains only a verified gap job (%s)", async (status) => {
    const plans: unknown[] = [];
    const go = vi.fn();
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input.toString();
      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse(makeCapabilityMap());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/gap-analysis")) return jsonResponse({
        id: "paired", case_id: CASE_ID, job_type: "analyse_gaps", status,
        result_json: { input_fingerprint: "b".repeat(64) },
      }, 202);
      if (url.includes("/plans")) {
        plans.push(JSON.parse(String(init?.body)));
        return jsonResponse({id: "new-plan"}, 202);
      }
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0 });
      return jsonResponse(makeGapMatrix());
    }));
    renderWithQuery(<GapMatrixTab caseId={CASE_ID} onNavigateTab={go} />);
    const run = await screen.findByRole("button", { name: "Analyse gaps and generate AI plan" });
    await waitFor(() => expect(run).toBeEnabled());
    fireEvent.click(run);
    if (status === "succeeded") {
      await waitFor(() => expect(go).toHaveBeenCalledWith("plans"));
      expect(plans).toEqual([expect.objectContaining({expected_gap_input_fingerprint:"b".repeat(64)})]);
    } else {
      await waitFor(() => expect(run).toBeEnabled());
      expect(plans).toHaveLength(0);
    }
  });

  it("renders GapMatrix summary, filters, side-by-side evidence, and triggers analysis with Idempotency-Key", async () => {
    let gapJobs: Job[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse(makeCapabilityMap());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: gapJobs, total: gapJobs.length, limit: 10, offset: 0 });
      if (url.includes("/gap-analysis") && method === "POST") {
        const headers = new Headers(init?.headers);
        expect(headers.get("Idempotency-Key")).toBeTruthy();
        const queued: Job = {
          id: "job-gap-new",
          case_id: CASE_ID,
          created_by: USER_ID_A,
          job_type: "analyse_gaps",
          status: "queued",
          progress_pct: 0,
          current_step: null,
          attempts: 0,
          max_attempts: 3,
          payload_json: {},
          result_json: null,
          error_json: null,
          lease_owner: null,
          lease_expires_at: null,
          heartbeat_at: null,
          started_at: null,
          finished_at: null,
          created_at: "2026-12-08T10:00:00Z",
        };
        gapJobs = [queued];
        return jsonResponse(queued, 202);
      }
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    const onNavigateTab = vi.fn();
    renderWithQuery(<GapMatrixTab caseId={CASE_ID} onNavigateTab={onNavigateTab} />);

    expect(await screen.findByText("Gap analysis v1")).toBeInTheDocument();
    expect(screen.getByText("REQ-EP-001")).toBeInTheDocument();
    expect(screen.getByText("REQ-AUTH-001")).toBeInTheDocument();
    expect(screen.getByText("app/Services/BillingGateway.php:14-24")).toBeInTheDocument();
    expect(screen.getByText("Coverage Limitations, Unknown Fields & Unresolved Doc Conflicts (2)")).toBeInTheDocument();

    // Valid doc source jump works; invalid doc source does not show jump button
    for (const summary of screen.getAllByText("Why did we identify this?")) {
      expect(summary.parentElement).not.toHaveAttribute("open");
      fireEvent.click(summary);
      expect(summary.parentElement).toHaveAttribute("open");
    }
    const docButtons = screen.getAllByRole("button", { name: "Inspect Source in Documentation" });
    expect(docButtons).toHaveLength(1);
    fireEvent.click(docButtons[0]);
    expect(onNavigateTab).toHaveBeenCalledWith("documentation", { sourceId: DOC_SRC_ID });

    // Search + category filter + clear filters
    const searchInput = screen.getByLabelText("Search requirements");
    fireEvent.change(searchInput, { target: { value: "invoices" } });
    expect(screen.getByText("REQ-EP-001")).toBeInTheDocument();
    expect(screen.queryByText("REQ-AUTH-001")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear Filters" }));
    expect(screen.getByText("REQ-AUTH-001")).toBeInTheDocument();

    // Re-run gap analysis with Idempotency-Key
    fireEvent.click(screen.getByRole("button", { name: /Re-run Gap Analysis/i }));
    expect(await screen.findByText(/Gap analysis queued/i)).toBeInTheDocument();
  });

  it("shows missing prerequisite warning when CapabilityMap is absent", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse({ detail: "Not found" }, 404);
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.includes("/gaps")) return jsonResponse({ detail: "Not found" }, 404);
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<GapMatrixTab caseId={CASE_ID} />);
    expect(await screen.findByText(/Prerequisites incomplete:/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Run Gap Analysis/i })).toBeDisabled();
  });

  it.each([true, false])("shows the current design without approval controls (outline %s)", async (withOutline) => {
    const gap = makeGapMatrix();
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.endsWith("/plan-designs/design-job")) return jsonResponse({
        objective:"Review changes",sections:[],questions:[],proposals:[],evidence:[],
        implementation_outline: withOutline ? [{
          id:"REQ-0",operation:"POST /quotes",change:"Verify the exact operation",
          target:"app/Quote.php",test:"tests/QuoteTest.php",check:"Capture a fake request",
          after:"Confirm the target",gates:"REQ-2"
        }] : undefined,
        trace:["proposed work","optional","investigation"].map((disposition,i)=>({
          id:"REQ-"+i,description:"Quote "+i,operation:"POST /quotes",classification:i===1?"optional_unselected":"missing",
          risk:"medium",documentation:"quotes",php:"not observed",action:"review",reason:"scope",
          disposition,
        })),
        rules:"rules",digest:"digest",
      });
      if (url.includes("/gaps")) return jsonResponse(gap);
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({
        items: [{
          id: "design-job", case_id: CASE_ID, job_type: "generate_plan", status: "succeeded",
          result_json: { status: "design_only", gap_matrix_id: "gm-1",
            gap_input_fingerprint: "gap-fp-aaaa111122223333" },
        }], total: 1,
      });
      if (url.includes("/plans?")) return jsonResponse({ ...makePlanList(), items: [], total: 0 });
      return jsonResponse({ detail: "Not found" }, 404);
    }));
    const { client } = renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    expect(await screen.findByRole("button", { name: "Download Implementation Design" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Download Markdown" })).toBeEnabled();
    expect(screen.getByText("1 proposed work item")).toBeVisible();
    expect(screen.getByText("1 optional input")).toBeVisible();
    expect(screen.getByText("1 investigation")).toBeVisible();
    if (withOutline) {
      expect(screen.queryByText("0 executable changes")).toBeNull();
      screen.getByText(/1\. POST \/quotes/).click();
      expect(screen.getByText("app/Quote.php")).toBeVisible();
      expect(screen.getByText("tests/QuoteTest.php")).toBeVisible();
      expect(screen.getByText(/Capture a fake request/)).toBeVisible();
    } else {
      expect(screen.getByText("0 executable changes")).toBeVisible();
    }
    expect(screen.queryByText(/ready for review/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /approve plan/i })).not.toBeInTheDocument();
    gap.input_fingerprint = "different";
    await client.invalidateQueries({ queryKey: ["gap-matrix"] });
    await waitFor(() => expect(screen.queryByLabelText("Implementation design")).toBeNull());
  });

  it("retains verified reports when a failed retry has displaced the design from recent jobs", async () => {
    const gap = { ...makeGapMatrix(), saved_design_job_id: "old-job", review_notes: ["Partial snapshot"] };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.endsWith("/plan-designs/old-job")) return jsonResponse({
        objective:"Saved work", sections:[], questions:[], proposals:[{
          path:"tests/Feature/TransferTest.php", symbol:"TransferTest::test_contract",
          purpose:"Check transfers", basis:"Inferred directory", rationale:"Keep transfers offline",
          dependencies:["TransferController"], checks:["Reject invalid amounts"], requirements:["REQ-A"],
        }], trace:[], evidence:[],
        rules:"rules", digest:"digest", review_notes: gap.review_notes,
      });
      if (url.includes("/gaps")) return jsonResponse(gap);
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({items:[{
        id:"retry", case_id:CASE_ID, job_type:"generate_plan", status:"failed",
        error_json:{message:"Provider timeout"},
      }], total:12});
      if (url.includes("/plans?")) return jsonResponse({...makePlanList(), items:[], total:0});
      return jsonResponse({detail:"Not found"},404);
    }));
    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    expect(await screen.findByText("Saved work")).toBeVisible();
    screen.getByText("tests/Feature/TransferTest.php").click();
    expect(await screen.findByText(/Inferred directory/)).toBeVisible();
    expect(screen.getByText(/Keep transfers offline/)).toBeVisible();
    expect(screen.getByText(/TransferController/)).toBeVisible();
    expect(screen.getByText("Reject invalid amounts")).toBeVisible();
    expect(screen.getByText(/Related investigations · REQ-A/)).toBeVisible();
    expect(screen.getByText("Partial snapshot")).toBeVisible();
    expect(screen.getByText(/latest retry failed/)).toBeVisible();
    expect(screen.getByRole("button",{name:"Download ZIP"})).toBeEnabled();
    expect(screen.queryByRole("button",{name:/approve plan/i})).toBeNull();
  });

  it("withholds downloads on a design verification failure", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({
        items: [{id:"job",case_id:CASE_ID,job_type:"generate_plan",status:"succeeded",
          result_json:{status:"design_only",gap_matrix_id:"gm-1",
            gap_input_fingerprint:"gap-fp-aaaa111122223333"}}],total:1,
      });
      if (url.includes("/plans?")) return jsonResponse({ ...makePlanList(), items: [], total: 0 });
      return jsonResponse({detail:"Source mismatch"},422);
    }));
    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    expect(await screen.findByRole("button",{name:"Retry design"})).toBeEnabled();
    expect(screen.queryByRole("button",{name:"Download ZIP"})).toBeNull();
  });

  it("replaces queued feedback with a single provider outage and preserves manual retry", async () => {
    const queued = {
      id: "job-new", case_id: CASE_ID, job_type: "generate_plan", status: "queued",
      error_json: null,
    };
    let job: object | null = null;
    let posts = 0;
    const failure = "AI provider temporarily unavailable (HTTP 503).";
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input.toString();
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({
        items: job ? [job] : [], total: job ? 1 : 0, limit: 10, offset: 0,
      });
      if (url.endsWith("/plans") && init?.method === "POST") {
        posts++;
        job = queued;
        return jsonResponse(queued, 202);
      }
      if (url.includes("/plans?")) return jsonResponse({ ...makePlanList(), items: [], total: 0 });
      return jsonResponse({ detail: "Not found" }, 404);
    }));
    const { client } = renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    const generate = screen.getByRole("button", { name: /Generate Integration Plan/i });
    await waitFor(() => expect(generate).toBeEnabled());
    fireEvent.click(generate);
    expect(await screen.findByRole("button", { name: /Generating Plan/i })).toBeDisabled();
    job = { ...queued, status: "failed", error_json: { message: failure } };
    await client.invalidateQueries({ queryKey: ["jobs"] });
    expect(await screen.findByText(/Your Gap Analysis is saved/)).toBeInTheDocument();
    expect(screen.queryByText(/Plan generation queued/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/No IntegrationPlan generated yet/i)).not.toBeInTheDocument();
    expect(generate).toBeEnabled();
    expect(posts).toBe(1);
  });

  it("renders all 15 plan sections, version selector, historical protection, and stale warning", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.endsWith("/plans/current")) return jsonResponse(makePlanResponse());
      if (url.endsWith("/plans/1")) {
        return jsonResponse(
          makePlanResponse({
            id: "plan-1",
            version: 1,
            status: "superseded",
            is_current: false,
            is_stale: true,
          }),
        );
      }
      if (url.includes("/plans/2/decisions") || url.includes("/plans/1/decisions")) {
        return jsonResponse({
          items: [],
          total: 0,
          plan_version: 2,
          plan_status: "awaiting_approval",
          approval_applicable_to_current_inputs: false,
        } satisfies PlanDecisionListResponse);
      }
      if (url.includes("/plans")) return jsonResponse(makePlanList(2));
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);

    expect(await screen.findByText("Implementation plan v2")).toBeInTheDocument();
    expect(screen.getByText(/Implement Laravel BillingInvoiceClient/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Advisory estimate only; subject to developer verification/i),
    ).toBeInTheDocument();
    expect(screen.getByText("OQ-1")).toBeInTheDocument();
    expect(screen.getByText(/After Bind Stripe config keys/i)).toBeInTheDocument();
    expect(screen.getByText("SERVICES_STRIPE_SECRET_KEY")).toBeInTheDocument();
    expect(screen.getByText("BillingInvoiceClientTest")).toBeInTheDocument();

    // Switch to historical v1 -> governance controls disappear and stale banner shows
    fireEvent.change(screen.getByLabelText("Plan version:"), { target: { value: "1" } });
    expect(await screen.findByText(/Plan v1 is STALE/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve Plan/i })).not.toBeInTheDocument();
  });

  it("separates investigations and proposed deferrals from patchable work before approval", async () => {
    const plan = makePlanResponse();
    plan.plan_json.plan_review = {
      schema_version: "1.0",
      prerequisites: [],
      approved_deferrals: [],
      dispositions: [
        { requirement_id: "REQ-I", kind: "investigation", step_id: null, reason: "Confirm the upstream runtime origin." },
        { requirement_id: "REQ-D", kind: "deferral_proposed", step_id: null, reason: "Provider rollout date is unknown." },
        { requirement_id: "REQ-EP-001", kind: "implementation", step_id: "STEP-2", reason: "Pinned client evidence." },
      ],
      steps: [{
        step_id: "STEP-2",
        guidance: {
          "REQ-EP-001": {
            operation: "POST /v1/invoices", current: ["Existing invoice request"],
            related: ["Caller checks HTTP 201"], instructions: ["Map the invoice reference"],
            examples: ["'reference' => $reference,"], authentication: "Scheme unspecified",
            responses: ["HTTP 201"], testing: ["Assert the captured reference"],
          },
        },
        scope: [{
          requirement_id: "REQ-EP-001", file_path: "app/Services/BillingGateway.php",
          action: "modify", symbol: "BillingGateway::createInvoice", evidence_id: "CAP-HTTP-1",
        }],
        checks: [{
          requirement_id: "REQ-EP-001", assertions: ["request:POST /v1/invoices"],
          scenario: "Fake the invoice transport.", expected_result: "Assert the outbound invoice POST.",
        }],
        supporting_tests: [{
          requirement_id: "REQ-EP-001",
          file_path: "tests/Feature/BillingGatewaySubmitTest.php",
          action: "create",
          test_class: "Tests\\Feature\\BillingGatewaySubmitTest",
          test_methods: ["testSendsExactlyOneInvoice"],
          acceptance_by_method: { testSendsExactlyOneInvoice: "Capture a single invoice POST." },
          reason: "Exercise request behavior with a fake transport.",
        }],
      }],
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.endsWith("/plans/current")) return jsonResponse(plan);
      if (url.includes("/decisions")) return jsonResponse({ items: [] });
      return jsonResponse(makePlanList(2));
    }));
    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);

    const review = await screen.findByRole("region", { name: "Investigations and deferrals" });
    expect(within(review).getByText("Investigation required")).toBeInTheDocument();
    expect(within(review).getByText("Deferral proposed")).toBeInTheDocument();
    expect(within(review).queryByText("Human-approved deferral")).not.toBeInTheDocument();
    const implementation = screen.getByRole("article", { name: "Plan step STEP-2" });
    fireEvent.click(within(implementation).getByText("STEP-2 file scope and behavior checks"));
    expect(within(implementation).getByText("BillingGateway::createInvoice")).toBeVisible();
    expect(within(implementation).getByText(/Assert the outbound invoice POST/)).toBeVisible();
    expect(within(implementation).getByText("Supporting test")).toBeVisible();
    expect(within(implementation).getByText("tests/Feature/BillingGatewaySubmitTest.php")).toBeVisible();
    expect(within(implementation).getByText("testSendsExactlyOneInvoice")).toBeVisible();
    expect(within(implementation).getByText(/Capture a single invoice POST/)).toBeVisible();
    expect(within(implementation).getByText(/Caller checks HTTP 201/)).toBeVisible();
    expect(within(implementation).getByText(/'reference' => \$reference/)).toBeVisible();
    expect(within(implementation).getByText("Assert the captured reference")).toBeVisible();
    expect(screen.getByRole("button", { name: "Download Markdown" })).toBeVisible();
  });

  it("shows only audit attempts belonging to the selected plan generation job", async () => {
    const plan = makePlanResponse();
    plan.plan_json.ai_review = {
      status: "passed", calls: 2, refinements: 0, reserved_tokens: 7000,
      suggestions: 1, blocking_findings: 0, critic_prompt_version: "v1",
    };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.endsWith("/plans/current")) return jsonResponse(plan);
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/decisions")) return jsonResponse({ items: [] });
      if (url.includes("/audit")) {
        const events = [
          [CASE_ID, plan.created_by_job_id, "REQ-EXPECTED"],
          [CASE_ID, "job-from-other-plan", "REQ-OTHER-PLAN"],
          ["different-case", plan.created_by_job_id, "REQ-OTHER-CASE"],
        ].map(([caseId, jobId, requirement], index) => ({
          id: String(index), case_id: caseId, resource_type: "job", resource_id: jobId,
          event_type: "ai.review.call_recorded", details_json: {
            ordinal: 2, stage: "critique", status: "validated",
            verified_findings: [{ kind: "behavior_check", severity: "suggestion", requirement_id: requirement }],
          },
        }));
        return jsonResponse({ items: events, total: 3, limit: 100, offset: 0 });
      }
      return jsonResponse(makePlanList(2));
    }));
    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    fireEvent.click(await screen.findByText("AI review history"));
    expect(await screen.findByText("REQ-EXPECTED")).toBeVisible();
    expect(screen.queryByText("REQ-OTHER-PLAN")).not.toBeInTheDocument();
    expect(screen.queryByText("REQ-OTHER-CASE")).not.toBeInTheDocument();
  });

  it("enforces decision validation, preserves inputs on 409 error, sends Idempotency-Key & hash binding, and displays self-approval + immutable ledger", async () => {
    let planState = makePlanResponse({ status: "ready_for_review", submitted_by: null, submitted_at: null });
    let ledger: PlanApprovalResponse[] = [];
    let failNextDecisionWith409 = true;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.endsWith("/plans/2/submit") && method === "POST") {
        planState = makePlanResponse({
          status: "awaiting_approval",
          submitted_by: USER_ID_A,
          submitted_at: "2026-12-08T10:05:00Z",
        });
        return jsonResponse(planState);
      }
      if (url.endsWith("/plans/2/decisions") && method === "POST") {
        const headers = new Headers(init?.headers);
        expect(headers.get("Idempotency-Key")).toBeTruthy();
        const body = JSON.parse(String(init?.body)) as {
          decision: "approved" | "rejected" | "changes_requested";
          reason: string | null;
          step_comments: Array<{ step_id: string; comment: string }>;
          expected_plan_content_hash: string | null;
        };
        expect(body.expected_plan_content_hash).toBe("plan-hash-bbbb44445555");

        if (failNextDecisionWith409) {
          failNextDecisionWith409 = false;
          return jsonResponse({ detail: "Plan state modified concurrently." }, 409);
        }

        const entry: PlanApprovalResponse = {
          id: "app-1",
          workspace_id: "ws-1",
          case_id: CASE_ID,
          plan_id: "plan-2",
          plan_version: 2,
          plan_content_hash: "plan-hash-bbbb44445555",
          gap_matrix_id: "gm-1",
          gap_matrix_version: 1,
          gap_input_fingerprint: "gap-fp-aaaa111122223333",
          service_spec_fingerprint: "spec-fp-1",
          doc_bundle_hash: "doc-hash-0001",
          snapshot_hash: "repo-snap-0001",
          approval_digest: "digest-cccc99990000",
          decision: body.decision,
          decided_by: USER_ID_A,
          decision_reason: body.reason,
          step_comments_json: body.step_comments,
          submitted_by: USER_ID_A,
          submitted_at: "2026-12-08T10:05:00Z",
          submission_correlation_id: "corr-sub-1",
          decision_correlation_id: "corr-dec-1",
          idempotency_key: headers.get("Idempotency-Key"),
          decided_at: "2026-12-08T10:10:00Z",
          applicable_to_current_inputs: body.decision === "approved",
        };
        ledger = [...ledger, entry];
        planState = makePlanResponse({
          status: body.decision,
          submitted_by: USER_ID_A,
          latest_decision: body.decision,
          latest_decision_by: USER_ID_A,
          latest_decision_reason: body.reason,
          approval_applicable_to_current_inputs: body.decision === "approved",
          approvals: ledger,
        });
        return jsonResponse(entry, 201);
      }
      if (url.includes("/plans/2/decisions")) {
        return jsonResponse({
          items: ledger,
          total: ledger.length,
          plan_version: 2,
          plan_status: planState.status,
          approval_applicable_to_current_inputs: planState.approval_applicable_to_current_inputs,
        } satisfies PlanDecisionListResponse);
      }
      if (url.endsWith("/plans/current")) return jsonResponse(planState);
      if (url.includes("/plans")) return jsonResponse(makePlanList(2));
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);

    // Submit ready_for_review plan
    const submitBtn = await screen.findByRole("button", { name: "Submit for Review" });
    fireEvent.click(submitBtn);
    fireEvent.click(screen.getByRole("button", { name: "Confirm Submit Plan v2" }));
    expect(await screen.findByRole("button", { name: /Request Changes/i })).toBeInTheDocument();

    // Open Request Changes and verify blank reason validation
    fireEvent.click(screen.getByRole("button", { name: /Request Changes/i }));
    fireEvent.click(screen.getByRole("button", { name: /Confirm changes requested/i }));
    expect(await screen.findByText(/A written reason is required/i)).toBeInTheDocument();

    // Fill reason and optional step comment, hit 409 error -> text is preserved!
    const reasonBox = screen.getByLabelText("Decision reason (required)");
    fireEvent.change(reasonBox, { target: { value: "Clarify retry backoff constants" } });
    fireEvent.click(screen.getByRole("button", { name: /Add Step Comment/i }));
    fireEvent.change(screen.getByLabelText("Step comment 1"), {
      target: { value: "Use 429 Retry-After header." },
    });

    fireEvent.click(screen.getByRole("button", { name: /Confirm changes requested/i }));
    expect(await screen.findByText(/Plan state modified concurrently/i)).toBeInTheDocument();
    expect((screen.getByLabelText("Decision reason (required)") as HTMLTextAreaElement).value).toBe(
      "Clarify retry backoff constants",
    );

    // Retry succeeds and populates immutable approval ledger + self-decision notice
    fireEvent.click(screen.getByRole("button", { name: /Confirm changes requested/i }));
    expect(
      await screen.findByText(/Recorded "changes requested" decision for Plan v2/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Self-approved \(same user\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Use 429 Retry-After header\./i)).toBeInTheDocument();
    // Immutable ledger never exposes Edit or Delete buttons
    expect(screen.queryByRole("button", { name: /Delete|Edit/i })).not.toBeInTheDocument();
  });

  it("hides mutation controls for viewer role and isolates query caches across workspaces", async () => {
    mockUseAuth.mockReturnValue({
      isAuthenticated: true,
      user: { id: "viewer-1", email: "viewer@example.com", full_name: "Viewer", is_active: true },
      workspaces: [],
      selectedWorkspace: null,
      selectedWorkspaceId: "ws-viewer-1",
      currentRole: "viewer",
      canWrite: false,
      login: vi.fn(),
      logout: vi.fn(),
      selectWorkspace: vi.fn(),
      refreshSession: vi.fn(),
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse(makeCapabilityMap());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/plans/2/decisions")) {
        return jsonResponse({
          items: [],
          total: 0,
          plan_version: 2,
          plan_status: "awaiting_approval",
          approval_applicable_to_current_inputs: false,
        });
      }
      if (url.endsWith("/plans/current")) return jsonResponse(makePlanResponse());
      if (url.includes("/plans")) return jsonResponse(makePlanList(2));
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    const { client } = renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    expect(await screen.findByText(/Read-only viewer role:/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve Plan/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Generate/i })).not.toBeInTheDocument();

    // Verify all Phase 4 query keys carry selectedWorkspaceId
    const keys = client.getQueryCache().getAll().map((q) => q.queryKey);
    expect(keys.every((k) => k.includes("ws-viewer-1"))).toBe(true);
  });

  it("supports Approve confirmation bound to plan hash & gap fingerprint and records approved decision", async () => {
    let approved = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.endsWith("/plans/2/decisions") && method === "POST") {
        const headers = new Headers(init?.headers);
        expect(headers.get("Idempotency-Key")).toBeTruthy();
        const body = JSON.parse(String(init?.body)) as {
          decision: string;
          expected_plan_content_hash: string;
        };
        expect(body.decision).toBe("approved");
        expect(body.expected_plan_content_hash).toBe("plan-hash-bbbb44445555");
        approved = true;
        const entry: PlanApprovalResponse = {
          id: "app-approve-1",
          workspace_id: "ws-1",
          case_id: CASE_ID,
          plan_id: "plan-2",
          plan_version: 2,
          plan_content_hash: "plan-hash-bbbb44445555",
          gap_matrix_id: "gm-1",
          gap_matrix_version: 1,
          gap_input_fingerprint: "gap-fp-aaaa111122223333",
          service_spec_fingerprint: "spec-fp-1",
          doc_bundle_hash: "doc-hash-0001",
          snapshot_hash: "repo-snap-0001",
          approval_digest: "digest-approved-1111",
          decision: "approved",
          decided_by: USER_ID_B,
          decision_reason: null,
          step_comments_json: [],
          submitted_by: USER_ID_A,
          submitted_at: "2026-12-08T09:15:00Z",
          submission_correlation_id: "corr-sub-1",
          decision_correlation_id: "corr-dec-approve",
          idempotency_key: headers.get("Idempotency-Key"),
          decided_at: "2026-12-08T10:20:00Z",
          applicable_to_current_inputs: true,
        };
        return jsonResponse(entry, 201);
      }
      if (url.includes("/plans/2/decisions")) {
        return jsonResponse({
          items: approved
            ? [
                {
                  id: "app-approve-1",
                  workspace_id: "ws-1",
                  case_id: CASE_ID,
                  plan_id: "plan-2",
                  plan_version: 2,
                  plan_content_hash: "plan-hash-bbbb44445555",
                  gap_matrix_id: "gm-1",
                  gap_matrix_version: 1,
                  gap_input_fingerprint: "gap-fp-aaaa111122223333",
                  service_spec_fingerprint: "spec-fp-1",
                  doc_bundle_hash: "doc-hash-0001",
                  snapshot_hash: "repo-snap-0001",
                  approval_digest: "digest-approved-1111",
                  decision: "approved",
                  decided_by: USER_ID_B,
                  decision_reason: null,
                  step_comments_json: [],
                  submitted_by: USER_ID_A,
                  submitted_at: "2026-12-08T09:15:00Z",
                  submission_correlation_id: "corr-sub-1",
                  decision_correlation_id: "corr-dec-approve",
                  idempotency_key: "key-1",
                  decided_at: "2026-12-08T10:20:00Z",
                  applicable_to_current_inputs: true,
                },
              ]
            : [],
          total: approved ? 1 : 0,
          plan_version: 2,
          plan_status: approved ? "approved" : "awaiting_approval",
          approval_applicable_to_current_inputs: approved,
        } satisfies PlanDecisionListResponse);
      }
      if (url.endsWith("/plans/current")) {
        return jsonResponse(
          makePlanResponse({
            status: approved ? "approved" : "awaiting_approval",
            latest_decision: approved ? "approved" : null,
            latest_decision_by: approved ? USER_ID_B : null,
            approval_applicable_to_current_inputs: approved,
          }),
        );
      }
      if (url.includes("/plans")) return jsonResponse(makePlanList(2));
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<PlanReviewTab caseId={CASE_ID} />);
    fireEvent.click(await screen.findByRole("button", { name: /Approve Plan/i }));
    expect(screen.getByText(/Confirming/i)).toBeInTheDocument();
    expect(screen.getAllByText(/plan-hash-bb/i).length).toBeGreaterThanOrEqual(1);
    fireEvent.click(screen.getByRole("button", { name: /Confirm approved/i }));
    expect(
      await screen.findByText(/Recorded "approved" decision for Plan v2/i),
    ).toBeInTheDocument();
    expect(screen.getByText("Applicable to current inputs")).toBeInTheDocument();
  });

  it("supports IntegrationDetailPage routing between overview, gap analysis, plan review, and doc evidence source", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith(`/api/v1/integrations/${CASE_ID}`)) return jsonResponse(makeCase());
      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse(makeCapabilityMap());
      if (url.includes("/repository")) return jsonResponse({ repositories: [], total: 0 });
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.includes("/gaps")) return jsonResponse(makeGapMatrix());
      if (url.endsWith("/plans/current")) return jsonResponse(makePlanResponse());
      if (url.includes("/plans/2/decisions")) {
        return jsonResponse({
          items: [],
          total: 0,
          plan_version: 2,
          plan_status: "awaiting_approval",
          approval_applicable_to_current_inputs: false,
        });
      }
      if (url.includes("/plans")) return jsonResponse(makePlanList(2));
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<IntegrationDetailPage />, `/integrations/${CASE_ID}`);

    expect(await screen.findByText("Stripe Billing PHP Sync")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getAllByText(/Plan v2 \(awaiting approval\)/i).length).toBeGreaterThan(0);
    });

    fireEvent.click(screen.getByRole("tab", { name: "Gap Analysis" }));
    expect(await screen.findByText("Gap analysis v1")).toBeInTheDocument();

    // Expand the evidence before following its source.
    for (const summary of screen.getAllByText("Why did we identify this?")) fireEvent.click(summary);
    fireEvent.click(screen.getByRole("button", { name: "Inspect Source in Documentation" }));
    expect(await screen.findByText("stripe-openapi.yaml")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Plan Review" }));
    expect(await screen.findByText("Implementation plan v2")).toBeInTheDocument();
  });

  it("supports aligned backend RequirementCategory values and GapEvidenceRef schema in GapMatrixTab", async () => {
    const configMatrix = makeGapMatrix();
    configMatrix.matrix_json.items.push({
      requirement_id: "REQ-CFG-001",
      requirement_description: "Configure Stripe webhook timeout operational constraint",
      category: "operational_constraint",
      service_spec_fact: {
        spec_section: "constraints",
        fact_key: "webhook_timeout",
        summary: "Process webhooks within 5 seconds",
        details_json: {},
        confidence: "documented",
      },
      doc_evidence: [],
      matched_capabilities: [],
      code_evidence: [],
      evidence_refs: [
        {
          source_kind: "documentation",
          source_id: DOC_SRC_ID,
          location: "constraints.webhook_timeout",
          symbol_or_path: null,
          confidence: "documented",
          excerpt: "Respond within 5s.",
        },
      ],
      status: "requires_investigation",
      confidence: "documented",
      explanation: "Operational constraint requires async queue worker check.",
      risk_level: "medium",
      risk_or_impact: "Webhook retries on timeout.",
      recommended_next_action: "Verify queue worker dispatch.",
      uncertainty_notes: [],
      matching_rule_id: "RULE-CONSTRAINT-REVIEW",
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/service-spec")) return jsonResponse(makeServiceSpec());
      if (url.includes("/capability-map")) return jsonResponse(makeCapabilityMap());
      if (url.includes("/documentation")) return jsonResponse(makeDocsList());
      if (url.includes("/jobs")) return jsonResponse({ items: [], total: 0, limit: 10, offset: 0 });
      if (url.includes("/gaps")) return jsonResponse(configMatrix);
      return jsonResponse({ detail: "Not found" }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderWithQuery(<GapMatrixTab caseId={CASE_ID} />);
    expect(await screen.findByText("REQ-CFG-001")).toBeInTheDocument();
    expect(screen.getAllByText("operational constraint").length).toBeGreaterThan(0);

    fireEvent.change(screen.getByLabelText("Category"), {
      target: { value: "operational_constraint" },
    });
    expect(screen.getByText("REQ-CFG-001")).toBeInTheDocument();
    expect(screen.queryByText("REQ-EP-001")).not.toBeInTheDocument();
  });
});
