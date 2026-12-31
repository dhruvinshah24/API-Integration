import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { configureApiClient } from "../api/client";
import * as integrationsApi from "../api/integrations";
import { AuthProvider } from "../auth/AuthContext";
import { IntegrationsListPage } from "../pages/IntegrationsListPage";
import { NewIntegrationPage } from "../pages/NewIntegrationPage";
import type { IntegrationCase } from "../types/api";

vi.mock("../auth/AuthContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../auth/AuthContext")>();
  return {
    ...actual,
    useAuth: () => ({
      isAuthenticated: true,
      user: { id: "u-1", email: "dev@example.com", full_name: "Dev", is_active: true },
      workspaces: [{ workspace_id: "ws-1", workspace_name: "Alpha", workspace_slug: "alpha", role: "developer" }],
      selectedWorkspace: { workspace_id: "ws-1", workspace_name: "Alpha", workspace_slug: "alpha", role: "developer" },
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

const SAMPLE_CASE: IntegrationCase = {
  id: "case-1",
  workspace_id: "ws-1",
  created_by: "u-1",
  title: "Stripe Billing Sync",
  goal: "Sync invoices and webhooks",
  status: "intake",
  current_stage: 1,
  constraints_json: { timeout_ms: 5000 },
  repo_source_path: null,
  active_doc_hash: null,
  active_commit_sha: null,
  active_plan_version: null,
  created_at: "2026-12-04T00:00:00Z",
  updated_at: "2026-12-04T00:00:00Z",
};

describe("IntegrationsListPage and NewIntegrationPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows error banner with retry and renders loaded integrations with search", async () => {
    configureApiClient({
      getAccessToken: () => "tok",
      getWorkspaceId: () => "ws-1",
      onUnauthorized: vi.fn(),
    });

    const listSpy = vi
      .spyOn(integrationsApi, "listIntegrations")
      .mockRejectedValueOnce(new Error("Network down"))
      .mockResolvedValueOnce({
        items: [SAMPLE_CASE],
        total: 1,
        limit: 10,
        offset: 0,
      });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <AuthProvider>
            <IntegrationsListPage />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    await waitFor(() => {
      expect(screen.getByText("Stripe Billing Sync")).toBeInTheDocument();
    });
    expect(listSpy).toHaveBeenCalledTimes(2);

    fireEvent.change(screen.getByPlaceholderText(/filter by title or goal/i), {
      target: { value: "nonexistent" },
    });
    expect(screen.queryByText("Stripe Billing Sync")).not.toBeInTheDocument();
  });

  it("validates and creates a new integration case", async () => {
    const createSpy = vi
      .spyOn(integrationsApi, "createIntegration")
      .mockResolvedValue(SAMPLE_CASE);

    const queryClient = new QueryClient();

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/integrations/new"]}>
          <Routes>
            <Route path="/integrations/new" element={<NewIntegrationPage />} />
            <Route path="/integrations/:caseId" element={<div>Detail View Reached</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    );

    fireEvent.change(screen.getByLabelText(/integration title/i), {
      target: { value: "Stripe Billing Sync" },
    });
    fireEvent.change(screen.getByLabelText(/goal & integration scope/i), {
      target: { value: "Sync invoices and webhooks" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create integration case/i }));

    await waitFor(() => {
      expect(screen.getByText("Detail View Reached")).toBeInTheDocument();
    });
    expect(createSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "Stripe Billing Sync",
        goal: "Sync invoices and webhooks",
      })
    );
  });
});
