import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";

export interface KeyFindingItem {
  id: string;
  title: string;
  detail: string;
  tone: "success" | "info" | "warn" | "danger";
  action?: ReactNode;
}

interface KeyFindingsProps {
  title?: string;
  items: KeyFindingItem[];
  emptyMessage?: string;
}

function FindingIcon({ tone }: { tone: KeyFindingItem["tone"] }) {
  if (tone === "success") return <CheckCircle2 size={15} className="ux-icon-success" aria-hidden="true" />;
  if (tone === "warn") return <AlertTriangle size={15} className="ux-icon-warn" aria-hidden="true" />;
  if (tone === "danger") return <XCircle size={15} className="ux-icon-danger" aria-hidden="true" />;
  return <Info size={15} className="ux-icon-info" aria-hidden="true" />;
}

export function KeyFindings({
  title = "Key Findings",
  items,
  emptyMessage = "No findings yet. Upload API documentation and a PHP repository to begin.",
}: KeyFindingsProps) {
  if (items.length === 0) {
    return (
      <div className="ux-key-findings-empty">
        <strong>{title}</strong>
        <p style={{ margin: "4px 0 0", color: "var(--text-secondary)", fontSize: 13 }}>
          {emptyMessage}
        </p>
      </div>
    );
  }

  return (
    <div className="ux-key-findings" aria-label={title}>
      <div className="ux-key-findings-title">{title}</div>
      <ul className="ux-key-findings-list">
        {items.map((item) => (
          <li key={item.id} className={`ux-finding-row tone-${item.tone}`}>
            <span className="ux-finding-icon">
              <FindingIcon tone={item.tone} />
            </span>
            <div className="ux-finding-content">
              <div className="ux-finding-title">{item.title}</div>
              <div className="ux-finding-detail">{item.detail}</div>
            </div>
            {item.action && <div className="ux-finding-action">{item.action}</div>}
          </li>
        ))}
      </ul>
    </div>
  );
}
