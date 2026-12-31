import { CheckCircle2, Clock, Lock, ShieldAlert } from "lucide-react";
import type { PlanStatus } from "../../types/api";

interface ExecutionGovernanceStepperProps {
  planStatus: PlanStatus | string;
  isStale: boolean;
  approvalApplicable: boolean;
}

interface GovernanceStage {
  stepNumber: number;
  title: string;
  stateLabel: string;
  tone: "complete" | "active" | "blocked" | "planned";
}

export function ExecutionGovernanceStepper({
  planStatus,
  isStale,
  approvalApplicable,
}: ExecutionGovernanceStepperProps) {
  let stage2Tone: GovernanceStage["tone"] = "active";
  let stage2Label = "Awaiting Review";

  if (isStale || planStatus === "stale") {
    stage2Tone = "blocked";
    stage2Label = "Stale — Re-plan Required";
  } else if (planStatus === "rejected") {
    stage2Tone = "blocked";
    stage2Label = "Rejected";
  } else if (planStatus === "superseded") {
    stage2Tone = "blocked";
    stage2Label = "Superseded";
  } else if (approvalApplicable && planStatus === "approved") {
    stage2Tone = "complete";
    stage2Label = "Plan Approved";
  } else if (planStatus === "approved" && !approvalApplicable) {
    stage2Tone = "blocked";
    stage2Label = "Approval Invalidated";
  } else if (planStatus === "changes_requested") {
    stage2Tone = "active";
    stage2Label = "Changes Requested";
  } else if (planStatus === "awaiting_approval") {
    stage2Tone = "active";
    stage2Label = "Awaiting Decision";
  } else if (planStatus === "ready_for_review") {
    stage2Tone = "active";
    stage2Label = "Ready to Submit";
  }

  const stages: GovernanceStage[] = [
    {
      stepNumber: 1,
      title: "AI Proposal",
      stateLabel: "Plan Generated",
      tone: "complete",
    },
    {
      stepNumber: 2,
      title: "Human Plan Approval",
      stateLabel: stage2Label,
      tone: stage2Tone,
    },
    {
      stepNumber: 3,
      title: "Execution Authorization",
      stateLabel: "Requires separate authorization",
      tone: "planned",
    },
    {
      stepNumber: 4,
      title: "Isolated Implementation",
      stateLabel: "Tracked in Execution & Delivery",
      tone: "planned",
    },
    {
      stepNumber: 5,
      title: "Automated Validation",
      stateLabel: "Receipts in Execution & Delivery",
      tone: "planned",
    },
    {
      stepNumber: 6,
      title: "Human Diff Acceptance",
      stateLabel: "Decision in Execution & Delivery",
      tone: "planned",
    },
  ];

  return (
    <section
      className="ux-gov-box"
      aria-label="Governance and Execution Boundary"
      data-testid="execution-governance-stepper"
    >
      <div className="ux-gov-grid">
        {stages.map((stage) => (
          <div
            key={stage.stepNumber}
            className={`ux-gov-stage is-${stage.tone}`}
          >
            <div className="ux-gov-stage-head">
              <span className="ux-gov-step-num tabular">{stage.stepNumber}</span>
              {stage.tone === "complete" && <CheckCircle2 size={13} aria-hidden="true" />}
              {stage.tone === "active" && <Clock size={13} aria-hidden="true" />}
              {stage.tone === "blocked" && <ShieldAlert size={13} aria-hidden="true" />}
              {stage.tone === "planned" && <Lock size={12} aria-hidden="true" />}
              <span className="ux-gov-stage-title">{stage.title}</span>
            </div>
            <div className="ux-gov-stage-label">{stage.stateLabel}</div>
          </div>
        ))}
      </div>

      <p className="ux-gov-disclosure">
        Plan approval records the decision on the proposed work. Start and authorize a run
        separately in Execution &amp; Delivery.
      </p>
    </section>
  );
}
