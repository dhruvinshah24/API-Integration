import { useMemo, useState } from "react";
import { ConflictIndicator } from "../../components/ui/ConflictIndicator";
import { SourceAttribution } from "../../components/ui/SourceAttribution";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { TechnicalDetails } from "../../components/ui/TechnicalDetails";
import type {
  ConflictRecord,
  DocEvidenceRef,
  EndpointSpec,
  ServiceSpecificationResponse,
} from "../../types/api";
import { EvidenceTrail } from "./EvidenceTrail";
import {
  extractSchemaFields,
  formatDocTypeLabel,
  formatSchemaType,
  formatSourceStatus,
  methodBadgeClass,
  uniqueSourceFilenames,
} from "./docHelpers";

interface ServiceSpecViewerProps {
  specRecord: ServiceSpecificationResponse;
  onInspectEvidence: (ev: DocEvidenceRef) => void;
}

function formatUnknownFieldLabel(field: string): string {
  const labels: Record<string, string> = {
    api_version: "API version (not explicitly stated in primary documentation)",
    base_urls: "Base URLs (not explicitly documented across uploaded sources)",
    auth_schemes: "Authentication schemes (not explicitly documented)",
    endpoints: "API endpoints (no structured endpoints documented)",
    rate_limits: "Rate limits (no explicit rate-limit rules documented)",
    pagination: "Pagination conventions (no pagination rules documented)",
    error_formats: "Error response format (no standard error envelope documented)",
  };
  return labels[field] ?? field.replaceAll("_", " ");
}

function conflictMatchesEndpoint(conflict: ConflictRecord, ep: EndpointSpec): boolean {
  const key = `${conflict.fact_key ?? ""} ${conflict.field_path ?? ""}`.toUpperCase();
  return key.includes(ep.path.toUpperCase()) && key.includes(ep.method.toUpperCase());
}

function SchemaFieldsTable({ schema }: { schema: Record<string, unknown> }) {
  const fields = extractSchemaFields(schema);
  if (fields.length === 0) {
    return (
      <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
        Type: <span className="mono">{formatSchemaType(schema)}</span>
      </div>
    );
  }
  return (
    <div className="table-wrap" style={{ marginTop: 6 }}>
      <table className="table">
        <thead>
          <tr>
            <th>Field</th>
            <th>Type</th>
            <th>Required</th>
            <th>Description</th>
          </tr>
        </thead>
        <tbody>
          {fields.map((field) => (
            <tr key={field.name}>
              <td className="mono">{field.name}</td>
              <td className="mono">{field.type}</td>
              <td>{field.required ? "Required" : "Optional"}</td>
              <td style={{ color: "var(--text-secondary)", fontSize: 12.5 }}>
                {field.description ?? "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ServiceSpecViewer({ specRecord, onInspectEvidence }: ServiceSpecViewerProps) {
  const spec = specRecord.spec_json;
  const endpoints = useMemo(() => spec.endpoints ?? [], [spec.endpoints]);
  const authSchemes = useMemo(() => spec.auth_schemes ?? [], [spec.auth_schemes]);
  const baseUrls = useMemo(() => spec.base_urls ?? [], [spec.base_urls]);
  const requiredHeaders = useMemo(() => spec.required_headers ?? [], [spec.required_headers]);
  const rateLimits = useMemo(() => spec.rate_limits ?? [], [spec.rate_limits]);
  const pagination = useMemo(() => spec.pagination ?? [], [spec.pagination]);
  const constraints = useMemo(() => spec.constraints ?? [], [spec.constraints]);
  const errorFormats = useMemo(() => spec.error_formats ?? [], [spec.error_formats]);
  const conflicts = spec.conflicts ?? [];
  const unknownFields = spec.unknown_fields ?? [];
  const sourceSummary = spec.source_summary ?? [];
  const documentationReferences = spec.documentation_references ?? [];
  const extractionWarnings = spec.extraction_warnings ?? [];

  const [endpointFilter, setEndpointFilter] = useState("");
  const [expandedEndpoints, setExpandedEndpoints] = useState<Set<string>>(() => {
    const first = endpoints[0];
    return first ? new Set([`${first.method} ${first.path}`]) : new Set();
  });

  const filteredEndpoints = useMemo(() => {
    const q = endpointFilter.trim().toLowerCase();
    if (!q) {
      return endpoints;
    }
    return endpoints.filter((ep) => {
      const hay = `${ep.method} ${ep.path} ${ep.summary ?? ""} ${ep.operation_id ?? ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [endpointFilter, endpoints]);

  const toggleEndpoint = (key: string) => {
    setExpandedEndpoints((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  };

  const inferredCount = useMemo(() => {
    const items: Array<{ confidence?: string }> = [
      ...baseUrls,
      ...authSchemes,
      ...endpoints,
      ...requiredHeaders,
      ...rateLimits,
      ...pagination,
      ...errorFormats,
      ...constraints,
    ];
    return items.filter((item) => item.confidence === "inferred").length;
  }, [
    baseUrls,
    authSchemes,
    endpoints,
    requiredHeaders,
    rateLimits,
    pagination,
    errorFormats,
    constraints,
  ]);

  const hasOperationalRules =
    rateLimits.length > 0 || pagination.length > 0 || constraints.length > 0;
  const hasGapOrConflictInfo =
    conflicts.length > 0 ||
    unknownFields.length > 0 ||
    documentationReferences.length > 0;

  return (
    <div className="panel" data-testid="unified-service-spec-panel">
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h3 className="panel-title">Unified Service Specification</h3>
            <span className="badge badge-success">Spec v{specRecord.version}</span>
            {spec.api_version && <span className="badge">API {spec.api_version}</span>}
          </div>
          {(spec.title || spec.description) && (
            <div style={{ fontSize: 13, color: "var(--text-secondary)", marginTop: 4 }}>
              {spec.title && <strong>{spec.title}</strong>}
              {spec.description ? `${spec.title ? " — " : ""}${spec.description}` : ""}
            </div>
          )}
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <span className="badge badge-info">
            {endpoints.length} Endpoint{endpoints.length === 1 ? "" : "s"}
          </span>
          <span className="badge">
            {authSchemes.length} Auth Scheme{authSchemes.length === 1 ? "" : "s"}
          </span>
          {inferredCount > 0 && (
            <span className="badge badge-info">
              {inferredCount} Inferred
            </span>
          )}
          {unknownFields.length > 0 && (
            <span className="badge badge-warn">
              {unknownFields.length} Unknown
            </span>
          )}
          {conflicts.length > 0 && (
            <span className="badge badge-warn">
              {conflicts.length} Conflict{conflicts.length === 1 ? "" : "s"}
            </span>
          )}
        </div>
      </div>

      <div className="panel-body doc-section-stack">
        {extractionWarnings.length > 0 && (
          <div className="alert alert-warn" style={{ marginBottom: 0 }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <strong>Processing notices</strong>
              {extractionWarnings.map((warn, idx) => (
                <span key={idx}>{warn}</span>
              ))}
            </div>
          </div>
        )}

        {/* Overview & Base URLs */}
        <section className="doc-spec-section" aria-label="API Overview">
          <h4 className="doc-spec-section-title">API Overview &amp; Base URLs</h4>

          {sourceSummary.length > 0 && (
            <div style={{ marginBottom: 12 }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 8,
                  flexWrap: "wrap",
                  marginBottom: 6,
                }}
              >
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  Sources evaluated in this specification:
                </span>
                {spec.precedence_rule && (
                  <span className="tag-chip" title="Configured backend merge authority order">
                    Precedence: {spec.precedence_rule}
                  </span>
                )}
              </div>
              <div className="doc-source-pills">
                {sourceSummary.map((src) => {
                  const st = formatSourceStatus(src.parse_status);
                  return (
                    <span
                      key={src.source_id}
                      className="badge"
                      title={`${src.filename} (${formatDocTypeLabel(src.format)})`}
                    >
                      <span>{src.filename}</span>
                      <span style={{ color: "var(--text-muted)" }}>
                        ({formatDocTypeLabel(src.format)})
                      </span>
                      <span className={st.badgeClass} style={{ padding: "0 6px", fontSize: 11 }}>
                        {st.label}
                      </span>
                    </span>
                  );
                })}
              </div>
            </div>
          )}

          {baseUrls.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              No server base URL was explicitly defined in the uploaded documentation.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {baseUrls.map((bu) => (
                <div
                  key={bu.url}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="mono" style={{ fontWeight: 600 }}>
                      {bu.url}
                    </span>
                    <StatusBadge status={bu.confidence ?? "documented"} />
                    {bu.description && (
                      <span style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                        {bu.description}
                      </span>
                    )}
                  </div>
                  <EvidenceTrail
                    evidence={bu.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Authentication & Required Headers */}
        {(authSchemes.length > 0 || requiredHeaders.length > 0) && (
          <section className="doc-spec-section" aria-label="Authentication">
            <h4 className="doc-spec-section-title">Authentication &amp; Required Headers</h4>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {authSchemes.map((auth) => (
                <div
                  key={`${auth.name}-${auth.scheme_type ?? "scheme"}`}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong>{auth.name}</strong>
                    {auth.scheme_type && <span className="badge badge-info">{auth.scheme_type}</span>}
                    {auth.location && <span className="badge">in {auth.location}</span>}
                    {auth.header_or_param_name && (
                      <span className="badge mono">{auth.header_or_param_name}</span>
                    )}
                    {auth.bearer_format && <span className="badge">{auth.bearer_format}</span>}
                    <StatusBadge status={auth.confidence ?? "documented"} />
                  </div>
                  {auth.description && (
                    <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                      {auth.description}
                    </div>
                  )}
                  <EvidenceTrail
                    evidence={auth.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}

              {requiredHeaders.length > 0 && (
                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Required Header</th>
                        <th>Type</th>
                        <th>Confidence</th>
                        <th>Description</th>
                      </tr>
                    </thead>
                    <tbody>
                      {requiredHeaders.map((hdr) => (
                        <tr key={`${hdr.location}-${hdr.name}`}>
                          <td className="mono">{hdr.name}</td>
                          <td className="mono">{formatSchemaType(hdr.schema_def)}</td>
                          <td>
                            <StatusBadge status={hdr.confidence ?? "documented"} />
                          </td>
                          <td style={{ color: "var(--text-secondary)", fontSize: 12.5 }}>
                            {hdr.description ?? "—"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>
        )}

        {/* Endpoints */}
        <section className="doc-spec-section" aria-label="Endpoints">
          <div className="doc-spec-section-title" style={{ flexWrap: "wrap" }}>
            <span>Endpoints ({endpoints.length})</span>
            {endpoints.length > 3 && (
              <input
                type="search"
                className="input"
                style={{ width: 240, height: 30, fontSize: 12.5, fontWeight: 400 }}
                placeholder="Filter endpoints by path or method..."
                aria-label="Filter endpoints"
                value={endpointFilter}
                onChange={(e) => setEndpointFilter(e.target.value)}
              />
            )}
          </div>

          {filteredEndpoints.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              No endpoints match the current filter.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {filteredEndpoints.map((ep) => {
                const key = `${ep.method} ${ep.path}`;
                const isOpen = expandedEndpoints.has(key);
                const epEvidence = ep.evidence ?? [];
                const sourceNames = uniqueSourceFilenames(epEvidence);
                const relatedConflicts = conflicts.filter((c) => conflictMatchesEndpoint(c, ep));
                const parameters = ep.parameters ?? [];
                const responses = ep.responses ?? [];
                const authSchemeNames = ep.auth_scheme_names ?? [];

                return (
                  <div
                    key={key}
                    className="doc-endpoint-card"
                    data-testid={`endpoint-card-${ep.method}-${ep.path}`}
                  >
                    <button
                      type="button"
                      className="doc-endpoint-trigger"
                      aria-expanded={isOpen}
                      onClick={() => toggleEndpoint(key)}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", minWidth: 0 }}>
                        <span className={methodBadgeClass(ep.method)}>{ep.method}</span>
                        <span className="mono" style={{ fontWeight: 600, fontSize: 13 }}>
                          {ep.path}
                        </span>
                        {ep.summary && (
                          <span style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                            {ep.summary}
                          </span>
                        )}
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", flexShrink: 0 }}>
                        {sourceNames.map((name) => (
                          <span key={name} className="badge" style={{ fontSize: 11 }}>
                            {name}
                          </span>
                        ))}
                        {relatedConflicts.length > 0 && (
                          <span className="badge badge-warn">Conflict</span>
                        )}
                        <StatusBadge status={ep.confidence ?? "documented"} />
                      </div>
                    </button>

                    {isOpen && (
                      <div className="doc-endpoint-body">
                        {(ep.description || ep.operation_id || authSchemeNames.length > 0) && (
                          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                            {ep.description && (
                              <div style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                                {ep.description}
                              </div>
                            )}
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 12 }}>
                              {ep.operation_id && (
                                <span className="badge">
                                  Operation: <span className="mono">{ep.operation_id}</span>
                                </span>
                              )}
                              {authSchemeNames.map((scheme) => (
                                <span key={scheme} className="badge badge-info">
                                  Auth: {scheme}
                                </span>
                              ))}
                            </div>
                          </div>
                        )}

                        {parameters.length > 0 && (
                          <div>
                            <strong style={{ fontSize: 12.5 }}>Parameters</strong>
                            <div className="table-wrap" style={{ marginTop: 6 }}>
                              <table className="table">
                                <thead>
                                  <tr>
                                    <th>Name</th>
                                    <th>Location</th>
                                    <th>Type</th>
                                    <th>Required</th>
                                    <th>Description</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {parameters.map((param) => (
                                    <tr key={`${param.location}-${param.name}`}>
                                      <td className="mono">{param.name}</td>
                                      <td>
                                        <span className="badge">{param.location}</span>
                                      </td>
                                      <td className="mono">
                                        {formatSchemaType(param.schema_def)}
                                      </td>
                                      <td>{param.required ? "Required" : "Optional"}</td>
                                      <td style={{ color: "var(--text-secondary)", fontSize: 12.5 }}>
                                        {param.description ?? "—"}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </div>
                        )}

                        {ep.request_body && (
                          <div>
                            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                              <strong style={{ fontSize: 12.5 }}>Request Body</strong>
                              {ep.request_body.required && (
                                <span className="badge badge-warn">Required</span>
                              )}
                              {(ep.request_body.content_types ?? []).map((ct) => (
                                <span key={ct} className="badge mono">
                                  {ct}
                                </span>
                              ))}
                            </div>
                            {ep.request_body.description && (
                              <div style={{ fontSize: 12.5, color: "var(--text-secondary)", marginTop: 4 }}>
                                {ep.request_body.description}
                              </div>
                            )}
                            {Object.entries(ep.request_body.schemas_by_content_type ?? {}).map(
                              ([ct, schema]) => (
                                <div key={ct} style={{ marginTop: 6 }}>
                                  {Object.keys(ep.request_body?.schemas_by_content_type ?? {}).length > 1 && (
                                    <div className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                                      {ct}
                                    </div>
                                  )}
                                  <SchemaFieldsTable schema={schema} />
                                </div>
                              )
                            )}
                          </div>
                        )}

                        {responses.length > 0 && (
                          <div>
                            <strong style={{ fontSize: 12.5 }}>Responses</strong>
                            <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 6 }}>
                              {responses.map((resp) => (
                                <div
                                  key={resp.status_code}
                                  style={{
                                    background: "var(--bg-surface)",
                                    border: "1px solid var(--border-subtle)",
                                    borderRadius: "var(--radius-sm)",
                                    padding: "8px 10px",
                                  }}
                                >
                                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                                    <span
                                      className={
                                        resp.is_error
                                          ? "badge badge-danger"
                                          : "badge badge-success"
                                      }
                                    >
                                      HTTP {resp.status_code}
                                    </span>
                                    {resp.description && (
                                      <span style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                                        {resp.description}
                                      </span>
                                    )}
                                    {(resp.content_types ?? []).map((ct) => (
                                      <span key={ct} className="badge mono">
                                        {ct}
                                      </span>
                                    ))}
                                  </div>
                                  {Object.entries(resp.schemas_by_content_type ?? {}).map(([ct, schema]) => (
                                    <SchemaFieldsTable key={ct} schema={schema} />
                                  ))}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {epEvidence.some((ev) => Boolean(ev?.filename || ev?.source_id)) && (
                          <div>
                            <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 4 }}>
                              Source attribution (click to inspect document extraction):
                            </div>
                            <EvidenceTrail
                              evidence={epEvidence}
                              onInspectEvidence={onInspectEvidence}
                            />
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Rate Limits, Pagination & Operational Constraints */}
        {hasOperationalRules && (
          <section className="doc-spec-section" aria-label="Operational Rules">
            <h4 className="doc-spec-section-title">
              Rate Limits, Pagination &amp; Operational Rules
            </h4>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {rateLimits.map((rl, idx) => (
                <div
                  key={`rl-${idx}`}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="badge badge-info">Rate limit ({rl.scope})</span>
                    {rl.requests !== null && rl.requests !== undefined && (
                      <span className="badge">
                        {rl.requests} req{rl.window ? ` / ${rl.window}` : ""}
                      </span>
                    )}
                    {rl.limit_header && <span className="badge mono">{rl.limit_header}</span>}
                    <StatusBadge status={rl.confidence ?? "documented"} />
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                    {rl.description}
                  </div>
                  <EvidenceTrail
                    evidence={rl.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}

              {pagination.map((pg, idx) => (
                <div
                  key={`pg-${idx}`}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="badge badge-info">Pagination ({pg.style})</span>
                    {pg.page_param && <span className="badge mono">page: {pg.page_param}</span>}
                    {pg.limit_param && <span className="badge mono">limit: {pg.limit_param}</span>}
                    {pg.cursor_param && <span className="badge mono">cursor: {pg.cursor_param}</span>}
                    {pg.next_field && <span className="badge mono">next: {pg.next_field}</span>}
                    <StatusBadge status={pg.confidence ?? "documented"} />
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                    {pg.description}
                  </div>
                  <EvidenceTrail
                    evidence={pg.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}

              {constraints.map((con, idx) => (
                <div
                  key={`con-${idx}`}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="badge">{con.category}</span>
                    <StatusBadge status={con.confidence ?? "documented"} />
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>{con.summary}</div>
                  <EvidenceTrail
                    evidence={con.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Errors */}
        {errorFormats.length > 0 && (
          <section className="doc-spec-section" aria-label="Error Handling">
            <h4 className="doc-spec-section-title">Error Formats &amp; Status Codes</h4>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {errorFormats.map((ef, idx) => (
                <div
                  key={`err-${idx}`}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    padding: "10px 12px",
                    background: "var(--bg-subtle)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    {ef.format_type && <span className="badge badge-danger">{ef.format_type}</span>}
                    {(ef.status_codes ?? []).map((code) => (
                      <span key={code} className="badge mono">
                        {code}
                      </span>
                    ))}
                    {(ef.fields ?? []).length > 0 && (
                      <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                        Fields: <span className="mono">{ef.fields.join(", ")}</span>
                      </span>
                    )}
                  </div>
                  {ef.description && (
                    <div style={{ fontSize: 12.5, color: "var(--text-secondary)" }}>
                      {ef.description}
                    </div>
                  )}
                  <EvidenceTrail
                    evidence={ef.evidence ?? []}
                    onInspectEvidence={onInspectEvidence}
                    compact
                  />
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Conflicts, Uncertainties & Supporting References */}
        {hasGapOrConflictInfo && (
          <section className="doc-spec-section" aria-label="Conflicts and Uncertainties">
            <h4 className="doc-spec-section-title">
              Conflicts, Missing Information &amp; References
            </h4>

            {conflicts.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 12 }}>
                {conflicts.map((conflict, idx) => {
                  const primaryEvidence = conflict.evidence?.find(
                    (ev) => !conflict.primary_format || ev.format === conflict.primary_format
                  );
                  const winningFilename =
                    conflict.primary_source_filename ?? primaryEvidence?.filename ?? null;
                  const ruleText = conflict.precedence_rule ?? spec.precedence_rule ?? null;
                  const competingEntries = conflict.competing_entries ?? [];

                  return (
                    <div
                      key={`${conflict.field_path}-${idx}`}
                      data-testid="spec-conflict-card"
                      style={{
                        border: "1px solid var(--warn-border)",
                        borderRadius: "var(--radius-sm)",
                        padding: "12px 14px",
                        background: "var(--warn-bg)",
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong>{conflict.summary}</strong>
                          {conflict.field_path && (
                            <span className="badge mono">{conflict.field_path}</span>
                          )}
                        </div>
                        <ConflictIndicator
                          resolutionStatus={conflict.resolution_status}
                          competingCount={
                            competingEntries.length || conflict.competing_values?.length || 0
                          }
                          winningLabel={
                            conflict.primary_format ? formatDocTypeLabel(conflict.primary_format) : null
                          }
                          ruleLabel={ruleText}
                        />
                      </div>

                      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))", gap: 10, fontSize: 12.5 }}>
                        <div>
                          <div style={{ color: "var(--text-muted)", marginBottom: 3 }}>
                            Selected value
                          </div>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span className="mono" style={{ fontWeight: 600 }}>
                              {conflict.primary_value}
                            </span>
                            {(winningFilename || conflict.primary_format) && (
                              <SourceAttribution
                                filename={winningFilename}
                                format={
                                  conflict.primary_format
                                    ? formatDocTypeLabel(conflict.primary_format)
                                    : null
                                }
                              />
                            )}
                          </div>
                        </div>
                        <div>
                          <div style={{ color: "var(--text-muted)", marginBottom: 3 }}>
                            Competing value(s)
                          </div>
                          {competingEntries.length > 0 ? (
                            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                              {competingEntries.map((entry, entryIdx) => (
                                <div
                                  key={`${entry.value}-${entryIdx}`}
                                  style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}
                                >
                                  <span className="mono">{entry.value}</span>
                                  {(entry.filename || entry.format) && (
                                    <SourceAttribution
                                      filename={entry.filename}
                                      format={entry.format ? formatDocTypeLabel(entry.format) : null}
                                    />
                                  )}
                                </div>
                              ))}
                            </div>
                          ) : (
                            <span className="mono">{(conflict.competing_values ?? []).join(", ")}</span>
                          )}
                        </div>
                      </div>

                      {(ruleText || conflict.resolution_reason) && (
                        <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.45 }}>
                          {conflict.resolution_reason && <div>{conflict.resolution_reason}</div>}
                          {ruleText && (
                            <div style={{ color: "var(--text-muted)", marginTop: 2 }}>
                              Precedence rule: <strong>{ruleText}</strong>
                            </div>
                          )}
                        </div>
                      )}

                      <EvidenceTrail
                        evidence={conflict.evidence ?? []}
                        onInspectEvidence={onInspectEvidence}
                        compact
                      />
                    </div>
                  );
                })}
              </div>
            )}

            {unknownFields.length > 0 && (
              <div style={{ marginBottom: 12 }}>
                <strong style={{ fontSize: 12.5 }}>Missing / Unconfirmed Information</strong>
                <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 12.5, color: "var(--text-secondary)" }}>
                  {unknownFields.map((item, idx) => (
                    <li key={idx}>{formatUnknownFieldLabel(item)}</li>
                  ))}
                </ul>
              </div>
            )}

            {documentationReferences.length > 0 && (
              <TechnicalDetails
                label={`Supporting Documentation References (${documentationReferences.length})`}
                summary="Supplemental prose & PDF page references"
              >
                <EvidenceTrail
                  evidence={documentationReferences}
                  onInspectEvidence={onInspectEvidence}
                  defaultOpen
                />
              </TechnicalDetails>
            )}
          </section>
        )}

        {/* Technical Raw JSON & Metadata (collapsed by default) */}
        <TechnicalDetails
          label="Technical Details & ServiceSpec Raw JSON"
          summary={
            spec.doc_bundle_hash || specRecord.doc_bundle_hash
              ? `Bundle hash ${(spec.doc_bundle_hash ?? specRecord.doc_bundle_hash ?? "").slice(0, 12)}…`
              : "Inspect full specification payload"
          }
          jsonData={specRecord.spec_json}
          jsonTitle={`Service Specification v${specRecord.version} Raw JSON`}
        />
      </div>
    </div>
  );
}
