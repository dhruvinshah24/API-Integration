import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import * as integrations from "../api/integrations";
import * as jobs from "../api/jobs";
import { OverviewPage } from "../pages/OverviewPage";

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    selectedWorkspace: { workspace_name: "Integration review" },
    selectedWorkspaceId: "review-workspace",
    canWrite: false,
  }),
}));

afterEach(() => vi.restoreAllMocks());

it("distinguishes an unavailable case list from an empty jobs list in a viewer workspace", async () => {
  vi.spyOn(integrations, "listIntegrations").mockRejectedValue(new Error("Unavailable"));
  vi.spyOn(jobs, "listJobs").mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}><OverviewPage /></QueryClientProvider>
    </MemoryRouter>,
  );

  expect(screen.getByText("Integration review")).toBeVisible();
  const cases = screen.getByRole("region", { name: "Recent Integrations" });
  expect(await within(cases).findByText("Failed to load integrations.")).toBeVisible();
  expect(within(cases).queryByText(/No integration cases/)).toBeNull();
  expect(await screen.findByText("No jobs queued in this workspace yet.")).toBeVisible();
  expect(screen.queryByRole("link", { name: "New Integration" })).toBeNull();
});
