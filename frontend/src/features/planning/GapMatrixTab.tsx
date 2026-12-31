import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, FileText, FolderGit2, GitCompare, Play, Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { OutboundEvidence } from "./OutboundEvidence";
import { getServiceSpec, listDocumentation } from "../../api/documentation";
import { getJob, listJobs } from "../../api/jobs";
import { enqueueGapAnalysis, enqueuePlanGeneration, getGapMatrix } from "../../api/planning";
import { getCapabilityMap } from "../../api/repository";
import { useAuth } from "../../auth/AuthContext";
import { EmptyState } from "../../components/ui/EmptyState";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { TableSkeleton } from "../../components/ui/LoadingSkeleton";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { StatusSummary } from "../../components/ui/StatusSummary";
import { TechnicalDetails } from "../../components/ui/TechnicalDetails";
import {
  DECISION_GROUPS_ORDER,
  groupItemsByDecision,
  mapGapStatusToDecision,
  summarizeDecisionCounts,
  type GapDecisionCategory,
} from "./gapDecisionAdapter";
import type {
  DocumentationListResponse,
  FactConfidence,
  GapItem,
  GapMatrixResponse,
  GapStatus,
  Job,
  RequirementCategory,
} from "../../types/api";
import {
  extractJobErrorDetail,
  formatTimestamp,
  GAP_STATUS_OPTIONS,
  getErrorMessage,
  isNotFoundError,
  newPlanningIdempotencyKey,
  shortHash,
} from "./planningUtils";

interface GapMatrixTabProps {
  caseId: string;
  designGapId?: string;
  onNavigateTab?: (
    tab: "documentation" | "repository" | "plans",
    options?: { sourceId?: string | null },
  ) => void;
}

const PAGE_SIZE = 200;

import { KeyFindings } from "../../components/ui/KeyFindings";
import { ReportDownload } from "./ReportDownload";

export function GapMatrixTab({ caseId, onNavigateTab, designGapId }: GapMatrixTabProps) {
  const { canWrite, selectedWorkspaceId } = useAuth();
  const queryClient = useQueryClient();

  const [searchQuery, setSearchQuery] = useState("");
  const [decisionFilter, setDecisionFilter] = useState<GapDecisionCategory | "all">("all");
  const [operationFilter, setOperationFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<GapStatus | "all">("all");
  const [categoryFilter, setCategoryFilter] = useState<RequirementCategory | "all">("all");
  const [confidenceFilter, setConfidenceFilter] = useState<FactConfidence | "all">("all");
  const [pageOffset, setPageOffset] = useState(0);
  const [feedback, setFeedback] = useState<string | null>(null);

  const trackedJobIdRef = useRef<string | null>(null);
  const handledTerminalKeyRef = useRef<string | null>(null);

  const specQuery = useQuery({
    queryKey: ["service-spec", selectedWorkspaceId, caseId],
    queryFn: async () => {
      try {
        return await getServiceSpec(caseId);
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    retry: false,
  });

  const capMapQuery = useQuery({
    queryKey: ["capability-map", selectedWorkspaceId, caseId],
    queryFn: async () => {
      try {
        return await getCapabilityMap(caseId);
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

  const matrixQuery = useQuery<GapMatrixResponse | null>({
    queryKey: [
      "gap-matrix",
      selectedWorkspaceId,
      caseId,
      statusFilter === "all" ? "all" : statusFilter,
      pageOffset,
    ],
    queryFn: async () => {
      try {
        return await getGapMatrix(caseId, {
          status: statusFilter === "all" ? undefined : statusFilter,
          limit: PAGE_SIZE,
          offset: pageOffset,
        });
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    retry: false,
  });

  const jobsQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, jobType: "analyse_gaps" }],
    queryFn: () => listJobs({ caseId, jobType: "analyse_gaps", limit: 10, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
    refetchInterval: (query) => {
      const jobs = (query.state.data?.items ?? []) as Job[];
      const hasActive = jobs.some(
        (j) =>
          j.job_type === "analyse_gaps" &&
          (j.status === "queued" || j.status === "running"),
      );
      return hasActive ? 1500 : false;
    },
  });

  const gapJobs = useMemo(
    () => (jobsQuery.data?.items ?? []).filter((j) => j.job_type === "analyse_gaps"),
    [jobsQuery.data],
  );
  const activeGapJob = useMemo(
    () => gapJobs.find((j) => j.status === "queued" || j.status === "running") ?? null,
    [gapJobs],
  );
  const latestGapJob = gapJobs[0] ?? null;

  useEffect(() => {
    if (activeGapJob) {
      trackedJobIdRef.current = activeGapJob.id;
    }
  }, [activeGapJob]);

  useEffect(() => {
    if (!latestGapJob) return;
    if (latestGapJob.status !== "succeeded" && latestGapJob.status !== "failed") return;
    const isTracked =
      trackedJobIdRef.current === latestGapJob.id || trackedJobIdRef.current === null;
    if (!isTracked) return;

    const terminalKey = `${latestGapJob.id}:${latestGapJob.status}`;
    if (handledTerminalKeyRef.current === terminalKey) return;
    handledTerminalKeyRef.current = terminalKey;
    trackedJobIdRef.current = null;

    if (latestGapJob.status === "succeeded") {
      setFeedback("Gap analysis is ready.");
      void queryClient.invalidateQueries({
        queryKey: ["gap-matrix", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["plans", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["plan-detail", selectedWorkspaceId, caseId],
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
  }, [caseId, latestGapJob, queryClient, selectedWorkspaceId]);

  // Only a click in this workspace can chain the two jobs. Never resume from job history.
  const pairedRun = useRef<AbortController | null>(null);
  useEffect(() => () => pairedRun.current?.abort(), [caseId, selectedWorkspaceId, canWrite]);
  const pair = useMutation({
    retry: false,
    mutationFn: async () => {
      const controller = new AbortController();
      pairedRun.current = controller;
      const { signal } = controller;
      setFeedback(null);
      const gap = await enqueueGapAnalysis(caseId, newPlanningIdempotencyKey("gap-analysis"));
      signal.throwIfAborted();
      trackedJobIdRef.current = gap.id;
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      let current = gap;
      for (let i = 0; i < 240 && ["queued", "running"].includes(current.status); i++) {
        await new Promise(resolve => setTimeout(resolve, 1500));
        signal.throwIfAborted();
        current = await getJob(gap.id);
        signal.throwIfAborted();
      }
      const fingerprint = current.result_json?.input_fingerprint;
      if (current.status !== "succeeded" || current.id !== gap.id ||
          current.case_id !== caseId || current.job_type !== "analyse_gaps" ||
          typeof fingerprint !== "string" || !/^[0-9a-f]{64}$/.test(fingerprint)) {
        throw new Error("No verified Gap Analysis result. Check Jobs before requesting a plan.");
      }
      await enqueuePlanGeneration(caseId, newPlanningIdempotencyKey("gen-plan"),
        { expectedGapFingerprint: fingerprint });
      signal.throwIfAborted();
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["gap-matrix", selectedWorkspaceId, caseId] });
      setFeedback("Gap Analysis saved. Plan generation queued.");
      onNavigateTab?.("plans");
    },
  });

  const runAnalysisMutation = useMutation({
    mutationFn: () =>
      enqueueGapAnalysis(caseId, newPlanningIdempotencyKey("gap-analysis")),
    onMutate: () => {
      setFeedback(null);
    },
    onSuccess: (job) => {
      trackedJobIdRef.current = job.id;
      setFeedback("Gap analysis queued.");
      void queryClient.invalidateQueries({
        queryKey: ["jobs", selectedWorkspaceId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["audit", selectedWorkspaceId, caseId],
      });
    },
  });

  const validDocSourceIds = useMemo(() => {
    const ids = new Set<string>();
    for (const src of docsQuery.data?.sources ?? []) {
      ids.add(src.id);
    }
    return ids;
  }, [docsQuery.data]);

  const matrix =
    matrixQuery.data && matrixQuery.data.matrix_json && matrixQuery.data.summary
      ? matrixQuery.data
      : null;
  const rawItems: GapItem[] = useMemo(
    () => matrix?.matrix_json.items ?? [],
    [matrix],
  );

  const availableCategories = useMemo(() => {
    const cats = new Set<RequirementCategory>();
    for (const item of rawItems) {
      cats.add(item.category);
    }
    return Array.from(cats).sort();
  }, [rawItems]);

  const documentedOperations = useMemo(() => Array.from(new Set(rawItems
    .filter((item) => item.category === "endpoint")
    .map((item) => item.service_spec_fact.fact_key))).sort(), [rawItems]);

  const operationById = useMemo(() => {
    const keys = [...documentedOperations].sort((a, b) => b.length - a.length);
    return new Map(rawItems.map((item) => {
        const fact = item.service_spec_fact;
        const path = fact.details_json.raw_path ?? fact.details_json.path;
        const method = fact.details_json.method;
        const operation = typeof method === "string" && typeof path === "string"
          ? `${method.toUpperCase()} ${path}`
          : keys.find((key) => fact.fact_key === key || fact.fact_key.startsWith(`${key} `));
        return [item.requirement_id, operation ?? "Shared requirements"] as const;
    }));
  }, [rawItems, documentedOperations]);

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return rawItems.filter((item) => {
      if (decisionFilter !== "all" && mapGapStatusToDecision(item.status).category !== decisionFilter) {
        return false;
      }
      if (statusFilter !== "all" && item.status !== statusFilter) return false;
      if (categoryFilter !== "all" && item.category !== categoryFilter) return false;
      if (confidenceFilter !== "all" && item.confidence !== confidenceFilter) return false;
      if (operationFilter && operationById.get(item.requirement_id) !== operationFilter) return false;
      if (!q) return true;
      const haystack = [
        item.requirement_id,
        item.requirement_description,
        item.explanation,
        item.recommended_next_action,
        item.service_spec_fact.summary,
        ...item.matched_capabilities.map((cap) => cap.symbol_or_path),
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [rawItems, searchQuery, decisionFilter, statusFilter, categoryFilter, confidenceFilter, operationFilter, operationById]);

  const decisionGroups = useMemo(() => {
    if (documentedOperations.length < 2) return groupItemsByDecision(filteredItems);
    const byOperation = new Map<string, typeof filteredItems>();
    for (const item of filteredItems) {
      const key = operationById.get(item.requirement_id) ?? "Shared requirements";
      if (!byOperation.has(key)) byOperation.set(key, []);
      byOperation.get(key)?.push(item);
    }
    return Array.from(byOperation, ([op, items]) => groupItemsByDecision(items).map(group => ({
      ...group, descriptor: { ...group.descriptor, label: op + " · " + group.descriptor.label },
    }))).flat();
  }, [filteredItems, documentedOperations, operationById]);

  const featuredFindings = useMemo(() => {
    const severity = { critical: 0, high: 1, medium: 2, low: 3 };
    const endpoints = rawItems.filter((item) => item.category === "endpoint");
    return [...(endpoints.length ? endpoints : rawItems)]
      .sort((a, b) => severity[a.risk_level] - severity[b.risk_level])
      .slice(0, 4)
      .map((item) => ({
        id: item.requirement_id,
        title: item.service_spec_fact.fact_key,
        detail: item.explanation,
        tone: item.status === "already_implemented" ? "success" as const
          : item.status === "conflicting_implementation" ? "danger" as const : "info" as const,
        action: item.recommended_next_action,
      }));
  }, [rawItems]);

  const hasFilters =
    searchQuery.trim().length > 0 ||
    Boolean(operationFilter) ||
    decisionFilter !== "all" ||
    statusFilter !== "all" ||
    categoryFilter !== "all" ||
    confidenceFilter !== "all";

  const prerequisitesReady = Boolean(specQuery.data && capMapQuery.data);
  const canRunAnalysis = canWrite && prerequisitesReady && !activeGapJob && !runAnalysisMutation.isPending && !pair.isPending;

  const latestFailedDetail =
    latestGapJob && latestGapJob.status === "failed"
      ? extractJobErrorDetail(latestGapJob.error_json) ?? "Gap analysis job failed."
      : null;

  return (
    <div className="stack planning-review">
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2>Gap Analysis</h2>
            <p className="muted" style={{ margin: "2px 0 0", fontSize: 13 }}>
              See which API requirements your application covers and what to build next.
            </p>
          </div>
          <div className="action-row">
            {canWrite && (
              <button type="button" className="btn" disabled={!canRunAnalysis}
                onClick={() => pair.mutate()}>
                {pair.isPending ? "Preparing reports…" : "Analyse gaps and generate AI plan"}
              </button>
            )}
            {onNavigateTab && matrix && (
              <button
                type="button"
                className="btn"
                onClick={() => onNavigateTab("plans")}
              >
                Go to Plan Review
              </button>
            )}
            {canWrite && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={!canRunAnalysis}
                onClick={() => runAnalysisMutation.mutate()}
              >
                <Play size={14} />
                {activeGapJob
                  ? `Analysing Gaps (${activeGapJob.status})…`
                  : matrix
                    ? "Re-run Gap Analysis"
                    : "Run Gap Analysis"}
              </button>
            )}
          </div>
        </div>

        {!canWrite && (
          <div className="alert alert-info" style={{ marginBottom: 12 }}>
            Read-only viewer role: you can inspect GapMatrix requirements and evidence, but only a
            developer or admin can trigger gap analysis.
          </div>
        )}

        {!specQuery.isLoading && !capMapQuery.isLoading && !prerequisitesReady && (
          <div className="alert alert-warn" style={{ marginBottom: 12 }}>
            <div>
              <strong>Prerequisites incomplete:</strong>{" "}
              {!specQuery.data && !capMapQuery.data
                ? "Unified ServiceSpec and PHP CapabilityMap are required before gap analysis can run."
                : !specQuery.data
                  ? "Unified ServiceSpec is not available yet — upload and analyse documentation first."
                  : "PHP CapabilityMap is not available yet — upload and analyse the PHP repository first."}
            </div>
            {onNavigateTab && (
              <div className="action-row" style={{ marginTop: 8 }}>
                {!specQuery.data && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => onNavigateTab("documentation")}
                  >
                    <FileText size={13} /> Go to Documentation
                  </button>
                )}
                {!capMapQuery.data && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => onNavigateTab("repository")}
                  >
                    <FolderGit2 size={13} /> Go to PHP Repository
                  </button>
                )}
              </div>
            )}
          </div>
        )}

        {pair.isPending && <p role="status">Keep this tab open until planning starts. This uses the configured AI provider.</p>}
        {pair.isError && <ErrorBanner message={getErrorMessage(pair.error)} />}
        {feedback && !pair.isError && !pair.isPending && <div className="alert alert-success">{feedback}</div>}
        {runAnalysisMutation.isError && (
          <ErrorBanner message={getErrorMessage(runAnalysisMutation.error)} />
        )}
        {latestFailedDetail && (
          <div className="alert alert-error">
            <strong>Last gap analysis job failed:</strong> {latestFailedDetail}
          </div>
        )}

        {activeGapJob && (
          <div className="alert alert-info" style={{ marginTop: 8 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <StatusBadge status={activeGapJob.status} />
              <span>
                Comparing API requirements with your application…
              </span>
            </div>
          </div>
        )}
      </div>

      {matrixQuery.isLoading && (
        <div className="panel">
          <TableSkeleton rows={4} />
        </div>
      )}

      {matrixQuery.isError && (
        <ErrorBanner message={getErrorMessage(matrixQuery.error)} />
      )}

      {!matrixQuery.isLoading && !matrixQuery.isError && !matrix && (
        <div className="panel">
          <EmptyState
            icon={<GitCompare size={28} />}
            title={
              statusFilter !== "all"
                ? `No GapMatrix items match status "${statusFilter.replaceAll("_", " ")}"`
                : "No GapMatrix generated yet"
            }
            description={
              statusFilter !== "all"
                ? "Clear the status filter to inspect all requirements in the current GapMatrix."
                : prerequisitesReady
                  ? "Run deterministic gap analysis to classify each documentation requirement against PHP code capabilities."
                  : "Complete documentation analysis and PHP repository analysis first."
            }
            action={
              statusFilter !== "all" ? (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setStatusFilter("all");
                    setPageOffset(0);
                  }}
                >
                  Clear Status Filter
                </button>
              ) : undefined
            }
          />
        </div>
      )}

      {matrix && (
        <>
          {matrix.analysis_status !== "valid" && (
            <div className="alert alert-warn" role="alert">
              <div style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
                <AlertTriangle size={16} style={{ marginTop: 2, flexShrink: 0 }} />
                <div>
                  <strong>
                    GapMatrix is {matrix.analysis_status.toUpperCase()} — upstream inputs changed.
                  </strong>{" "}
                  Documentation or repository analysis produced newer inputs since GapMatrix v
                  {matrix.version} was computed (fingerprint{" "}
                  <span className="mono">{shortHash(matrix.input_fingerprint)}</span>). Re-run gap
                  analysis before generating or approving a new IntegrationPlan.
                </div>
              </div>
            </div>
          )}

          <div className="panel">
            <div className="panel-header">
              <div className="action-row">
                <h3>Gap analysis v{matrix.version}</h3>
                {(matrix.saved_design_job_id || (matrix.saved_design_job_id === undefined &&
                  matrix.id === designGapId)) && matrix.analysis_status === "valid" && matrix.is_current &&
                  <>
                    <p>Design only · New work describes missing evidence in the uploaded snapshot.
                      Investigations identify what to verify before any edits.</p>
                    {onNavigateTab && <button className="btn btn-primary" type="button"
                      onClick={() => onNavigateTab("plans")}>Open saved design and reports</button>}
                  </>}
                <ReportDownload caseId={caseId} kind="gaps" version={matrix.version} />
              </div>
            </div>

            {!!matrix.review_notes?.length && <section className="panel-body">
              <strong>{matrix.review_notes[0]}</strong>
              {matrix.review_notes.length > 1 && <details><summary>Scope and open questions</summary>
                <ul>{matrix.review_notes.slice(1).map(note => <li key={note}>{note}</li>)}</ul>
              </details>}
            </section>}
            {(() => {
              const counts = summarizeDecisionCounts(matrix.summary);
              return (
                <div style={{ display: "grid", gap: 12 }}>
                  <StatusSummary
                    ariaLabel="Engineering decision summary"
                    items={[
                      {
                        label: "Needs correction",
                        value: counts.conflicts,
                        tone: counts.conflicts > 0 ? "danger" : "neutral",
                      },
                      {
                        label: "Needs checking",
                        value: counts.investigate,
                        tone: counts.investigate > 0 ? "warn" : "neutral",
                      },
                      {
                        label: "New work",
                        value: counts.createNew,
                        tone: counts.createNew > 0 ? "warn" : "neutral",
                      },
                      {
                        label: "Needs improvement",
                        value: counts.extendExisting,
                        tone: counts.extendExisting > 0 ? "info" : "neutral",
                      },
                      {
                        label: "Already covered",
                        value: counts.reuseConfirmed,
                        tone: counts.reuseConfirmed > 0 ? "success" : "neutral",
                      },
                      {
                        label: "Optional inputs",
                        value: matrix.matrix_json.summary.optional_unselected ?? 0,
                      },
                      {
                        label: "Total Requirements",
                        value: counts.total,
                      },
                    ]}
                  />

                  {featuredFindings.length > 0 && (
                    <KeyFindings title="Key findings in this view" items={featuredFindings} />
                  )}
                  <TechnicalDetails
                    label="Analysis versions and source details"
                    summary={formatTimestamp(matrix.matrix_json.generated_at)}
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
                      <span>API requirements v{matrix.service_spec_version}</span>
                      <span>Application analysis v{matrix.capability_map_version}</span>
                      <span>{matrix.primary_framework}</span>
                      <span>{matrix.engine_version} / {matrix.rules_version}</span>
                      <span title={matrix.input_fingerprint}>
                        Input fingerprint:{" "}
                        <span className="mono">{shortHash(matrix.input_fingerprint)}</span>
                      </span>
                      <span title={matrix.doc_bundle_hash}>
                        Doc bundle:{" "}
                        <span className="mono">{shortHash(matrix.doc_bundle_hash)}</span>
                      </span>
                      <span title={matrix.snapshot_hash}>
                        Repo snapshot:{" "}
                        <span className="mono">{shortHash(matrix.snapshot_hash)}</span>
                      </span>
                      <span>Generated: {formatTimestamp(matrix.matrix_json.generated_at)}</span>
                    </div>
                  </TechnicalDetails>
                </div>
              );
            })()}

            {(matrix.matrix_json.unresolved_doc_conflicts.length > 0 ||
              matrix.matrix_json.unknown_spec_fields.length > 0 ||
              matrix.matrix_json.coverage_limitations.length > 0) && (
              <details style={{ marginTop: 12 }}>
                <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: 13 }}>
                  Coverage Limitations, Unknown Fields &amp; Unresolved Doc Conflicts (
                  {matrix.matrix_json.coverage_limitations.length +
                    matrix.matrix_json.unknown_spec_fields.length +
                    matrix.matrix_json.unresolved_doc_conflicts.length}
                  )
                </summary>
                <div className="stack-sm" style={{ marginTop: 8 }}>
                  {matrix.matrix_json.coverage_limitations.length > 0 && (
                    <div>
                      <strong>Coverage limitations:</strong>
                      <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                        {matrix.matrix_json.coverage_limitations.map((item, idx) => (
                          <li key={idx}>{item}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {matrix.matrix_json.unknown_spec_fields.length > 0 && (
                    <div>
                      <strong>Unknown ServiceSpec fields:</strong>{" "}
                      <span className="mono">
                        {matrix.matrix_json.unknown_spec_fields.join(", ")}
                      </span>
                    </div>
                  )}
                  {matrix.matrix_json.unresolved_doc_conflicts.length > 0 && (
                    <div>
                      <strong>Unresolved documentation conflicts:</strong>
                      <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                        {matrix.matrix_json.unresolved_doc_conflicts.map((conflict, idx) => (
                          <li key={idx}>
                            <span className="mono">{conflict.field_path}</span>:{" "}
                            {conflict.summary} ({conflict.resolution_status.replaceAll("_", " ")})
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </details>
            )}
          </div>

          <div className="panel">
            {documentedOperations.length > 0 && (
              <div className="documented-operation">
                <label htmlFor="gap-operation-filter">Documented operation</label>
                <select
                  id="gap-operation-filter"
                  className="select mono"
                  value={operationFilter}
                  onChange={(event) => {
                    setOperationFilter(event.target.value);
                    setPageOffset(0);
                  }}
                >
                  <option value="">All requirements</option>
                  {documentedOperations.map((key) => <option key={key} value={key}>{key}</option>)}
                </select>
              </div>
            )}
            <div className="phase4-filter-bar" style={{ marginBottom: 14 }}>
              <div className="field" style={{ margin: 0 }}>
                <label htmlFor="gap-search-input">Search requirements</label>
                <div style={{ position: "relative" }}>
                  <input
                    id="gap-search-input"
                    type="search"
                    className="input"
                    placeholder="Search ID, description, or symbol…"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    style={{ width: "100%" }}
                  />
                </div>
              </div>

              <div className="field" style={{ margin: 0 }}>
                <label htmlFor="gap-status-filter">Gap status</label>
                <select
                  id="gap-status-filter"
                  className="select"
                  value={statusFilter}
                  onChange={(e) => {
                    setStatusFilter(e.target.value as GapStatus | "all");
                    setPageOffset(0);
                  }}
                >
                  <option value="all">All statuses</option>
                  {GAP_STATUS_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field" style={{ margin: 0 }}>
                <label htmlFor="gap-category-filter">Category</label>
                <select
                  id="gap-category-filter"
                  className="select"
                  value={categoryFilter}
                  onChange={(e) =>
                    setCategoryFilter(e.target.value as RequirementCategory | "all")
                  }
                >
                  <option value="all">All categories</option>
                  {availableCategories.map((cat) => (
                    <option key={cat} value={cat}>
                      {cat.replaceAll("_", " ")}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field" style={{ margin: 0 }}>
                <label htmlFor="gap-confidence-filter">Confidence</label>
                <select
                  id="gap-confidence-filter"
                  className="select"
                  value={confidenceFilter}
                  onChange={(e) =>
                    setConfidenceFilter(e.target.value as FactConfidence | "all")
                  }
                >
                  <option value="all">All confidence levels</option>
                  <option value="documented">documented</option>
                  <option value="inferred">inferred</option>
                  <option value="unknown">unknown</option>
                </select>
              </div>

              <div>
                {hasFilters && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setSearchQuery("");
                      setDecisionFilter("all");
                      setOperationFilter("");
                      setStatusFilter("all");
                      setCategoryFilter("all");
                      setConfidenceFilter("all");
                      setPageOffset(0);
                    }}
                  >
                    Clear Filters
                  </button>
                )}
              </div>
            </div>

            <div
              className="chip-row"
              style={{ marginBottom: 12 }}
              role="group"
              aria-label="Filter by engineering decision"
            >
              <button
                type="button"
                className={`btn btn-sm ${decisionFilter === "all" ? "btn-primary" : ""}`}
                onClick={() => setDecisionFilter("all")}
              >
                All Decisions
              </button>
              {DECISION_GROUPS_ORDER.map((desc) => (
                <button
                  key={desc.category}
                  type="button"
                  className={`btn btn-sm ${decisionFilter === desc.category ? "btn-primary" : ""}`}
                  onClick={() => setDecisionFilter(desc.category)}
                >
                  {desc.shortLabel}
                </button>
              ))}
            </div>

            <div
              className="muted"
              style={{
                fontSize: 12,
                marginBottom: 12,
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                flexWrap: "wrap",
                gap: 8,
              }}
            >
              <span>
                Showing {filteredItems.length} requirement
                {filteredItems.length === 1 ? "" : "s"}
                {matrix.total_items > rawItems.length
                  ? ` (page starting at ${pageOffset + 1} of ${matrix.total_items})`
                  : ` of ${matrix.total_items}`}
              </span>
              {matrix.total_items > PAGE_SIZE && (
                <div className="action-row">
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={pageOffset === 0}
                    onClick={() => setPageOffset(Math.max(0, pageOffset - PAGE_SIZE))}
                  >
                    Previous page
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={pageOffset + rawItems.length >= matrix.total_items}
                    onClick={() => setPageOffset(pageOffset + PAGE_SIZE)}
                  >
                    Next page
                  </button>
                </div>
              )}
            </div>

            {filteredItems.length === 0 ? (
              <EmptyState
                icon={<Search size={24} />}
                title="No requirements match the current filters"
                description="Try clearing search text or filter dropdowns to see all GapMatrix requirements."
              />
            ) : (
              <div className="stack" style={{ gap: 18 }}>
                {decisionGroups.map((group) => (
                  <section key={group.descriptor.label} aria-label={group.descriptor.label}>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        flexWrap: "wrap",
                        marginBottom: 8,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span className={`badge ${group.descriptor.badgeClass}`}>
                          {group.descriptor.label}
                        </span>
                        <span className="muted" style={{ fontSize: 12.5 }}>
                          {group.descriptor.description}
                        </span>
                      </div>
                      <span className="tag-chip tabular">
                        {group.items.length} item{group.items.length === 1 ? "" : "s"}
                      </span>
                    </div>

                    <div className="stack">
                      {group.items.map((item) => {
                        const decision = mapGapStatusToDecision(item.status);
                        return (
                          <article
                            key={item.requirement_id}
                            className="gap-item-card integration-requirement"
                            aria-label={`Requirement ${item.requirement_id}`}
                          >
                            <div className="integration-requirement-header">
                              <h4>{item.requirement_description}</h4>
                              <span className={"badge " + decision.badgeClass}>{decision.shortLabel}</span>
                            </div>
                            <p className="integration-requirement-explanation">{item.explanation}</p>
                            <OutboundEvidence calls={item.outbound_operations ?? []} />
                            <details className="planning-disclosure">
                              <summary>Why did we identify this?</summary>
                              <p className="muted"><strong>Impact:</strong> {item.risk_or_impact}</p>
                              <p className="muted"><strong>Next action:</strong> {item.recommended_next_action}</p>
                              <div className="chip-row planning-evidence-meta">
                                <span className="tag-chip">Confidence {item.confidence}</span>
                                <span className="tag-chip">Risk {item.risk_level}</span>
                                {designGapId && matrix.id===designGapId && matrix.analysis_status==="valid" &&
                                  item.status!=="already_implemented" && item.status!=="optional_unselected" && <span className="tag-chip">Investigation</span>}
                                <span className="tag-chip">{item.category.replaceAll("_", " ")}</span>
                                <span className="mono muted">{item.requirement_id}</span>
                              </div>
                              <div className="gap-evidence-grid">
                                <div className="evidence-box">
                                  <div
                                    style={{
                                      display: "flex",
                                      justifyContent: "space-between",
                                      alignItems: "center",
                                      gap: 8,
                                      marginBottom: 6,
                                    }}
                                  >
                                    <strong style={{ fontSize: 12.5 }}>
                                      Documentation Evidence ({item.doc_evidence.length})
                                    </strong>
                                  </div>
                                  {item.doc_evidence.length === 0 ? (
                                    <div className="muted" style={{ fontSize: 12 }}>
                                      No documentation excerpt recorded.
                                    </div>
                                  ) : (
                                    <div className="stack-sm">
                                      {item.doc_evidence.map((ev, idx) => {
                                        const canJumpToDoc =
                                          Boolean(onNavigateTab) &&
                                          Boolean(ev.source_id) &&
                                          validDocSourceIds.has(ev.source_id);
                                        return (
                                          <div key={idx} style={{ fontSize: 12.5 }}>
                                            <div
                                              style={{
                                                display: "flex",
                                                justifyContent: "space-between",
                                                gap: 8,
                                                flexWrap: "wrap",
                                              }}
                                            >
                                              <span>
                                                <strong>{ev.heading || ev.filename}</strong>{" "}
                                                {ev.schema_path && (
                                                  <span className="mono">({ev.schema_path})</span>
                                                )}
                                                {ev.page_number != null && (
                                                  <span className="mono"> p.{ev.page_number}</span>
                                                )}
                                                {ev.line_start != null && (
                                                  <span className="mono">
                                                    {" "}
                                                    L{ev.line_start}
                                                    {ev.line_end && ev.line_end !== ev.line_start
                                                      ? `-${ev.line_end}`
                                                      : ""}
                                                  </span>
                                                )}
                                              </span>
                                              <span className="muted" style={{ fontSize: 11.5 }}>
                                                {ev.confidence ?? "unknown"} ·{" "}
                                                {ev.extraction_method ?? ev.format}
                                              </span>
                                            </div>
                                            {ev.excerpt && (
                                              <pre className="evidence-excerpt">{ev.excerpt}</pre>
                                            )}
                                            {canJumpToDoc && (
                                              <button
                                                type="button"
                                                className="btn btn-sm"
                                                style={{ marginTop: 6 }}
                                                onClick={() =>
                                                  onNavigateTab?.("documentation", {
                                                    sourceId: ev.source_id,
                                                  })
                                                }
                                              >
                                                Inspect Source in Documentation
                                              </button>
                                            )}
                                          </div>
                                        );
                                      })}
                                    </div>
                                  )}
                                </div>

                                <div className="evidence-box">
                                  <div
                                    style={{
                                      display: "flex",
                                      justifyContent: "space-between",
                                      alignItems: "center",
                                      gap: 8,
                                      marginBottom: 6,
                                    }}
                                  >
                                    <strong style={{ fontSize: 12.5 }}>
                                      PHP Code Evidence ({item.code_evidence.length})
                                    </strong>
                                    {onNavigateTab && item.code_evidence.length > 0 && (
                                      <button
                                        type="button"
                                        className="btn btn-sm"
                                        onClick={() => onNavigateTab("repository")}
                                      >
                                        Open application analysis
                                      </button>
                                    )}
                                  </div>
                                  {item.code_evidence.length === 0 ? (
                                    <div className="muted" style={{ fontSize: 12 }}>
                                      No matching PHP repository code evidence found.
                                    </div>
                                  ) : (
                                    <div className="stack-sm">
                                      {item.code_evidence.map((ev, idx) => (
                                        <div key={idx} style={{ fontSize: 12.5 }}>
                                          <div
                                            style={{
                                              display: "flex",
                                              justifyContent: "space-between",
                                              gap: 8,
                                              flexWrap: "wrap",
                                            }}
                                          >
                                            <span className="mono">
                                              {ev.file_path}
                                              {ev.line_start !== null
                                                ? `:${ev.line_start}${
                                                    ev.line_end && ev.line_end !== ev.line_start
                                                      ? `-${ev.line_end}`
                                                      : ""
                                                  }`
                                                : ""}
                                            </span>
                                            <span className="muted" style={{ fontSize: 11.5 }}>
                                              {ev.confidence} · {ev.extraction_method}
                                            </span>
                                          </div>
                                          {ev.symbol_name && (
                                            <div className="muted" style={{ fontSize: 11.5 }}>
                                              Symbol: <span className="mono">{ev.symbol_name}</span>
                                            </div>
                                          )}
                                          {ev.excerpt && (
                                            <pre className="evidence-excerpt">{ev.excerpt}</pre>
                                          )}
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              </div>

                              <details style={{ marginTop: 10 }}>
                                <summary style={{ cursor: "pointer", fontSize: 12.5, fontWeight: 600 }}>
                                  Classification Rule, Matched Capabilities &amp; Uncertainty Notes
                                </summary>
                                <div className="stack-sm" style={{ marginTop: 8, fontSize: 12.5 }}>
                                  <div>
                                    <strong>Rule ID:</strong>{" "}
                                    <span className="mono">{item.matching_rule_id}</span> ·{" "}
                                    <strong>ServiceSpec fact:</strong>{" "}
                                    <span className="mono">
                                      {item.service_spec_fact.spec_section}.{item.service_spec_fact.fact_key}
                                    </span>{" "}
                                    — {item.service_spec_fact.summary}
                                  </div>
                                  {item.matched_capabilities.length > 0 && (
                                    <div>
                                      <strong>Matched capabilities:</strong>
                                      <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                                        {item.matched_capabilities.map((cap, idx) => (
                                          <li key={idx}>
                                            <span className="mono">{cap.symbol_or_path}</span> (
                                            {cap.capability_section}, {cap.implementation_status},{" "}
                                            {cap.confidence}) — signals:{" "}
                                            {cap.match_signals.join(", ") || "none"}
                                          </li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}
                                  {item.uncertainty_notes.length > 0 && (
                                    <div>
                                      <strong>Uncertainty notes:</strong>
                                      <ul style={{ margin: "4px 0", paddingLeft: 18 }}>
                                        {item.uncertainty_notes.map((note, idx) => (
                                          <li key={idx}>{note}</li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}
                                </div>
                              </details>
                            </details>
                          </article>
                        );
                      })}
                    </div>
                  </section>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
