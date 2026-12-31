import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { useState } from "react";
import { listCaseAuditEvents } from "../../api/audit";
import { ApiError } from "../../api/client";
import { getWorkflowState, transitionWorkflowState } from "../../api/workflow";
import { useAuth } from "../../auth/AuthContext";
import { SafeJsonBlock } from "../../components/common/SafeJsonBlock";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { TableSkeleton } from "../../components/ui/LoadingSkeleton";
import { StatusBadge } from "../../components/ui/StatusBadge";
import type { WorkflowState } from "../../types/api";

export function WorkflowTab({ caseId }: { caseId: string }) {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const workflowQuery = useQuery({
    queryKey: ["workflow", selectedWorkspaceId, caseId],
    queryFn: () => getWorkflowState(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const auditQuery = useQuery({
    queryKey: ["audit", selectedWorkspaceId, caseId, { limit: 50, offset: 0 }],
    queryFn: () => listCaseAuditEvents(caseId, { limit: 50, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const transitionMutation = useMutation({
    mutationFn: ({ target, expected }: { target: WorkflowState; expected: WorkflowState }) =>
      transitionWorkflowState(caseId, {
        target_state: target,
        expected_state: expected,
        reason: reason.trim() || undefined,
      }),
    onSuccess: () => {
      setReason("");
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["workflow", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["integration", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["integrations", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setActionError(err instanceof ApiError ? err.detail : "Transition failed.");
    },
  });

  if (workflowQuery.isLoading) {
    return (
      <div className="panel">
        <TableSkeleton rows={3} />
      </div>
    );
  }

  if (workflowQuery.isError || !workflowQuery.data) {
    return (
      <ErrorBanner
        message={
          workflowQuery.error instanceof ApiError
            ? workflowQuery.error.detail
            : "Unable to load workflow state."
        }
        onRetry={() => void workflowQuery.refetch()}
      />
    );
  }

  const wf = workflowQuery.data;
  const transitionEvents = (auditQuery.data?.items ?? []).filter(
    (ev) => ev.event_type === "case.state_transitioned"
  );

  return (
    <div className="grid-2">
      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Current State &amp; Allowed Transitions</h2>
          <StatusBadge status={wf.status} />
        </div>
        <div className="panel-body">
          <div style={{ marginBottom: 16 }}>
            <div style={{ fontSize: 12, color: "var(--text-muted)" }}>Pipeline Progress</div>
            <div className="tabular" style={{ fontSize: 18, fontWeight: 600, margin: "4px 0 8px" }}>
              Stage {wf.current_stage} of 10
            </div>
            <div className="progress-track">
              <div
                className="progress-fill"
                style={{ width: `${Math.min(100, Math.max(10, wf.current_stage * 10))}%` }}
              />
            </div>
          </div>

          {actionError && <ErrorBanner message={actionError} />}

          {canWrite ? (
            <>
              <div className="field">
                <label htmlFor="transition-reason" className="field-label">
                  Transition reason (optional)
                </label>
                <input
                  id="transition-reason"
                  className="input"
                  placeholder="e.g., Provider documentation verified"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  disabled={transitionMutation.isPending}
                />
              </div>

              <div style={{ fontSize: 12.5, fontWeight: 500, marginBottom: 8 }}>
                Backend-approved next transitions
              </div>
              {wf.allowed_transitions.length === 0 ? (
                <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
                  No further transitions available from <span className="mono">{wf.status}</span>.
                </div>
              ) : (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                  {wf.allowed_transitions.map((next) => (
                    <button
                      key={next.state}
                      type="button"
                      className="btn btn-sm"
                      disabled={transitionMutation.isPending}
                      onClick={() =>
                        transitionMutation.mutate({
                          target: next.state,
                          expected: wf.status,
                        })
                      }
                    >
                      <span>{next.state.replaceAll("_", " ")}</span>
                      <ArrowRight size={13} aria-hidden="true" />
                      <span className="tabular" style={{ color: "var(--text-muted)" }}>
                        S{next.stage}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </>
          ) : (
            <div className="alert alert-info" style={{ marginBottom: 0 }}>
              Viewer role is read-only. Workflow transitions require developer or admin role.
            </div>
          )}
        </div>
      </section>

      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Workflow Timeline</h2>
          <span className="tabular" style={{ fontSize: 12, color: "var(--text-muted)" }}>
            {transitionEvents.length} events
          </span>
        </div>
        <div className="panel-body">
          {transitionEvents.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              No workflow transitions recorded yet.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {transitionEvents.map((ev) => (
                <div
                  key={ev.id}
                  style={{
                    paddingBottom: 12,
                    borderBottom: "1px solid var(--border-subtle)",
                  }}
                >
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      gap: 8,
                      marginBottom: 6,
                      fontSize: 12.5,
                    }}
                  >
                    <strong>
                      {String(ev.details_json.from_status ?? "?")} →{" "}
                      {String(ev.details_json.to_status ?? "?")}
                    </strong>
                    <span className="tabular" style={{ color: "var(--text-muted)" }}>
                      {new Date(ev.created_at).toLocaleString()}
                    </span>
                  </div>
                  <SafeJsonBlock data={ev.details_json} />
                </div>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
