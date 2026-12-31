import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { IntegrationDetailPage } from "../pages/IntegrationDetailPage";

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

describe("M7 Executive Overview & Progressive Disclosure", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it.each(["plan_ready", "completed"])("shows the %s case findings and collapses technical details", async (status) => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/integrations/case-exec-1")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "case-exec-1",
              workspace_id: "ws-1",
              created_by: "u-1",
              title: "Payments Gateway Integration",
              goal: "Connect Laravel billing service to Payments API.",
              constraints_json: { environment: "sandbox" },
              status,
              current_stage: status === "completed" ? 10 : 7,
              repo_source_path: null,
              active_doc_hash: "a".repeat(64),
              active_commit_sha: "b".repeat(64),
              active_plan_version: 1,
              created_at: "2026-12-08T00:00:00Z",
              updated_at: "2026-12-08T00:00:00Z",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/documentation")) {
        return Promise.resolve(
          new Response(JSON.stringify({ sources: [], sections: [], total_sections: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.includes("/repository")) {
        return Promise.resolve(
          new Response(JSON.stringify({ repositories: [], total: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.includes("/jobs")) {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [], total: 0, limit: 10, offset: 0 }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.includes("/gaps")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              id: "gm-1",
              case_id: "case-exec-1",
              version: 1,
              analysis_status: "valid",
              is_current: true,
              primary_framework: "laravel",
              summary: {
                total_requirements: 4,
                already_implemented: 1,
                partially_implemented: 1,
                missing: 1,
                conflicting_implementation: 1,
                requires_investigation: 0,
                undetermined: 0,
              },
              matrix_json: {
                items: [],
                unresolved_doc_conflicts: [],
                unknown_spec_fields: [],
                coverage_limitations: [],
                generated_at: "2026-12-08T00:00:00Z",
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/plans")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              items: [
                {
                  id: "plan-1",
                  version: 1,
                  status: "approved",
                  is_current: true,
                  is_stale: false,
                  approval_applicable_to_current_inputs: true,
                  gap_matrix_version: 1,
                  steps_count: 3,
                },
              ],
              total: 1,
              current_version: 1,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(new Response(JSON.stringify({ detail: "Not found" }), { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/integrations/case-exec-1"]}>
          <Routes>
            <Route path="/integrations/:caseId" element={<IntegrationDetailPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Integration findings")).toBeInTheDocument();
    });

    if (status === "completed") {
      expect(screen.getByText("Integration completed")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "View Execution & Delivery" })).toBeVisible();
    } else {
      expect(screen.getByText(/IntegrationPlan v1 approved \(approach only\)/i)).toBeInTheDocument();
    }
    expect(screen.queryByText(/Stage 10 \/ 10/)).not.toBeInTheDocument();
    expect(screen.queryByText(/No repository code modifications have been executed/)).not.toBeInTheDocument();
    expect(
      screen.getByText(/1 gap item\(s\) require conflict resolution or investigation/i)
    ).toBeInTheDocument();

    // Case Metadata & Constraints JSON are collapsed by default behind TechnicalDetails
    expect(screen.queryByText("Edit Permitted Fields")).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: /Case Settings, Constraints JSON & Edit Fields/i })
    );
    expect(screen.getByText("Edit Permitted Fields")).toBeInTheDocument();
    expect(screen.getAllByText(/"sandbox"/).length).toBeGreaterThanOrEqual(1);
  });
});
