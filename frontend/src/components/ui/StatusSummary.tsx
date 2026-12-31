export interface StatusSummaryMetric {
  label: string;
  value: string | number;
  detail?: string;
  tone?: "neutral" | "success" | "info" | "warn" | "danger";
}

interface StatusSummaryProps {
  items: StatusSummaryMetric[];
  ariaLabel?: string;
}

export function StatusSummary({ items, ariaLabel = "Status summary" }: StatusSummaryProps) {
  if (items.length === 0) return null;

  return (
    <div className="ux-status-strip" role="region" aria-label={ariaLabel}>
      {items.map((item) => (
        <div
          key={item.label}
          className={`ux-status-metric tone-${item.tone ?? "neutral"}`}
        >
          <span className="ux-status-metric-label">{item.label}</span>
          <span className="ux-status-metric-value tabular">{item.value}</span>
          {item.detail && <span className="ux-status-metric-detail">{item.detail}</span>}
        </div>
      ))}
    </div>
  );
}
