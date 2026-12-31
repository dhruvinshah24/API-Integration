import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentationTab } from "../features/documentation/DocumentationTab";

vi.mock("../auth/AuthContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../auth/AuthContext")>();
  return {
    ...actual,
    useAuth: () => ({
      isAuthenticated: true,
      user: { id: "u-1", email: "dev@local.dev", full_name: "Local Dev", is_active: true },
      workspaces: [
        { workspace_id: "ws-1", workspace_name: "Dev WS", workspace_slug: "dev-ws", role: "developer" },
      ],
      selectedWorkspace: {
        workspace_id: "ws-1",
        workspace_name: "Dev WS",
        workspace_slug: "dev-ws",
        role: "developer",
      },
      selectedWorkspaceId: "ws-1",
      currentRole: "developer",
      canWrite: true,
      login: vi.fn(),
      logout: vi.fn(),
      selectWorkspace: vi.fn(),
      refreshSession: vi.fn(),
    }),
  };
});

function renderDocTab(caseId = "case-1") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DocumentationTab caseId={caseId} />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("DocumentationTab multi-document workflow", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("uploads multiple files resiliently when one file fails validation", async () => {
    let uploadAttempt = 0;
    const sourcesState = [
      {
        id: "doc-existing",
        case_id: "case-1",
        created_by: "u-1",
        source_type: "openapi_json",
        origin_kind: "upload",
        origin_url: null,
        original_filename: "valid.json",
        content_sha256: "a".repeat(64),
        byte_size: 1200,
        parser_version: "docs-1.4",
        parse_status: "uploaded",
        warnings_json: [],
        parse_error_json: null,
        created_at: "2026-12-07T00:00:00Z",
      },
    ];

    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.includes("/documentation") && (!init || !init.method || init.method === "GET")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: sourcesState,
              sections: [],
              total_sections: 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/documentation") && init?.method === "POST") {
        uploadAttempt += 1;
        if (uploadAttempt === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ detail: "Malformed JSON documentation file." }),
              { status: 422, headers: { "Content-Type": "application/json" } }
            )
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "doc-postman",
              case_id: "case-1",
              created_by: "u-1",
              source_type: "postman_collection",
              origin_kind: "upload",
              origin_url: null,
              original_filename: "collection.json",
              content_sha256: "b".repeat(64),
              byte_size: 980,
              parser_version: "docs-1.4",
              parse_status: "uploaded",
              warnings_json: [],
              parse_error_json: null,
              created_at: "2026-12-07T00:00:00Z",
            }),
            {
              status: 201,
              headers: {
                "Content-Type": "application/json",
                "X-Document-Deduplicated": "false",
              },
            }
          )
        );
      }
      if (url.includes("/service-spec")) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: "Not found" }), {
            status: 404,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderDocTab();

    const input = screen.getByLabelText("Select documentation files") as HTMLInputElement;
    const badFile = new File(["{bad"], "malformed.json", { type: "application/json" });
    const goodFile = new File(['{"info":{"name":"Demo"}}'], "collection.json", {
      type: "application/json",
    });

    fireEvent.drop(input, { dataTransfer: { files: [badFile, goodFile] } });
    expect(screen.getByRole("list", { name: "Selected documentation files" })).toHaveTextContent(
      "malformed.jsoncollection.json",
    );
    expect(uploadAttempt).toBe(0);
    fireEvent.click(screen.getByRole("button", { name: /Upload Selected Documentation/i }));

    await waitFor(() => {
      expect(screen.getByText(/Uploaded 1 documentation file/i)).toBeInTheDocument();
      expect(screen.getByText(/1 file could not be uploaded/i)).toBeInTheDocument();
      expect(screen.getByText(/Malformed JSON documentation file/i)).toBeInTheDocument();
    });
  });

  it("displays structured ServiceSpec cleanly without raw JSON by default, exposes individual extractions on click, and handles fast job completion", async () => {
    let specReady = false;
    let jobCalls = 0;

    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.includes("/analyse-docs") && init?.method === "POST") {
        specReady = true;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "job-fast-1",
              case_id: "case-1",
              created_by: "u-1",
              job_type: "analyse_docs",
              status: "queued",
              progress_pct: 0,
              current_step: "queued",
              payload_json: {},
              attempts: 0,
              max_attempts: 3,
              error_json: null,
              result_json: null,
              lease_owner: null,
              lease_expires_at: null,
              heartbeat_at: null,
              created_at: "2026-12-07T00:00:00Z",
              started_at: null,
              finished_at: null,
            }),
            { status: 202, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/jobs")) {
        jobCalls += 1;
        const items = specReady
          ? [
              {
                id: "job-fast-1",
                case_id: "case-1",
                created_by: "u-1",
                job_type: "analyse_docs",
                status: "succeeded",
                progress_pct: 100,
                current_step: "completed",
                payload_json: {},
                attempts: 1,
                max_attempts: 3,
                error_json: null,
                result_json: { sources_parsed: 2, failed_sources_count: 1 },
                lease_owner: null,
                lease_expires_at: null,
                heartbeat_at: null,
                created_at: "2026-12-07T00:00:00Z",
                started_at: "2026-12-07T00:00:01Z",
                finished_at: "2026-12-07T00:00:02Z",
              },
            ]
          : [];
        return Promise.resolve(
          new Response(JSON.stringify({ items, total: items.length, limit: 10, offset: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.includes("/documentation")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: [
                {
                  id: "src-oa",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "openapi_json",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "01_demopay_openapi.json",
                  content_sha256: "1".repeat(64),
                  byte_size: 2048,
                  parser_version: "docs-1.4",
                  parse_status: specReady ? "parsed" : "uploaded",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-07T00:00:00Z",
                },
                {
                  id: "src-pdf",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "pdf",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "06_demopay_pdf_guide.pdf",
                  content_sha256: "2".repeat(64),
                  byte_size: 4096,
                  parser_version: "docs-1.4",
                  parse_status: specReady ? "parsed" : "uploaded",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-07T00:00:01Z",
                },
                {
                  id: "src-bad",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "markdown",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "broken.md",
                  content_sha256: "3".repeat(64),
                  byte_size: 120,
                  parser_version: "docs-1.4",
                  parse_status: specReady ? "failed" : "uploaded",
                  warnings_json: [],
                  parse_error_json: specReady
                    ? { message: "Corrupted UTF-8 stream detected." }
                    : null,
                  created_at: "2026-12-07T00:00:02Z",
                },
              ],
              sections: specReady
                ? [
                    {
                      id: "sec-oa-1",
                      source_id: "src-oa",
                      case_id: "case-1",
                      section_order: 1,
                      section_key: "op-create-payment",
                      heading: "POST /v1/payments",
                      page_number: null,
                      source_pointer_json: {
                        schema_path: "paths./v1/payments.post",
                      },
                      content_text: "Creates a payment intent in DemoPay.",
                      created_at: "2026-12-07T00:00:02Z",
                    },
                    {
                      id: "sec-pdf-1",
                      source_id: "src-pdf",
                      case_id: "case-1",
                      section_order: 1,
                      section_key: "pdf-page-2",
                      heading: "Sandbox & Auth Rules",
                      page_number: 2,
                      source_pointer_json: { page_number: 2 },
                      content_text: "Bearer token expires every 3600 seconds.",
                      created_at: "2026-12-07T00:00:02Z",
                    },
                  ]
                : [],
              total_sections: specReady ? 2 : 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/service-spec")) {
        if (!specReady) {
          return Promise.resolve(
            new Response(JSON.stringify({ detail: "Not found" }), {
              status: 404,
              headers: { "Content-Type": "application/json" },
            })
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "spec-1",
              case_id: "case-1",
              created_by_job_id: "job-fast-1",
              version: 2,
              doc_bundle_hash: "h".repeat(64),
              spec_json: {
                schema_version: "1.0",
                title: "DemoPay Unified API",
                api_version: "2.1.0",
                description: "Combined payment gateway spec",
                doc_bundle_hash: "h".repeat(64),
                base_urls: [
                  {
                    url: "https://api.demopay.example/v1",
                    description: "Production base URL",
                    confidence: "documented",
                    evidence: [
                      {
                        source_id: "src-oa",
                        filename: "01_demopay_openapi.json",
                        format: "openapi_json",
                        schema_path: "servers[0]",
                      },
                    ],
                  },
                ],
                auth_schemes: [
                  {
                    name: "BearerAuth",
                    scheme_type: "http",
                    location: "header",
                    header_or_param_name: "Authorization",
                    scheme: "bearer",
                    bearer_format: "JWT",
                    description: "Use a merchant bearer token.",
                    confidence: "documented",
                    evidence: [
                      {
                        source_id: "src-pdf",
                        filename: "06_demopay_pdf_guide.pdf",
                        format: "pdf",
                        page_number: 2,
                        heading: "Sandbox & Auth Rules",
                      },
                    ],
                  },
                ],
                endpoints: [
                  {
                    operation_id: "createPayment",
                    method: "POST",
                    path: "/v1/payments",
                    summary: "Create a payment",
                    description: "Creates a new charge.",
                    tags: ["payments"],
                    auth_scheme_names: ["BearerAuth"],
                    parameters: [
                      {
                        name: "Idempotency-Key",
                        location: "header",
                        required: true,
                        schema_def: { type: "string" },
                        description: "Unique request token",
                        confidence: "documented",
                      },
                    ],
                    request_body: {
                      required: true,
                      content_types: ["application/json"],
                      schemas_by_content_type: {
                        "application/json": {
                          type: "object",
                          required: ["amount_minor"],
                          properties: {
                            amount_minor: { type: "integer", description: "Minor currency units" },
                            currency: { type: "string", description: "ISO currency code" },
                          },
                        },
                      },
                      confidence: "documented",
                    },
                    responses: [
                      {
                        status_code: "201",
                        description: "Payment created",
                        content_types: ["application/json"],
                        schemas_by_content_type: {
                          "application/json": {
                            type: "object",
                            required: ["payment_id"],
                            properties: {
                              payment_id: { type: "string", description: "Payment ID" },
                            },
                          },
                        },
                        is_error: false,
                        confidence: "documented",
                      },
                    ],
                    error_codes: ["400", "401"],
                    confidence: "documented",
                    evidence: [
                      {
                        source_id: "src-oa",
                        filename: "01_demopay_openapi.json",
                        format: "openapi_json",
                        schema_path: "paths./v1/payments.post",
                      },
                    ],
                  },
                ],
                required_headers: [],
                webhooks: [],
                rate_limits: [
                  {
                    scope: "merchant",
                    requests: 120,
                    window: "minute",
                    limit_header: "X-RateLimit-Remaining",
                    description: "120 requests per minute per merchant key.",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                pagination: [],
                error_formats: [
                  {
                    status_codes: ["400", "401"],
                    format_type: "json_error",
                    fields: ["error_code", "message"],
                    description: "Standard JSON error envelope",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                constraints: [],
                precedence_rule: "OpenAPI > Postman > Markdown > HTML > PDF",
                conflicts: [
                  {
                    field_path: "base_urls",
                    fact_key: "base_url",
                    summary: "Base URL mismatch between OpenAPI and Markdown guide",
                    primary_value: "https://api.demopay.example/v1",
                    competing_values: ["https://sandbox.demopay.old/v1"],
                    primary_format: "openapi_json",
                    primary_source_id: "src-oa",
                    primary_source_filename: "01_demopay_openapi.json",
                    precedence_rule: "OpenAPI > Postman > Markdown > HTML > PDF",
                    resolution_reason:
                      "Retained value from OPENAPI JSON (01_demopay_openapi.json) per backend source precedence; alternative value(s) preserved for traceability.",
                    competing_entries: [
                      {
                        value: "https://sandbox.demopay.old/v1",
                        source_id: "src-md",
                        filename: "03_demopay_guide.md",
                        format: "markdown",
                      },
                    ],
                    resolution_status: "primary_retained_with_alternatives",
                    evidence: [],
                  },
                ],
                unknown_fields: ["Webhook retry schedule is not documented."],
                source_summary: [
                  {
                    source_id: "src-oa",
                    filename: "01_demopay_openapi.json",
                    format: "openapi_json",
                    origin_kind: "upload",
                    parse_status: "parsed",
                    endpoints_count: 1,
                    auth_schemes_count: 1,
                  },
                  {
                    source_id: "src-pdf",
                    filename: "06_demopay_pdf_guide.pdf",
                    format: "pdf",
                    origin_kind: "upload",
                    parse_status: "parsed",
                    auth_schemes_count: 1,
                  },
                  {
                    source_id: "src-bad",
                    filename: "broken.md",
                    format: "markdown",
                    origin_kind: "upload",
                    parse_status: "failed",
                  },
                ],
                documentation_references: [],
                extraction_warnings: [
                  "Document 'broken.md' could not be processed: Corrupted UTF-8 stream detected.",
                ],
              },
              created_at: "2026-12-07T00:00:03Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(new Response("{}", { status: 200 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderDocTab();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Run Documentation Analysis/i })).toBeEnabled();
    });

    fireEvent.click(screen.getByRole("button", { name: /Run Documentation Analysis/i }));

    await waitFor(() => {
      expect(screen.getByTestId("unified-service-spec-panel")).toBeInTheDocument();
      expect(screen.getByText(/DemoPay Unified API/i)).toBeInTheDocument();
      expect(screen.getAllByText("https://api.demopay.example/v1").length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("/v1/payments")).toBeInTheDocument();
      expect(screen.getByText("amount_minor")).toBeInTheDocument();
      expect(screen.getByText("payment_id")).toBeInTheDocument();
      expect(screen.getAllByText("BearerAuth").length).toBeGreaterThanOrEqual(1);
      expect(screen.getByText(/Base URL mismatch between OpenAPI and Markdown guide/i)).toBeInTheDocument();
      expect(screen.getByText(/Webhook retry schedule is not documented/i)).toBeInTheDocument();
      expect(screen.getAllByText(/Corrupted UTF-8 stream detected/i).length).toBeGreaterThanOrEqual(2);
    });

    // Ensure raw JSON and grouped evidence drawers are collapsed by default
    expect(screen.queryByText(/Service Specification v2 Raw JSON/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Bearer token expires every 3600 seconds/i)).not.toBeInTheDocument();

    // Verify backend conflict provenance & source attribution
    expect(screen.getByText(/Precedence rule:/i)).toBeInTheDocument();
    expect(screen.getAllByText(/01_demopay_openapi\.json/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/03_demopay_guide\.md/i)).toBeInTheDocument();
    expect(screen.getAllByText(/1 endpoint/i).length).toBeGreaterThanOrEqual(2);

    // Opening grouped Evidence drawer lets user jump to & expand the PDF source extraction card
    const evidenceTriggers = screen.getAllByRole("button", { name: /Evidence \(1\)/i });
    fireEvent.click(evidenceTriggers[1]);
    fireEvent.click(screen.getByRole("button", { name: "06_demopay_pdf_guide.pdf" }));
    await waitFor(() => {
      expect(screen.getByText(/Bearer token expires every 3600 seconds/i)).toBeInTheDocument();
    });

    // Verify fast polling completed
    expect(jobCalls).toBeGreaterThanOrEqual(1);
  });

  it("shows honest PDF-only state without inventing endpoints when no ServiceSpec exists", async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url.includes("/documentation")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: [
                {
                  id: "src-pdf-only",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "pdf",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "guide_only.pdf",
                  content_sha256: "9".repeat(64),
                  byte_size: 1800,
                  parser_version: "docs-1.4",
                  parse_status: "parsed",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-07T00:00:00Z",
                },
              ],
              sections: [
                {
                  id: "sec-1",
                  source_id: "src-pdf-only",
                  case_id: "case-1",
                  section_order: 1,
                  section_key: "page-1",
                  heading: "Authentication Guide",
                  page_number: 1,
                  source_pointer_json: { page_number: 1 },
                  content_text: "Send merchant credentials over HTTPS.",
                  created_at: "2026-12-07T00:00:01Z",
                },
              ],
              total_sections: 1,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/service-spec")) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: "Not found" }), {
            status: 404,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderDocTab();

    await waitFor(() => {
      expect(screen.getByTestId("pdf-only-notice-panel")).toBeInTheDocument();
      expect(screen.getByText(/a final API specification was not invented/i)).toBeInTheDocument();
      expect(screen.getByText("Send merchant credentials over HTTPS.")).toBeInTheDocument();
    });
  });

  it("loads paginated sections beyond 200, highlights unresolved conflicts and inferred/unknown facts, and clears search filter on evidence jump", async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url.includes("/documentation") && url.includes("offset=200")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: [],
              sections: [
                {
                  id: "sec-late-201",
                  source_id: "src-md",
                  case_id: "case-1",
                  section_order: 201,
                  section_key: "webhooks",
                  heading: "Webhook Retries",
                  page_number: null,
                  source_pointer_json: { line_start: 40, line_end: 55 },
                  content_text: "HMAC SHA256 signature verification details.",
                  created_at: "2026-12-08T00:00:01Z",
                },
              ],
              total_sections: 201,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/documentation")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: [
                {
                  id: "src-md",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "markdown",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "webhooks.md",
                  content_sha256: "4".repeat(64),
                  byte_size: 900,
                  parser_version: "docs-1.4",
                  parse_status: "parsed",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-08T00:00:00Z",
                },
                {
                  id: "src-scan",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "pdf",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "scanned_appendix.pdf",
                  content_sha256: "5".repeat(64),
                  byte_size: 3200,
                  parser_version: "docs-1.4",
                  parse_status: "needs_ocr_or_manual_review",
                  warnings_json: ["Low extractable text density; OCR recommended."],
                  parse_error_json: null,
                  created_at: "2026-12-08T00:00:00Z",
                },
              ],
              sections: [
                {
                  id: "sec-early-1",
                  source_id: "src-md",
                  case_id: "case-1",
                  section_order: 1,
                  section_key: "intro",
                  heading: "Overview",
                  page_number: null,
                  source_pointer_json: { line_start: 1, line_end: 5 },
                  content_text: "Introduction to webhooks.",
                  created_at: "2026-12-08T00:00:00Z",
                },
              ],
              total_sections: 201,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/service-spec")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "spec-2",
              case_id: "case-1",
              created_by_job_id: "job-2",
              version: 3,
              doc_bundle_hash: "u".repeat(64),
              spec_json: {
                schema_version: "1.0",
                title: "Conflict & Certainty Spec",
                api_version: "1.0.0",
                description: null,
                doc_bundle_hash: "u".repeat(64),
                base_urls: [],
                auth_schemes: [],
                endpoints: [
                  {
                    method: "POST",
                    path: "/v1/webhooks",
                    summary: "Verify webhook",
                    tags: [],
                    auth_scheme_names: [],
                    parameters: [],
                    responses: [],
                    error_codes: [],
                    confidence: "inferred",
                    evidence: [
                      {
                        source_id: "src-md",
                        filename: "webhooks.md",
                        format: "markdown",
                        line_start: 40,
                        line_end: 55,
                      },
                    ],
                  },
                ],
                required_headers: [
                  {
                    name: "X-Webhook-Signature",
                    location: "header",
                    required: true,
                    schema_def: { type: "string" },
                    description: "HMAC digest",
                    confidence: "inferred",
                  },
                ],
                webhooks: [],
                rate_limits: [],
                pagination: [],
                error_formats: [],
                constraints: [],
                conflicts: [
                  {
                    field_path: "auth_schemes",
                    fact_key: "auth_scheme_mismatch",
                    summary: "Different authentication schemes documented across sources.",
                    primary_value: "openapi_json: BearerAuth",
                    competing_values: ["postman_collection: ApiKeyAuth"],
                    primary_format: "openapi_json",
                    resolution_status: "unresolved_conflict",
                    evidence: [],
                  },
                ],
                unknown_fields: ["rate_limits"],
                source_summary: [],
                documentation_references: [],
                extraction_warnings: [],
              },
              created_at: "2026-12-08T00:00:02Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderDocTab();

    await waitFor(() => {
      expect(screen.getByText("2 Inferred")).toBeInTheDocument();
      expect(screen.getByText("1 Unknown")).toBeInTheDocument();
      expect(screen.getByText(/Unresolved Conflict/i)).toBeInTheDocument();
      expect(
        screen.getByText("Rate limits (no explicit rate-limit rules documented)")
      ).toBeInTheDocument();
      // Scanned OCR source auto-expands even though ServiceSpec exists
      expect(screen.getByText("Low extractable text density; OCR recommended.")).toBeInTheDocument();
    });

    // Apply a filter that hides Webhook Retries, then jump via grouped Evidence drawer -> clears filter & expands source
    const filterInput = screen.getByLabelText("Filter extracted content");
    fireEvent.change(filterInput, { target: { value: "NOMATCH" } });
    fireEvent.click(screen.getByRole("button", { name: /Evidence \(1\)/i }));
    fireEvent.click(screen.getByRole("button", { name: "webhooks.md" }));

    await waitFor(() => {
      expect(screen.getByText("HMAC SHA256 signature verification details.")).toBeInTheDocument();
    });
  });
});
