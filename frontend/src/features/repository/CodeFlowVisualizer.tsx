import { useMemo, useState } from "react";
import { ArrowRight } from "lucide-react";
import { ConfidenceIndicator, EmptyState, EvidenceDrawer } from "../../components/ui";
import type { CapabilityMapData } from "../../types/api";

interface CodeFlowVisualizerProps {
  relationships: CapabilityMapData["relationships"];
}

function formatRelationLabel(relation: string): string {
  return relation.replaceAll("_", " ");
}

export function CodeFlowVisualizer({ relationships }: CodeFlowVisualizerProps) {
  const [relationFilter, setRelationFilter] = useState<string>("all");

  const relationTypes = useMemo(() => {
    const unique = new Set<string>();
    for (const rel of relationships) {
      if (rel.relation) unique.add(rel.relation);
    }
    return Array.from(unique).sort();
  }, [relationships]);

  const filtered = useMemo(() => {
    if (relationFilter === "all") return relationships;
    return relationships.filter((rel) => rel.relation === relationFilter);
  }, [relationships, relationFilter]);

  if (relationships.length === 0) {
    return (
      <EmptyState
        title="No static component flow edges recorded"
        description="This repository snapshot did not emit confirmed route-to-controller, DI injection, HTTP client, or persistence relationship edges."
      />
    );
  }

  return (
    <div style={{ display: "grid", gap: 12 }} data-testid="code-flow-visualizer">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
        <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
          Showing <strong>{filtered.length}</strong> of {relationships.length} statically confirmed component relationship{relationships.length === 1 ? "" : "s"}.
        </div>
        {relationTypes.length > 1 && (
          <div className="chip-row" role="group" aria-label="Filter relationships by type">
            <button
              type="button"
              className={`btn btn-sm ${relationFilter === "all" ? "btn-primary" : ""}`}
              onClick={() => setRelationFilter("all")}
            >
              All ({relationships.length})
            </button>
            {relationTypes.map((relType) => (
              <button
                key={relType}
                type="button"
                className={`btn btn-sm ${relationFilter === relType ? "btn-primary" : ""}`}
                onClick={() => setRelationFilter(relType)}
              >
                {formatRelationLabel(relType)}
              </button>
            ))}
          </div>
        )}
      </div>

      <div style={{ display: "grid", gap: 8 }}>
        {filtered.map((rel, idx) => (
          <div
            key={`${rel.source_symbol}-${rel.relation}-${rel.target_symbol}-${idx}`}
            className="ux-flow-row"
            style={{
              border: "1px solid var(--border-subtle)",
              borderRadius: "var(--radius-sm)",
              background: "var(--bg-surface)",
              padding: "10px 12px",
              display: "grid",
              gap: 6,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
                <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>
                  {rel.source_symbol}
                </span>
                <span className="badge badge-info" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                  <ArrowRight size={11} aria-hidden="true" />
                  <span>{formatRelationLabel(rel.relation)}</span>
                </span>
                <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>
                  {rel.target_symbol}
                </span>
              </div>
              <ConfidenceIndicator level={rel.confidence} />
            </div>

            {rel.evidence.length > 0 && (
              <EvidenceDrawer
                items={rel.evidence.map((ev, evIdx) => ({
                  id: `${ev.file_path}-${ev.line_start}-${evIdx}`,
                  title: ev.file_path,
                  badge: ev.extraction_method,
                  location: `L${ev.line_start}-L${ev.line_end}`,
                  subtitle: ev.symbol_name ?? undefined,
                  excerpt: ev.excerpt,
                  meta: [ev.confidence],
                }))}
              />
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
