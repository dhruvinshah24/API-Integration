import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, RotateCcw, XCircle } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { ApiError } from "../../api/client";
import { cancelJob, createCaseJob, listJobs, retryJob } from "../../api/jobs";
import { useAuth } from "../../auth/AuthContext";
import { SafeJsonBlock } from "../../components/common/SafeJsonBlock";
import { EmptyState } from "../../components/ui/EmptyState";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { TableSkeleton } from "../../components/ui/LoadingSkeleton";
import { StatusBadge } from "../../components/ui/StatusBadge";

function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `idem-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function JobsTab({ caseId }: { caseId: string }) {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();

  const [steps, setSteps] = useState(3);
  const [note, setNote] = useState("");
  const [maxAttempts, setMaxAttempts] = useState(3);
  const [actionError, setActionError] = useState<string | null>(null);

  // Reuse the exact same Idempotency-Key across retries of the same logical submission.
  const idempotencyKeyRef = useRef<string>(newIdempotencyKey());
  const resetIdempotencyKey = () => {
    idempotencyKeyRef.current = newIdempotencyKey();
  };

  const jobsQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, limit: 20, offset: 0 }],
    queryFn: () => listJobs({ caseId, limit: 20, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const hasActive = items.some((j) => j.status === "queued" || j.status === "running");
      return hasActive ? 1500 : false;
    },
  });

  const createMutation = useMutation({
    mutationFn: () =>
      createCaseJob(
        caseId,
        {
          job_type: "dummy_noop",
          payload_json: {
            steps,
            ...(note.trim() ? { note: note.trim() } : {}),
          },
          max_attempts: maxAttempts,
        },
        idempotencyKeyRef.current
      ),
    onSuccess: () => {
      setActionError(null);
      setNote("");
      resetIdempotencyKey();
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.detail : "Failed to enqueue job.");
    },
  });

  const cancelMutation = useMutation({
    mutationFn: cancelJob,
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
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
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.detail : "Unable to retry job.");
    },
  });

  const handleEnqueue = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setActionError(null);
    createMutation.mutate();
  };

  const jobs = jobsQuery.data?.items ?? [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      {canWrite && (
        <section className="panel">
          <div className="panel-header">
            <h2 className="panel-title">Enqueue Harmless Dummy Job (`dummy_noop`)</h2>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
              Idempotency-Key protected
            </span>
          </div>
          <div className="panel-body">
            {actionError && <ErrorBanner message={actionError} />}

            <form
              onSubmit={handleEnqueue}
              style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end" }}
            >
              <div className="field" style={{ marginBottom: 0, width: 110 }}>
                <label htmlFor="job-steps" className="field-label">
                  Steps
                </label>
                <input
                  id="job-steps"
                  type="number"
                  min={1}
                  max={20}
                  className="input"
                  value={steps}
                  onChange={(e) => {
                    setSteps(Number(e.target.value) || 1);
                    resetIdempotencyKey();
                  }}
                />
              </div>

              <div className="field" style={{ marginBottom: 0, width: 130 }}>
                <label htmlFor="job-max-attempts" className="field-label">
                  Max attempts
                </label>
                <input
                  id="job-max-attempts"
                  type="number"
                  min={1}
                  max={5}
                  className="input"
                  value={maxAttempts}
                  onChange={(e) => {
                    setMaxAttempts(Number(e.target.value) || 1);
                    resetIdempotencyKey();
                  }}
                />
              </div>

              <div className="field" style={{ marginBottom: 0, flex: "1 1 220px" }}>
                <label htmlFor="job-note" className="field-label">
                  Note (optional)
                </label>
                <input
                  id="job-note"
                  className="input"
                  placeholder="Optional execution label"
                  value={note}
                  onChange={(e) => {
                    setNote(e.target.value);
                    resetIdempotencyKey();
                  }}
                />
              </div>

              <button
                type="submit"
                className="btn btn-primary"
                style={{ height: 36 }}
                disabled={createMutation.isPending}
              >
                <Play size={14} aria-hidden="true" />
                <span>{createMutation.isPending ? "Enqueuing..." : "Run Dummy Job"}</span>
              </button>
            </form>
          </div>
        </section>
      )}

      {!canWrite && actionError && <ErrorBanner message={actionError} />}

      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Case Jobs</h2>
          <span className="tabular" style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
            {jobs.some((j) => j.status === "queued" || j.status === "running")
              ? "Polling active jobs..."
              : `${jobs.length} jobs`}
          </span>
        </div>

        {jobsQuery.isLoading ? (
          <TableSkeleton rows={3} />
        ) : jobsQuery.isError ? (
          <div className="panel-body">
            <ErrorBanner
              message={
                jobsQuery.error instanceof ApiError ? jobsQuery.error.detail : "Failed to load jobs."
              }
              onRetry={() => void jobsQuery.refetch()}
            />
          </div>
        ) : jobs.length === 0 ? (
          <EmptyState
            title="No jobs for this integration"
            description="Enqueue a harmless dummy_noop job to verify background worker execution and polling."
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column" }}>
            {jobs.map((job) => (
              <div
                key={job.id}
                style={{
                  padding: 16,
                  borderBottom: "1px solid var(--border-subtle)",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 10,
                    marginBottom: 8,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <StatusBadge status={job.status} />
                    <span className="mono" style={{ fontWeight: 600 }}>
                      {job.job_type}
                    </span>
                    <span className="mono" style={{ color: "var(--text-muted)" }}>
                      {job.id}
                    </span>
                  </div>

                  {canWrite && (
                    <div style={{ display: "flex", gap: 8 }}>
                      {job.status === "queued" && (
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          disabled={cancelMutation.isPending}
                          onClick={() => cancelMutation.mutate(job.id)}
                        >
                          <XCircle size={13} aria-hidden="true" />
                          <span>Cancel</span>
                        </button>
                      )}
                      {job.status === "failed" && job.attempts < job.max_attempts && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={retryMutation.isPending}
                          onClick={() => retryMutation.mutate(job.id)}
                        >
                          <RotateCcw size={13} aria-hidden="true" />
                          <span>Retry</span>
                        </button>
                      )}
                    </div>
                  )}
                </div>

                <div
                  className="tabular"
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    gap: 16,
                    fontSize: 12.5,
                    color: "var(--text-secondary)",
                    marginBottom: 8,
                  }}
                >
                  <span>Progress: {job.progress_pct}%</span>
                  <span>
                    Attempts: {job.attempts} / {job.max_attempts}
                  </span>
                  <span>Step: {job.current_step ?? "—"}</span>
                  {job.lease_owner && <span>Worker: {job.lease_owner}</span>}
                </div>

                <div className="progress-track" style={{ marginBottom: 10 }}>
                  <div className="progress-fill" style={{ width: `${job.progress_pct}%` }} />
                </div>

                {job.error_json && (
                  <div style={{ marginTop: 8 }}>
                    <SafeJsonBlock data={job.error_json} title="Failure Details" variant="error" />
                  </div>
                )}

                {job.result_json && (
                  <div style={{ marginTop: 8 }}>
                    <SafeJsonBlock data={job.result_json} title="Execution Result" variant="success" />
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
