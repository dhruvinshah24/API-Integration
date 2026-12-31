import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentationTab } from "../features/documentation/DocumentationTab";
import { RepositoryTab } from "../features/repository/RepositoryTab";
import { IntegrationDetailPage } from "../pages/IntegrationDetailPage";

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

function renderTab(ui: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>
  );
}

describe("Phase 2 DocumentationTab and Phase 3 RepositoryTab", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("uploads documentation file, lists sources, and renders ServiceSpec", async () => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url.includes("/documentation") && (!init || init.method === "GET" || !init.method)) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sources: [
                {
                  id: "doc-1",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "openapi_json",
                  origin_kind: "upload",
                  origin_url: null,
                  original_filename: "01_demopay_openapi.json",
                  content_sha256: "a".repeat(64),
                  byte_size: 2462,
                  parser_version: "docs-1.4",
                  parse_status: "parsed",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-07T00:00:00Z",
                },
              ],
              sections: [],
              total_sections: 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/documentation") && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "doc-1",
              case_id: "case-1",
              created_by: "u-1",
              source_type: "openapi_json",
              origin_kind: "upload",
              origin_url: null,
              original_filename: "01_demopay_openapi.json",
              content_sha256: "a".repeat(64),
              byte_size: 2462,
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
          new Response(
            JSON.stringify({
              id: "spec-1",
              case_id: "case-1",
              created_by_job_id: "job-1",
              version: 1,
              doc_bundle_hash: "b".repeat(64),
              spec_json: {
                endpoints: [
                  {
                    method: "POST",
                    path: "/v1/payments",
                    operation_id: "createPayment",
                    confidence: "documented",
                    evidence: [{}],
                  },
                ],
                auth_schemes: [{ name: "BearerAuth" }],
                conflicts: [],
                unknown_fields: [],
              },
              created_at: "2026-12-07T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 5, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderTab(<DocumentationTab caseId="case-1" />);

    await waitFor(() => {
      expect(screen.getByText("01_demopay_openapi.json")).toBeInTheDocument();
      expect(screen.getByText("/v1/payments")).toBeInTheDocument();
    });

    const input = screen.getByLabelText("Select documentation files") as HTMLInputElement;
    const file = new File(['{"openapi":"3.0.3"}'], "01_demopay_openapi.json", {
      type: "application/json",
    });
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: /Upload Selected Documentation/i }));

    await waitFor(() => {
      expect(screen.getByText(/Uploaded 1 documentation file/i)).toBeInTheDocument();
    });
  });

  it("renders uploaded PHP repository and CapabilityMap routes", async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url.includes("/repository")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              repositories: [
                {
                  id: "repo-1",
                  case_id: "case-1",
                  created_by: "u-1",
                  origin_kind: "zip_upload",
                  original_filename: "demopay-php.zip",
                  archive_sha256: "c".repeat(64),
                  byte_size: 4096,
                  parser_version: "php-repo-1.0",
                  analysis_status: "analysed",
                  file_count: 5,
                  excluded_files_count: 1,
                  total_uncompressed_bytes: 8000,
                  files_manifest_json: [],
                  excluded_files_json: [],
                  coverage_json: null,
                  error_json: null,
                  created_at: "2026-12-07T00:00:00Z",
                },
              ],
              total: 1,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/capability-map")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "cap-1",
              case_id: "case-1",
              repository_source_id: "repo-1",
              created_by_job_id: "job-2",
              version: 1,
              snapshot_hash: "c".repeat(64),
              primary_framework: "generic_php",
              map_json: {
                schema_version: "1.0",
                repo_source_id: "repo-1",
                snapshot_hash: "c".repeat(64),
                commit_sha: "c".repeat(64),
                framework_detection: {
                  primary_framework: "generic_php",
                  php_version_constraint: "^8.2",
                  parser_target_php_version: "8.4",
                  parser_runtime_php_version: "8.3.37",
                  nikic_parser_version: "5.10.0",
                  php_version_resolution_status: "range_resolved",
                  detected_frameworks: [],
                  composer_packages: [],
                },
                coverage: {
                  total_files_in_archive: 6,
                  analyzed_php_files: 5,
                  excluded_files_count: 1,
                  truncated: false,
                  syntax_error_files: [],
                  version_mismatch_files: [],
                  unresolved_dynamic_constructs: [],
                  limitations: [],
                },
                routes: [
                  {
                    method: "POST",
                    path: "/api/v1/orders",
                    is_dynamic_path: false,
                    handler_symbol: "OrderController::store",
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [
                      {
                        repo_source_id: "repo-1",
                        file_path: "routes.php",
                        line_start: 8,
                        line_end: 8,
                        symbol_name: "OrderController::store",
                        extraction_method: "php_ast",
                        confidence: "documented",
                        excerpt: "$router->post('/api/v1/orders', ...);",
                      },
                    ],
                  },
                ],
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
              created_at: "2026-12-07T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify({ items: [], total: 0, limit: 5, offset: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderTab(<RepositoryTab caseId="case-1" />);

    await waitFor(() => {
      expect(screen.getByText("demopay-php.zip")).toBeInTheDocument();
      expect(screen.getByText("/api/v1/orders")).toBeInTheDocument();
    });
  });

  it("renders failed repo diagnostics, framework badge, guards, and pipeline readiness summary", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/integrations/case-1?")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "case-1",
              workspace_id: "ws-1",
              created_by: "u-1",
              title: "DemoPay Laravel",
              goal: "Integrate DemoPay",
              constraints_json: {},
              status: "intake",
              current_stage: 1,
              repo_source_path: null,
              active_doc_hash: "a".repeat(64),
              active_commit_sha: "c".repeat(64),
              active_plan_version: null,
              created_at: "2026-12-08T00:00:00Z",
              updated_at: "2026-12-08T00:00:00Z",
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
                  id: "doc-1",
                  case_id: "case-1",
                  created_by: "u-1",
                  source_type: "openapi",
                  origin_kind: "file",
                  origin_url: null,
                  original_filename: "openapi.yaml",
                  content_sha256: "a".repeat(64),
                  byte_size: 100,
                  parser_version: "1.0",
                  parse_status: "parsed",
                  warnings_json: [],
                  parse_error_json: null,
                  created_at: "2026-12-08T00:00:00Z",
                },
              ],
              sections: [],
              total_sections: 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/service-spec")) {
        return Promise.resolve(new Response(JSON.stringify({ detail: "Not found" }), { status: 404 }));
      }
      if (url.includes("/repository")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              repositories: [
                {
                  id: "repo-1",
                  case_id: "case-1",
                  created_by: "u-1",
                  origin_kind: "zip_upload",
                  original_filename: "laravel-app.zip",
                  archive_sha256: "d".repeat(64),
                  byte_size: 2048,
                  parser_version: "1.0",
                  analysis_status: "failed",
                  file_count: 4,
                  excluded_files_count: 1,
                  total_uncompressed_bytes: 4096,
                  files_manifest_json: [],
                  excluded_files_json: [],
                  coverage_json: null,
                  error_json: { message: "Docker parser timed out after 30s" },
                  created_at: "2026-12-08T00:00:00Z",
                },
              ],
              total: 1,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/capability-map")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "cap-2",
              case_id: "case-1",
              repository_source_id: "repo-1",
              created_by_job_id: "job-2",
              version: 2,
              snapshot_hash: "d".repeat(64),
              primary_framework: "laravel",
              map_json: {
                schema_version: "1.0",
                repo_source_id: "repo-1",
                snapshot_hash: "d".repeat(64),
                commit_sha: null,
                framework_detection: {
                  primary_framework: "laravel",
                  php_version_constraint: "^8.2",
                  parser_target_php_version: "8.3",
                  parser_runtime_php_version: "8.3.37",
                  nikic_parser_version: "5.10.0",
                  php_version_resolution_status: "exact",
                  detected_frameworks: [{ name: "laravel", version_constraint: "^11.0", confidence: "documented" }],
                  composer_packages: [],
                },
                coverage: {
                  total_files_in_archive: 5,
                  analyzed_php_files: 4,
                  excluded_files_count: 1,
                  truncated: false,
                  syntax_error_files: [],
                  version_mismatch_files: [],
                  unresolved_dynamic_constructs: [],
                  limitations: [],
                },
                routes: [
                  {
                    method: "POST",
                    path: "/api/payouts",
                    is_dynamic_path: false,
                    handler_symbol: "PayoutController::store",
                    middleware: ["auth:sanctum"],
                    auth_guards: ["auth:sanctum"],
                    request_params: ["amount", "currency"],
                    response_statuses: ["201", "422"],
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                controllers: [],
                services: [],
                persistence_models: [
                  {
                    entity_name: "Payout",
                    table_or_collection: "payouts",
                    persistence_style: "eloquent",
                    operations: ["create"],
                    columns_or_fields: ["amount", "currency"],
                    is_dynamic_query: false,
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                external_http_clients: [],
                auth_and_middleware: [],
                validation_rules: [],
                responses_and_errors: [],
                config_references: [],
                relationships: [],
                analysis_warnings: [],
              },
              created_at: "2026-12-08T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/api/v1/integrations/case-1")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "case-1",
              workspace_id: "ws-1",
              created_by: "u-1",
              title: "DemoPay Laravel",
              goal: "Integrate DemoPay",
              constraints_json: {},
              status: "intake",
              current_stage: 1,
              repo_source_path: null,
              active_doc_hash: "a".repeat(64),
              active_commit_sha: "d".repeat(64),
              active_plan_version: null,
              created_at: "2026-12-08T00:00:00Z",
              updated_at: "2026-12-08T00:00:00Z",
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

    renderTab(<RepositoryTab caseId="case-1" />);
    await waitFor(() => {
      expect(screen.getByText("Docker parser timed out after 30s")).toBeInTheDocument();
      expect(screen.getByText("laravel")).toBeInTheDocument();
      expect(screen.getByText("Analysis adapter")).toBeInTheDocument();
      expect(screen.getByText("Declared PHP ^8.2")).toBeInTheDocument();
      expect(screen.getByText("Declared dependencies laravel (^11.0)")).toBeInTheDocument();
      expect(screen.getByText("Guards: auth:sanctum")).toBeInTheDocument();
      expect(screen.getByText("Params: amount, currency")).toBeInTheDocument();
    });

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/integrations/case-1"]}>
          <Routes>
            <Route path="/integrations/:caseId" element={<IntegrationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    );
    await waitFor(() => {
      expect(screen.getByText("Pipeline Readiness Summary")).toBeInTheDocument();
      expect(screen.getByText("1 Source(s) Uploaded")).toBeInTheDocument();
      expect(screen.getByText("CapabilityMap Ready (v2 · laravel)")).toBeInTheDocument();
    });
  });
});
