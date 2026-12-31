interface StatusBadgeProps {
  status: string;
}

const SUCCESS_STATES = new Set([
  "succeeded",
  "approved",
  "completed",
  "ok",
  "parsed",
  "analysed",
  "spec_ready",
  "repo_analysed",
  "documented",
  "explicitly_implemented",
  "already_implemented",
  "valid",
  "verified_fact",
]);
const INFO_STATES = new Set([
  "running",
  "executing",
  "awaiting_approval",
  "ready_for_review",
  "gaps_identified",
  "plan_ready",
  "developer",
  "admin",
  "parsing",
  "analysing",
  "docs_ingested",
  "inferred",
  "inferred_from_evidence",
  "partially_implemented",
  "recommendation",
]);
const WARN_STATES = new Set([
  "needs_clarification",
  "stale",
  "queued",
  "viewer",
  "uploaded",
  "needs_ocr_or_manual_review",
  "unknown",
  "missing",
  "requires_investigation",
  "undetermined",
  "changes_requested",
  "superseded",
  "assumption",
  "blocking",
]);
const DANGER_STATES = new Set([
  "failed",
  "degraded",
  "cancelled",
  "unavailable",
  "conflicting_implementation",
  "rejected",
  "invalid",
  "critical",
]);

export function StatusBadge({ status }: StatusBadgeProps) {
  const normalized = status.toLowerCase();
  let variant = "badge";
  if (SUCCESS_STATES.has(normalized)) {
    variant = "badge badge-success";
  } else if (INFO_STATES.has(normalized)) {
    variant = "badge badge-info";
  } else if (WARN_STATES.has(normalized)) {
    variant = "badge badge-warn";
  } else if (DANGER_STATES.has(normalized)) {
    variant = "badge badge-danger";
  }

  return <span className={variant}>{status.replaceAll("_", " ")}</span>;
}
