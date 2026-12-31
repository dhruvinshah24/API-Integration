import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as auditApi from "../api/audit";
import * as jobsApi from "../api/jobs";
import * as workflowApi from "../api/workflow";
import { AuditTab } from "../features/audit/AuditTab";
import { JobsTab } from "../features/jobs/JobsTab";
import { WorkflowTab } from "../features/workflow/WorkflowTab";
import type { Job } from "../types/api";

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    selectedWorkspaceId: "ws-1",
    canWrite: true,
    currentRole: "developer",
  }),
}));

const BASE_JOB: Job = {
  id: "job-11112222",
  case_id: "case-1",
  created_by: "u-1",
  job_type: "dummy_noop",
  status: "failed",
  progress_pct: 50,
  current_step: "step_2",
  payload_json: { steps: 3 },
  result_json: null,
  error_json: { message: "Simulated worker crash" },
  attempts: 1,
  max_attempts: 3,
  lease_owner: null,
  lease_expires_at: null,
  heartbeat_at: null,
  created_at: "2026-12-04T00:00:00Z",
  started_at: "2026-12-04T00:00:01Z",
  finished_at: "2026-12-04T00:00:02Z",
};

describe("WorkflowTab, JobsTab, and AuditTab", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("displays allowed workflow transitions and submits a transition", async () => {
    vi.spyOn(workflowApi, "getWorkflowState").mockResolvedValue({
      case_id: "case-1",
      status: "intake",
      current_stage: 1,
      allowed_transitions: [
        { state: "docs_ingested", stage: 2 },
        { state: "needs_clarification", stage: 1 },
      ],
      updated_at: "2026-12-04T00:00:00Z",
    });
    const transitionSpy = vi.spyOn(workflowApi, "transitionWorkflowState").mockResolvedValue({
      case_id: "case-1",
      status: "docs_ingested",
      current_stage: 2,
      allowed_transitions: [{ state: "spec_ready", stage: 2 }],
      updated_at: "2026-12-04T00:01:00Z",
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <WorkflowTab caseId="case-1" />
      </QueryClientProvider>
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /docs ingested/i })).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/transition reason/i), {
      target: { value: "API docs uploaded" },
    });
    fireEvent.click(screen.getByRole("button", { name: /docs ingested/i }));

    await waitFor(() => {
      expect(transitionSpy).toHaveBeenCalledWith("case-1", {
        target_state: "docs_ingested",
        expected_state: "intake",
        reason: "API docs uploaded",
      });
    });
  });

  it("reuses the exact same Idempotency-Key when retrying a failed job submission", async () => {
    vi.spyOn(jobsApi, "listJobs").mockResolvedValue({
      items: [BASE_JOB],
      total: 1,
      limit: 20,
      offset: 0,
    });
    const createSpy = vi
      .spyOn(jobsApi, "createCaseJob")
      .mockRejectedValueOnce(new Error("Temporary network error"))
      .mockResolvedValueOnce({ ...BASE_JOB, id: "job-new", status: "queued", attempts: 0 });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    render(
      <QueryClientProvider client={queryClient}>
        <JobsTab caseId="case-1" />
      </QueryClientProvider>
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /run dummy job/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /run dummy job/i }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: /run dummy job/i }));
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(2));

    const firstKey = createSpy.mock.calls[0]?.[2];
    const secondKey = createSpy.mock.calls[1]?.[2];
    expect(firstKey).toBeTruthy();
    expect(secondKey).toBe(firstKey);
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument();
  });

  it("masks secret-like fields in AuditTab details", async () => {
    vi.spyOn(auditApi, "listCaseAuditEvents").mockResolvedValue({
      items: [
        {
          id: "ev-1",
          case_id: "case-1",
          actor_id: "user-1",
          actor_type: "user",
          event_type: "integration_case.created",
          resource_type: "integration_case",
          resource_id: "case-1",
          details_json: {
            title: "Stripe Sync",
            api_key: "sk_live_secret_value",
            access_token: "secret-jwt",
          },
          correlation_id: "corr-1",
          created_at: "2026-12-04T00:00:00Z",
        },
      ],
      total: 1,
      limit: 100,
      offset: 0,
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <AuditTab caseId="case-1" />
      </QueryClientProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("integration_case.created")).toBeInTheDocument();
    });
    expect(screen.queryByText(/sk_live_secret_value/)).not.toBeInTheDocument();
    expect(screen.queryByText(/secret-jwt/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/\[REDACTED\]/).length).toBeGreaterThan(0);

    // Filter chips narrow visible events cleanly
    fireEvent.click(screen.getByRole("button", { name: /^jobs$/i }));
    expect(screen.queryByText("integration_case.created")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^all$/i }));
    expect(screen.getByText("integration_case.created")).toBeInTheDocument();
  });
});
