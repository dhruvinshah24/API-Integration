import { AlertTriangle, CheckCircle2 } from "lucide-react";

interface ConflictIndicatorProps {
  resolutionStatus: string;
  competingCount?: number;
  winningLabel?: string | null;
  ruleLabel?: string | null;
}

export function ConflictIndicator({
  resolutionStatus,
  competingCount = 0,
  winningLabel,
  ruleLabel,
}: ConflictIndicatorProps) {
  const isUnresolved = resolutionStatus === "unresolved_conflict";

  return (
    <span
      className={`badge ${isUnresolved ? "badge-danger" : "badge-warn"} ux-conflict-pill`}
      title={ruleLabel ?? undefined}
    >
      {isUnresolved ? (
        <AlertTriangle size={12} aria-hidden="true" />
      ) : (
        <CheckCircle2 size={12} aria-hidden="true" />
      )}
      <span>
        {isUnresolved ? "Unresolved Conflict" : "Precedence Applied"}
        {winningLabel ? ` · ${winningLabel}` : ""}
        {competingCount > 0 ? ` (${competingCount} alt)` : ""}
      </span>
    </span>
  );
}
