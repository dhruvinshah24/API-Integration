import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/execution";
import { getPlanVersion } from "../api/planning";
import { ExecutionTab } from "../features/execution/ExecutionTab";
import * as localUpdate from "../features/execution/localUpdate";
import type { ExecutionProgress, ExecutionRun, ExecutionValidationSummary, IntegrationCase, IntegrationPlanResponse } from "../types/api";

vi.mock("../api/execution");
vi.mock("../api/planning");

const digest = "a".repeat(64);
const binding = "b".repeat(64);
const diffDigest = "d".repeat(64);
const head = "c".repeat(40);
const integration = { id: "case-1", active_plan_version: 1, status: "approved" } as IntegrationCase;
const plan = {
  is_current: true,
  approval_applicable_to_current_inputs: true,
  approvals: [{ decision: "approved", applicable_to_current_inputs: true, approval_digest: digest, plan_version: 1 }],
  plan_json: {
    api_integration_steps: [{ step_id: "STEP-01", title: "Update routes", depends_on: [], affected_files: ["routes/api.php"] }],
    open_questions: [],
  },
} as unknown as IntegrationPlanResponse;
const run: ExecutionRun = {
  id: "run-1", plan_version: 1, approval_digest: digest, execution_binding_digest: binding,
  status: "initialized", failure_code: null, retention_until: null, cleaned_at: null,
  created_at: "2026-01-01T00:00:00Z",
};
const freshProgress: ExecutionProgress = {
  inputs_current: true, head_commit: null, can_apply_next_step: true,
  preflight_blocker: null, steps: [],
};

function renderTab(canWrite = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <ExecutionTab integration={integration} workspaceId="ws-1" canWrite={canWrite} onReviewPlan={() => {}} />
  </QueryClientProvider>);
}

function readyForReview(withVerification = false) {
  vi.mocked(api.getExecutionDelivery).mockResolvedValue({
    run_id: run.id, execution_binding_digest: binding, head_commit: head,
    baseline_commit: "0".repeat(40), diff_sha256: diffDigest,
    artifacts: withVerification ? { "validation-summary.json": {
      filename: "validation-summary.json", sha256: "e".repeat(64), byte_size: 100, media_type: "application/json",
    } } : {},
  });
  vi.mocked(api.getExecutionChangeMatrix).mockResolvedValue({
    steps: [{ step_id: "STEP-01", requirement_ids: ["REQ-01"], commit: head }],
    files: [{ path: "routes/api.php", status: "modified", step_ids: ["STEP-01"] }],
  });
  vi.mocked(api.getExecutionArtifact).mockResolvedValue({
    text: async () => "diff --git a/routes/api.php b/routes/api.php\n--- a/routes/api.php\n+++ b/routes/api.php\n@@ -1 +1 @@\n-old\n+new\n",
  } as Blob);
}

const verification: NonNullable<ExecutionValidationSummary["post_execution"]> = {
  schema_version: "1.0", baseline_commit: "0".repeat(40), final_commit: head, execution_binding_digest: binding,
  analysis_status: "complete", pinned_spec_version: 3, comparison_matcher: { engine: "engine-v1", rules: "rules-v2" },
  requirements: [{
    requirement_id: "REQ-01", requirement: "POST /items", section: "operations", outcome: "regressed",
    baseline_status: "already_implemented", comparison_baseline_status: "already_implemented", final_status: "missing",
    static_final_evidence: [{ file_path: "routes/api.php", line_start: 8, line_end: 10, symbol_name: "store" }],
  }],
  outcomes: { regressed: 1 }, regressions: ["REQ-01"], unresolved: ["REQ-01"],
  behavioral_tests: [
    { step_id: "STEP-01", commit: head, exact_final_commit: true,
      suite_checks: [{ status: "unavailable", code: "missing_runner", version: null }] },
    { step_id: "STEP-00", commit: "1".repeat(40), exact_final_commit: false,
      suite_checks: [{ status: "passed", code: "ok", version: "PHPUnit 11" }] },
  ],
  historical_behavioral_tests: [{ step_id: "STEP-00", commit: "2".repeat(40), exact_final_commit: false,
    suite_checks: [{ status: "not_executed", code: "no_test_check_in_receipt", version: null }] }],
};

async function openDiff() {
  const details = (await screen.findByText("Review unified diff")).closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  expect(await screen.findByLabelText("Unified diff")).toHaveTextContent("+new");
}

describe("Execution & Delivery", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getPlanVersion).mockResolvedValue(plan);
    vi.mocked(api.listExecutions).mockResolvedValue([]);
    vi.mocked(api.getExecutionDelivery).mockResolvedValue(null);
    vi.mocked(api.getExecutionDecision).mockResolvedValue(null);
    vi.mocked(api.getExecutionProgress).mockResolvedValue(freshProgress);
  });

  it("updates a selected local folder only after the acceptance succeeds", async () => {
    const available = vi.spyOn(localUpdate, "localUpdateAvailable").mockReturnValue(true);
    const folder = { name: "Laravel Project" } as localUpdate.LocalDirectory;
    const choose = vi.spyOn(localUpdate, "pickLocalProject").mockResolvedValue(folder);
    const write = vi.spyOn(localUpdate, "applyLocalUpdate").mockResolvedValue(undefined);
    const save = vi.spyOn(localUpdate, "saveLocalHandoff").mockResolvedValue(undefined);
    const load = vi.spyOn(localUpdate, "loadLocalHandoff").mockResolvedValue(undefined);
    try {
      vi.mocked(api.listExecutions).mockResolvedValue([run]);
      vi.mocked(api.getExecutionProgress).mockResolvedValue({ ...freshProgress, head_commit: head });
      readyForReview();
      const bundle = { head_commit: head, diff_sha256: diffDigest, composer_sha256: digest, files: [] };
      vi.mocked(api.getAcceptedLocalUpdate).mockResolvedValue(bundle);
      vi.mocked(api.recordExecutionDecision).mockImplementation(async () => {
        const decision = {
          decision: "accepted" as const, expected_diff_sha256: diffDigest, actor_id: "reviewer",
          decided_at: "2026-01-01T00:00:00Z", reason: null, closeout_evidence: null,
        };
        vi.mocked(api.getExecutionDecision).mockResolvedValue(decision);
        return decision;
      });
      renderTab();
      await openDiff();
      fireEvent.click(screen.getByRole("button", { name: "Mark diff reviewed" }));
      fireEvent.click(screen.getByRole("button", { name: "Accept delivery" }));
      expect(screen.getByRole("button", { name: "Confirm acceptance" })).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: /Choose local project folder/ }));
      expect(await screen.findByText("Apply to Laravel Project after acceptance")).toBeVisible();
      expect(api.getAcceptedLocalUpdate).not.toHaveBeenCalled();
      expect(write).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Accept and update original project" }));
      await waitFor(() => expect(write).toHaveBeenCalledWith(folder, bundle, expect.any(String)));
      expect(save).toHaveBeenNthCalledWith(1, expect.any(String), { directory: folder, applied: false });
      expect(save.mock.invocationCallOrder[0]).toBeLessThan(
        vi.mocked(api.recordExecutionDecision).mock.invocationCallOrder[0],
      );
      expect(await screen.findByText(/verified against the accepted PHP files/)).toBeVisible();
    } finally {
      available.mockRestore();
      choose.mockRestore();
      write.mockRestore();
      save.mockRestore();
      load.mockRestore();
    }
  });

  it.each(["granted", "denied"] as const)(
    "recovers an accepted delivery after reopening with folder permission %s",
    async (permission) => {
      const available = vi.spyOn(localUpdate, "localUpdateAvailable").mockReturnValue(true);
      const folder: localUpdate.LocalDirectory = {
        name: "Laravel Project",
        queryPermission: vi.fn(async () => permission),
        isSameEntry: vi.fn(),
        getDirectoryHandle: vi.fn(),
        getFileHandle: vi.fn(),
      };
      const choose = vi.spyOn(localUpdate, "pickLocalProject").mockResolvedValue(folder);
      const load = vi.spyOn(localUpdate, "loadLocalHandoff").mockResolvedValue({ directory: folder, applied: false });
      const save = vi.spyOn(localUpdate, "saveLocalHandoff").mockResolvedValue(undefined);
      const write = vi.spyOn(localUpdate, "applyLocalUpdate").mockResolvedValue(undefined);
      try {
        vi.mocked(api.listExecutions).mockResolvedValue([{ ...run, status: "accepted" }]);
        vi.mocked(api.getExecutionDecision).mockResolvedValue({
          decision: "accepted", expected_diff_sha256: diffDigest, actor_id: "reviewer",
          decided_at: "2026-01-01T00:00:00Z", reason: null, closeout_evidence: null,
        });
        readyForReview();
        const bundle = { head_commit: head, diff_sha256: diffDigest, composer_sha256: digest, files: [] };
        vi.mocked(api.getAcceptedLocalUpdate).mockResolvedValue(bundle);
        renderTab();
        if (permission === "denied") {
          expect(await screen.findByText(/Update pending for Laravel Project/)).toBeVisible();
          expect(write).not.toHaveBeenCalled();
          expect(screen.queryByText(/verified against the accepted PHP files/)).not.toBeInTheDocument();
          fireEvent.click(screen.getByRole("button", { name: "Resume local project update" }));
        }
        expect(await screen.findByText(/verified against the accepted PHP files/)).toBeVisible();
        expect(folder.queryPermission).toHaveBeenCalledWith({ mode: "readwrite" });
        expect(write).toHaveBeenCalledExactlyOnceWith(folder, bundle, expect.any(String));
        expect(api.recordExecutionDecision).not.toHaveBeenCalled();
        expect(choose).toHaveBeenCalledTimes(permission === "denied" ? 1 : 0);
      } finally {
        available.mockRestore();
        choose.mockRestore();
        load.mockRestore();
        save.mockRestore();
        write.mockRestore();
      }
    },
  );

  it("confirms the displayed approval before starting and submits its digest", async () => {
    vi.mocked(api.startExecution).mockResolvedValue(run);
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Start execution" }));
    expect(screen.getByRole("group", { name: "Confirm execution" })).toHaveTextContent(digest);
    expect(api.startExecution).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm start" }));
    await waitFor(() => expect(api.startExecution).toHaveBeenCalledWith(integration.id, 1, digest, expect.any(String)));
  });

  it("shows saved static outcomes and separates behavioral tests by exact commit on archived deliveries", async () => {
    readyForReview(true);
    vi.mocked(api.listExecutions).mockResolvedValue([{ ...run, status: "accepted", cleaned_at: "2026-01-02" }]);
    vi.mocked(api.getExecutionValidationSummary).mockResolvedValue({ post_execution: verification });
    renderTab();
    const review = within(await screen.findByRole("region", { name: "Saved delivery verification" }));
    expect(await review.findByText("Regressions: REQ-01")).toBeVisible();
    expect(review.getByText("Final commit")).toHaveTextContent(head);
    expect(review.getByText("Unavailable · missing runner")).toBeVisible();
    expect(review.getByText("Passed · PHPUnit 11")).not.toBeVisible();
    const historical = review.getByText(/results from earlier commits/).closest("details")!;
    historical.open = true;
    expect(review.getByText("Passed · PHPUnit 11")).toBeVisible();
    expect(review.getByText(/Not executed · no test check/)).toBeVisible();
    const evidence = review.getByText("View requirement outcomes and PHP evidence").closest("details")!;
    evidence.open = true;
    expect(review.getByText("routes/api.php:8–10")).toBeVisible();
    expect(review.getByText("store")).toBeVisible();
    expect(api.getExecutionValidationSummary).toHaveBeenCalledWith(integration.id, run.id);
  });

  it.each(["final_commit", "baseline_commit", "execution_binding_digest"] as const)(
    "withholds saved verification with a mismatched %s", async (field) => {
      readyForReview(true);
      vi.mocked(api.listExecutions).mockResolvedValue([run]);
      vi.mocked(api.getExecutionValidationSummary).mockResolvedValue({ post_execution: { ...verification, [field]: "stale" } });
      renderTab();
      expect(await screen.findByText(/Saved verification does not match/)).toBeVisible();
      expect(screen.queryByText("Regressions: REQ-01")).not.toBeInTheDocument();
      expect(screen.queryByText("Unavailable · missing runner")).not.toBeInTheDocument();
    },
  );

  it("explains when an older validation artifact has no verification", async () => {
    readyForReview(true);
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionValidationSummary).mockResolvedValue({});
    renderTab();
    expect(await screen.findByText("This delivery has no saved post-execution verification.")).toBeVisible();
    expect(screen.queryByText("Static requirement comparison")).not.toBeInTheDocument();
  });

  it("distinguishes unavailable static analysis from a missing behavioral receipt", async () => {
    readyForReview(true);
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionValidationSummary).mockResolvedValue({ post_execution: {
      ...verification, analysis_status: "unavailable", unavailable_code: "report_size_or_redaction_limit",
      requirements: undefined, behavioral_tests: undefined, historical_behavioral_tests: undefined,
      regressions: undefined, unresolved: undefined, outcomes: undefined,
    } });
    renderTab();
    expect(await screen.findByText(/Static analysis was unavailable/)).toBeVisible();
    expect(screen.getByText("No behavioral test results were saved for the final commit.")).toBeVisible();
  });

  it("polls current step receipts and updates validation progress", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionProgress).mockResolvedValueOnce(freshProgress)
      .mockResolvedValue({
        ...freshProgress, head_commit: head,
        steps: [{
          step_id: "STEP-01", commit: head, files: ["routes/api.php"],
          validation: { status: "passed", step_id: "STEP-01", step_commit: head, repair_attempt: 0, checks: [] },
        }],
      });
    renderTab();
    expect(await screen.findByText("0 of 1 steps validated")).toBeVisible();
    expect(await screen.findByText("1 of 1 steps validated", {}, { timeout: 6500 })).toBeVisible();
    expect(api.getExecutionProgress).toHaveBeenCalledTimes(2);
  }, 9000);

  it("waits for saved progress before showing a validated-step count", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([{ ...run, status: "accepted" }]);
    let resolveProgress!: (data: ExecutionProgress) => void;
    vi.mocked(api.getExecutionProgress).mockReturnValue(new Promise((resolve) => { resolveProgress = resolve; }));
    renderTab();
    expect(await screen.findByText("Loading step progress…")).toBeVisible();
    expect(screen.queryByText("0 of 1 steps validated")).not.toBeInTheDocument();
    resolveProgress({
      ...freshProgress, inputs_current: false, head_commit: head,
      steps: [{
        step_id: "STEP-01", commit: head, files: ["routes/api.php"],
        validation: { status: "passed", step_id: "STEP-01", step_commit: head, repair_attempt: 0, checks: [] },
      }],
    });
    expect(await screen.findByText("1 of 1 steps validated")).toBeVisible();
  });

  it("shows a retryable dependency error while progress has no saved receipt", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionProgress).mockResolvedValue({
      ...freshProgress, head_commit: head, can_apply_next_step: false,
      steps: [{ step_id: "STEP-01", commit: head, files: [], validation: null }],
    });
    vi.mocked(api.validateExecutionStep).mockResolvedValue({
      step_id: "STEP-01", step_commit: head, status: "error", repair_attempt: 0,
      checks: [{ kind: "tests", status: "error", code: "unsupported_dependency_profile", files: [] }],
    });
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Validate step" }));
    expect(await screen.findByText(/offline sandbox cannot satisfy/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry validation" })).toBeVisible();
    expect(screen.getByText("0 of 1 steps validated")).toBeVisible();
  });

  it("flags unscoped steps and allows changes explicitly approved in the plan", async () => {
    const first = { ...plan.plan_json.api_integration_steps[0], affected_files: [], target_requirement_ids: ["REQ-01"] };
    vi.mocked(getPlanVersion).mockResolvedValue({
      ...plan,
      plan_json: {
        ...plan.plan_json,
        api_integration_steps: [
          first, { ...first, step_id: "STEP-02", target_requirement_ids: ["REQ-02"] },
        ],
        proposed_file_changes: [{
          action: "modify", file_path: "routes/api.php", requirement_ids: ["REQ-02"],
          component_role: "routes", summary: "Update route", epistemic_status: "recommendation",
        }],
      },
    });
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    renderTab();
    expect(await screen.findByText("Needs plan review")).toBeVisible();
    expect(screen.getByText(/1 of 2 steps with no eligible PHP files to patch/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Review plan scope" })).toBeVisible();
    expect(screen.queryByLabelText("Structured patch for STEP-01")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Structured patch for STEP-02")).toBeInTheDocument();
  });

  it("requires an eligible PHP path in affected files or matching proposals", async () => {
    const first = {
      ...plan.plan_json.api_integration_steps[0], target_requirement_ids: ["REQ-01"],
      affected_files: ["composer.json", "vendor/example.php", "src/Token.php", "src/CON.php"],
    };
    vi.mocked(getPlanVersion).mockResolvedValue({
      ...plan,
      plan_json: {
        ...plan.plan_json,
        api_integration_steps: [
          first,
          { ...first, step_id: "STEP-02", target_requirement_ids: ["REQ-02"], affected_files: [] },
          { ...first, step_id: "STEP-03", affected_files: ["composer.json", "app/Client.PHP"] },
        ],
        proposed_file_changes: [{
          action: "create", file_path: "docs/notes.md", requirement_ids: ["REQ-02"],
          component_role: "documentation", summary: "Document the workflow", epistemic_status: "recommendation",
        }],
      },
    });
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    renderTab();
    expect(await screen.findByText(/2 of 3 steps with no eligible PHP files to patch/)).toBeVisible();
    expect(screen.queryByLabelText("Structured patch for STEP-01")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Structured patch for STEP-02")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Structured patch for STEP-03")).toBeInTheDocument();
  });

  it.each([false, true])("hides the scope blocker after closeout (archived: %s)", async (archived) => {
    vi.mocked(getPlanVersion).mockResolvedValue({
      ...plan,
      plan_json: {
        ...plan.plan_json,
        api_integration_steps: [{ ...plan.plan_json.api_integration_steps[0], affected_files: [] }],
      },
    });
    vi.mocked(api.listExecutions).mockResolvedValue([{
      ...run, status: "closed", cleaned_at: archived ? "2026-01-02T00:00:00Z" : null,
    }]);
    vi.mocked(api.getExecutionDecision).mockResolvedValue({
      decision: "closed", expected_diff_sha256: null, actor_id: "reviewer",
      decided_at: "2026-01-01T00:00:00Z", reason: "Closed for review.",
      closeout_evidence: { blocker_code: "execution_repository_missing", validation_receipts: [] },
    });
    renderTab();
    expect(await screen.findByText(/Delivery decision recorded:/)).toHaveTextContent("closed");
    expect(screen.queryByText(/Delivery is blocked/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review plan scope" })).not.toBeInTheDocument();
  });

  it("reruns an existing head receipt and shows the new PHPUnit version", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    const prior = {
      step_id: "STEP-01", step_commit: head, status: "passed" as const, repair_attempt: 0, checks: [],
    };
    const state = { step_id: "STEP-01", commit: head, files: [], validation: prior };
    vi.mocked(api.getExecutionProgress).mockResolvedValue({
      ...freshProgress, head_commit: head,
      steps: [{ ...state, can_revalidate: true }],
    });
    vi.mocked(api.validateExecutionStep).mockImplementation(async () => {
      const updated = { ...prior, checks: [
        { kind: "tests" as const, status: "passed" as const, code: "ok", files: [], tool_version: "12.5.47" },
      ] };
      vi.mocked(api.getExecutionProgress).mockResolvedValue({
        ...freshProgress, head_commit: head,
        steps: [{ ...state, validation: updated, can_revalidate: false }],
      });
      return updated;
    });
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: "Revalidate step" }));
    fireEvent.click(screen.getByText("Step files and checks"));
    expect(await screen.findByText("PHPUnit 12.5.47 · passed")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Revalidate step" })).not.toBeInTheDocument();
  });

  it.each(["unvalidated", "failed"] as const)("waits for an %s head before offering another independent patch", async (state) => {
    vi.mocked(getPlanVersion).mockResolvedValue({
      ...plan,
      plan_json: { ...plan.plan_json, api_integration_steps: [
        plan.plan_json.api_integration_steps[0],
        { ...plan.plan_json.api_integration_steps[0], step_id: "STEP-02", title: "Update the client" },
      ] },
    });
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    const failed = { status: "failed" as const, step_id: "STEP-01", step_commit: head, repair_attempt: 0, checks: [] };
    const pending: ExecutionProgress = {
      ...freshProgress, head_commit: head, can_apply_next_step: false,
      steps: [{ step_id: "STEP-01", commit: head, files: [], validation: state === "failed" ? failed : null }],
    };
    vi.mocked(api.getExecutionProgress).mockResolvedValue(pending);
    renderTab();
    expect(await screen.findByText("Waiting for head validation")).toBeVisible();
    expect(screen.queryByLabelText("Structured patch for STEP-02")).not.toBeInTheDocument();
    if (state === "failed") {
      fireEvent.click(screen.getAllByText("Step files and checks")[0]);
      expect(screen.getByRole("button", { name: "Apply repair" })).toBeInTheDocument();
    } else {
      expect(screen.getByRole("button", { name: "Validate step" })).toBeVisible();
    }

    vi.mocked(api.getExecutionProgress).mockResolvedValue({
      ...pending, can_apply_next_step: true,
      steps: [{ ...pending.steps[0], validation: { ...failed, status: "passed" } }],
    });
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByLabelText("Structured patch for STEP-02")).toBeInTheDocument();
  });

  it("surfaces a missing archive while leaving the saved diff and closeout available", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionProgress).mockResolvedValue({
      ...freshProgress, inputs_current: false, head_commit: head, can_apply_next_step: false,
      preflight_blocker: {
        error_code: "execution_repository_missing", detail: "Restore or upload the approved repository archive.",
      },
    });
    vi.mocked(api.recordExecutionDecision).mockResolvedValue({
      decision: "closed", expected_diff_sha256: null, actor_id: "reviewer",
      decided_at: "2026-01-01T00:00:00Z", reason: "Archive missing",
      closeout_evidence: { blocker_code: "execution_repository_missing", validation_receipts: [] },
    });
    readyForReview();
    renderTab();
    await openDiff();
    expect(screen.getByText(/Restore or upload the approved repository archive/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Accept delivery" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close run" }));
    fireEvent.change(screen.getByLabelText("Closeout reason"), { target: { value: "Archive missing" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm closeout" }));
    await waitFor(() => expect(api.recordExecutionDecision).toHaveBeenCalledWith(
      integration.id, run.id, binding, "closed", "Archive missing", expect.any(String), undefined,
    ));
  });

  it("keeps viewer diff review read-only", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    readyForReview();
    renderTab(false);
    await openDiff();
    expect(screen.getByText(/Read-only access/)).toBeVisible();
    expect(screen.queryByRole("button", { name: /accept delivery|prepare delivery|mark diff reviewed|start execution/i })).not.toBeInTheDocument();
  });

  it("requires a review and a reason before rejecting the exact delivery", async () => {
    vi.mocked(api.listExecutions).mockResolvedValue([run]);
    vi.mocked(api.getExecutionProgress).mockResolvedValue({ ...freshProgress, head_commit: head });
    readyForReview();
    vi.mocked(api.recordExecutionDecision).mockResolvedValue({
      decision: "rejected", expected_diff_sha256: diffDigest, actor_id: "reviewer",
      decided_at: "2026-01-01T00:00:00Z", reason: "Needs a change", closeout_evidence: null,
    });
    renderTab();
    await openDiff();
    expect(screen.queryByRole("button", { name: "Reject delivery" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Mark diff reviewed" }));
    fireEvent.click(screen.getByRole("button", { name: "Reject delivery" }));
    expect(screen.getByRole("button", { name: "Confirm rejection" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Rejection reason"), { target: { value: "Needs a change" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    await waitFor(() => expect(api.recordExecutionDecision).toHaveBeenCalledWith(
      integration.id, run.id, binding, "rejected", "Needs a change", expect.any(String), diffDigest,
    ));
  });
});
