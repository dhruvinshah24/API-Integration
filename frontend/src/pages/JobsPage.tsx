import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cpu, RotateCcw, XCircle } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api/client";
import { cancelJob, listJobs, retryJob } from "../api/jobs";
import { useAuth } from "../auth/AuthContext";
import { SafeJsonBlock } from "../components/common/SafeJsonBlock";
import { EmptyState } from "../components/ui/EmptyState";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { TableSkeleton } from "../components/ui/LoadingSkeleton";
import { StatusBadge } from "../components/ui/StatusBadge";
import type { JobStatus } from "../types/api";

const PAGE_SIZE = 10;
const JOB_STATUS_OPTIONS: JobStatus[] = [
  "queued",
  "running",
  "succeeded",
  "failed",
  "cancelled",
];

export function JobsPage() {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();

  const [statusFilter, setStatusFilter] = useState<JobStatus | "">("");
  const [offset, setOffset] = useState(0);
  const [actionError, setActionError] = useState<string | null>(null);

  const jobsQuery = useQuery({
    queryKey: [
      "jobs",
      selectedWorkspaceId,
      { status: statusFilter || undefined, limit: PAGE_SIZE, offset },
    ],
    queryFn: () =>
      listJobs({
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
    enabled: Boolean(selectedWorkspaceId),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const hasActive = items.some((j) => j.status === "queued" || j.status === "running");
      return hasActive ? 1500 : false;
    },
  });

  const cancelMutation = useMutation({
    mutationFn: cancelJob,
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.detail : "Unable to cancel job.");
    },
  });

  const retryMutation = useMutation({
    mutationFn: retryJob,
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.detail : "Unable to retry job.");
    },
  });

  const items = jobsQuery.data?.items ?? [];
  const total = jobsQuery.data?.total ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Jobs</h1>
          <p className="page-subtitle">
            Monitor queued, running, completed, and failed background jobs in this workspace.
          </p>
        </div>
      </div>

      {actionError && (
        <div style={{ marginBottom: 14 }}>
          <ErrorBanner message={actionError} />
        </div>
      )}

      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="filters-row">
          <div className="field" style={{ minWidth: 220 }}>
            <label className="field-label" htmlFor="jobs-status-filter">
              Status Filter
            </label>
            <select
              id="jobs-status-filter"
              className="select"
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value as JobStatus | "");
                setOffset(0);
              }}
            >
              <option value="">All statuses</option>
              {JOB_STATUS_OPTIONS.map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
            </select>
          </div>
          <div style={{ marginLeft: "auto", fontSize: 12.5, color: "var(--text-muted)" }}>
            <span className="tabular">{total} total jobs</span>
          </div>
        </div>
      </div>

      {jobsQuery.isLoading ? (
        <div className="panel">
          <TableSkeleton rows={5} />
        </div>
      ) : jobsQuery.isError ? (
        <ErrorBanner
          message={
            jobsQuery.error instanceof ApiError
              ? jobsQuery.error.detail
              : "Failed to load workspace jobs."
          }
          onRetry={() => void jobsQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <div className="panel">
          <EmptyState
            icon={<Cpu size={28} />}
            title="No jobs found"
            description={
              statusFilter
                ? `No jobs match status "${statusFilter}".`
                : "Enqueue a dummy job from an integration's Jobs tab to see worker execution here."
            }
          />
        </div>
      ) : (
        <div className="panel">
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Job</th>
                  <th>Case</th>
                  <th>Status</th>
                  <th>Attempts</th>
                  <th>Result / Error</th>
                  <th>Created</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((job) => {
                  const canCancel = canWrite && job.status === "queued";
                  const canRetry =
                    canWrite && job.status === "failed" && job.attempts < job.max_attempts;
                  return (
                    <tr key={job.id}>
                      <td>
                        <div className="mono" style={{ fontWeight: 600 }}>
                          {job.job_type}
                        </div>
                        <div className="mono" style={{ color: "var(--text-muted)" }}>
                          {job.id.slice(0, 8)}…
                        </div>
                      </td>
                      <td>
                        <Link
                          to={`/integrations/${job.case_id}`}
                          className="mono"
                          style={{ fontWeight: 500 }}
                        >
                          {job.case_id.slice(0, 8)}…
                        </Link>
                      </td>
                      <td>
                        <StatusBadge status={job.status} />
                        <div className="tabular" style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 2 }}>
                          {job.progress_pct}%{job.current_step ? ` · ${job.current_step}` : ""}
                        </div>
                      </td>
                      <td className="tabular">
                        {job.attempts} / {job.max_attempts}
                      </td>
                      <td style={{ minWidth: 220, maxWidth: 360 }}>
                        {job.error_json ? (
                          <SafeJsonBlock data={job.error_json} title="Failure" variant="error" />
                        ) : job.result_json ? (
                          <SafeJsonBlock data={job.result_json} title="Result" variant="success" />
                        ) : (
                          <span style={{ color: "var(--text-subtle)", fontSize: 12.5 }}>—</span>
                        )}
                      </td>
                      <td className="tabular" style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>
                        {new Date(job.created_at).toLocaleString()}
                      </td>
                      <td>
                        <div className="inline-actions">
                          {canCancel && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              disabled={cancelMutation.isPending}
                              onClick={() => cancelMutation.mutate(job.id)}
                            >
                              <XCircle size={13} /> Cancel
                            </button>
                          )}
                          {canRetry && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              disabled={retryMutation.isPending}
                              onClick={() => retryMutation.mutate(job.id)}
                            >
                              <RotateCcw size={13} /> Retry
                            </button>
                          )}
                          {!canCancel && !canRetry && (
                            <span style={{ color: "var(--text-subtle)", fontSize: 12 }}>—</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="pagination">
            <span>
              Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
            </span>
            <div className="inline-actions">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={!hasPrev}
                onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
              >
                Previous
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={!hasNext}
                onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
              >
                Next
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
