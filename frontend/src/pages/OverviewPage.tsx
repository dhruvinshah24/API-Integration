import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, Plus } from "lucide-react";
import { Link } from "react-router-dom";
import { listIntegrations } from "../api/integrations";
import { listJobs } from "../api/jobs";
import { useAuth } from "../auth/AuthContext";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { StatusBadge } from "../components/ui/StatusBadge";

export function OverviewPage() {
  const { selectedWorkspace, selectedWorkspaceId, canWrite } = useAuth();
  const cases = useQuery({
    queryKey: ["integrations", selectedWorkspaceId, { limit: 50, offset: 0 }],
    queryFn: () => listIntegrations({ limit: 50, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId),
  });
  const jobs = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { limit: 50, offset: 0 }],
    queryFn: () => listJobs({ limit: 50, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId),
    refetchInterval: (query) =>
      query.state.data?.items.some((job) => job.status === "queued" || job.status === "running")
        ? 2000 : false,
  });
  const recentCases = (cases.data?.items ?? []).slice(0, 8);
  const recentJobs = (jobs.data?.items ?? []).slice(0, 6);
  const live = jobs.data?.items.some((job) => job.status === "queued" || job.status === "running");

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Workspace Overview</h1>
          <p className="page-subtitle">
            {selectedWorkspace?.workspace_name ?? "Select a workspace to view integration activity."}
          </p>
        </div>
        {canWrite && (
          <Link to="/integrations/new" className="btn btn-primary">
            <Plus size={15} aria-hidden="true" /> New Integration
          </Link>
        )}
      </div>

      <div className="dashboard-grid">
        <section className="panel dashboard-panel" aria-labelledby="overview-integrations">
          <div className="panel-header">
            <div>
              <h2 id="overview-integrations" className="panel-title">Recent Integrations</h2>
              {cases.data && <p>{cases.data.total} in this workspace</p>}
            </div>
            <Link to="/integrations" className="btn btn-sm">
              All integrations <ArrowRight size={13} aria-hidden="true" />
            </Link>
          </div>
          {cases.isError ? (
            <ErrorBanner message="Failed to load integrations." onRetry={() => void cases.refetch()} />
          ) : cases.isLoading ? (
            <p className="dashboard-empty" role="status">Loading integrations…</p>
          ) : recentCases.length ? (
            <ul className="dashboard-list">
              {recentCases.map((item) => (
                <li key={item.id}>
                  <Link to={`/integrations/${item.id}`}>
                    <span style={{display:"grid",gap:4,overflowWrap:"anywhere"}}><strong>{item.title}</strong>{item.design_summary ? <>
                      <small>{item.design_summary.provider} · {item.design_summary.repository}</small>
                      <small>Documentation parsed · PHP analysed · Gap Matrix, design and reports ready</small>
                      <small>Completed {new Date(item.design_summary.finished).toLocaleString()} · {item.design_summary.job.slice(0,8)}</small>
                    </> : <small>Stage {item.current_stage} of 10</small>}</span>
                    <StatusBadge status={item.status} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : <p className="dashboard-empty">No integration cases in this workspace yet.</p>}
        </section>

        <section className="panel dashboard-panel" aria-labelledby="overview-jobs">
          <div className="panel-header">
            <div>
              <h2 id="overview-jobs" className="panel-title">Recent Jobs</h2>
              {live && <p><Activity size={12} aria-hidden="true" /> Refreshing active jobs</p>}
            </div>
            <Link to="/jobs" className="btn btn-sm">
              All jobs <ArrowRight size={13} aria-hidden="true" />
            </Link>
          </div>
          {jobs.isError ? (
            <ErrorBanner message="Failed to load jobs." onRetry={() => void jobs.refetch()} />
          ) : jobs.isLoading ? (
            <p className="dashboard-empty" role="status">Loading jobs…</p>
          ) : recentJobs.length ? (
            <ul className="dashboard-list">
              {recentJobs.map((job) => (
                <li key={job.id}>
                  <Link to={`/integrations/${job.case_id}?tab=jobs`}>
                    <span>
                      <strong>{job.job_type.replaceAll("_", " ")}</strong>
                      <small className="tabular">{job.progress_pct}% · Attempt {job.attempts}/{job.max_attempts}</small>
                    </span>
                    <StatusBadge status={job.status} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : <p className="dashboard-empty">No jobs queued in this workspace yet.</p>}
        </section>
      </div>
    </div>
  );
}
