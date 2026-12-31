import type {
  DocumentationSection,
  DocumentationSource,
  ServiceSpecSourceSummary,
} from "../../types/api";
import {
  formatByteSize,
  formatDocTypeLabel,
  formatOriginLabel,
  formatSourceStatus,
} from "./docHelpers";

interface SourceExtractionListProps {
  sources: DocumentationSource[];
  sections: DocumentationSection[];
  sourceSummary?: ServiceSpecSourceSummary[];
  searchQuery: string;
  onSearchQueryChange: (value: string) => void;
  expandedSourceIds: Set<string>;
  highlightedSourceId: string | null;
  onToggleSource: (sourceId: string) => void;
  onExpandAll: () => void;
  onCollapseAll: () => void;
}

function formatSectionLocation(sec: DocumentationSection): string | null {
  const ptr = sec.source_pointer_json;
  if (sec.page_number !== null && sec.page_number !== undefined) {
    return `Page ${sec.page_number}`;
  }
  const lineStart = typeof ptr.line_start === "number" ? ptr.line_start : null;
  const lineEnd = typeof ptr.line_end === "number" ? ptr.line_end : null;
  if (lineStart !== null && lineEnd !== null) {
    return lineStart === lineEnd ? `Line ${lineStart}` : `Lines ${lineStart}-${lineEnd}`;
  }
  if (typeof ptr.anchor === "string" && ptr.anchor) {
    return `#${ptr.anchor.replace(/^#/, "")}`;
  }
  if (typeof ptr.schema_path === "string" && ptr.schema_path) {
    return ptr.schema_path;
  }
  return null;
}

function extractEndpointHints(sec: DocumentationSection): string[] {
  const rawHints = sec.source_pointer_json.endpoint_hints;
  if (!Array.isArray(rawHints)) {
    return [];
  }
  return rawHints.filter((h): h is string => typeof h === "string" && h.trim().length > 0);
}

export function SourceExtractionList({
  sources,
  sections,
  sourceSummary = [],
  searchQuery,
  onSearchQueryChange,
  expandedSourceIds,
  highlightedSourceId,
  onToggleSource,
  onExpandAll,
  onCollapseAll,
}: SourceExtractionListProps) {
  const q = searchQuery.trim().toLowerCase();
  const summaryBySourceId = new Map<string, ServiceSpecSourceSummary>(
    sourceSummary.map((item) => [item.source_id, item])
  );
  const sectionsBySource = new Map<string, DocumentationSection[]>();
  for (const sec of sections) {
    if (
      q &&
      !`${sec.heading} ${sec.content_text} ${sec.section_key}`.toLowerCase().includes(q)
    ) {
      continue;
    }
    const list = sectionsBySource.get(sec.source_id);
    if (list) {
      list.push(sec);
    } else {
      sectionsBySource.set(sec.source_id, [sec]);
    }
  }

  return (
    <div className="panel" data-testid="source-extraction-panel">
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div>
          <h3 className="panel-title">Individual Document Extractions</h3>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
            Verify what was extracted from each document before normalization and merging.
          </div>
        </div>
        {sources.length > 0 && (
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <input
              type="search"
              className="input"
              style={{ width: 220, height: 30, fontSize: 12.5 }}
              placeholder="Filter extracted content..."
              aria-label="Filter extracted content"
              value={searchQuery}
              onChange={(e) => onSearchQueryChange(e.target.value)}
            />
            <button type="button" className="btn btn-sm" onClick={onExpandAll}>
              Expand all
            </button>
            <button type="button" className="btn btn-sm" onClick={onCollapseAll}>
              Collapse all
            </button>
          </div>
        )}
      </div>

      <div className="panel-body">
        {sources.length === 0 ? (
          <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
            No documents uploaded yet. Upload one or more files above to inspect individual extractions.
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {sources.map((src) => {
              const sourceSections = sectionsBySource.get(src.id) ?? [];
              const summaryEntry = summaryBySourceId.get(src.id);
              const statusDisplay = formatSourceStatus(src.parse_status);
              const isExpanded = expandedSourceIds.has(src.id);
              const isHighlighted = highlightedSourceId === src.id;
              const parseError =
                src.parse_error_json && typeof src.parse_error_json.message === "string"
                  ? src.parse_error_json.message
                  : null;
              const contributionChips: string[] = [];
              if (summaryEntry) {
                if ((summaryEntry.endpoints_count ?? 0) > 0) {
                  contributionChips.push(
                    `${summaryEntry.endpoints_count} endpoint${summaryEntry.endpoints_count === 1 ? "" : "s"}`
                  );
                }
                if ((summaryEntry.auth_schemes_count ?? 0) > 0) {
                  contributionChips.push(
                    `${summaryEntry.auth_schemes_count} auth`
                  );
                }
                if ((summaryEntry.required_headers_count ?? 0) > 0) {
                  contributionChips.push(
                    `${summaryEntry.required_headers_count} header${summaryEntry.required_headers_count === 1 ? "" : "s"}`
                  );
                }
                if ((summaryEntry.error_formats_count ?? 0) > 0) {
                  contributionChips.push(
                    `${summaryEntry.error_formats_count} error spec${summaryEntry.error_formats_count === 1 ? "" : "s"}`
                  );
                }
                if ((summaryEntry.rate_limits_count ?? 0) > 0) {
                  contributionChips.push(
                    `${summaryEntry.rate_limits_count} rate limit${summaryEntry.rate_limits_count === 1 ? "" : "s"}`
                  );
                }
              }

              return (
                <div
                  key={src.id}
                  id={`doc-source-${src.id}`}
                  data-testid={`source-card-${src.original_filename}`}
                  className={isHighlighted ? "doc-endpoint-card doc-highlight-ring" : "doc-endpoint-card"}
                >
                  <button
                    type="button"
                    className="doc-collapsible-header"
                    aria-expanded={isExpanded}
                    onClick={() => onToggleSource(src.id)}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", minWidth: 0 }}>
                      <span style={{ fontWeight: 600, fontSize: 13.5, wordBreak: "break-word" }}>
                        {src.original_filename}
                      </span>
                      <span className="badge">{formatDocTypeLabel(src.source_type)}</span>
                      <span className={statusDisplay.badgeClass}>{statusDisplay.label}</span>
                      <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                        {formatOriginLabel(src.origin_kind)} · {formatByteSize(src.byte_size)}
                      </span>
                      {contributionChips.map((chip) => (
                        <span key={chip} className="tag-chip">
                          {chip}
                        </span>
                      ))}
                      {(summaryEntry?.warnings_count ?? src.warnings_json.length) > 0 && (
                        <span className="badge badge-warn">
                          {summaryEntry?.warnings_count ?? src.warnings_json.length} warning
                          {(summaryEntry?.warnings_count ?? src.warnings_json.length) === 1 ? "" : "s"}
                        </span>
                      )}
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexShrink: 0 }}>
                      <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                        {src.parse_status === "failed"
                          ? "Processing error"
                          : `${sourceSections.length} extracted section${sourceSections.length === 1 ? "" : "s"}`}
                      </span>
                      <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                        {isExpanded ? "Hide details" : "Inspect source"}
                      </span>
                    </div>
                  </button>

                  {isExpanded && (
                    <div className="doc-endpoint-body">
                      {parseError && (
                        <div className="alert alert-error" style={{ marginBottom: 0 }}>
                          <span>
                            <strong>Processing failed:</strong> {parseError}
                          </span>
                        </div>
                      )}

                      {src.warnings_json.length > 0 && (
                        <div className="alert alert-warn" style={{ marginBottom: 0 }}>
                          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                            {src.warnings_json.map((warning, idx) => (
                              <span key={idx}>{warning}</span>
                            ))}
                          </div>
                        </div>
                      )}

                      {src.source_type === "pdf" && src.parse_status !== "failed" && (
                        <div className="alert alert-info" style={{ marginBottom: 0 }}>
                          <span>
                            PDF text and page numbers are extracted for evidence traceability. PDF prose alone does not generate verified OpenAPI endpoint schemas without structured API definitions.
                          </span>
                        </div>
                      )}

                      {sourceSections.length === 0 ? (
                        <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
                          {src.parse_status === "uploaded" || src.parse_status === "parsing"
                            ? "Run Documentation Analysis to extract structured details from this document."
                            : searchQuery.trim()
                            ? "No sections in this document match the active search filter."
                            : "No sections extracted from this document."}
                        </div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                          {sourceSections.map((sec) => {
                            const loc = formatSectionLocation(sec);
                            const hints = extractEndpointHints(sec);
                            return (
                              <div
                                key={sec.id}
                                style={{
                                  background: "var(--bg-surface)",
                                  border: "1px solid var(--border-subtle)",
                                  borderRadius: "var(--radius-sm)",
                                  padding: "10px 12px",
                                }}
                              >
                                <div
                                  style={{
                                    display: "flex",
                                    alignItems: "center",
                                    justifyContent: "space-between",
                                    gap: 8,
                                    flexWrap: "wrap",
                                    marginBottom: 6,
                                  }}
                                >
                                  <strong style={{ fontSize: 13 }}>{sec.heading}</strong>
                                  {loc && <span className="badge">{loc}</span>}
                                </div>
                                {hints.length > 0 && (
                                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 6 }}>
                                    {hints.map((hint) => (
                                      <span key={hint} className="badge badge-info mono">
                                        {hint}
                                      </span>
                                    ))}
                                  </div>
                                )}
                                <p
                                  style={{
                                    margin: 0,
                                    fontSize: 12.5,
                                    color: "var(--text-secondary)",
                                    whiteSpace: "pre-wrap",
                                    lineHeight: 1.5,
                                  }}
                                >
                                  {sec.content_text.length > 500
                                    ? `${sec.content_text.slice(0, 500)}...`
                                    : sec.content_text}
                                </p>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
