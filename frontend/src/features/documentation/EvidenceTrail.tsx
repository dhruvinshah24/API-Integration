import { EvidenceDrawer } from "../../components/ui/EvidenceDrawer";
import type { DocEvidenceRef } from "../../types/api";
import { formatDocTypeLabel, formatEvidenceLocation } from "./docHelpers";

interface EvidenceTrailProps {
  evidence: DocEvidenceRef[];
  onInspectEvidence?: (ev: DocEvidenceRef) => void;
  compact?: boolean;
  defaultOpen?: boolean;
  label?: string;
}

export function EvidenceTrail({
  evidence,
  onInspectEvidence,
  compact = false,
  defaultOpen = false,
  label,
}: EvidenceTrailProps) {
  const validEvidence = evidence.filter((ev) => Boolean(ev?.filename || ev?.source_id));
  if (validEvidence.length === 0) {
    return null;
  }

  const items = validEvidence.map((ev, index) => {
    const location = formatEvidenceLocation({
      ...ev,
      format: ev.format ?? "unknown",
    });
    const displayFilename = ev.filename || "Source document";
    const meta: string[] = [];
    if (!compact && ev.extraction_method) {
      meta.push(ev.extraction_method.replaceAll("_", " "));
    }
    if (ev.confidence) {
      meta.push(ev.confidence);
    }
    if (ev.origin_kind === "url_fetch" && ev.origin_url) {
      meta.push(ev.origin_url);
    }

    return {
      id: `${ev.source_id ?? "src"}-${location}-${index}`,
      title: displayFilename,
      badge: formatDocTypeLabel(ev.format ?? "unknown"),
      location,
      excerpt: ev.excerpt ?? null,
      meta,
      onNavigate: onInspectEvidence ? () => onInspectEvidence(ev) : undefined,
    };
  });

  return (
    <EvidenceDrawer
      items={items}
      label={label ?? `Evidence (${items.length})`}
      defaultOpen={defaultOpen}
    />
  );
}
