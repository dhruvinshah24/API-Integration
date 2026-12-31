import { useQuery } from "@tanstack/react-query";
import { GitBranch, Plus, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError } from "../api/client";
import { listIntegrations } from "../api/integrations";
import { useAuth } from "../auth/AuthContext";
import { EmptyState } from "../components/ui/EmptyState";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { TableSkeleton } from "../components/ui/LoadingSkeleton";
import { StatusBadge } from "../components/ui/StatusBadge";

const PAGE_SIZE = 10;
const STATUS_OPTIONS = [
  "",
  "intake",
  "needs_clarification",
  "docs_ingested",
  "spec_ready",
  "repo_analysed",
  "gaps_identified",
  "plan_ready",
  "awaiting_approval",
  "approved",
  "stale",
  "executing",
  "completed",
  "failed",
  "cancelled",
];

export function IntegrationsListPage() {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const navigate = useNavigate();

  const [statusFilter, setStatusFilter] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [offset, setOffset] = useState(0);

  const query = useQuery({
    queryKey: [
      "integrations",
      selectedWorkspaceId,
      { status: statusFilter || undefined, limit: PAGE_SIZE, offset },
    ],
    queryFn: () =>
      listIntegrations({
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
    enabled: Boolean(selectedWorkspaceId),
  });

  const filteredItems = useMemo(() => {
    const items = query.data?.items ?? [];
    const term = searchQuery.trim().toLowerCase();
    if (!term) {
      return items;
    }
    return items.filter(
      (item) =>
        item.title.toLowerCase().includes(term) || item.goal.toLowerCase().includes(term)
    );
  }, [query.data?.items, searchQuery]);

  const total = query.data?.total ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Integrations</h1>
          <p className="page-subtitle">
            Manage third-party API integration cases in the selected workspace.
          </p>
        </div>
        {canWrite && (
          <Link to="/integrations/new" className="btn btn-primary">
            <Plus size={15} aria-hidden="true" />
            <span>New Integration</span>
          </Link>
        )}
      </div>

      {query.isError && (
        <ErrorBanner
          message={
            query.error instanceof ApiError
              ? query.error.detail
              : "Unable to load integration cases."
          }
          onRetry={() => void query.refetch()}
        />
      )}

      <div className="panel">
        <div className="panel-header" style={{ flexWrap: "wrap" }}>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", flex: 1 }}>
            <div style={{ position: "relative", minWidth: 220, flex: "1 1 240px", maxWidth: 340 }}>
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
                aria-label="Filter loaded integrations"
                className="input"
                style={{ paddingLeft: 30, height: 32 }}
                placeholder="Filter by title or goal..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>

            <select
              aria-label="Filter by workflow status"
              className="select"
              style={{ width: "auto", minWidth: 180, height: 32 }}
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All workflow statuses</option>
              {STATUS_OPTIONS.filter(Boolean).map((st) => (
                <option key={st} value={st}>
                  {st.replaceAll("_", " ")}
                </option>
              ))}
            </select>
          </div>

          <div className="tabular" style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
            {total} {total === 1 ? "case" : "cases"}
          </div>
        </div>

        {query.isLoading ? (
          <TableSkeleton rows={5} />
        ) : filteredItems.length === 0 ? (
          <EmptyState
            icon={<GitBranch size={28} />}
            title="No integration cases found"
            description={
              statusFilter || searchQuery
                ? "Try clearing your status filter or search query."
                : "Create your first integration case to begin tracking workflow stages and jobs."
            }
            action={
              canWrite && !statusFilter && !searchQuery ? (
                <Link to="/integrations/new" className="btn btn-primary">
                  Create Integration
                </Link>
              ) : undefined
            }
          />
        ) : (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Integration</th>
                    <th>Status</th>
                    <th>Stage</th>
                    <th>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((item) => (
                    <tr
                      key={item.id}
                      onClick={() => navigate(`/integrations/${item.id}`)}
                      style={{ cursor: "pointer" }}
                    >
                      <td>
                        <Link
                          to={`/integrations/${item.id}`}
                          onClick={(e) => e.stopPropagation()}
                          style={{ fontWeight: 600, color: "var(--text-primary)" }}
                        >
                          {item.title}
                        </Link>
                        <div
                          style={{
                            fontSize: 12.5,
                            color: "var(--text-secondary)",
                            maxWidth: 480,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {item.goal}
                        </div>
                        {item.design_summary && <div style={{whiteSpace:"normal",maxWidth:550,overflowWrap:"anywhere"}}>
                          <p>{item.design_summary.provider} · {item.design_summary.repository}</p>
                          <p>Documentation parsed · Repository analysed · Gap Matrix ready</p>
                          <Link to={`/integrations/${item.id}?tab=plans`} onClick={e=>e.stopPropagation()}>
                            Design-only plan and reports
                          </Link> · Completed {new Date(item.design_summary.finished).toLocaleString()} · {item.design_summary.job.slice(0,8)}
                        </div>}
                      </td>
                      <td>
                        <StatusBadge status={item.status} />
                      </td>
                      <td className="tabular">Stage {item.current_stage} / 10</td>
                      <td className="tabular" style={{ color: "var(--text-muted)", fontSize: 12.5 }}>
                        {new Date(item.created_at).toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div
              className="panel-header"
              style={{ borderTop: "1px solid var(--border-subtle)", borderBottom: "none" }}
            >
              <span className="tabular" style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
                Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!hasPrev}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!hasNext}
                  onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                >
                  Next
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
