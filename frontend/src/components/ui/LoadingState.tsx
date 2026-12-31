import { TableSkeleton } from "./LoadingSkeleton";

interface LoadingStateProps {
  label?: string;
  description?: string;
  rows?: number;
}

export function LoadingState({
  label = "Loading analysis results…",
  description,
  rows = 3,
}: LoadingStateProps) {
  return (
    <div className="ux-loading-state panel" aria-busy="true" aria-live="polite">
      <div className="ux-loading-head">
        <div className="ux-loading-title">{label}</div>
        {description && <div className="ux-loading-desc">{description}</div>}
      </div>
      <TableSkeleton rows={rows} />
    </div>
  );
}
