import { useId, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, Code2 } from "lucide-react";
import { SafeJsonBlock } from "../common/SafeJsonBlock";

interface TechnicalDetailsProps {
  label?: string;
  summary?: string;
  defaultOpen?: boolean;
  open?: boolean;
  onToggle?: (nextOpen: boolean) => void;
  jsonData?: unknown;
  jsonTitle?: string;
  children?: ReactNode;
  className?: string;
}

export function TechnicalDetails({
  label = "Technical Details",
  summary,
  defaultOpen = false,
  open: controlledOpen,
  onToggle,
  jsonData,
  jsonTitle = "Technical Raw JSON",
  children,
  className = "",
}: TechnicalDetailsProps) {
  const [internalOpen, setInternalOpen] = useState(defaultOpen);
  const contentId = useId();
  const isOpen = controlledOpen !== undefined ? controlledOpen : internalOpen;

  const handleToggle = () => {
    const next = !isOpen;
    if (controlledOpen === undefined) {
      setInternalOpen(next);
    }
    onToggle?.(next);
  };

  return (
    <div className={`ux-tech-details ${isOpen ? "is-open" : ""} ${className}`.trim()}>
      <button
        type="button"
        className="ux-tech-toggle"
        aria-expanded={isOpen}
        aria-controls={contentId}
        onClick={handleToggle}
      >
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {isOpen ? (
            <ChevronDown size={14} aria-hidden="true" />
          ) : (
            <ChevronRight size={14} aria-hidden="true" />
          )}
          <Code2 size={13} aria-hidden="true" />
          <span>{label}</span>
        </span>
        {summary && <span className="ux-tech-summary">{summary}</span>}
      </button>

      {isOpen && (
        <div id={contentId} className="ux-tech-body">
          {children}
          {jsonData !== undefined && (
            <SafeJsonBlock
              title={jsonTitle}
              data={
                jsonData !== null && typeof jsonData === "object"
                  ? (jsonData as Record<string, unknown>)
                  : jsonData === null
                    ? null
                    : { value: jsonData }
              }
              emptyText="No technical payload available."
            />
          )}
        </div>
      )}
    </div>
  );
}
