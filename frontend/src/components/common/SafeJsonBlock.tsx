import { Check, ChevronDown, ChevronRight, Copy } from "lucide-react";
import { useEffect, useState } from "react";

const SENSITIVE_KEY_PATTERN = /(password|secret|token|authorization|cookie|api[-_]?key|credential)/i;
const LONG_STRING_LIMIT = 220;

export function sanitizeForDisplay(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sanitizeForDisplay);
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
      out[key] = SENSITIVE_KEY_PATTERN.test(key) ? "[REDACTED]" : sanitizeForDisplay(val);
    }
    return out;
  }
  return value;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function JsonStringValue({ value }: { value: string }) {
  const [expanded, setExpanded] = useState(false);
  const isLong = value.length > LONG_STRING_LIMIT;
  const displayValue = isLong && !expanded ? `${value.slice(0, LONG_STRING_LIMIT)}…` : value;

  return (
    <span className="json-str">
      &quot;{displayValue}&quot;
      {isLong && (
        <button
          type="button"
          className="json-inline-btn"
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? "Show less" : `Show full (${value.length} chars)`}
        </button>
      )}
    </span>
  );
}

function JsonTreeNode({
  label,
  value,
  depth,
  defaultExpandedDepth = 1,
}: {
  label?: string;
  value: unknown;
  depth: number;
  defaultExpandedDepth?: number;
}) {
  const isArr = Array.isArray(value);
  const isObj = isPlainObject(value);
  const isBranch = isArr || isObj;

  const [expanded, setExpanded] = useState(() => depth < defaultExpandedDepth);

  if (!isBranch) {
    return (
      <div className="json-leaf" style={{ paddingLeft: depth * 14 }}>
        {label !== undefined && <span className="json-key">{label}: </span>}
        {typeof value === "string" ? (
          <JsonStringValue value={value} />
        ) : typeof value === "number" ? (
          <span className="json-num">{String(value)}</span>
        ) : typeof value === "boolean" ? (
          <span className="json-bool">{String(value)}</span>
        ) : (
          <span className="json-null">null</span>
        )}
      </div>
    );
  }

  const entries = isArr
    ? value.map((item, idx) => [String(idx), item] as const)
    : Object.entries(value);
  const count = entries.length;
  const summary = isArr ? `[${count} ${count === 1 ? "item" : "items"}]` : `{${count} ${count === 1 ? "key" : "keys"}}`;

  return (
    <div className="json-branch">
      <div className="json-branch-row" style={{ paddingLeft: depth * 14 }}>
        <button
          type="button"
          className="json-toggle-btn"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? (
            <ChevronDown size={13} aria-hidden="true" />
          ) : (
            <ChevronRight size={13} aria-hidden="true" />
          )}
          {label !== undefined && <span className="json-key">{label}: </span>}
          <span className="json-summary">{summary}</span>
        </button>
      </div>
      {expanded && (
        <div className="json-children">
          {count === 0 ? (
            <div className="json-empty-branch" style={{ paddingLeft: (depth + 1) * 14 }}>
              {isArr ? "[]" : "{}"}
            </div>
          ) : (
            entries.map(([k, v]) => (
              <JsonTreeNode
                key={`${depth}-${k}`}
                label={k}
                value={v}
                depth={depth + 1}
                defaultExpandedDepth={defaultExpandedDepth}
              />
            ))
          )}
        </div>
      )}
    </div>
  );
}

export interface SafeJsonBlockProps {
  data: Record<string, unknown> | null | undefined;
  title?: string;
  variant?: "default" | "success" | "error";
  emptyText?: string;
  maxHeight?: number;
}

export function SafeJsonBlock({
  data,
  title,
  variant = "default",
  emptyText = "No JSON data recorded.",
  maxHeight = 260,
}: SafeJsonBlockProps) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);

  if (!data || (isPlainObject(data) && Object.keys(data).length === 0)) {
    return (
      <div className={`json-viewer json-viewer-${variant}`}>
        <div className="json-viewer-empty">{emptyText}</div>
      </div>
    );
  }

  const safe = sanitizeForDisplay(data) as Record<string, unknown>;
  const formattedJson = JSON.stringify(safe, null, 2);

  const handleCopy = async () => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(formattedJson);
        setCopied(true);
      }
    } catch {
      setCopied(false);
    }
  };

  const badgeLabel =
    title ?? (variant === "error" ? "Error" : variant === "success" ? "Result" : "JSON");

  return (
    <div className={`json-viewer json-viewer-${variant}`}>
      <div className="json-viewer-header">
        <span className="json-viewer-title">{badgeLabel}</span>
        <button
          type="button"
          className="json-copy-btn"
          aria-label={`Copy ${badgeLabel}`}
          onClick={() => void handleCopy()}
        >
          {copied ? (
            <>
              <Check size={12} aria-hidden="true" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy size={12} aria-hidden="true" />
              <span>Copy JSON</span>
            </>
          )}
        </button>
      </div>
      <div className="json-viewer-body mono" style={{ maxHeight }}>
        {Object.entries(safe).map(([key, val]) => (
          <JsonTreeNode key={key} label={key} value={val} depth={0} defaultExpandedDepth={1} />
        ))}
      </div>
    </div>
  );
}
