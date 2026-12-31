import { useQuery } from "@tanstack/react-query";
import { Activity, Check, Copy, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { listCaseAuditEvents } from "../../api/audit";
import { ApiError } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { SafeJsonBlock } from "../../components/common/SafeJsonBlock";
import { EmptyState } from "../../components/ui/EmptyState";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { TableSkeleton } from "../../components/ui/LoadingSkeleton";
import { StatusBadge } from "../../components/ui/StatusBadge";

type AuditCategory = "all" | "case" | "workflow" | "job" | "worker";

const CATEGORY_OPTIONS: ReadonlyArray<{ id: AuditCategory; label: string }> = [
  { id: "all", label: "All" },
  { id: "case", label: "Cases" },
  { id: "workflow", label: "Workflow" },
  { id: "job", label: "Jobs" },
  { id: "worker", label: "Worker" },
];

export function AuditTab({ caseId }: { caseId: string }) {
  const { selectedWorkspaceId } = useAuth();
  const [category, setCategory] = useState<AuditCategory>("all");
  const [search, setSearch] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const auditQuery = useQuery({
    queryKey: ["audit", selectedWorkspaceId, caseId, { limit: 100, offset: 0 }],
    queryFn: () => listCaseAuditEvents(caseId, { limit: 100, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const events = useMemo(() => {
    const items = auditQuery.data?.items ?? [];
    const term = search.trim().toLowerCase();
    return items.filter((ev) => {
      if (category === "case" && !ev.event_type.startsWith("case.")) {
        return false;
      }
      if (category === "workflow" && ev.event_type !== "case.state_transitioned") {
        return false;
      }
      if (category === "job" && !ev.event_type.startsWith("job.") && !ev.event_type.startsWith("idempotency.")) {
        return false;
      }
      if (category === "worker" && ev.actor_type !== "worker" && !ev.event_type.startsWith("worker.")) {
        return false;
      }
      if (!term) {
        return true;
      }
      return (
        ev.event_type.toLowerCase().includes(term) ||
        (ev.correlation_id ?? "").toLowerCase().includes(term) ||
        ev.resource_type.toLowerCase().includes(term)
      );
    });
  }, [auditQuery.data?.items, category, search]);

  const handleCopyCid = async (eventId: string, cid: string) => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(cid);
        setCopiedId(eventId);
        window.setTimeout(() => setCopiedId((curr) => (curr === eventId ? null : curr)), 1600);
      }
    } catch {
      setCopiedId(null);
    }
  };

  if (auditQuery.isLoading) {
    return (
      <div className="panel">
        <TableSkeleton rows={4} />
      </div>
    );
  }

  if (auditQuery.isError) {
    return (
      <ErrorBanner
        message={
          auditQuery.error instanceof ApiError
            ? auditQuery.error.detail
            : "Failed to load audit events."
        }
        onRetry={() => void auditQuery.refetch()}
      />
    );
  }

  const totalCount = auditQuery.data?.total ?? 0;

  return (
    <section className="panel">
      <div className="panel-header" style={{ flexWrap: "wrap", gap: 10 }}>
        <h2 className="panel-title">Immutable Audit Trail</h2>
        <span className="tabular" style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
          {events.length === totalCount
            ? `${totalCount} events`
            : `${events.length} of ${totalCount} events`}
        </span>
      </div>

      {totalCount > 0 && (
        <div className="audit-filter-bar">
          <div className="filter-chips" role="group" aria-label="Filter audit events by category">
            {CATEGORY_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`filter-chip ${category === opt.id ? "active" : ""}`}
                aria-pressed={category === opt.id}
                onClick={() => setCategory(opt.id)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div style={{ position: "relative", minWidth: 200, flex: "1 1 220px", maxWidth: 320 }}>
            <Search
              size={14}
              aria-hidden="true"
              style={{
                position: "absolute",
                left: 10,
                top: "50%",
                transform: "translateY(-50%)",
                color: "var(--text-muted)",
              }}
            />
            <input
              type="search"
              aria-label="Search audit events or correlation ID"
              className="input"
              style={{ paddingLeft: 30, height: 32 }}
              placeholder="Filter event or correlation ID..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </div>
      )}

      {events.length === 0 ? (
        <EmptyState
          icon={<Activity size={26} />}
          title={totalCount === 0 ? "No audit events yet" : "No matching audit events"}
          description={
            totalCount === 0
              ? "State transitions, job lifecycle actions, and updates will appear here."
              : "Adjust the category filter or search term to see events."
          }
        />
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Event</th>
                <th>Actor</th>
                <th>Resource</th>
                <th>Correlation ID</th>
                <th>Timestamp</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr key={ev.id}>
                  <td>
                    <span className="mono" style={{ fontWeight: 600 }}>
                      {ev.event_type}
                    </span>
                  </td>
                  <td>
                    <StatusBadge status={ev.actor_type} />
                    {ev.actor_id && (
                      <div className="mono" style={{ color: "var(--text-muted)", marginTop: 2 }}>
                        {ev.actor_id.slice(0, 8)}…
                      </div>
                    )}
                  </td>
                  <td>
                    <span>{ev.resource_type}</span>
                    {ev.resource_id && (
                      <div className="mono" style={{ color: "var(--text-muted)" }}>
                        {ev.resource_id.slice(0, 8)}…
                      </div>
                    )}
                  </td>
                  <td className="mono" style={{ color: "var(--text-muted)" }}>
                    {ev.correlation_id ? (
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <span>{ev.correlation_id.slice(0, 14)}…</span>
                        <button
                          type="button"
                          className="json-copy-btn"
                          aria-label={`Copy correlation ID ${ev.correlation_id}`}
                          onClick={() => void handleCopyCid(ev.id, ev.correlation_id!)}
                        >
                          {copiedId === ev.id ? (
                            <Check size={11} aria-hidden="true" />
                          ) : (
                            <Copy size={11} aria-hidden="true" />
                          )}
                        </button>
                      </div>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="tabular" style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>
                    {new Date(ev.created_at).toLocaleString()}
                  </td>
                  <td style={{ minWidth: 220 }}>
                    <SafeJsonBlock data={ev.details_json} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
