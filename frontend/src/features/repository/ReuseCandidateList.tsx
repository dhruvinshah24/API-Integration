import { ConfidenceIndicator, EmptyState, EvidenceDrawer, StatusBadge } from "../../components/ui";
import type { CapabilityMapData, CodeEvidenceRef } from "../../types/api";

interface ReuseCandidateListProps {
  capData: CapabilityMapData;
}

interface ReuseCandidateItem {
  id: string;
  category: string;
  name: string;
  summary: string;
  reuseGuidance: string;
  status: string;
  confidence: string;
  evidence: CodeEvidenceRef[];
}

function buildReuseCandidates(capData: CapabilityMapData): ReuseCandidateItem[] {
  const items: ReuseCandidateItem[] = [];

  for (const svc of capData.services) {
    items.push({
      id: `svc-${svc.class_fqn}`,
      category: "Service",
      name: svc.class_fqn,
      summary:
        svc.public_methods.length > 0
          ? `Public methods: ${svc.public_methods.slice(0, 5).join(", ")}${svc.public_methods.length > 5 ? "…" : ""}`
          : `Defined in ${svc.file_path}`,
      reuseGuidance:
        svc.implementation_status === "explicitly_implemented"
          ? "Confirmed service class available for direct reuse or extension."
          : "Partial or inferred service structure — inspect methods before extending.",
      status: svc.implementation_status,
      confidence: svc.confidence,
      evidence: svc.evidence,
    });
  }

  for (const client of capData.external_http_clients) {
    const target = client.target_url_or_expr ?? "dynamic target";
    items.push({
      id: `http-${client.client_library}-${client.caller_symbol ?? target}`,
      category: "Outbound HTTP Client",
      name: `${client.client_library}${client.http_method ? ` · ${client.http_method}` : ""}`,
      summary: `Target: ${target}${client.caller_symbol ? ` (caller: ${client.caller_symbol})` : ""}`,
      reuseGuidance: client.is_dynamic_target
        ? "Target URL is dynamically constructed — verify configuration and base URLs before reusing."
        : "Existing outbound HTTP client integration detected.",
      status: client.implementation_status,
      confidence: client.confidence,
      evidence: client.evidence,
    });
  }

  for (const auth of capData.auth_and_middleware) {
    items.push({
      id: `auth-${auth.kind}-${auth.name}`,
      category: "Auth / Guard",
      name: auth.header_or_mechanism ?? auth.name,
      summary: auth.enforcement_scope
        ? `Scope: ${auth.enforcement_scope}`
        : `Kind: ${auth.kind}`,
      reuseGuidance:
        auth.implementation_status === "explicitly_implemented"
          ? "Existing authentication/guard mechanism can be applied to new endpoints."
          : "Partial auth declaration — confirm middleware enforcement.",
      status: auth.implementation_status,
      confidence: auth.confidence,
      evidence: auth.evidence,
    });
  }

  for (const model of capData.persistence_models) {
    items.push({
      id: `db-${model.entity_name}`,
      category: `Persistence (${model.persistence_style})`,
      name: model.table_or_collection ? `${model.entity_name} (${model.table_or_collection})` : model.entity_name,
      summary:
        model.operations.length > 0
          ? `Operations: ${model.operations.join(", ")}`
          : "Model detected",
      reuseGuidance: model.is_dynamic_query
        ? "Dynamic query detected — verify table columns and schema constraints."
        : "Existing persistence model available for storing integration state.",
      status: model.implementation_status,
      confidence: model.confidence,
      evidence: model.evidence,
    });
  }

  return items;
}

export function ReuseCandidateList({ capData }: ReuseCandidateListProps) {
  const candidates = buildReuseCandidates(capData);

  if (candidates.length === 0) {
    return (
      <EmptyState
        title="No confirmed reusable services, HTTP clients, or models found"
        description="Routes may still be inspected in the Routes tab. Add service classes, persistence models, or HTTP clients in the repository to surface reuse candidates."
      />
    );
  }

  return (
    <div style={{ display: "grid", gap: 10 }} data-testid="reuse-candidate-list">
      {candidates.map((item) => (
        <div
          key={item.id}
          style={{
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--radius-sm)",
            background: "var(--bg-surface)",
            padding: "12px 14px",
            display: "grid",
            gap: 6,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="badge">{item.category}</span>
              <strong className="mono" style={{ fontSize: 13 }}>
                {item.name}
              </strong>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <StatusBadge status={item.status} />
              <ConfidenceIndicator level={item.confidence} />
            </div>
          </div>

          <div style={{ fontSize: 12.5, color: "var(--text-primary)" }}>{item.summary}</div>
          <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>{item.reuseGuidance}</div>

          {item.evidence.length > 0 && (
            <EvidenceDrawer
              items={item.evidence.map((ev, evIdx) => ({
                id: `${item.id}-ev-${evIdx}`,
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
  );
}
