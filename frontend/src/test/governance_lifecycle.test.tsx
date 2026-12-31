import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ExecutionGovernanceStepper } from "../features/planning/ExecutionGovernanceStepper";

describe("M6 ExecutionGovernanceStepper", () => {
  it("shows where execution is governed without implying a run has already started", () => {
    render(
      <ExecutionGovernanceStepper
        planStatus="approved"
        isStale={false}
        approvalApplicable={true}
      />
    );

    expect(screen.getByText("AI Proposal")).toBeInTheDocument();
    expect(screen.getByText("Human Plan Approval")).toBeInTheDocument();
    expect(screen.getByText("Plan Approved")).toBeInTheDocument();
    expect(screen.getByText("Execution Authorization")).toBeInTheDocument();
    expect(screen.getByText("Isolated Implementation")).toBeInTheDocument();
    expect(screen.getByText("Automated Validation")).toBeInTheDocument();
    expect(screen.getByText("Human Diff Acceptance")).toBeInTheDocument();
    expect(screen.getByText("Requires separate authorization")).toBeInTheDocument();
    expect(screen.getByText("Receipts in Execution & Delivery")).toBeInTheDocument();
    expect(screen.getByText(/Start and authorize a run separately/i)).toBeInTheDocument();
    expect(screen.queryByText("Phase 5 Planned")).not.toBeInTheDocument();

    // Zero interactive execution buttons rendered for Phase 5 stages
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows stale or invalidated status accurately on Stage 2", () => {
    render(
      <ExecutionGovernanceStepper
        planStatus="approved"
        isStale={true}
        approvalApplicable={false}
      />
    );

    expect(screen.getByText("Stale — Re-plan Required")).toBeInTheDocument();
  });
});
