import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, ArrowLeft, FileCode2, FileText, GitCompare, ListChecks, Play, ShieldCheck, Workflow } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { getServiceSpec, listDocumentation } from "../api/documentation";
import { getIntegration, updateIntegration } from "../api/integrations";
import { listJobs } from "../api/jobs";
import { getGapMatrix, listPlans } from "../api/planning";
import { getCapabilityMap, listRepositories } from "../api/repository";
import { useAuth } from "../auth/AuthContext";
import { SafeJsonBlock } from "../components/common/SafeJsonBlock";
import { WorkflowPipelineStepper } from "../components/common/WorkflowPipelineStepper";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { TableSkeleton } from "../components/ui/LoadingSkeleton";
import { StatusBadge } from "../components/ui/StatusBadge";
import { TechnicalDetails } from "../components/ui/TechnicalDetails";
import { AuditTab } from "../features/audit/AuditTab";
import { DocumentationTab } from "../features/documentation/DocumentationTab";
import { ExecutionTab } from "../features/execution/ExecutionTab";
import { JobsTab } from "../features/jobs/JobsTab";
import { GapMatrixTab } from "../features/planning/GapMatrixTab";
import { PlanReviewTab } from "../features/planning/PlanReviewTab";
import { isNotFoundError } from "../features/planning/planningUtils";
import { RepositoryTab } from "../features/repository/RepositoryTab";
import { WorkflowTab } from "../features/workflow/WorkflowTab";
import "../styles/integration-detail.css";

const DETAIL_SECTIONS = [
  ["overview", "Overview", Workflow],
  ["documentation", "Documentation & Spec", FileText],
  ["repository", "PHP Repo & Code Map", FileCode2],
  ["gaps", "Gap Analysis", GitCompare],
  ["plans", "Plan Review", ListChecks],
  ["execution", "Execution & Delivery", Play],
  ["workflow", "Workflow", Workflow],
  ["jobs", "Jobs", Activity],
  ["audit", "Audit", ShieldCheck],
] as const;

type DetailTab = typeof DETAIL_SECTIONS[number][0];

export function IntegrationDetailPage() {
  const { caseId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();
  const tabButtons = useRef<Partial<Record<DetailTab, HTMLButtonElement>>>({});

  const rawTab = searchParams.get("tab");
  const highlightSourceId = searchParams.get("sourceId");
  const activeTab: DetailTab =
    rawTab === "documentation" ||
    rawTab === "repository" ||
    rawTab === "gaps" ||
    rawTab === "plans" ||
    rawTab === "execution" ||
    rawTab === "workflow" ||
    rawTab === "jobs" ||
    rawTab === "audit"
      ? rawTab
      : "overview";

  const navigateTab = (
    tab: DetailTab,
    options?: { sourceId?: string | null },
  ) => {
    if (tab === "overview") {
      setSearchParams({});
      return;
    }
    const next: Record<string, string> = { tab };
    if (options?.sourceId) {
      next.sourceId = options.sourceId;
    }
    setSearchParams(next);
  };

  const caseQuery = useQuery({
    queryKey: ["integration", selectedWorkspaceId, caseId],
    queryFn: () => getIntegration(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const docsSummaryQuery = useQuery({
    queryKey: ["documentation", selectedWorkspaceId, caseId],
    queryFn: () => listDocumentation(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const specSummaryQuery = useQuery({
    queryKey: ["service-spec", selectedWorkspaceId, caseId, "latest"],
    queryFn: () => getServiceSpec(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const reposSummaryQuery = useQuery({
    queryKey: ["repository", selectedWorkspaceId, caseId],
    queryFn: () => listRepositories(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const capMapSummaryQuery = useQuery({
    queryKey: ["capability-map", selectedWorkspaceId, caseId, "latest"],
    queryFn: () => getCapabilityMap(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const jobsSummaryQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, summary: true }],
    queryFn: () => listJobs({ caseId, limit: 10, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const gapSummaryQuery = useQuery({
    queryKey: ["gap-matrix", selectedWorkspaceId, caseId, "overview"],
    queryFn: async () => {
      try {
        return await getGapMatrix(caseId, { limit: 1 });
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const plansSummaryQuery = useQuery({
    queryKey: ["plans", selectedWorkspaceId, caseId],
    queryFn: async () => {
      try {
        return await listPlans(caseId, { limit: 20 });
      } catch (err) {
        if (isNotFoundError(err)) return null;
        throw err;
      }
    },
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const [editTitle, setEditTitle] = useState("");
  const [editGoal, setEditGoal] = useState("");
  const [editRepo, setEditRepo] = useState("");
  const [editConstraints, setEditConstraints] = useState("{}");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);

  useEffect(() => {
    if (caseQuery.data) {
      setEditTitle(caseQuery.data.title);
      setEditGoal(caseQuery.data.goal);
      setEditRepo(caseQuery.data.repo_source_path ?? "");
      setEditConstraints(JSON.stringify(caseQuery.data.constraints_json ?? {}, null, 2));
    }
  }, [caseQuery.data]);

  const updateMutation = useMutation({
    mutationFn: () => {
      let parsedConstraints: Record<string, unknown> = {};
      if (editConstraints.trim()) {
        const parsed = JSON.parse(editConstraints);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("Constraints must be a valid JSON object.");
        }
        parsedConstraints = parsed as Record<string, unknown>;
      }
      return updateIntegration(caseId, {
        title: editTitle.trim(),
        goal: editGoal.trim(),
        repo_source_path: editRepo.trim() || null,
        constraints_json: parsedConstraints,
      });
    },
    onSuccess: (updated) => {
      setSaveError(null);
      setSaveSuccess("Integration metadata updated.");
      queryClient.setQueryData(["integration", selectedWorkspaceId, caseId], updated);
      void queryClient.invalidateQueries({ queryKey: ["integrations", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setSaveSuccess(null);
      if (err instanceof ApiError) {
        setSaveError(err.detail);
      } else if (err instanceof Error) {
        setSaveError(err.message);
      } else {
        setSaveError("Update failed.");
      }
    },
  });

  const handleSave = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setSaveError(null);
    setSaveSuccess(null);
    updateMutation.mutate();
  };

  if (caseQuery.isLoading) {
    return (
      <div className="panel">
        <TableSkeleton rows={4} />
      </div>
    );
  }

  if (caseQuery.isError || !caseQuery.data) {
    return (
      <div>
        <Link to="/integrations" className="btn btn-sm" style={{ marginBottom: 14 }}>
          <ArrowLeft size={14} aria-hidden="true" />
          <span>Back to Integrations</span>
        </Link>
        <ErrorBanner
          message={
            caseQuery.error instanceof ApiError
              ? caseQuery.error.detail
              : "Integration case not found."
          }
          onRetry={() => void caseQuery.refetch()}
        />
      </div>
    );
  }

  const item = caseQuery.data;

  return (
    <div>
      <div className="page-header integration-heading">
        <div>
          <Link
            to="/integrations"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12.5,
              color: "var(--text-muted)",
              marginBottom: 8,
            }}
          >
            <ArrowLeft size={14} aria-hidden="true" />
            <span>Back to Integrations</span>
          </Link>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <h1 className="page-title">{item.title}</h1>
            <StatusBadge status={item.status} />
          </div>
          <p className="page-subtitle">{item.goal}</p>
        </div>
      </div>

      <div
        className="case-navigation"
        role="tablist"
        aria-label="Integration sections"
        onKeyDown={(event) => {
          const index = DETAIL_SECTIONS.findIndex(([tab]) => tabButtons.current[tab] === event.target);
          if (index < 0) return;
          const total = DETAIL_SECTIONS.length;
          const destinations: Record<string, number> = {
            ArrowRight: (index + 1) % total,
            ArrowLeft: (index + total - 1) % total,
            Home: 0,
            End: total - 1,
          };
          const next = destinations[event.key];
          if (next === undefined) return;
          event.preventDefault();
          const [tab] = DETAIL_SECTIONS[next];
          navigateTab(tab);
          tabButtons.current[tab]?.focus();
        }}
      >
        {DETAIL_SECTIONS.map(([tab, label, Icon]) => (
          <button
            key={tab}
            id={`case-tab-${tab}`}
            ref={(node) => {
              if (node) tabButtons.current[tab] = node;
              else delete tabButtons.current[tab];
            }}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            aria-controls={activeTab === tab ? "case-section-content" : undefined}
            tabIndex={activeTab === tab ? 0 : -1}
            onClick={() => navigateTab(tab)}
          >
            <Icon size={15} aria-hidden="true" />
            {label}
          </button>
        ))}
      </div>

      <div id="case-section-content" tabIndex={0} role="tabpanel" aria-labelledby={`case-tab-${activeTab}`}>
      {activeTab === "overview" && (() => {
        const docSources = docsSummaryQuery.data?.sources ?? [];
        const repos = reposSummaryQuery.data?.repositories ?? [];
        const jobs = jobsSummaryQuery.data?.items ?? [];
        const latestDocJob = jobs.find((j) => j.job_type === "analyse_docs");
        const latestRepoJob = jobs.find((j) => j.job_type === "analyse_repo");
        const spec = specSummaryQuery.data ?? null;
        const capMap = capMapSummaryQuery.data ?? null;
        const rawGap = gapSummaryQuery.data;
        const gapMatrix =
          rawGap && rawGap.summary && typeof rawGap.version === "number" ? rawGap : null;
        const planItems = Array.isArray(plansSummaryQuery.data?.items)
          ? plansSummaryQuery.data.items
          : [];
        const currentPlanSummary =
          planItems.find((p) => p.is_current) ?? planItems[0] ?? null;

        let docStatusLabel = "Not Started";
        let docBadgeClass = "badge";
        if (spec) {
          docStatusLabel = `ServiceSpec Ready (v${spec.version})`;
          docBadgeClass = "badge badge-info";
        } else if (latestDocJob?.status === "queued" || latestDocJob?.status === "running") {
          docStatusLabel = `Processing (${latestDocJob.status})`;
          docBadgeClass = "badge badge-warn";
        } else if (
          latestDocJob?.status === "failed" ||
          docSources.some((s) => s.parse_status === "failed")
        ) {
          docStatusLabel = "Documentation Failed";
          docBadgeClass = "badge badge-danger";
        } else if (docSources.length > 0) {
          docStatusLabel = `${docSources.length} Source(s) Uploaded`;
          docBadgeClass = "badge";
        }

        let repoStatusLabel = "Not Started";
        let repoBadgeClass = "badge";
        if (capMap) {
          repoStatusLabel = `CapabilityMap Ready (v${capMap.version} · ${capMap.primary_framework})`;
          repoBadgeClass = "badge badge-info";
        } else if (latestRepoJob?.status === "queued" || latestRepoJob?.status === "running") {
          repoStatusLabel = `Analysing (${latestRepoJob.status})`;
          repoBadgeClass = "badge badge-warn";
        } else if (
          latestRepoJob?.status === "failed" ||
          repos.some((r) => r.analysis_status === "failed")
        ) {
          repoStatusLabel = "Repository Analysis Failed";
          repoBadgeClass = "badge badge-danger";
        } else if (repos.length > 0) {
          repoStatusLabel = `${repos.length} Archive(s) Uploaded`;
          repoBadgeClass = "badge";
        }

        const waiting = [latestDocJob, latestRepoJob].some(
          (job) => job?.status === "queued" || job?.status === "running",
        );
        const inputFailure = docBadgeClass === "badge badge-danger" || repoBadgeClass === "badge badge-danger";
        const next: { tab: DetailTab; title: string; action: string; detail: string } =
          item.status === "completed"
            ? { tab: "execution", title: "Integration completed", action: "View Execution & Delivery",
                detail: "Review the saved validation, changes, and delivery decision." }
            : item.status === "executing"
              ? { tab: "execution", title: "Execution in progress", action: "View execution",
                  detail: "Check the current step and any execution blockers." }
              : currentPlanSummary?.is_stale
                ? { tab: "gaps", title: "Plan inputs changed", action: "Review Gap Analysis",
                    detail: "Refresh the requirements comparison before generating a new plan." }
                : currentPlanSummary?.approval_applicable_to_current_inputs
                  ? { tab: "execution", title: `IntegrationPlan v${currentPlanSummary.version} approved (approach only)`,
                      action: "Open Execution & Delivery", detail: "Review execution preflight for the approved plan." }
                  : !spec || !capMap
                    ? { tab: waiting && !inputFailure ? "jobs" : !spec ? "documentation" : "repository",
                        title: inputFailure ? "Input analysis needs attention" : waiting ? "Analysing inputs" : "Prepare integration inputs",
                        action: waiting && !inputFailure ? "View jobs" : !spec ? "Open documentation" : "Open repository",
                        detail: !spec ? "An analysed API specification is required." : "An analysed PHP snapshot is required." }
                    : gapMatrix?.analysis_status !== "valid"
                      ? { tab: "gaps", title: "Compare requirements with the repository", action: "Open Gap Analysis",
                          detail: "Use the current specification and repository snapshot for Gap Analysis." }
                      : { tab: "plans", title: currentPlanSummary
                          ? `Plan v${currentPlanSummary.version} (${currentPlanSummary.status.replaceAll("_", " ")})`
                          : "Prepare the implementation plan",
                          action: "Open Plan Review", detail: "Review the proposed work and its approval status." };

        const design = gapMatrix?.analysis_status === "valid" && planItems.length === 0 &&
          gapMatrix.saved_design_job_id;
        const conflicts = gapMatrix ? gapMatrix.summary.conflicting_implementation +
          gapMatrix.summary.requires_investigation + gapMatrix.summary.undetermined : 0;
        return (
        <div className="integration-workspace">
          <section className="panel integration-next" aria-label="Current integration and next action">
            <div>
              <h2>{design ? "Implementation Plan · Design only" : next.title}</h2>
              <p>{design ? "Review the investigations and proposed components. No approved executable changes." : next.detail}</p>
            </div>
            <button type="button" className="btn btn-primary" onClick={() => navigateTab(design ? "plans" : next.tab)}>
              {design ? "View design and reports" : next.action}
            </button>
          </section>
          <section className="design-sources" aria-label="Uploaded sources and analysis">
            <h3>Uploaded sources and analysis</h3>
            {docSources.map(source=><article key={source.id}>
              <b>{source.original_filename}</b>
              <p>{source.source_type} · {new Date(source.created_at).toLocaleString()} · {source.parse_status} · {source.parser_version}</p>
            </article>)}
            {spec?.spec_json?.endpoints && <p>ServiceSpec v{spec.version} · {spec.spec_json.title} · {spec.spec_json.endpoints.length} operations
              {spec.spec_json.endpoints.map(ep=><span key={ep.method+ep.path}> · <code>{ep.method} {ep.path}</code></span>)}</p>}
            {repos.map(repo=><article key={repo.id}>
              <b>{repo.original_filename}</b>
              <p>{new Date(repo.created_at).toLocaleString()} · {repo.analysis_status} · {repo.file_count} included · {repo.excluded_files_count} excluded</p>
              {capMap?.repository_source_id===repo.id && capMap.map_json?.coverage && (()=>{
                const {framework_detection:f,coverage:c}=capMap.map_json;
                const total=repo.files_manifest_json?.filter(x=>/\.(php|phtml|inc)$/i.test(x.relative_path)).length;
                return <>
                  <p>CapabilityMap v{capMap.version} · Snapshot extracted · {total} PHP files discovered · {c.analyzed_php_files} analysed
                    {total>=c.analyzed_php_files && <> · {total-c.analyzed_php_files} skipped</>}</p>
                  <p>Composer · PHP {f.php_version_constraint ?? "unknown"} · {f.primary_framework}
                    {f.detected_frameworks?.map(x=><span key={x.name}> {x.version_constraint} ({x.confidence})</span>)}</p>
                </>;
              })()}
            </article>)}
            <div className="design-actions">
              <button className="btn" onClick={()=>navigateTab("documentation")}>API operations and ServiceSpec</button>
              <button className="btn" onClick={()=>navigateTab("repository")}>Repository and CapabilityMap</button>
              <button className="btn" onClick={()=>navigateTab("jobs")}>Analysis history and diagnostics</button>
            </div>
          </section>
          <section className="panel integration-brief" aria-label="Integration findings and inputs">
            <h2>Integration findings</h2>
            {gapMatrix?.analysis_status === "valid" && (
              <p>{conflicts > 0
                ? `${conflicts} gap item(s) require conflict resolution or investigation`
                : `${gapMatrix.summary.missing} requirements need new work`}.{" "}
                <button type="button" className="btn btn-sm" onClick={() => navigateTab("gaps")}>
                  View requirements
                </button>
              </p>
            )}
            {spec && (spec.spec_json.conflicts?.length ?? 0) > 0 && (
              <p>{(spec.spec_json.conflicts?.length ?? 0)} source conflicts are recorded in the API specification.</p>
            )}
            <h3>Pipeline Readiness Summary</h3>
            <ul className="integration-inputs">
              <li><button type="button" className="btn btn-sm" onClick={() => navigateTab("documentation")}>
                API documentation
              </button> <span className={docBadgeClass}>{docStatusLabel}</span></li>
              <li><button type="button" className="btn btn-sm" onClick={() => navigateTab("repository")}>
                PHP repository
              </button> <span className={repoBadgeClass}>{repoStatusLabel}</span></li>
            </ul>
            <TechnicalDetails label="Workflow stages">
              <WorkflowPipelineStepper currentStage={item.current_stage} status={item.status} />
            </TechnicalDetails>
          </section>

          <TechnicalDetails
            label="Case Settings, Constraints JSON & Edit Fields"
            summary={`Case ID ${item.id.slice(0, 8)}… · Created ${new Date(item.created_at).toLocaleDateString()}`}
          >
            <div className="grid-2">
              <section className="panel">
                <div className="panel-header">
                  <h2 className="panel-title">Case Metadata</h2>
                </div>
                <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  <div>
                    <div className="field-label">Case ID</div>
                    <div className="mono" style={{ marginTop: 2, fontSize: 12.5 }}>{item.id}</div>
                  </div>
                  <div>
                    <div className="field-label">Goal</div>
                    <div style={{ color: "var(--text-secondary)", marginTop: 2 }}>{item.goal}</div>
                  </div>
                  <div>
                    <div className="field-label">Repository Source Path</div>
                    <div className="mono" style={{ marginTop: 2 }}>
                      {item.repo_source_path ?? "Not connected"}
                    </div>
                  </div>
                  <div>
                    <div className="field-label">Constraints</div>
                    <div style={{ marginTop: 4 }}>
                      <SafeJsonBlock data={item.constraints_json} />
                    </div>
                  </div>
                  <div
                    className="tabular"
                    style={{ fontSize: 12.5, color: "var(--text-muted)", paddingTop: 4 }}
                  >
                    Created: {new Date(item.created_at).toLocaleString()} • Updated:{" "}
                    {new Date(item.updated_at).toLocaleString()}
                  </div>
                </div>
              </section>

              <section className="panel">
                <div className="panel-header">
                  <h2 className="panel-title">Edit Permitted Fields</h2>
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    Workflow status is protected
                  </span>
                </div>
                <div className="panel-body">
                  {!canWrite ? (
                    <div className="alert alert-info" style={{ marginBottom: 0 }}>
                      Viewer role is read-only. Updates require developer or admin access.
                    </div>
                  ) : (
                    <form onSubmit={handleSave}>
                      {saveError && <ErrorBanner message={saveError} />}
                      {saveSuccess && (
                        <div className="alert alert-info" role="status">
                          {saveSuccess}
                        </div>
                      )}

                      <div className="field">
                        <label htmlFor="edit-title" className="field-label">
                          Title
                        </label>
                        <input
                          id="edit-title"
                          className="input"
                          value={editTitle}
                          onChange={(e) => setEditTitle(e.target.value)}
                          required
                        />
                      </div>

                      <div className="field">
                        <label htmlFor="edit-goal" className="field-label">
                          Goal
                        </label>
                        <textarea
                          id="edit-goal"
                          className="textarea"
                          value={editGoal}
                          onChange={(e) => setEditGoal(e.target.value)}
                          required
                        />
                      </div>

                      <div className="field">
                        <label htmlFor="edit-repo" className="field-label">
                          Repository Path (`samples/...`)
                        </label>
                        <input
                          id="edit-repo"
                          className="input mono"
                          value={editRepo}
                          onChange={(e) => setEditRepo(e.target.value)}
                        />
                      </div>

                      <div className="field">
                        <label htmlFor="edit-constraints" className="field-label">
                          Constraints (JSON)
                        </label>
                        <textarea
                          id="edit-constraints"
                          className="textarea mono"
                          value={editConstraints}
                          onChange={(e) => setEditConstraints(e.target.value)}
                        />
                      </div>

                      <button
                        type="submit"
                        className="btn btn-primary"
                        disabled={updateMutation.isPending}
                      >
                        {updateMutation.isPending ? "Saving..." : "Save Changes"}
                      </button>
                    </form>
                  )}
                </div>
              </section>
            </div>
          </TechnicalDetails>
        </div>
        );
      })()}

      {activeTab === "documentation" && (
        <DocumentationTab caseId={caseId} highlightSourceId={highlightSourceId} />
      )}
      {activeTab === "repository" && <RepositoryTab caseId={caseId} />}
      {activeTab === "gaps" && (
        <GapMatrixTab caseId={caseId} designGapId={String(jobsSummaryQuery.data?.items.find(
          j=>j.job_type==="generate_plan" && j.status==="succeeded" &&
            j.result_json?.status==="design_only" &&
            j.result_json.gap_input_fingerprint===gapSummaryQuery.data?.input_fingerprint
        )?.result_json?.gap_matrix_id ?? "")} onNavigateTab={(tab, opts) => navigateTab(tab, opts)} />
      )}
      {activeTab === "plans" && (
        <PlanReviewTab
          caseId={caseId}
          goal={caseQuery.data?.goal}
          onNavigateTab={(tab, opts) => navigateTab(tab, opts)}
        />
      )}
      {activeTab === "workflow" && <WorkflowTab caseId={caseId} />}
      {activeTab === "execution" && selectedWorkspaceId && (
        <ExecutionTab
          key={`${selectedWorkspaceId}:${caseId}`}
          integration={item}
          workspaceId={selectedWorkspaceId}
          canWrite={canWrite}
          onReviewPlan={() => navigateTab("plans")}
        />
      )}
      {activeTab === "jobs" && <JobsTab caseId={caseId} />}
      {activeTab === "audit" && <AuditTab caseId={caseId} />}
      </div>
    </div>
  );
}
