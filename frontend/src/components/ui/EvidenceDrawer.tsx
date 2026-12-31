import { useId, useState } from "react";
import { ChevronDown, ChevronRight, FileText } from "lucide-react";

export interface EvidenceDrawerItem {
  id?: string;
  title: string;
  subtitle?: string;
  badge?: string;
  location?: string | null;
  excerpt?: string | null;
  meta?: string[];
  onNavigate?: () => void;
}

interface EvidenceDrawerProps {
  items: EvidenceDrawerItem[];
  label?: string;
  defaultOpen?: boolean;
  emptyText?: string;
}

export function EvidenceDrawer({
  items,
  label,
  defaultOpen = false,
  emptyText = "No supporting evidence attached.",
}: EvidenceDrawerProps) {
  const [isOpen, setIsOpen] = useState(defaultOpen);
  const drawerId = useId();
  const displayLabel = label ?? `Evidence (${items.length})`;

  if (items.length === 0) {
    return (
      <span className="ux-muted-inline" aria-label={displayLabel}>
        {emptyText}
      </span>
    );
  }

  return (
    <div className={`ux-evidence-drawer ${isOpen ? "is-open" : ""}`}>
      <button
        type="button"
        className="ux-evidence-trigger"
        aria-expanded={isOpen}
        aria-controls={drawerId}
        onClick={() => setIsOpen((prev) => !prev)}
      >
        <FileText size={12} aria-hidden="true" />
        <span>{displayLabel}</span>
        {isOpen ? (
          <ChevronDown size={12} aria-hidden="true" />
        ) : (
          <ChevronRight size={12} aria-hidden="true" />
        )}
      </button>

      {isOpen && (
        <div id={drawerId} className="ux-evidence-panel" role="region" aria-label={displayLabel}>
          {items.map((item, idx) => (
            <div key={item.id ?? `${item.title}-${idx}`} className="ux-evidence-entry">
              <div className="ux-evidence-entry-head">
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  {item.onNavigate ? (
                    <button
                      type="button"
                      className="ux-link-btn"
                      onClick={item.onNavigate}
                    >
                      {item.title}
                    </button>
                  ) : (
                    <span className="ux-evidence-title">{item.title}</span>
                  )}
                  {item.badge && <span className="badge">{item.badge}</span>}
                </div>
                {item.location && (
                  <span className="mono ux-evidence-location">{item.location}</span>
                )}
              </div>

              {item.subtitle && (
                <div className="ux-evidence-sub">{item.subtitle}</div>
              )}

              {item.meta && item.meta.length > 0 && (
                <div className="chip-row" style={{ marginTop: 4 }}>
                  {item.meta.map((m, metaIdx) => (
                    <span key={metaIdx} className="tag-chip">
                      {m}
                    </span>
                  ))}
                </div>
              )}

              {item.excerpt && <pre className="evidence-excerpt">{item.excerpt}</pre>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
