import type { ReactNode } from "react";

interface SummarySectionProps {
  title: string;
  subtitle?: string;
  badge?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  ariaLabel?: string;
}

export function SummarySection({
  title,
  subtitle,
  badge,
  actions,
  children,
  className = "",
  ariaLabel,
}: SummarySectionProps) {
  return (
    <section
      className={`panel ux-summary-section ${className}`.trim()}
      aria-label={ariaLabel ?? title}
    >
      <div className="panel-header ux-summary-header">
        <div className="ux-summary-heading">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h2 className="panel-title">{title}</h2>
            {badge}
          </div>
          {subtitle && <p className="panel-subtitle">{subtitle}</p>}
        </div>
        {actions && <div className="ux-summary-actions">{actions}</div>}
      </div>
      <div className="ux-summary-body">{children}</div>
    </section>
  );
}
