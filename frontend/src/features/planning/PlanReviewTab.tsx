import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ScopedPlanForm } from "./ScopedPlanForm";
import { DesignPanel } from "./DesignPanel";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  FileText,
  GitCompare,
  Play,
  Plus,
  Send,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { listDocumentation } from "../../api/documentation";
import { listJobs } from "../../api/jobs";
import {
  enqueuePlanGeneration,
  getCurrentPlan,
  getGapMatrix,
  getPlanVersion,
  listPlanDecisions,
  listPlans,
  recordPlanDecision,
  submitPlanForReview,
} from "../../api/planning";
import { useAuth } from "../../auth/AuthContext";
import { EmptyState } from "../../components/ui/EmptyState";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { TechnicalDetails } from "../../components/ui/TechnicalDetails";
import { PlanAIReviewHistory } from "./PlanAIReviewHistory";
import { ExecutionGovernanceStepper } from "./ExecutionGovernanceStepper";
import { TableSkeleton } from "../../components/ui/LoadingSkeleton";
import { StatusBadge } from "../../components/ui/StatusBadge";
import type {
  DocumentationListResponse,
  EpistemicStatus,
  GapMatrixResponse,
  IntegrationPlanListResponse,
  IntegrationPlanResponse,
  Job,
  JobListResponse,
  PlanApprovalResponse,
  PlanDecisionListResponse,
  PlanDecisionType,
  PlanStepCommentInput,
} from "../../types/api";
import {
  EPISTEMIC_LABELS,
  extractJobErrorDetail,
  formatTimestamp,
  getErrorMessage,
  isNotFoundError,
  newPlanningIdempotencyKey,
  shortHash,
} from "./planningUtils";

interface PlanReviewTabProps {
  goal?: string;
  caseId: string;
  onNavigateTab?: (
    tab: "gaps" | "documentation" | "repository",
    options?: { sourceId?: string | null },
  ) => void;
}

function EpistemicBadge({ status }: { status: EpistemicStatus }) {
  return (
    <span className="tag-chip" title={`Epistemic classification: ${status}`}>
      {EPISTEMIC_LABELS[status] ?? status.replaceAll("_", " ")}
    </span>
  );
}

import { ReportDownload } from "./ReportDownload";

export function PlanReviewTab({ caseId, goal, onNavigateTab }: PlanReviewTabProps) {
  const { canWrite, selectedWorkspaceId } = useAuth();
  const queryClient = useQueryClient();

  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  // Submission controls
  const [submitNote, setSubmitNote] = useState("");
  const [confirmSubmitOpen, setConfirmSubmitOpen] = useState(false);

  // Decision controls
  const [decisionMode, setDecisionMode] = useState<PlanDecisionType | null>(null);
  const [decisionReason, setDecisionReason] = useState("");
  const [decisionValidationError, setDecisionValidationError] = useState<string | null>(null);
  const [stepComments, setStepComments] = useState<PlanStepCommentInput[]>([]);

  const trackedJobIdRef = useRef<string | null>(null);
  const handledTerminalKeyRef = useRef<string | null>(null);
  const decisionIdempotencyRef = useRef<{ signature: string; key: string } | null>(null);

  // Reset per-case local UI state if caseId or workspace changes
  useEffect(() => {
    setSelectedVersion(null);
    setConfirmSubmitOpen(false);
    setDecisionMode(null);
    setDecisionReason("");
    setDecisionValidationError(null);
    setStepComments([]);
    setSubmitNote("");
    setFeedback(null);
    trackedJobIdRef.current = null;
    handledTerminalKeyRef.current = null;
    decisionIdempotencyRef.current = null;
  }, [caseId, selectedWorkspaceId]);

  const plansListQuery = useQuery<IntegrationPlanListResponse>({
    queryKey: ["plans", selectedWorkspaceId, caseId],
    queryFn: () => listPlans(caseId, { limit: 100 }),
  });

  const gapMatrixQuery = useQuery<GapMatrixResponse | null>({
    queryKey: ["gap-matrix", selectedWorkspaceId, caseId, "plan-check"],
    queryFn: async () => {
      try {
        return await getGapMatrix(caseId, { limit: 1 });
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    retry: false,
  });

  const docsQuery = useQuery<DocumentationListResponse>({
    queryKey: ["documentation", selectedWorkspaceId, caseId],
    queryFn: () => listDocumentation(caseId),
  });

  const activePlanVersionQueryKey = selectedVersion ?? "current";
  const planDetailQuery = useQuery<IntegrationPlanResponse | null>({
    queryKey: ["plan-detail", selectedWorkspaceId, caseId, activePlanVersionQueryKey],
    enabled: selectedVersion !== null || !!plansListQuery.data?.items.length,
    queryFn: async () => {
      try {
        if (selectedVersion !== null) {
          return await getPlanVersion(caseId, selectedVersion);
        }
        return await getCurrentPlan(caseId);
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    retry: false,
  });

  const plan =
    planDetailQuery.data && planDetailQuery.data.plan_json ? planDetailQuery.data : null;
  const displayedVersion = plan?.version ?? selectedVersion ?? null;

  const decisionsQuery = useQuery<PlanDecisionListResponse>({
    queryKey: ["plan-decisions", selectedWorkspaceId, caseId, displayedVersion],
    queryFn: () => listPlanDecisions(caseId, displayedVersion!),
    enabled: displayedVersion !== null,
    retry: false,
  });

  const jobsQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, jobType: "generate_plan" }],
    queryFn: () => listJobs({ caseId, jobType: "generate_plan", limit: 10, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
    refetchInterval: (query) => {
      const jobs = (query.state.data?.items ?? []) as Job[];
      const hasActive = jobs.some(
        (j) =>
          j.job_type === "generate_plan" &&
          (j.status === "queued" || j.status === "running"),
      );
      return hasActive ? 1500 : false;
    },
  });

  const planJobs = useMemo(
    () => (jobsQuery.data?.items ?? []).filter((j) => j.job_type === "generate_plan"),
    [jobsQuery.data],
  );
  const activePlanJob = useMemo(
    () => planJobs.find((j) => j.status === "queued" || j.status === "running") ?? null,
    [planJobs],
  );
  const latestPlanJob = planJobs[0] ?? null;

  useEffect(() => {
    if (activePlanJob) {
      trackedJobIdRef.current = activePlanJob.id;
    }
  }, [activePlanJob]);

  useEffect(() => {
    if (!latestPlanJob) return;
    if (latestPlanJob.status !== "succeeded" && latestPlanJob.status !== "failed") return;
    const isTracked =
      trackedJobIdRef.current === latestPlanJob.id || trackedJobIdRef.current === null;
    if (!isTracked) return;

    const terminalKey = `${latestPlanJob.id}:${latestPlanJob.status}`;
    if (handledTerminalKeyRef.current === terminalKey) return;
    handledTerminalKeyRef.current = terminalKey;
    trackedJobIdRef.current = null;

    if (latestPlanJob.status === "succeeded") {
      if (latestPlanJob.result_json?.status === "design_only") {
        setFeedback(null);
        void queryClient.invalidateQueries({ queryKey: ["gap-matrix", selectedWorkspaceId, caseId] });
        return;
      }
      setSelectedVersion(null);
      setFeedback("New IntegrationPlan generated and ready for review.");
      void queryClient.invalidateQueries({
        queryKey: ["plans", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["plan-detail", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["plan-decisions", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["integration", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["workflow", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["audit", selectedWorkspaceId, caseId],
      });
    }
  }, [caseId, latestPlanJob, queryClient, selectedWorkspaceId]);

  const invalidateReviewQueries = () => {
    void queryClient.invalidateQueries({
      queryKey: ["plans", selectedWorkspaceId, caseId],
    });
    void queryClient.invalidateQueries({
      queryKey: ["plan-detail", selectedWorkspaceId, caseId],
    });
    void queryClient.invalidateQueries({
      queryKey: ["plan-decisions", selectedWorkspaceId, caseId],
    });
    void queryClient.invalidateQueries({
      queryKey: ["integration", selectedWorkspaceId, caseId],
    });
    void queryClient.invalidateQueries({
      queryKey: ["workflow", selectedWorkspaceId, caseId],
    });
    void queryClient.invalidateQueries({
      queryKey: ["audit", selectedWorkspaceId, caseId],
    });
  };

  const generatePlanMutation = useMutation({
    mutationFn: (options?: Parameters<typeof enqueuePlanGeneration>[2]) =>
      enqueuePlanGeneration(caseId, newPlanningIdempotencyKey("gen-plan"), options),
    onMutate: () => {
      setFeedback(null);
    },
    onSuccess: (job) => {
      trackedJobIdRef.current = job.id;
      // The enqueue acknowledgement is provisional. Job polling owns the visible status.
      queryClient.setQueryData<JobListResponse>(
        ["jobs", selectedWorkspaceId, { caseId, jobType: "generate_plan" }],
        (prev) => ({
          items: [job, ...(prev?.items ?? []).filter((item) => item.id !== job.id)].slice(0, 10),
          total: (prev?.total ?? 0) + (prev?.items.some((item) => item.id === job.id) ? 0 : 1),
          limit: 10,
          offset: 0,
        }),
      );
      void queryClient.invalidateQueries({
        queryKey: ["jobs", selectedWorkspaceId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["audit", selectedWorkspaceId, caseId],
      });
    },
  });

  const submitReviewMutation = useMutation({
    mutationFn: ({ version, note }: { version: number; note: string }) =>
      submitPlanForReview(caseId, version, {
        note: note.trim() ? note.trim() : null,
        idempotencyKey: newPlanningIdempotencyKey(`submit-v${version}`),
      }),
    onMutate: () => {
      setFeedback(null);
    },
    onSuccess: (updated) => {
      setConfirmSubmitOpen(false);
      setSubmitNote("");
      setFeedback(`Plan v${updated.version} submitted for human approval.`);
      invalidateReviewQueries();
    },
  });

  const recordDecisionMutation = useMutation({
    mutationFn: ({
      version,
      decision,
      reason,
      comments,
      expectedHash,
    }: {
      version: number;
      decision: PlanDecisionType;
      reason: string | null;
      comments: PlanStepCommentInput[];
      expectedHash: string;
    }) => {
      const signature = JSON.stringify({ version, decision, reason, comments, expectedHash });
      if (
        !decisionIdempotencyRef.current ||
        decisionIdempotencyRef.current.signature !== signature
      ) {
        decisionIdempotencyRef.current = {
          signature,
          key: newPlanningIdempotencyKey(`decision-v${version}`),
        };
      }
      return recordPlanDecision(
        caseId,
        version,
        {
          decision,
          reason,
          step_comments: comments,
          expected_plan_content_hash: expectedHash,
        },
        decisionIdempotencyRef.current.key,
      );
    },
    onMutate: () => {
      setFeedback(null);
      setDecisionValidationError(null);
    },
    onSuccess: (approval) => {
      decisionIdempotencyRef.current = null;
      setDecisionMode(null);
      setDecisionReason("");
      setStepComments([]);
      setFeedback(
        `Recorded "${approval.decision.replaceAll("_", " ")}" decision for Plan v${approval.plan_version}.`,
      );
      invalidateReviewQueries();
    },
  });

  const validDocSourceIds = useMemo(() => {
    const ids = new Set<string>();
    for (const src of docsQuery.data?.sources ?? []) {
      ids.add(src.id);
    }
    return ids;
  }, [docsQuery.data]);

  const gapMatrix =
    gapMatrixQuery.data && gapMatrixQuery.data.analysis_status
      ? gapMatrixQuery.data
      : null;
  const gapMatrixValid = Boolean(gapMatrix && gapMatrix.analysis_status === "valid");
  // A retry can fail or be in flight while the last verified design remains available.
  const designId = gapMatrixValid && gapMatrix?.is_current
    ? gapMatrix.saved_design_job_id === undefined
      ? planJobs.find(job => job.case_id === caseId && job.status === "succeeded" &&
          job.result_json?.status === "design_only" &&
          job.result_json.gap_matrix_id === gapMatrix.id &&
          job.result_json.gap_input_fingerprint === gapMatrix.input_fingerprint)?.id
      : gapMatrix.saved_design_job_id
    : null;
  const canTriggerGenerate =
    canWrite && gapMatrixValid && !activePlanJob && !generatePlanMutation.isPending;

  const planVersions = Array.isArray(plansListQuery.data?.items)
    ? plansListQuery.data.items
    : [];
  const approvalsLedger: PlanApprovalResponse[] =
    decisionsQuery.data?.items ?? plan?.approvals ?? [];

  const isHistoricalOrStale = Boolean(
    plan &&
      (!plan.is_current ||
        plan.is_stale ||
        plan.status === "stale" ||
        plan.status === "superseded" ||
        plan.status === "invalid"),
  );

  const canSubmitCurrentPlan = Boolean(
    canWrite &&
      plan &&
      !isHistoricalOrStale &&
      (plan.status === "ready_for_review" || plan.status === "changes_requested"),
  );

  const canDecideCurrentPlan = Boolean(
    canWrite && plan && !isHistoricalOrStale && plan.status === "awaiting_approval",
  );

  const latestFailedDetail =
    !activePlanJob && !generatePlanMutation.isPending && latestPlanJob?.status === "failed"
      ? extractJobErrorDetail(latestPlanJob.error_json) ?? "Plan generation job failed."
      : null;

  const handleConfirmDecision = () => {
    if (!plan || !decisionMode) return;
    const trimmedReason = decisionReason.trim();
    if (
      (decisionMode === "rejected" || decisionMode === "changes_requested") &&
      !trimmedReason
    ) {
      setDecisionValidationError(
        `A written reason is required when marking a plan "${decisionMode.replaceAll("_", " ")}".`,
      );
      return;
    }

    const cleanComments = stepComments
      .map((item) => ({ step_id: item.step_id.trim(), comment: item.comment.trim() }))
      .filter((item) => item.step_id.length > 0 && item.comment.length > 0);

    recordDecisionMutation.mutate({
      version: plan.version,
      decision: decisionMode,
      reason: trimmedReason || null,
      comments: cleanComments,
      expectedHash: plan.plan_content_hash,
    });
  };

  const renderDocSourceChip = (sourceId: string) => {
    if (onNavigateTab && validDocSourceIds.has(sourceId)) {
      return (
        <button
          key={sourceId}
          type="button"
          className="btn btn-sm"
          onClick={() => onNavigateTab("documentation", { sourceId })}
        >
          <FileText size={12} /> Doc {shortHash(sourceId, 8)}
        </button>
      );
    }
    return (
      <span key={sourceId} className="tag-chip mono" title={sourceId}>
        doc:{shortHash(sourceId, 8)}
      </span>
    );
  };

  return (
    <div className="stack planning-review">
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2>Implementation Plan</h2>
            <p className="muted" style={{ margin: "2px 0 0", fontSize: 13 }}>
              Review the work, its dependencies, and the approval status.
            </p>
          </div>
          <div className="action-row">
            {onNavigateTab && (
              <button
                type="button"
                className="btn"
                onClick={() => onNavigateTab("gaps")}
              >
                <GitCompare size={14} /> View GapMatrix
              </button>
            )}
            {canWrite && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={!canTriggerGenerate}
                onClick={() => generatePlanMutation.mutate(undefined)}
              >
                <Play size={14} />
                {activePlanJob
                  ? `Generating Plan (${activePlanJob.status})…`
                  : designId ? "Regenerate plan"
                  : planVersions.length > 0
                    ? "Generate New Plan Version"
                    : "Generate Integration Plan"}
              </button>
            )}
          </div>
        </div>

        {canTriggerGenerate && gapMatrix && (
          <ScopedPlanForm key={gapMatrix.input_fingerprint} gap={gapMatrix}
            onGenerate={(options) => generatePlanMutation.mutate(options)} />
        )}
        {!canWrite && (
          <div className="alert alert-info" style={{ marginBottom: 12 }}>
            Read-only viewer role: you can inspect plans and approval history, but only a developer
            or admin can generate, submit, or approve IntegrationPlans.
          </div>
        )}

        {!gapMatrixQuery.isLoading && !gapMatrixValid && (
          <div className="alert alert-warn" style={{ marginBottom: 12 }}>
            <div>
              <strong>GapMatrix prerequisite not ready:</strong>{" "}
              {!gapMatrix
                ? "Run deterministic GapMatrix analysis before generating an IntegrationPlan."
                : `Current GapMatrix v${gapMatrix.version} is "${gapMatrix.analysis_status}". Re-run Gap Analysis so plans are grounded in fresh inputs.`}
            </div>
            {onNavigateTab && (
              <div style={{ marginTop: 8 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => onNavigateTab("gaps")}
                >
                  Open Gap Analysis Tab
                </button>
              </div>
            )}
          </div>
        )}

        {feedback && !activePlanJob && <div className="alert alert-success">{feedback}</div>}
        {designId && (
          <section className="panel-body design-review" aria-label="Implementation design">
            <strong>Implementation design available · Review only</strong>
            <p>The planner found no verified edit target. Review the proposed components,
              dependencies and tests. Supply the missing evidence and regenerate before approval.
              This design cannot be approved or executed.</p>
            {latestFailedDetail && <p>The latest retry failed. The saved design and reports remain available.</p>}
            <DesignPanel key={designId} caseId={caseId} jobId={designId} workspace={selectedWorkspaceId} />
            {plan && <p>The saved plan below is separate from this design.</p>}
          </section>
        )}
        {generatePlanMutation.isError && (
          <ErrorBanner message={getErrorMessage(generatePlanMutation.error)} />
        )}
        {latestFailedDetail && (
          <div className="alert alert-error" role="alert">
            <strong>Plan generation failed. </strong>{latestFailedDetail}
            {latestFailedDetail.includes("HTTP 503") && gapMatrixValid && (
              <div>
                Your Gap Analysis is saved. No new plan was created. Wait for the AI provider
                to recover, then try generating the plan again. You can reuse the existing uploads.
              </div>
            )}
          </div>
        )}

        {activePlanJob && (
          <div className="alert alert-info" style={{ marginTop: 8 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <StatusBadge status={activePlanJob.status} />
              <span>
                Generating structured IntegrationPlan from validated GapMatrix context…
              </span>
            </div>
          </div>
        )}

        {planVersions.length > 0 && (
          <div
            style={{
              marginTop: 12,
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              flexWrap: "wrap",
              gap: 12,
            }}
          >
            <div className="action-row">
              <label htmlFor="plan-version-select" style={{ fontWeight: 600, fontSize: 13 }}>
                Plan version:
              </label>
              <select
                id="plan-version-select"
                className="select"
                value={displayedVersion ?? ""}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setSelectedVersion(Number.isFinite(val) ? val : null);
                  setConfirmSubmitOpen(false);
                  setDecisionMode(null);
                  setDecisionValidationError(null);
                }}
              >
                {planVersions.map((item) => (
                  <option key={item.id} value={item.version}>
                    v{item.version} — {item.status.replaceAll("_", " ")}
                    {item.is_current ? " (current)" : " (historical)"}
                    {item.is_stale ? " [STALE]" : ""}
                  </option>
                ))}
              </select>
            </div>
            <div className="muted" style={{ fontSize: 12 }}>
              Total persisted versions: {plansListQuery.data?.total ?? planVersions.length}
              {plansListQuery.data?.current_version
                ? ` · Active current version: v${plansListQuery.data.current_version}`
                : " · No non-stale current version"}
            </div>
          </div>
        )}
      </div>

      {planDetailQuery.isLoading && (
        <div className="panel">
          <TableSkeleton rows={5} />
        </div>
      )}

      {planDetailQuery.isError && (
        <ErrorBanner message={getErrorMessage(planDetailQuery.error)} />
      )}

      {(gapMatrixQuery.isLoading || jobsQuery.isLoading) && !plan && !designId &&
        <p role="status">Checking for a saved plan or design…</p>}
      {gapMatrixQuery.isError && <div role="alert">Could not verify the saved Gap Analysis.{" "}
        <button className="btn" onClick={() => void gapMatrixQuery.refetch()}>Retry Gap Analysis lookup</button></div>}
      {jobsQuery.isError && !designId && <div role="alert">Could not check planning jobs.{" "}
        <button className="btn" onClick={() => void jobsQuery.refetch()}>Retry jobs</button></div>}
      {!gapMatrixQuery.isLoading && !gapMatrixQuery.isError && !jobsQuery.isLoading && !jobsQuery.isError &&
        !planDetailQuery.isLoading && !planDetailQuery.isError && !plan && !activePlanJob && !latestFailedDetail && !designId && (
        <div className="panel">
          <EmptyState
            icon={<ClipboardCheck size={28} />}
            title={
              planVersions.length > 0
                ? "No non-stale current plan active"
                : "No IntegrationPlan generated yet"
            }
            description={
              planVersions.length > 0
                ? "Upstream inputs invalidated the latest current plan, or only historical versions remain. Select a version above to inspect it or generate a new plan."
                : gapMatrixValid
                  ? "Trigger AI plan generation from the validated GapMatrix to produce a structured implementation plan for human review."
                  : "Complete deterministic GapMatrix analysis first."
            }
            action={
              planVersions.length > 0 ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => setSelectedVersion(planVersions[0].version)}
                >
                  Inspect Latest Historical Version (v{planVersions[0].version})
                </button>
              ) : undefined
            }
          />
        </div>
      )}

      {plan && (
        <>
          {plan.is_stale && (
            <div className="alert alert-warn" role="alert">
              <div style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
                <AlertTriangle size={16} style={{ marginTop: 2, flexShrink: 0 }} />
                <div>
                  <strong>Plan v{plan.version} is STALE.</strong> Upstream GapMatrix,
                  ServiceSpec, or PHP CapabilityMap inputs changed since fingerprint{" "}
                  <span className="mono">{shortHash(plan.gap_input_fingerprint)}</span>. Submission
                  and approval are blocked for stale plans, and prior approvals do not apply to
                  current inputs.
                </div>
              </div>
            </div>
          )}

          {!plan.is_current && !plan.is_stale && (
            <div className="alert alert-info" role="status">
              <strong>Viewing historical version v{plan.version}</strong> (status:{" "}
              {plan.status.replaceAll("_", " ")}). Governance transitions and approval decisions are
              disabled for historical versions.
            </div>
          )}

          {plan.status === "approved" && !plan.approval_applicable_to_current_inputs && (
            <div className="alert alert-warn" role="alert">
              <strong>Approval not applicable to current inputs:</strong> Plan v{plan.version} was
              previously approved, but it is either superseded or stale relative to current case
              inputs. Re-plan and re-approve before relying on it.
            </div>
          )}

          <div className="panel">
            <div className="panel-header">
              <div className="chip-row">
                <h3>
                  Implementation plan v{plan.version}
                </h3>
                <ReportDownload caseId={caseId} kind="plans" version={plan.version} />
                <a className="btn" href="#plan-review-actions">Review and approval</a>
                <StatusBadge status={plan.status} />
                {plan.is_current ? (
                  <span className="tag-chip">Current version</span>
                ) : (
                  <span className="tag-chip">Historical version</span>
                )}
                {plan.submitted_by &&
                  plan.latest_decision_by &&
                  plan.submitted_by === plan.latest_decision_by && (
                    <span className="badge badge-warn">
                      Self-{plan.latest_decision ?? "decided"} (same user)
                    </span>
                  )}
              </div>
            </div>

            <p className="planning-lead">{goal?.trim() || plan.plan_json.executive_summary}</p>

            <p className="muted">Gap Analysis v{plan.gap_matrix_version} · {plan.steps.length} implementation steps</p>

            <div style={{ marginTop: 10 }}>
              <TechnicalDetails
                label="Plan versions and source details"
                summary={formatTimestamp(plan.generated_at)}
              >
                <div
                  className="muted"
                  style={{
                    fontSize: 12,
                    display: "flex",
                    flexWrap: "wrap",
                    gap: 14,
                  }}
                >
                  <span title={plan.plan_content_hash}>
                    Plan content hash:{" "}
                    <span className="mono">{shortHash(plan.plan_content_hash)}</span>
                  </span>
                  <span title={plan.gap_input_fingerprint}>
                    Gap fingerprint:{" "}
                    <span className="mono">{shortHash(plan.gap_input_fingerprint)}</span>
                  </span>
                  <span>
                    Specs v{plan.service_spec_version} / CapMap v{plan.capability_map_version}
                  </span>
                  <span>{plan.primary_framework}</span>
                  <span>{plan.provider} / {plan.model_name}</span>
                  <span>{plan.prompt_template_id}@{plan.prompt_template_version}</span>
                  {plan.submitted_by && (
                    <span>
                      Submitted by: <span className="mono">{plan.submitted_by}</span> (
                      {formatTimestamp(plan.submitted_at)})
                    </span>
                  )}
                  {plan.latest_decision && plan.latest_decision_by && (
                    <span>
                      Latest decision ({plan.latest_decision.replaceAll("_", " ")}) by:{" "}
                      <span className="mono">{plan.latest_decision_by}</span>
                    </span>
                  )}
                </div>
              </TechnicalDetails>
            </div>

          </div>

          {plan.plan_json.open_questions.length > 0 && (
            <div className="panel" aria-label="Open Questions">
              <div className="panel-header">
                <h3>Open Questions &amp; Clarifications ({plan.plan_json.open_questions.length})</h3>
                <span className="tag-chip">Human clarification</span>
              </div>
              <div className="stack-sm">
                {plan.plan_json.open_questions.map((oq) => (
                  <div key={oq.question_id} className="plan-section-card">
                    <div className="chip-row" style={{ marginBottom: 4 }}>
                      <span className="mono" style={{ fontWeight: 700 }}>
                        {oq.question_id}
                      </span>
                      {oq.blocking ? (
                        <StatusBadge status="blocking" />
                      ) : (
                        <span className="tag-chip">Non-blocking</span>
                      )}
                      {oq.related_requirement_id && (
                        <span className="tag-chip mono">{oq.related_requirement_id}</span>
                      )}
                    </div>
                    <p style={{ margin: "4px 0", fontWeight: 600 }}>{oq.question}</p>
                    <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
                      Why needed: {oq.why_needed}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

          {plan.plan_json.plan_review && (
            <section className="panel" aria-labelledby="verified-plan-review">
              <h3 id="verified-plan-review">Investigations and deferrals</h3>
              <ul className="stack-sm">
                {plan.plan_json.plan_review.dispositions
                  .filter((entry) => entry.kind !== "implementation")
                  .map((entry) => (
                    <li key={entry.requirement_id}>
                      <strong>{{
                        investigation: "Investigation required",
                        deferral_proposed: "Deferral proposed",
                        deferred: "Human-approved deferral",
                        implementation: "Implementation",
                      }[entry.kind]}</strong>{" "}
                      <code>{entry.requirement_id}</code> — {entry.reason}
                      {entry.kind === "deferral_proposed" && canWrite && !isHistoricalOrStale && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={!canTriggerGenerate ||
                            gapMatrix?.input_fingerprint !== plan.gap_input_fingerprint}
                          onClick={() => generatePlanMutation.mutate({
                            humanDeferrals: [{ requirement_id: entry.requirement_id, reason: entry.reason }],
                            expectedGapFingerprint: plan.gap_input_fingerprint,
                          })}
                        >
                          Approve this deferral in a new plan
                        </button>
                      )}
                    </li>
                  ))}
              </ul>
              {plan.plan_json.plan_review.steps.length === 0 && (
                <p>Resolve the investigations to generate executable implementation steps.</p>
              )}
            </section>
          )}
          <div className="panel" id="plan-review-actions">
            <h3>Review and approval</h3>
            <PlanAIReviewHistory
              key={plan.id}
              caseId={caseId}
              workspaceId={selectedWorkspaceId}
              jobId={plan.created_by_job_id}
              summary={plan.plan_json.ai_review}
            />
            <ExecutionGovernanceStepper
              planStatus={plan.status}
              isStale={plan.is_stale}
              approvalApplicable={plan.approval_applicable_to_current_inputs}
            />

            {/* Governance Action Controls */}
            {canSubmitCurrentPlan && (
              <div className="review-confirm-box">
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 12,
                    flexWrap: "wrap",
                  }}
                >
                  <div>
                    <strong>Ready for review</strong>
                    <div className="muted" style={{ fontSize: 12.5 }}>
                      Send this version for approval.
                    </div>
                  </div>
                  {!confirmSubmitOpen && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={submitReviewMutation.isPending}
                      onClick={() => setConfirmSubmitOpen(true)}
                    >
                      <Send size={14} />
                      {plan.status === "changes_requested"
                        ? "Resubmit for Review"
                        : "Submit for Review"}
                    </button>
                  )}
                </div>

                {confirmSubmitOpen && (
                  <div className="stack-sm" style={{ marginTop: 12 }}>
                    <div className="field" style={{ margin: 0 }}>
                      <label htmlFor="submit-review-note">
                        Submission note (optional)
                      </label>
                      <input
                        id="submit-review-note"
                        className="input"
                        type="text"
                        placeholder="Optional context for reviewers…"
                        value={submitNote}
                        onChange={(e) => setSubmitNote(e.target.value)}
                      />
                    </div>
                    {submitReviewMutation.isError && (
                      <ErrorBanner message={getErrorMessage(submitReviewMutation.error)} />
                    )}
                    <div className="action-row">
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={submitReviewMutation.isPending}
                        onClick={() =>
                          submitReviewMutation.mutate({
                            version: plan.version,
                            note: submitNote,
                          })
                        }
                      >
                        {submitReviewMutation.isPending
                          ? "Submitting…"
                          : `Confirm Submit Plan v${plan.version}`}
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={submitReviewMutation.isPending}
                        onClick={() => setConfirmSubmitOpen(false)}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}

            {canDecideCurrentPlan && (
              <div className="review-confirm-box">
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    flexWrap: "wrap",
                    gap: 10,
                  }}
                >
                  <div>
                    <strong>Human Approval Decision Required</strong>
                    <div className="muted" style={{ fontSize: 12.5 }}>
                      Bound to Plan v{plan.version} content hash{" "}
                      <span className="mono">{shortHash(plan.plan_content_hash)}</span> and
                      GapMatrix fingerprint{" "}
                      <span className="mono">{shortHash(plan.gap_input_fingerprint)}</span>.
                    </div>
                  </div>
                  <div className="action-row">
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={recordDecisionMutation.isPending}
                      onClick={() => {
                        setDecisionMode("approved");
                        setDecisionValidationError(null);
                      }}
                    >
                      <CheckCircle2 size={14} /> Approve Plan
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={recordDecisionMutation.isPending}
                      onClick={() => {
                        setDecisionMode("changes_requested");
                        setDecisionValidationError(null);
                      }}
                    >
                      Request Changes
                    </button>
                    <button
                      type="button"
                      className="btn btn-danger"
                      disabled={recordDecisionMutation.isPending}
                      onClick={() => {
                        setDecisionMode("rejected");
                        setDecisionValidationError(null);
                      }}
                    >
                      <XCircle size={14} /> Reject Plan
                    </button>
                  </div>
                </div>

                {decisionMode && (
                  <div className="stack-sm" style={{ marginTop: 12 }}>
                    <div className="alert alert-info">
                      Confirming{" "}
                      <strong>{decisionMode.replaceAll("_", " ").toUpperCase()}</strong> for Plan v
                      {plan.version} (hash{" "}
                      <span className="mono">{shortHash(plan.plan_content_hash)}</span>, gap
                      fingerprint{" "}
                      <span className="mono">{shortHash(plan.gap_input_fingerprint)}</span>).
                    </div>

                    <div className="field" style={{ margin: 0 }}>
                      <label htmlFor="decision-reason-input">
                        {decisionMode === "approved"
                          ? "Approval note (optional)"
                          : "Decision reason (required)"}
                      </label>
                      <textarea
                        id="decision-reason-input"
                        className="textarea"
                        rows={3}
                        placeholder={
                          decisionMode === "approved"
                            ? "Optional approval notes or sign-off checklist remarks…"
                            : "Explain required changes or why the plan is rejected…"
                        }
                        value={decisionReason}
                        onChange={(e) => {
                          setDecisionReason(e.target.value);
                          if (decisionValidationError) setDecisionValidationError(null);
                        }}
                      />
                    </div>

                    {decisionMode === "changes_requested" && (
                      <div className="stack-sm">
                        <div
                          style={{
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                          }}
                        >
                          <strong style={{ fontSize: 12.5 }}>
                            Optional per-step feedback ({stepComments.length})
                          </strong>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              setStepComments((prev) => [
                                ...prev,
                                {
                                  step_id: plan.steps[0]?.step_id ?? "",
                                  comment: "",
                                },
                              ])
                            }
                          >
                            <Plus size={12} /> Add Step Comment
                          </button>
                        </div>

                        {stepComments.map((row, idx) => (
                          <div
                            key={idx}
                            style={{
                              display: "grid",
                              gridTemplateColumns: "minmax(140px, 220px) 1fr auto",
                              gap: 8,
                              alignItems: "center",
                            }}
                          >
                            <select
                              aria-label={`Step selector for comment ${idx + 1}`}
                              className="select"
                              value={row.step_id}
                              onChange={(e) =>
                                setStepComments((prev) =>
                                  prev.map((item, i) =>
                                    i === idx ? { ...item, step_id: e.target.value } : item,
                                  ),
                                )
                              }
                            >
                              {plan.steps.map((s) => (
                                <option key={s.step_id} value={s.step_id}>
                                  {s.step_id} — {s.title}
                                </option>
                              ))}
                            </select>
                            <input
                              aria-label={`Step comment ${idx + 1}`}
                              type="text"
                              className="input"
                              placeholder="Specific revision needed on this step…"
                              value={row.comment}
                              onChange={(e) =>
                                setStepComments((prev) =>
                                  prev.map((item, i) =>
                                    i === idx ? { ...item, comment: e.target.value } : item,
                                  ),
                                )
                              }
                            />
                            <button
                              type="button"
                              className="btn btn-sm"
                              aria-label={`Remove step comment ${idx + 1}`}
                              onClick={() =>
                                setStepComments((prev) => prev.filter((_, i) => i !== idx))
                              }
                            >
                              <Trash2 size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}

                    {decisionValidationError && (
                      <div className="alert alert-error" role="alert">
                        {decisionValidationError}
                      </div>
                    )}
                    {recordDecisionMutation.isError && (
                      <ErrorBanner message={getErrorMessage(recordDecisionMutation.error)} />
                    )}

                    <div className="action-row">
                      <button
                        type="button"
                        className={
                          decisionMode === "rejected" ? "btn btn-danger" : "btn btn-primary"
                        }
                        disabled={recordDecisionMutation.isPending}
                        onClick={handleConfirmDecision}
                      >
                        {recordDecisionMutation.isPending
                          ? "Recording Decision…"
                          : `Confirm ${decisionMode.replaceAll("_", " ")}`}
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={recordDecisionMutation.isPending}
                        onClick={() => {
                          setDecisionMode(null);
                          setDecisionValidationError(null);
                        }}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Sections 1, 2 & 15: Summaries & Qualified Complexity Estimate */}
          {/* Section 7: Ordered API Integration Steps (DAG) */}
          <div className="panel">
            <div className="panel-header">
              <h3>Implementation steps</h3>
            </div>
            {plan.steps.length === 0 && <p>No patchable implementation steps were saved.</p>}
            {plan.plan_json.plan_review?.analysis_notes?.length ? <details className="planning-disclosure">
              <summary>{plan.plan_json.plan_review.analysis_notes[0]}</summary>
              {plan.plan_json.plan_review.analysis_notes.slice(1).map((note, i) => <p key={i}>{note}</p>)}
            </details> : null}
            {plan.steps.length > 1 && <nav aria-label="Jump to implementation step">
              <ol>{plan.steps.map(s => <li key={s.id}><a href={"#plan-" + s.step_id}>
                {Array.from(new Set(Object.values(plan.plan_json.plan_review?.steps
                  .find(entry => entry.step_id === s.step_id)?.guidance ?? {})
                  .map(guide => guide.operation))).join(", ")} {s.step_id} · {s.title}</a></li>)}</ol>
            </nav>}
            <div className="implementation-roadmap">
              {plan.steps.map((step) => {
                const verified = plan.plan_json.plan_review?.steps.find((entry) => entry.step_id === step.step_id);
                return (
                <article key={step.id} id={"plan-" + step.step_id} tabIndex={-1} className="plan-step-card" aria-label={`Plan step ${step.step_id}`}>
                  <div className="chip-row">
                    <span className="mono">Step {step.step_order}</span>
                    {step.depends_on_json.map((dep) => (
                      <span key={dep} className="planning-dependency">
                        After {plan.steps.find((s) => s.step_id === dep)?.title ?? dep}
                      </span>
                    ))}
                  </div>
                  {verified?.guidance && <div className="muted">
                    {Array.from(new Set(Object.values(verified.guidance).map(guide => guide.operation))).join(", ")}
                    {" · "}{Array.from(new Set(verified.scope.map(ref => ref.file_path))).join(", ")}
                  </div>}
                  <h4>{step.title}</h4>
                  <details className="planning-disclosure">
                    <summary>{step.step_id} file scope and behavior checks</summary>
                    <p>{step.description}</p>
                    {Object.entries(verified?.guidance ?? {}).map(([id, guide]) => (
                      <section key={id} aria-label={`Developer guidance for ${id}`}>
                        <strong>{id} · {guide.operation}</strong>
                        <p>{guide.current.join(" · ")}</p>
                        {guide.source_lines?.length ? <>
                          <strong>Existing PHP mappings</strong>
                          <pre><code>{guide.source_lines.join("\n")}</code></pre>
                        </> : null}
                        <p>Related code · {guide.related.join(" · ")}</p>
                        {guide.examples.length > 0 && <>
                          <strong>Proposed mapping · verify the input source</strong>
                          <pre><code>{guide.examples.join("\n")}</code></pre>
                        </>}
                        <p>{guide.authentication}</p>
                        {guide.request_examples?.length ? <>
                          <strong>Proposed JSON fragments for separate requests</strong>
                          <pre><code>{guide.request_examples.join("\n")}</code></pre>
                        </> : null}
                        <p>{guide.responses.join(" · ")}</p>
                        <ul>{guide.testing.map((note, index) => <li key={index}>{note}</li>)}</ul>
                      </section>
                    ))}
                    {verified && (
                      <ul aria-label="Verified symbol scope and behavior checks">
                        {verified.scope.map((entry) => (
                          <li key={`${entry.requirement_id}-${entry.file_path}-${entry.symbol}`}>
                            {entry.action === "create" ? "Create" : "Modify"}{" "}
                            <code>{entry.file_path}</code> · <code>{entry.symbol}</code>
                          </li>
                        ))}
                        {verified.checks.map((check) => (
                          <li key={check.requirement_id}>{check.scenario} {check.expected_result}</li>
                        ))}
                        {verified.supporting_tests?.map((test) => (
                          <li key={test.file_path}>
                            <strong>Supporting test</strong>{" "}
                            {test.action === "create" ? "Create" : "Modify"}{" "}
                            <code>{test.file_path}</code> · <code>{test.test_class}</code>
                            <p>{test.requirement_id} · {test.reason}</p>
                            <ul>
                              {test.test_methods.map((method) => (
                                <li key={method}><code>{method}</code> · {test.acceptance_by_method[method]}</li>
                              ))}
                            </ul>
                          </li>
                        ))}
                      </ul>
                    )}
                    {step.acceptance_criteria_json.filter((criterion) =>
                      !verified?.checks.some((check) => check.expected_result === criterion)
                        && !verified?.supporting_tests?.some((test) =>
                          Object.values(test.acceptance_by_method).includes(criterion))
                    ).length > 0 && (
                      <ul aria-label="Acceptance criteria">
                        {step.acceptance_criteria_json.filter((criterion) =>
                          !verified?.checks.some((check) => check.expected_result === criterion)
                            && !verified?.supporting_tests?.some((test) =>
                              Object.values(test.acceptance_by_method).includes(criterion))
                        ).map((criterion, idx) => <li key={idx}>{criterion}</li>)}
                      </ul>
                    )}
                    <EpistemicBadge status={step.epistemic_status} />
                    {step.target_requirement_ids_json.length > 0 && (
                      <div className="chip-row" style={{ marginBottom: 6 }}>
                        <span className="muted" style={{ fontSize: 12 }}>
                          Requirements:
                        </span>
                        {step.target_requirement_ids_json.map((reqId) => (
                          <span key={reqId} className="tag-chip mono">
                            {reqId}
                          </span>
                        ))}
                      </div>
                    )}

                    {step.affected_files_json.length > 0 && (
                      <div className="muted" style={{ fontSize: 12.5, marginBottom: 6 }}>
                        <strong>Affected files:</strong>{" "}
                        <span className="mono">{step.affected_files_json.join(", ")}</span>
                      </div>
                    )}

                    {step.doc_source_ids_json.length > 0 && (
                      <div className="chip-row" style={{ marginTop: 8 }}>
                        <span className="muted" style={{ fontSize: 12 }}>
                          Doc references:
                        </span>
                        {step.doc_source_ids_json.map((srcId) => renderDocSourceChip(srcId))}
                      </div>
                    )}
                  </details>
                </article>
                );
              })}
            </div>
          </div>

          <div className="panel">
            <div className="panel-header">
              <h3>Current application and effort</h3>
            </div>
            <div className="evidence-box" style={{ marginBottom: 12 }}>
              <div className="chip-row">
                <strong>Estimated effort</strong>
                <span className="tag-chip">
                  Level: {plan.plan_json.complexity_estimate.level.replaceAll("_", " ")}
                </span>
                <span className="tag-chip">
                  Range: {plan.plan_json.complexity_estimate.estimated_person_days_range}
                </span>
                <span className="tag-chip">Advisory Estimate Only</span>
              </div>
              <p className="muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                {plan.plan_json.complexity_estimate.estimate_disclaimer}
              </p>
            </div>
            <details>
              <summary style={{ cursor: "pointer", fontWeight: 600 }}>
                What the application supports today
              </summary>
              {goal?.trim() && <p>{plan.plan_json.executive_summary}</p>}
              <p style={{ margin: "8px 0 0" }}>{plan.plan_json.current_capabilities_summary}</p>
            </details>
          </div>

          {/* Section 3: Identified Gaps Summary */}
          <div className="panel">
            <details open>
              <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 15 }}>
                Requirements covered by this plan ({plan.plan_json.identified_gaps_summary.length})
              </summary>
              <div className="stack-sm" style={{ marginTop: 10 }}>
                {plan.plan_json.identified_gaps_summary.map((gap) => (
                  <div key={gap.requirement_id} className="plan-section-card">
                    <div className="chip-row" style={{ marginBottom: 4 }}>
                      <span className="mono" style={{ fontWeight: 700 }}>
                        {gap.requirement_id}
                      </span>
                      <StatusBadge status={gap.deterministic_status} />
                      <EpistemicBadge status={gap.epistemic_status} />
                    </div>
                    <p style={{ margin: 0 }}>{gap.planning_note}</p>
                  </div>
                ))}
              </div>
            </details>
          </div>

          {/* Sections 4, 5, 6: Architecture, Existing Refs & Proposed File Changes */}
          <div className="panel">
            <details open>
              <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 15 }}>
                4–6. Architecture &amp; Repository File Plan
              </summary>
              <div className="stack" style={{ marginTop: 12 }}>
                <div>
                  <h4>4. Architecture Changes ({plan.plan_json.architecture_changes.length})</h4>
                  {plan.plan_json.architecture_changes.length === 0 ? (
                    <p className="muted">No structural architecture changes proposed.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.architecture_changes.map((arch, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <strong>{arch.title}</strong>
                            <EpistemicBadge status={arch.epistemic_status} />
                            {arch.requirement_ids.map((id) => (
                              <span key={id} className="tag-chip mono">
                                {id}
                              </span>
                            ))}
                          </div>
                          <p style={{ margin: "4px 0" }}>{arch.rationale}</p>
                          {arch.code_files.length > 0 && (
                            <div className="muted" style={{ fontSize: 12 }}>
                              Code files: <span className="mono">{arch.code_files.join(", ")}</span>
                            </div>
                          )}
                          {arch.doc_source_ids.length > 0 && (
                            <div className="chip-row" style={{ marginTop: 6 }}>
                              {arch.doc_source_ids.map((srcId) => renderDocSourceChip(srcId))}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <h4>
                    5. Existing Files to Reference ({plan.plan_json.existing_files_to_reference.length})
                  </h4>
                  {plan.plan_json.existing_files_to_reference.length === 0 ? (
                    <p className="muted">No existing PHP reference files listed.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.existing_files_to_reference.map((ref, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row">
                            <span className="badge badge-success">Confirmed in Repository</span>
                            <span className="mono" style={{ fontWeight: 700 }}>
                              {ref.file_path}
                            </span>
                            <span className="tag-chip">{ref.role}</span>
                          </div>
                          <p className="muted" style={{ margin: "4px 0 0", fontSize: 12.5 }}>
                            {ref.reason}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <h4>
                    6. Proposed File Changes ({plan.plan_json.proposed_file_changes.length})
                  </h4>
                  {plan.plan_json.proposed_file_changes.length === 0 ? (
                    <p className="muted">No proposed file edits recorded.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.proposed_file_changes.map((chg, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <span
                              className={`badge ${
                                chg.action === "create" ? "badge-info" : "badge-warn"
                              }`}
                            >
                              {chg.action === "create" ? "Proposed New File" : `Proposed ${chg.action}`}
                            </span>
                            <span className="mono" style={{ fontWeight: 700 }}>
                              {chg.file_path}
                            </span>
                            <span className="tag-chip">{chg.component_role}</span>
                            <EpistemicBadge status={chg.epistemic_status} />
                          </div>
                          <p style={{ margin: "4px 0 0" }}>{chg.summary}</p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </details>
          </div>

          {/* Sections 8, 9, 10, 11: Auth, Mappings, Errors & Database (collapsed technical details) */}
          <div className="panel">
            <details>
              <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 15 }}>
                8–11. Technical Specifications: Security, Mappings, Retries &amp; Database Changes
              </summary>
              <div className="stack" style={{ marginTop: 12 }}>
                <div>
                  <h4>
                    8. Auth &amp; Security Requirements (
                    {plan.plan_json.auth_and_security_requirements.length})
                  </h4>
                  {plan.plan_json.auth_and_security_requirements.length === 0 ? (
                    <p className="muted">No auth/security items specified.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.auth_and_security_requirements.map((sec, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <span className="mono" style={{ fontWeight: 700 }}>
                              {sec.requirement_id}
                            </span>
                            <span className="tag-chip">{sec.mechanism}</span>
                            <EpistemicBadge status={sec.epistemic_status} />
                          </div>
                          <p style={{ margin: "4px 0" }}>{sec.implementation_notes}</p>
                          {sec.config_keys_only.length > 0 && (
                            <div className="muted" style={{ fontSize: 12 }}>
                              Config keys (names only):{" "}
                              <span className="mono">{sec.config_keys_only.join(", ")}</span>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <h4>
                    9. Request / Response Mappings (
                    {plan.plan_json.request_response_mappings.length})
                  </h4>
                  {plan.plan_json.request_response_mappings.length === 0 ? (
                    <p className="muted">No endpoint mappings listed.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.request_response_mappings.map((mapping, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <span className="mono" style={{ fontWeight: 700 }}>
                              {mapping.method} {mapping.path}
                            </span>
                            <span className="tag-chip mono">{mapping.requirement_id}</span>
                            <EpistemicBadge status={mapping.epistemic_status} />
                          </div>
                          <p style={{ margin: "4px 0" }}>{mapping.mapping_notes}</p>
                          <div className="muted" style={{ fontSize: 12 }}>
                            Request fields:{" "}
                            <span className="mono">
                              {mapping.request_fields.join(", ") || "none"}
                            </span>{" "}
                            · Response fields:{" "}
                            <span className="mono">
                              {mapping.response_fields.join(", ") || "none"}
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <h4>
                    10. Error Handling &amp; Retries (
                    {plan.plan_json.error_handling_and_retries.length})
                  </h4>
                  {plan.plan_json.error_handling_and_retries.length === 0 ? (
                    <p className="muted">No retry/error items specified.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.error_handling_and_retries.map((err, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <strong>{err.scope}</strong>
                            <EpistemicBadge status={err.epistemic_status} />
                            {err.status_codes.map((code) => (
                              <span key={code} className="tag-chip mono">
                                {code}
                              </span>
                            ))}
                          </div>
                          <p style={{ margin: "4px 0" }}>
                            <strong>Retry policy:</strong> {err.retry_policy}
                          </p>
                          <p style={{ margin: 0 }}>
                            <strong>Idempotency strategy:</strong> {err.idempotency_strategy}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <h4>11. Database Changes ({plan.plan_json.database_changes.length})</h4>
                  {plan.plan_json.database_changes.length === 0 ? (
                    <p className="muted">No database changes proposed.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.database_changes.map((db, idx) => (
                        <div key={idx} className="plan-section-card">
                          <div className="chip-row" style={{ marginBottom: 4 }}>
                            <span className="tag-chip">{db.change_type.replaceAll("_", " ")}</span>
                            <span className="mono">{db.target}</span>
                            <EpistemicBadge status={db.epistemic_status} />
                          </div>
                          <p style={{ margin: 0 }}>{db.reason}</p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </details>
          </div>

          {/* Sections 12 & 13: Testing Strategy & Risks (collapsed technical details) */}
          <div className="panel">
            <details>
              <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 15 }}>
                12–13. Verification Strategy &amp; Technical Risks
              </summary>
              <div className="grid-2" style={{ marginTop: 12 }}>
                <div className="plan-section-card">
                  <h4>12. Testing Strategy</h4>
                  <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
                    Runner:{" "}
                    <span className="mono">
                      {plan.plan_json.testing_strategy.framework_test_runner}
                    </span>
                  </div>
                  <div className="stack-sm" style={{ fontSize: 12.5 }}>
                    <div>
                      <strong>Unit tests:</strong>{" "}
                      {plan.plan_json.testing_strategy.unit_tests.join("; ") || "None"}
                    </div>
                    <div>
                      <strong>Mock integration tests:</strong>{" "}
                      {plan.plan_json.testing_strategy.mock_integration_tests.join("; ") || "None"}
                    </div>
                    <div>
                      <strong>Contract checks:</strong>{" "}
                      {plan.plan_json.testing_strategy.contract_checks.join("; ") || "None"}
                    </div>
                    <div>
                      <strong>Regression scope:</strong>{" "}
                      {plan.plan_json.testing_strategy.regression_scope.join("; ") || "None"}
                    </div>
                  </div>
                </div>

                <div className="plan-section-card">
                  <h4>
                    13. Risks &amp; Dependencies ({plan.plan_json.risks_and_dependencies.length})
                  </h4>
                  {plan.plan_json.risks_and_dependencies.length === 0 ? (
                    <p className="muted">No specific risks recorded.</p>
                  ) : (
                    <div className="stack-sm">
                      {plan.plan_json.risks_and_dependencies.map((risk, idx) => (
                        <div key={idx} style={{ fontSize: 12.5 }}>
                          <div className="chip-row">
                            <StatusBadge status={risk.severity} />
                            <strong>{risk.risk}</strong>
                          </div>
                          <div className="muted">Mitigation: {risk.mitigation}</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </details>
          </div>

          {/* Immutable Approval History Ledger */}
          <div className="panel" aria-label="Approval History Ledger">
            <div className="panel-header">
              <div className="action-row">
                <ShieldCheck size={18} />
                <h3>Immutable Approval Ledger (v{plan.version})</h3>
              </div>
              <span className="tag-chip">Append-only audit records</span>
            </div>

            {approvalsLedger.length === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No formal approval, change-request, or rejection decisions have been recorded for
                Plan v{plan.version} yet.
              </p>
            ) : (
              <div className="stack">
                {approvalsLedger.map((entry) => {
                  const isSelfApproved =
                    Boolean(entry.submitted_by) && entry.submitted_by === entry.decided_by;
                  return (
                    <div
                      key={entry.id}
                      className={`plan-approval-card ${
                        entry.applicable_to_current_inputs
                          ? "is-applicable"
                          : "is-non-applicable"
                      }`}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          flexWrap: "wrap",
                        }}
                      >
                        <div className="chip-row">
                          <span className="mono" style={{ fontWeight: 700 }}>
                            Plan v{entry.plan_version}
                          </span>
                          <StatusBadge status={entry.decision} />
                          {isSelfApproved && (
                            <span className="badge badge-warn">
                              Self-approved (same user)
                            </span>
                          )}
                          <span className="tag-chip">
                            {entry.applicable_to_current_inputs
                              ? "Applicable to current inputs"
                              : "Not applicable to current inputs"}
                          </span>
                        </div>
                        <span className="muted" style={{ fontSize: 12 }}>
                          {formatTimestamp(entry.decided_at)}
                        </span>
                      </div>

                      {entry.decision_reason && (
                        <p style={{ margin: "8px 0 4px" }}>{entry.decision_reason}</p>
                      )}

                      {entry.step_comments_json.length > 0 && (
                        <div style={{ marginTop: 6, fontSize: 12.5 }}>
                          <strong>Step comments:</strong>
                          <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                            {entry.step_comments_json.map((sc, idx) => (
                              <li key={idx}>
                                <span className="mono">{sc.step_id}</span>: {sc.comment}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <div style={{ marginTop: 8 }}>
                        <TechnicalDetails
                          label="Cryptographic Approval Binding"
                          summary={`Digest ${shortHash(entry.approval_digest)} · Decided by ${entry.decided_by}`}
                        >
                          <div
                            className="muted"
                            style={{
                              fontSize: 11.5,
                              display: "flex",
                              flexWrap: "wrap",
                              gap: 12,
                            }}
                          >
                            <span>
                              Decided by: <span className="mono">{entry.decided_by}</span>
                            </span>
                            {entry.submitted_by && (
                              <span>
                                Submitted by: <span className="mono">{entry.submitted_by}</span>
                              </span>
                            )}
                            <span title={entry.approval_digest}>
                              Digest: <span className="mono">{shortHash(entry.approval_digest)}</span>
                            </span>
                            <span title={entry.plan_content_hash}>
                              Content hash:{" "}
                              <span className="mono">{shortHash(entry.plan_content_hash)}</span>
                            </span>
                            <span title={entry.gap_input_fingerprint}>
                              Gap fingerprint:{" "}
                              <span className="mono">{shortHash(entry.gap_input_fingerprint)}</span>
                            </span>
                          </div>
                        </TechnicalDetails>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <TechnicalDetails
            label="Technical Details & IntegrationPlan Raw JSON"
            summary={`Plan v${plan.version} structured AI draft`}
            jsonData={plan.plan_json}
            jsonTitle={`IntegrationPlan v${plan.version} Raw JSON`}
          />
        </>
      )}
    </div>
  );
}
