import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RepositoryTab } from "../features/repository/RepositoryTab";

vi.mock("../auth/AuthContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../auth/AuthContext")>();
  return {
    ...actual,
    useAuth: () => ({
      isAuthenticated: true,
      user: { id: "u-1", email: "dev@local.dev", full_name: "Dev User", is_active: true },
      workspaces: [
        { workspace_id: "ws-1", workspace_name: "Demo", workspace_slug: "demo", role: "developer" },
      ],
      selectedWorkspace: {
        workspace_id: "ws-1",
        workspace_name: "Demo",
        workspace_slug: "demo",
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

function renderRepoTab(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("M3 Repository Intelligence & Application Code Map", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Code Flow, Reuse Candidates, structured Validation/Responses/Coverage without raw JSON by default", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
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
                  original_filename: "laravel-payments.zip",
                  archive_sha256: "e".repeat(64),
                  byte_size: 4096,
                  parser_version: "php-repo-1.2",
                  analysis_status: "analysed",
                  file_count: 8,
                  excluded_files_count: 1,
                  total_uncompressed_bytes: 12000,
                  files_manifest_json: [],
                  excluded_files_json: [],
                  coverage_json: null,
                  error_json: null,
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
              id: "cap-1",
              case_id: "case-1",
              repository_source_id: "repo-1",
              created_by_job_id: "job-1",
              version: 1,
              snapshot_hash: "e".repeat(64),
              primary_framework: "laravel",
              map_json: {
                schema_version: "1.0",
                repo_source_id: "repo-1",
                snapshot_hash: "e".repeat(64),
                commit_sha: null,
                framework_detection: {
                  primary_framework: "laravel",
                  php_version_constraint: "^8.2",
                  parser_target_php_version: "8.2",
                  parser_runtime_php_version: "8.3.1",
                  nikic_parser_version: "5.10.0",
                  php_version_resolution_status: "range_resolved",
                  detected_frameworks: [{ name: "laravel", version_constraint: "^11.0", confidence: "documented" }],
                  composer_packages: [{ name: "laravel/framework", version_constraint: "^11.0", section: "require" }],
                },
                coverage: {
                  total_files_in_archive: 9,
                  analyzed_php_files: 8,
                  excluded_files_count: 1,
                  truncated: false,
                  syntax_error_files: [
                    { file_path: "app/Broken.php", reason: "Unexpected token", line_start: 12 },
                  ],
                  version_mismatch_files: [],
                  unresolved_dynamic_constructs: [],
                  limitations: ["Vendor directory excluded by policy."],
                },
                routes: [
                  {
                    method: "POST",
                    path: "/api/payments",
                    is_dynamic_path: false,
                    handler_symbol: "PaymentController@store",
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [
                      {
                        repo_source_id: "repo-1",
                        file_path: "routes/api.php",
                        line_start: 10,
                        line_end: 12,
                        symbol_name: "PaymentController@store",
                        extraction_method: "laravel_ast",
                        confidence: "documented",
                        excerpt: "Route::post('/payments', [PaymentController::class, 'store']);",
                      },
                    ],
                  },
                ],
                controllers: [],
                services: [
                  {
                    class_fqn: "App\\Services\\GatewayClientService",
                    file_path: "app/Services/GatewayClientService.php",
                    injected_dependencies: [],
                    public_methods: ["createCharge", "refundCharge"],
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [
                      {
                        repo_source_id: "repo-1",
                        file_path: "app/Services/GatewayClientService.php",
                        line_start: 5,
                        line_end: 45,
                        symbol_name: "GatewayClientService",
                        extraction_method: "php_ast",
                        confidence: "documented",
                        excerpt: "class GatewayClientService {}",
                      },
                    ],
                  },
                ],
                persistence_models: [],
                external_http_clients: [
                  {
                    client_library: "laravel_http",
                    http_method: "POST",
                    target_url_or_expr: "$baseUrl . '/charges'",
                    is_dynamic_target: true,
                    caller_symbol: "GatewayClientService::createCharge",
                    auth_header_hints: ["Authorization"],
                    implementation_status: "partially_implemented",
                    confidence: "inferred",
                    evidence: [],
                  },
                ],
                auth_and_middleware: [
                  {
                    kind: "middleware",
                    name: "auth:sanctum",
                    header_or_mechanism: "Bearer Sanctum",
                    enforcement_scope: "routes/api.php",
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                validation_rules: [
                  {
                    target_symbol: "StorePaymentRequest",
                    rules_by_field: { amount: ["required", "integer"] },
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                responses_and_errors: [
                  {
                    handler_symbol: "PaymentController@store",
                    status_codes: ["201", "422"],
                    content_types: ["application/json"],
                    exception_classes: ["ValidationException"],
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                config_references: [
                  {
                    config_key: "services.payments.base_url",
                    source_file: "config/services.php",
                    access_pattern: "config()",
                    implementation_status: "explicitly_implemented",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                relationships: [
                  {
                    source_symbol: "POST /api/payments",
                    relation: "routes_to",
                    target_symbol: "PaymentController@store",
                    confidence: "documented",
                    evidence: [],
                  },
                  {
                    source_symbol: "PaymentController@store",
                    relation: "calls",
                    target_symbol: "GatewayClientService::createCharge",
                    confidence: "documented",
                    evidence: [],
                  },
                ],
                analysis_warnings: [],
              },
              created_at: "2026-12-08T00:00:00Z",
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

    renderRepoTab(<RepositoryTab caseId="case-1" />);

    await waitFor(() => {
      expect(screen.getByText("/api/payments")).toBeInTheDocument();
    });

    // No top-level Raw JSON tab & raw JSON payload collapsed by default
    expect(screen.queryByRole("tab", { name: /^Raw JSON$/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/CapabilityMap v1 Raw JSON/i)).not.toBeInTheDocument();

    // Evidence excerpt is collapsed behind grouped Evidence (1) button until clicked
    expect(screen.queryByText(/Route::post\('\/payments'/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Evidence \(1\)/i }));
    expect(screen.getByText(/Route::post\('\/payments'/)).toBeInTheDocument();

    // Reuse Candidates tab surfaces Service + dynamic HTTP target warning
    fireEvent.click(screen.getByRole("tab", { name: /Reuse Candidates/i }));
    expect(screen.getByTestId("reuse-candidate-list")).toBeInTheDocument();
    expect(screen.getByText("App\\Services\\GatewayClientService")).toBeInTheDocument();
    expect(screen.getByText(/Target URL is dynamically constructed/i)).toBeInTheDocument();

    // Code Flow tab renders confirmed relationships & relation filter
    fireEvent.click(screen.getByRole("tab", { name: /Code Flow \(2\)/i }));
    expect(screen.getByTestId("code-flow-visualizer")).toBeInTheDocument();
    expect(screen.getByText("POST /api/payments")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "calls" }));
    expect(screen.queryByText("POST /api/payments")).not.toBeInTheDocument();
    expect(screen.getByText("GatewayClientService::createCharge")).toBeInTheDocument();

    // Auth & Validation renders structured validation table (no raw JSON)
    fireEvent.click(screen.getByRole("tab", { name: /Auth & Validation/i }));
    expect(screen.getByText("StorePaymentRequest")).toBeInTheDocument();
    expect(screen.getByText(/required, integer/i)).toBeInTheDocument();

    // Responses & Config renders structured tables (no raw JSON)
    fireEvent.click(screen.getByRole("tab", { name: /Responses & Config/i }));
    expect(screen.getByText("201, 422")).toBeInTheDocument();
    expect(screen.getByText("services.payments.base_url")).toBeInTheDocument();

    // Coverage & Warnings renders structured syntax errors and limitations
    fireEvent.click(screen.getByRole("tab", { name: /Coverage & Warnings/i }));
    expect(screen.getByText("app/Broken.php")).toBeInTheDocument();
    expect(screen.getByText("Vendor directory excluded by policy.")).toBeInTheDocument();

    // Expanding Technical Details reveals raw JSON on demand
    fireEvent.click(screen.getByRole("button", { name: /Technical Details & CapabilityMap Raw JSON/i }));
    expect(screen.getByText(/CapabilityMap v1 Raw JSON/i)).toBeInTheDocument();
  });
});
