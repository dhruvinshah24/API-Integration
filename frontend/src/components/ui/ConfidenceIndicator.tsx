interface ConfidenceIndicatorProps {
  level?: string | number | null;
  status?: string | null;
  reason?: string | null;
}

function normalizeConfidence(level?: string | number | null): {
  label: string;
  tone: "badge-success" | "badge-info" | "badge-warn" | "badge";
} {
  if (typeof level === "number" && Number.isFinite(level)) {
    const pct = level <= 1 ? Math.round(level * 100) : Math.round(level);
    if (pct >= 80) return { label: `High (${pct}%)`, tone: "badge-success" };
    if (pct >= 50) return { label: `Medium (${pct}%)`, tone: "badge-info" };
    return { label: `Low (${pct}%)`, tone: "badge-warn" };
  }
  const normalized = String(level ?? "").toLowerCase().trim();
  if (normalized === "high" || normalized === "explicit" || normalized === "confirmed") {
    return { label: "High confidence", tone: "badge-success" };
  }
  if (normalized === "medium" || normalized === "inferred" || normalized === "moderate") {
    return { label: "Medium confidence", tone: "badge-info" };
  }
  if (normalized === "low" || normalized === "weak" || normalized === "tentative") {
    return { label: "Low confidence", tone: "badge-warn" };
  }
  if (!normalized) {
    return { label: "Unrated", tone: "badge" };
  }
  return { label: normalized.replaceAll("_", " "), tone: "badge" };
}

export function ConfidenceIndicator({ level, status, reason }: ConfidenceIndicatorProps) {
  const { label, tone } = normalizeConfidence(level);
  const statusLabel = status ? status.replaceAll("_", " ") : null;

  return (
    <span
      className="ux-confidence-group"
      title={reason ?? undefined}
    >
      <span className={`badge ${tone} ux-confidence-pill`}>
        {label}
      </span>
      {statusLabel && (
        <span className="badge ux-status-qualifier">{statusLabel}</span>
      )}
    </span>
  );
}
