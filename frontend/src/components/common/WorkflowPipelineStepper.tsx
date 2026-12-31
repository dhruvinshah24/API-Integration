import { Check } from "lucide-react";
import type { WorkflowState } from "../../types/api";

const PIPELINE_STAGES: ReadonlyArray<{ stage: number; label: string }> = [
  { stage: 1, label: "Intake" },
  { stage: 2, label: "Docs" },
  { stage: 3, label: "Spec" },
  { stage: 4, label: "Repo" },
  { stage: 5, label: "Gaps" },
  { stage: 6, label: "Plan" },
  { stage: 7, label: "Approve" },
  { stage: 8, label: "Execute" },
  { stage: 9, label: "Verify" },
  { stage: 10, label: "Deliver" },
];

export function WorkflowPipelineStepper({
  currentStage,
  status,
}: {
  currentStage: number;
  status: WorkflowState | string;
}) {
  const isFailed = status === "failed" || status === "cancelled";
  const isWarning = status === "needs_clarification" || status === "stale";
  const isCompletedAll = status === "completed";

  return (
    <section className="panel" style={{ marginBottom: 16 }} aria-label="Workflow stage progress">
      <div className="panel-body" style={{ padding: "12px 16px" }}>
        <ol className="pipeline-stepper">
          {PIPELINE_STAGES.map(({ stage, label }) => {
            const done = isCompletedAll || stage < currentStage;
            const active = !isCompletedAll && stage === currentStage;
            const stateClass = done
              ? "done"
              : active
                ? isFailed
                  ? "failed"
                  : isWarning
                    ? "warn"
                    : "active"
                : "upcoming";

            return (
              <li
                key={stage}
                className={`pipeline-step pipeline-step-${stateClass}`}
                aria-current={active ? "step" : undefined}
              >
                <span className="pipeline-dot" aria-hidden="true">
                  {done ? <Check size={11} strokeWidth={2.75} /> : stage}
                </span>
                <span className="pipeline-label">{label}</span>
              </li>
            );
          })}
        </ol>
      </div>
    </section>
  );
}
