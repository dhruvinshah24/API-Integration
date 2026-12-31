import type { CodeEvidenceRef, GapItem } from "../../types/api";

function sourceAnchor(source: CodeEvidenceRef) {
  return `${source.file_path}:${source.line_start}${source.symbol_name ? ` · ${source.symbol_name}` : ""}`;
}

export function OutboundEvidence({ calls }: { calls: NonNullable<GapItem["outbound_operations"]> }) {
  if (calls.length === 0) return null;

  return (
    <details className="planning-disclosure outbound-evidence">
      <summary>Outbound call evidence ({calls.length})</summary>
      <p className="muted">These observations come from static analysis. Runtime behavior is unverified.</p>
      {calls.map((call) => (
        <div className="outbound-call" key={call.call_site_id}>
          <div className="outbound-call-heading">
            <strong className="mono">{call.http_method ?? "HTTP method unresolved"} {call.target ?? "Target unresolved"}</strong>
            <span className={`badge ${call.mapping === "verified" ? "badge-info" : "badge-warn"}`}>
              {call.mapping === "verified" ? "Static match" : "Unresolved match"}
            </span>
          </div>
          <dl className="outbound-call-facts">
            <dt>Transport</dt><dd>{call.transport}{call.receiver ? ` · ${call.receiver}` : ""}</dd>
            <dt>Call site</dt><dd><code>{sourceAnchor(call.call_source)}</code></dd>
            <dt>Invocation</dt><dd>{
              call.invocation_sources.length > 0
                ? call.invocation_sources.map(sourceAnchor).join(" → ") : "No invocation chain recorded"
            }</dd>
            <dt>Headers</dt><dd>{call.headers.join(", ") || "None observed"}</dd>
            <dt>Payload paths</dt><dd>{call.payload_paths.join(", ") || "None observed"}</dd>
            <dt>Guards</dt><dd>{
              call.validation_guards.map(({ path, rule, anchors }) =>
                `${path} · ${rule} (${anchors.map(({ line_start }) => `L${line_start}`).join(", ")})`
              ).join("; ") || "None observed"
            }</dd>
          </dl>
        </div>
      ))}
    </details>
  );
}
