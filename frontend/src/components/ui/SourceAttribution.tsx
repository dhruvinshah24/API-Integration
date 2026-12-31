import { FileCode2 } from "lucide-react";

interface SourceAttributionProps {
  filename?: string | null;
  format?: string | null;
  location?: string | null;
  onClick?: () => void;
}

export function SourceAttribution({
  filename,
  format,
  location,
  onClick,
}: SourceAttributionProps) {
  const displayName = filename?.trim() || "Unknown source";
  const formatText = format ? format.toUpperCase() : null;

  const content = (
    <>
      <FileCode2 size={12} aria-hidden="true" />
      <span className="ux-source-name">{displayName}</span>
      {formatText && <span className="ux-source-format">{formatText}</span>}
      {location && <span className="mono ux-source-loc">{location}</span>}
    </>
  );

  if (onClick) {
    return (
      <button type="button" className="ux-source-chip is-clickable" onClick={onClick}>
        {content}
      </button>
    );
  }

  return <span className="ux-source-chip">{content}</span>;
}
