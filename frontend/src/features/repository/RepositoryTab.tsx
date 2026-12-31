import { AnalysisProgress, RepositoryInventory } from "./RepositoryInventory";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileArchive, Play } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "../../api/client";
import { listJobs } from "../../api/jobs";
import {
  enqueueAnalyseRepo,
  getCapabilityMap,
  getRepositoryFolderLimits,
  listRepositories,
  uploadRepositoryZip,
  uploadRepositoryFolder,
  retrieveRepository,
} from "../../api/repository";
import { useAuth } from "../../auth/AuthContext";
import {
  EmptyState,
  ErrorBanner,
  EvidenceDrawer,
  StatusBadge,
  StatusSummary,
  TableSkeleton,
  TechnicalDetails,
} from "../../components/ui";
import type { CapabilityMapData, CodeEvidenceRef, RepositoryFolderLimits } from "../../types/api";
import { CodeFlowVisualizer } from "./CodeFlowVisualizer";
import { ReuseCandidateList } from "./ReuseCandidateList";

type CapRouteItem = CapabilityMapData["routes"][number] & {
  middleware?: string[];
  auth_guards?: string[];
  request_params?: string[];
  response_statuses?: string[];
};

type CapPersistenceItem = CapabilityMapData["persistence_models"][number] & {
  columns_or_fields?: string[];
};

function extractErrorDetail(errorJson: Record<string, unknown> | null): string | null {
  if (!errorJson) return null;
  const msg = errorJson.message;
  if (typeof msg === "string" && msg.trim()) return msg;
  const code = errorJson.error_code ?? errorJson.code;
  if (typeof code === "string" && code.trim()) return code;
  return null;
}

type CapSectionTab =
  | "routes"
  | "reuse"
  | "flow"
  | "controllers"
  | "persistence"
  | "http"
  | "auth"
  | "responses"
  | "coverage";

function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `repo-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function inspectFolder(files: File[], limits?: RepositoryFolderLimits) {
  const name = files[0]?.webkitRelativePath.split("/")[0];
  const bytes = files.reduce((sum, file) => sum + file.size, 0);
  let error: string | null = null;
  if (!files.length || !name) {
    error = "Select a project folder containing PHP source files.";
  } else if (files.some((file) => !file.webkitRelativePath.startsWith(`${name}/`))) {
    error = "Select files from a single project folder.";
  } else if (limits) {
    if (files.length > limits.max_files) error = `Select at most ${limits.max_files} files.`;
    else if (bytes > limits.max_total_bytes) error = `The folder exceeds ${formatBytes(limits.max_total_bytes)}.`;
    else if (files.some((file) => file.size > limits.max_file_bytes)) {
      error = `A selected file exceeds ${formatBytes(limits.max_file_bytes)}.`;
    } else if (files.some((file) => Array.from(file.webkitRelativePath).length > limits.max_path_length
      || file.webkitRelativePath.split("/").length > limits.max_directory_depth + 1)) {
      error = "A selected file path is too long or nested too deeply.";
    } else {
      const encoder = new TextEncoder();
      if (files.some((file) => file.webkitRelativePath.split("/")
        .some((part) => encoder.encode(part).length > limits.max_path_component_bytes))) {
        error = `A folder path component exceeds ${limits.max_path_component_bytes} UTF-8 bytes.`;
      }
    }
  }
  return { name, bytes, error };
}

function EvidenceList({ refs }: { refs: CodeEvidenceRef[] }) {
  if (refs.length === 0) return <span>—</span>;
  return (
    <EvidenceDrawer
      items={refs.map((ev, idx) => ({
        id: `${ev.file_path}-${ev.line_start}-${idx}`,
        title: ev.file_path,
        badge: ev.extraction_method,
        location: `L${ev.line_start}-L${ev.line_end}`,
        subtitle: ev.symbol_name ?? undefined,
        excerpt: ev.excerpt,
        meta: [ev.confidence],
      }))}
    />
  );
}

export function RepositoryTab({ caseId }: { caseId: string }) {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();

  const [inputMode, setInputMode] = useState<"zip" | "link" | "folder">("zip");
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [selectedZip, setSelectedZip] = useState<File | null>(null);
  const [folderFiles, setFolderFiles] = useState<File[] | null>(null);
  const [uploadPercent, setUploadPercent] = useState(0);
  const [mapVersion, setMapVersion] = useState<number | undefined>(undefined);
  const [capSection, setCapSection] = useState<CapSectionTab>("routes");
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const folderSubmitting = useRef(false);
  const idempotencyKeyRef = useRef<string>(newIdempotencyKey());

  const reposQuery = useQuery({
    queryKey: ["repository", selectedWorkspaceId, caseId],
    queryFn: () => listRepositories(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });
  const limits = useQuery({
    queryKey: ["repository-folder-limits", selectedWorkspaceId, caseId],
    queryFn: () => getRepositoryFolderLimits(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId && canWrite && inputMode === "folder"),
    retry: false,
  });
  const folder = folderFiles === null ? null : inspectFolder(folderFiles, limits.data);
  const clearFolder = () => {
    setFolderFiles(null);
    setUploadPercent(0);
    if (folderInputRef.current) folderInputRef.current.value = "";
  };
  const uploadFolder = useMutation({
    mutationFn: (files: File[]) => uploadRepositoryFolder(caseId, files, setUploadPercent),
    onSuccess: ({ data, deduplicated }) => {
      setActionMessage(
        `${deduplicated ? "Reused the snapshot for" : "Uploaded folder"} '${folder?.name}' ` +
        `(${data.file_count} safe files, ${data.excluded_files_count} excluded). Ready to analyse.`
      );
      clearFolder();
      void queryClient.invalidateQueries({ queryKey: ["repository", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["integration", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (error) => setActionError(error.message),
    onSettled: () => { folderSubmitting.current = false; },
  });

  const jobsQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, jobType: "analyse_repo" }],
    queryFn: () => listJobs({ caseId, jobType: "analyse_repo", limit: 5, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const active = items.some((j) => j.status === "queued" || j.status === "running");
      return active ? 1500 : false;
    },
  });

  const latestRepoJob = jobsQuery.data?.items[0] ?? null;
  const prevJobStatusRef = useRef<string | null>(null);

  useEffect(() => {
    const curStatus = latestRepoJob?.status ?? null;
    if (
      prevJobStatusRef.current &&
      (prevJobStatusRef.current === "queued" || prevJobStatusRef.current === "running") &&
      (curStatus === "succeeded" || curStatus === "failed")
    ) {
      void queryClient.invalidateQueries({ queryKey: ["repository", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({
        queryKey: ["capability-map", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({ queryKey: ["integration", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    }
    prevJobStatusRef.current = curStatus;
  }, [latestRepoJob?.status, queryClient, selectedWorkspaceId, caseId]);

  const capMapQuery = useQuery({
    queryKey: ["capability-map", selectedWorkspaceId, caseId, mapVersion ?? "latest"],
    queryFn: () => getCapabilityMap(caseId, mapVersion),
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => uploadRepositoryZip(caseId, file),
    onSuccess: ({ repository, deduplicated }) => {
      setActionError(null);
      setActionMessage(
        `Uploaded PHP ZIP '${repository.original_filename}' (${repository.file_count} safe files, ` +
          `${repository.excluded_files_count} excluded)` +
          (deduplicated ? " (deduplicated)." : ".")
      );
      setSelectedZip(null);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      void queryClient.invalidateQueries({ queryKey: ["repository", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["integration", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setActionMessage(null);
      setActionError(err instanceof ApiError ? err.detail : "PHP repository upload failed.");
    },
  });

  const retrieve = useMutation({
    mutationFn: () => retrieveRepository(caseId, repositoryUrl.trim()),
    onSuccess: (repo) => {
      setActionError(null);
      setActionMessage(`Ready to analyse ${repo.retrieval_metadata?.repository ?? repo.original_filename} ? ${repo.file_count} source files.`);
      void queryClient.invalidateQueries({ queryKey: ["repository", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["integration", selectedWorkspaceId, caseId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => setActionError(err.message),
  });

  const analyseMutation = useMutation({
    mutationFn: () => enqueueAnalyseRepo(caseId, idempotencyKeyRef.current),
    onSuccess: () => {
      setActionError(null);
      setActionMessage("Application analysis queued.");
      idempotencyKeyRef.current = newIdempotencyKey();
      void queryClient.invalidateQueries({
        queryKey: ["jobs", selectedWorkspaceId, { caseId, jobType: "analyse_repo" }],
      });
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["audit", selectedWorkspaceId, caseId] });
    },
    onError: (err) => {
      setActionMessage(null);
      setActionError(err instanceof ApiError ? err.detail : "Failed to start PHP AST analysis.");
    },
  });

  const handleUploadSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (folderSubmitting.current || retrieve.isPending || uploadMutation.isPending) return;
    if (inputMode === "folder") {
      if (!folderFiles || !folder || folder.error || !limits.data) return;
      folderSubmitting.current = true;
      setUploadPercent(0);
      setActionError(null);
      setActionMessage(null);
      uploadFolder.mutate(folderFiles);
      return;
    }
    if (inputMode === "link") {
      setActionError(null);
      setActionMessage(null);
      retrieve.mutate();
      return;
    }
    if (!selectedZip) return;
    setActionError(null);
    setActionMessage(null);
    uploadMutation.mutate(selectedZip);
  };

  const repositories = reposQuery.data?.repositories ?? [];
  const capData = capMapQuery.data?.map_json ?? null;
  const uploading = retrieve.isPending || uploadMutation.isPending || uploadFolder.isPending;
  const selectionReady = inputMode === "link"
    ? /^https:\/\/github\.com\/[\w-]+\/[\w.-]+\/?$/.test(repositoryUrl.trim())
    : inputMode === "folder" ? Boolean(folder && !folder.error && limits.data) : Boolean(selectedZip);

  return (
    <div style={{ display: "grid", gap: 16 }}>
      {actionError ? <ErrorBanner message={actionError} /> : null}
      {latestRepoJob?.status === "failed" ? (
        <ErrorBanner
          message={
            extractErrorDetail(latestRepoJob.error_json) ??
            "Latest PHP AST analysis job failed. Check the Jobs tab for details."
          }
        />
      ) : null}
      {actionMessage ? (
        <div className="alert alert-info" role="status">
          <span>{actionMessage}</span>
        </div>
      ) : null}

      {canWrite ? (
        <div className="panel">
          <h2 className="panel-title" style={{ marginBottom: 6 }}>
            Add your PHP application
          </h2>
          <p style={{ fontSize: 12.5, color: "var(--text-muted)", marginBottom: 12 }}>
            Choose a source to inspect. The platform reads your PHP code without running it.
          </p>
          <form onSubmit={handleUploadSubmit} style={{ display: "grid", gap: 10 }}>
            <div className="action-row" aria-label="Application source">
              <button type="button" className="btn" disabled={uploading} aria-pressed={inputMode === "zip"} onClick={() => { clearFolder(); setInputMode("zip"); }}>Upload ZIP</button>
              <button type="button" className="btn" disabled={uploading} aria-pressed={inputMode === "link"} onClick={() => { clearFolder(); setSelectedZip(null); setInputMode("link"); }}>Use repository link</button>
              <button type="button" className="btn" disabled={uploading} aria-pressed={inputMode === "folder"} onClick={() => { setSelectedZip(null); setInputMode("folder"); }}>Select local folder</button>
            </div>
            {inputMode === "link" ? <label>Public GitHub repository
              <input type="url" required value={repositoryUrl} onChange={e => setRepositoryUrl(e.target.value)}
                placeholder="https://github.com/owner/repository" />
            </label> : inputMode === "folder" ? <>
              <input
                ref={(input) => {
                  folderInputRef.current = input;
                  input?.setAttribute("webkitdirectory", "");
                }}
                type="file"
                multiple
                aria-label="Select PHP project folder"
                disabled={uploading || !limits.data}
                onChange={(event) => {
                  setFolderFiles(Array.from(event.currentTarget.files ?? []));
                  setActionError(null);
                  setActionMessage(null);
                }}
              />
              {limits.isPending && <p role="status">Loading folder upload limits…</p>}
              {limits.error && <ErrorBanner message={limits.error.message} onRetry={() => void limits.refetch()} />}
              {folder?.name && <div className="action-row">
                <span>{folder.name} · {folderFiles?.length} files · {formatBytes(folder.bytes)}</span>
                <button type="button" className="btn btn-sm" disabled={uploading} onClick={clearFolder}>Clear folder</button>
              </div>}
              {folder?.error && <ErrorBanner message={folder.error} />}
              {uploadFolder.isPending && <label>
                {uploadPercent < 100 ? `Uploading folder… ${uploadPercent}%` : "Validating repository snapshot…"}
                {" "}<progress aria-label="Folder upload progress" max={100} value={uploadPercent} />
              </label>}
            </> : <div
              className="field input-dropzone"
              onDragOver={(event) => event.preventDefault()}
              onDrop={(event) => {
                event.preventDefault();
                if (uploading) return;
                const files = event.dataTransfer.files;
                if (files.length === 0) return;
                if (fileInputRef.current) fileInputRef.current.value = "";
                if (files.length !== 1 || !files[0].name.toLowerCase().endsWith(".zip")) {
                  setSelectedZip(null);
                  setActionError("Select one PHP repository ZIP archive.");
                  return;
                }
                setSelectedZip(files[0]);
                setActionError(null);
              }}
            >
              <label htmlFor="php-zip-file" className="field-label">Select PHP repository ZIP archive</label>
              <input
                id="php-zip-file"
                ref={fileInputRef}
                type="file"
                accept=".zip,application/zip"
                disabled={uploading}
                aria-describedby="php-zip-hint"
                onChange={(e) => {
                  setSelectedZip(e.target.files?.[0] ?? null);
                  setActionError(null);
                }}
              />
              <span className="field-hint" id="php-zip-hint">Drop one ZIP archive or browse for a file.</span>
              {selectedZip && <span className="input-file-queue" role="status">{selectedZip.name} · {formatBytes(selectedZip.size)}</span>}
            </div>}
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={uploading || !selectionReady}
              >
                <FileArchive size={14} aria-hidden="true" />
                <span>{inputMode === "link" ? (retrieve.isPending ? "Retrieving…" : "Retrieve repository")
                  : inputMode === "folder" ? (uploadFolder.isPending ? "Uploading…" : "Upload folder")
                  : (uploadMutation.isPending ? "Uploading..." : "Upload PHP ZIP")}</span>
              </button>
              <button
                type="button"
                className="btn"
                disabled={repositories.length === 0 || uploading || analyseMutation.isPending}
                onClick={() => {
                  setActionError(null);
                  setActionMessage(null);
                  analyseMutation.mutate();
                }}
              >
                <Play size={14} aria-hidden="true" />
                <span>
                  {analyseMutation.isPending ? "Queueing..." : "Run PHP AST Analysis"}
                </span>
              </button>
              {latestRepoJob ? (
                <span style={{ display: "inline-flex", gap: 8, alignItems: "center", fontSize: 12.5 }}>
                  <span>Application analysis</span>
                  <StatusBadge status={latestRepoJob.status} />
                  <AnalysisProgress percent={latestRepoJob.progress_pct} step={latestRepoJob.current_step} />
                </span>
              ) : null}
            </div>
          </form>
        </div>
      ) : null}

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Uploaded Repository Snapshots ({repositories.length})</h2>
            <p className="panel-subtitle">Content-addressed ZIP archives with excluded-file audit</p>
          </div>
        </div>
        {reposQuery.isLoading ? (
          <TableSkeleton rows={2} />
        ) : repositories.length === 0 ? (
          <EmptyState
            title="No PHP repository uploaded yet"
            description="Upload a ZIP, select a local folder, or retrieve a public GitHub repository, then run analysis."
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Archive</th>
                  <th>Snapshot</th>
                  <th>Status</th>
                  <th>Safe Files</th>
                  <th>Excluded</th>
                  <th>Size</th>
                </tr>
              </thead>
              <tbody>
                {repositories.map((repo) => (
                  <tr key={repo.id}>
                    <td className="mono" style={{ fontSize: 12.5 }}>
                      {repo.retrieval_metadata?.repository ?? repo.retrieval_metadata?.folder_name ?? repo.original_filename}
                    </td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {repo.retrieval_metadata?.commit ? "Commit " : repo.origin_kind === "folder_upload" ? "Folder " : "ZIP "}
                      {(repo.retrieval_metadata?.commit ?? repo.archive_sha256).slice(0, 12)}
                      {repo.retrieval_metadata && <div>{repo.retrieval_metadata.reference}</div>}
                    </td>
                    <td>
                      <StatusBadge status={repo.analysis_status} />
                      {repo.analysis_status === "failed" && extractErrorDetail(repo.error_json) ? (
                        <div style={{ fontSize: 11.5, color: "var(--danger, #b91c1c)", marginTop: 4 }}>
                          {extractErrorDetail(repo.error_json)}
                        </div>
                      ) : null}
                    </td>
                    <td className="tabular">{repo.file_count}</td>
                    <td className="tabular">{repo.excluded_files_count}</td>
                    <td className="tabular">{formatBytes(repo.byte_size)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              PHP CapabilityMap {capMapQuery.data ? `(v${capMapQuery.data.version})` : ""}
            </h2>
            <p className="panel-subtitle">
              Language-neutral static AST evidence with secret redaction &amp; certainty status
            </p>
          </div>
          {capMapQuery.data ? (
            <label style={{ fontSize: 12, color: "var(--text-muted)" }}>
              Version:
              <input
                type="number"
                min={1}
                className="input"
                style={{ width: 72, marginLeft: 6 }}
                value={mapVersion ?? capMapQuery.data.version}
                onChange={(e) => {
                  const n = Number(e.target.value);
                  setMapVersion(Number.isFinite(n) && n >= 1 ? n : undefined);
                }}
              />
            </label>
          ) : null}
        </div>

        {capMapQuery.isLoading ? (
          <TableSkeleton rows={3} />
        ) : capMapQuery.isError || !capData ? (
          <EmptyState
            title="CapabilityMap not generated yet"
            description="Add a PHP repository and click Run PHP AST Analysis."
          />
        ) : (
          <div style={{ display: "grid", gap: 14 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12.5, color: "var(--text-muted)" }}>Analysis adapter</span>
              <span className="badge badge-info">
                {capMapQuery.data?.primary_framework ?? capData.framework_detection.primary_framework}
              </span>
              <span style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
                PHP parser target <strong>{capData.framework_detection.parser_target_php_version ?? "newest"}</strong> (
                {capData.framework_detection.php_version_resolution_status.replaceAll("_", " ")})
              </span>
              {capData.framework_detection.php_version_constraint && (
                <span className="tag-chip">Declared PHP {capData.framework_detection.php_version_constraint}</span>
              )}
              {capData.framework_detection.detected_frameworks.length > 0 && (
                <span className="tag-chip">
                  Declared dependencies{" "}
                  {capData.framework_detection.detected_frameworks
                    .map((fw) =>
                      fw.version_constraint ? `${fw.name} (${fw.version_constraint})` : fw.name
                    )
                    .join(", ")}
                </span>
              )}
            </div>

            <StatusSummary
              ariaLabel="Application Code Map summary"
              items={[
                {
                  label: "PHP Files Analysed",
                  value: capData.coverage.analyzed_php_files,
                  detail: `${capData.coverage.excluded_files_count} excluded`,
                  tone: capData.coverage.syntax_error_files.length > 0 ? "warn" : "info",
                },
                {
                  label: "Routes",
                  value: capData.routes.length,
                  detail: `${capData.controllers.length} controllers · ${capData.services.length} services`,
                  tone: "info",
                },
                {
                  label: "Persistence & HTTP",
                  value: capData.persistence_models.length + capData.external_http_clients.length,
                  detail: `${capData.persistence_models.length} models · ${capData.external_http_clients.length} HTTP clients`,
                },
                {
                  label: "Auth & Validation",
                  value: capData.auth_and_middleware.length + capData.validation_rules.length,
                  detail:
                    capData.coverage.syntax_error_files.length > 0
                      ? `${capData.coverage.syntax_error_files.length} syntax error(s)`
                      : "0 syntax errors",
                  tone: capData.coverage.syntax_error_files.length > 0 ? "warn" : "success",
                },
              ]}
            />

            {capData.repository_index && <RepositoryInventory index={capData.repository_index} />}
            <div className="tabs" role="tablist" aria-label="CapabilityMap sections">
              {(
                [
                  ["routes", `Routes (${capData.routes.length})`],
                  ["reuse", "Reuse Candidates"],
                  ["flow", `Code Flow (${capData.relationships.length})`],
                  [
                    "controllers",
                    `Controllers & Services (${capData.controllers.length + capData.services.length})`,
                  ],
                  ["persistence", `Persistence (${capData.persistence_models.length})`],
                  ["http", `External HTTP (${capData.external_http_clients.length})`],
                  [
                    "auth",
                    `Auth & Validation (${capData.auth_and_middleware.length + capData.validation_rules.length})`,
                  ],
                  [
                    "responses",
                    `Responses & Config (${capData.responses_and_errors.length + capData.config_references.length})`,
                  ],
                  ["coverage", "Coverage & Warnings"],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={capSection === key}
                  className={`tab-btn ${capSection === key ? "active" : ""}`}
                  onClick={() => setCapSection(key)}
                >
                  {label}
                </button>
              ))}
            </div>

            {capSection === "reuse" ? (
              <ReuseCandidateList capData={capData} />
            ) : null}

            {capSection === "flow" ? (
              <CodeFlowVisualizer relationships={capData.relationships} />
            ) : null}

            {capSection === "routes" ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Method</th>
                      <th>Path</th>
                      <th>Handler</th>
                      <th>Guards, Middleware &amp; I/O</th>
                      <th>Status</th>
                      <th>Evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(capData.routes as CapRouteItem[]).map((r, i) => {
                      const guards = r.auth_guards ?? [];
                      const middleware = r.middleware ?? [];
                      const reqParams = r.request_params ?? [];
                      const respStatuses = r.response_statuses ?? [];
                      const hasDetails =
                        guards.length > 0 ||
                        middleware.length > 0 ||
                        reqParams.length > 0 ||
                        respStatuses.length > 0;
                      return (
                        <tr key={`${r.method}-${r.path}-${i}`}>
                          <td>
                            <span className="badge badge-info">{r.method}</span>
                          </td>
                          <td className="mono">{r.path}</td>
                          <td className="mono" style={{ fontSize: 12 }}>
                            {r.handler_symbol ?? "—"}
                          </td>
                          <td style={{ fontSize: 11.5 }}>
                            {!hasDetails ? (
                              <span>—</span>
                            ) : (
                              <div style={{ display: "grid", gap: 3 }}>
                                {guards.length > 0 ? (
                                  <div>
                                    <span className="badge badge-warn">
                                      Guards: {guards.join(", ")}
                                    </span>
                                  </div>
                                ) : null}
                                {middleware.length > 0 ? (
                                  <div className="mono">Middleware: {middleware.join(", ")}</div>
                                ) : null}
                                {reqParams.length > 0 ? (
                                  <div className="mono">Params: {reqParams.join(", ")}</div>
                                ) : null}
                                {respStatuses.length > 0 ? (
                                  <div className="mono">Statuses: {respStatuses.join(", ")}</div>
                                ) : null}
                              </div>
                            )}
                          </td>
                          <td>
                            <StatusBadge status={r.implementation_status} />
                          </td>
                          <td>
                            <EvidenceList refs={r.evidence} />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : null}

            {capSection === "controllers" ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Role</th>
                      <th>Class</th>
                      <th>Dependencies</th>
                      <th>Status</th>
                      <th>Evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {capData.controllers.map((c) => (
                      <tr key={`ctrl-${c.class_fqn}`}>
                        <td>Controller</td>
                        <td className="mono">{c.class_fqn}</td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {c.dependencies.join(", ") || "—"}
                        </td>
                        <td>
                          <StatusBadge status={c.implementation_status} />
                        </td>
                        <td>
                          <EvidenceList refs={c.evidence} />
                        </td>
                      </tr>
                    ))}
                    {capData.services.map((s) => (
                      <tr key={`svc-${s.class_fqn}`}>
                        <td>Service</td>
                        <td className="mono">{s.class_fqn}</td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {s.injected_dependencies.join(", ") || "—"}
                        </td>
                        <td>
                          <StatusBadge status={s.implementation_status} />
                        </td>
                        <td>
                          <EvidenceList refs={s.evidence} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}

            {capSection === "persistence" ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Style</th>
                      <th>Entity / Table</th>
                      <th>Operations</th>
                      <th>Columns / Fields</th>
                      <th>Status</th>
                      <th>Evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(capData.persistence_models as CapPersistenceItem[]).map((p, i) => (
                      <tr key={`${p.entity_name}-${i}`}>
                        <td>
                          <span className="badge">{p.persistence_style}</span>
                        </td>
                        <td className="mono">{p.table_or_collection ?? p.entity_name}</td>
                        <td>{p.operations.join(", ")}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>
                          {(p.columns_or_fields ?? []).join(", ") || "—"}
                        </td>
                        <td>
                          <StatusBadge status={p.implementation_status} />
                        </td>
                        <td>
                          <EvidenceList refs={p.evidence} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}

            {capSection === "http" ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Library</th>
                      <th>Method</th>
                      <th>Target</th>
                      <th>Caller</th>
                      <th>Status</th>
                      <th>Evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {capData.external_http_clients.map((h, i) => (
                      <tr key={`${h.client_library}-${i}`}>
                        <td>
                          <span className="badge">{h.client_library}</span>
                        </td>
                        <td>{h.http_method ?? "—"}</td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {h.target_url_or_expr ?? "—"}
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>
                          {h.caller_symbol ?? "—"}
                        </td>
                        <td>
                          <StatusBadge status={h.implementation_status} />
                        </td>
                        <td>
                          <EvidenceList refs={h.evidence} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}

            {capSection === "auth" ? (
              <div style={{ display: "grid", gap: 12 }}>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Kind</th>
                        <th>Mechanism</th>
                        <th>Scope</th>
                        <th>Status</th>
                        <th>Evidence</th>
                      </tr>
                    </thead>
                    <tbody>
                      {capData.auth_and_middleware.map((a, i) => (
                        <tr key={`${a.name}-${i}`}>
                          <td>
                            <span className="badge badge-info">{a.kind}</span>
                          </td>
                          <td>{a.header_or_mechanism ?? a.name}</td>
                          <td className="mono" style={{ fontSize: 12 }}>
                            {a.enforcement_scope ?? "—"}
                          </td>
                          <td>
                            <StatusBadge status={a.implementation_status} />
                          </td>
                          <td>
                            <EvidenceList refs={a.evidence} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {capData.validation_rules.length > 0 ? (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Target Symbol</th>
                          <th>Validation Rules</th>
                          <th>Status</th>
                          <th>Evidence</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capData.validation_rules.map((vr, i) => (
                          <tr key={`${vr.target_symbol ?? "val"}-${i}`}>
                            <td className="mono">{vr.target_symbol ?? "—"}</td>
                            <td style={{ fontSize: 12 }}>
                              {Object.entries(vr.rules_by_field).length === 0 ? (
                                <span>—</span>
                              ) : (
                                <div style={{ display: "grid", gap: 3 }}>
                                  {Object.entries(vr.rules_by_field).map(([field, rules]) => (
                                    <div key={field} className="mono">
                                      <strong>{field}</strong>: {rules.join(", ")}
                                    </div>
                                  ))}
                                </div>
                              )}
                            </td>
                            <td>
                              <StatusBadge status={vr.implementation_status} />
                            </td>
                            <td>
                              <EvidenceList refs={vr.evidence} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <EmptyState
                    title="No validation rules detected"
                    description="No FormRequest rules, Laravel validator calls, or Symfony Assert constraints were extracted."
                  />
                )}
              </div>
            ) : null}

            {capSection === "responses" ? (
              <div style={{ display: "grid", gap: 14 }}>
                {capData.responses_and_errors.length > 0 ? (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Handler</th>
                          <th>Status Codes &amp; Content Types</th>
                          <th>Exceptions</th>
                          <th>Status</th>
                          <th>Evidence</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capData.responses_and_errors.map((re, i) => (
                          <tr key={`${re.handler_symbol ?? "resp"}-${i}`}>
                            <td className="mono">{re.handler_symbol ?? "—"}</td>
                            <td style={{ fontSize: 12 }}>
                              <div>{re.status_codes.join(", ") || "—"}</div>
                              {re.content_types.length > 0 && (
                                <div className="mono" style={{ color: "var(--text-muted)" }}>
                                  {re.content_types.join(", ")}
                                </div>
                              )}
                            </td>
                            <td className="mono" style={{ fontSize: 12 }}>
                              {re.exception_classes.join(", ") || "—"}
                            </td>
                            <td>
                              <StatusBadge status={re.implementation_status} />
                            </td>
                            <td>
                              <EvidenceList refs={re.evidence} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <EmptyState
                    title="No response or exception handlers recorded"
                    description="No explicit HTTP status responses or exception blocks were extracted."
                  />
                )}

                {capData.config_references.length > 0 && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Config Key</th>
                          <th>Access Pattern</th>
                          <th>Source File</th>
                          <th>Status</th>
                          <th>Evidence</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capData.config_references.map((cfg, i) => (
                          <tr key={`${cfg.config_key}-${i}`}>
                            <td className="mono">{cfg.config_key}</td>
                            <td>
                              <span className="badge">{cfg.access_pattern}</span>
                            </td>
                            <td className="mono" style={{ fontSize: 12 }}>
                              {cfg.source_file}
                            </td>
                            <td>
                              <StatusBadge status={cfg.implementation_status} />
                            </td>
                            <td>
                              <EvidenceList refs={cfg.evidence} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ) : null}

            {capSection === "coverage" ? (
              <div style={{ display: "grid", gap: 12 }}>
                <StatusSummary
                  ariaLabel="Coverage metrics"
                  items={[
                    { label: "Total Files in Archive", value: capData.coverage.total_files_in_archive },
                    { label: "Analysed PHP Files", value: capData.coverage.analyzed_php_files, tone: "info" },
                    { label: "Excluded Files", value: capData.coverage.excluded_files_count },
                    {
                      label: "Syntax Errors",
                      value: capData.coverage.syntax_error_files.length,
                      tone: capData.coverage.syntax_error_files.length > 0 ? "warn" : "success",
                    },
                    {
                      label: "Dynamic Constructs",
                      value: capData.coverage.unresolved_dynamic_constructs.length,
                      tone: capData.coverage.unresolved_dynamic_constructs.length > 0 ? "warn" : "neutral",
                    },
                  ]}
                />

                {capData.coverage.limitations.length > 0 && (
                  <div className="alert alert-warn" style={{ marginBottom: 0 }}>
                    <div style={{ display: "grid", gap: 4 }}>
                      <strong>Analysis coverage limitations</strong>
                      {capData.coverage.limitations.map((lim, idx) => (
                        <span key={idx}>{lim}</span>
                      ))}
                    </div>
                  </div>
                )}

                {capData.analysis_warnings.length > 0 && (
                  <div className="alert alert-warn" style={{ marginBottom: 0 }}>
                    <div style={{ display: "grid", gap: 4 }}>
                      <strong>Analysis warnings</strong>
                      {capData.analysis_warnings.map((warn, idx) => (
                        <span key={idx}>{warn}</span>
                      ))}
                    </div>
                  </div>
                )}

                {capData.coverage.syntax_error_files.length > 0 && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Syntax Error File</th>
                          <th>Line</th>
                          <th>Reason</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capData.coverage.syntax_error_files.map((item, idx) => (
                          <tr key={`${item.file_path}-${idx}`}>
                            <td className="mono">{item.file_path}</td>
                            <td className="mono">{item.line_start ?? "—"}</td>
                            <td>{item.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {capData.coverage.unresolved_dynamic_constructs.length > 0 && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Dynamic Construct File</th>
                          <th>Line</th>
                          <th>Kind</th>
                          <th>Reason</th>
                        </tr>
                      </thead>
                      <tbody>
                        {capData.coverage.unresolved_dynamic_constructs.map((item, idx) => (
                          <tr key={`${item.file_path}-${item.line}-${idx}`}>
                            <td className="mono">{item.file_path}</td>
                            <td className="mono">{item.line}</td>
                            <td>
                              <span className="badge badge-warn">{item.kind}</span>
                            </td>
                            <td>{item.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {capData.coverage.syntax_error_files.length === 0 &&
                  capData.coverage.unresolved_dynamic_constructs.length === 0 &&
                  capData.coverage.limitations.length === 0 &&
                  capData.analysis_warnings.length === 0 && (
                    <div style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                      No syntax errors, version mismatches, or unresolved dynamic construct warnings were recorded.
                    </div>
                  )}

                {capData.framework_detection.composer_packages.length > 0 && (
                  <TechnicalDetails
                    label={`Composer Packages (${capData.framework_detection.composer_packages.length})`}
                    summary="Static dependency manifest"
                  >
                    <div className="chip-row">
                      {capData.framework_detection.composer_packages.map((pkg) => (
                        <span key={`${pkg.section}-${pkg.name}`} className="tag-chip mono">
                          {pkg.name}: {pkg.version_constraint} ({pkg.section})
                        </span>
                      ))}
                    </div>
                  </TechnicalDetails>
                )}
              </div>
            ) : null}

            <TechnicalDetails
              label="Technical Details & CapabilityMap Raw JSON"
              summary={`Snapshot ${capMapQuery.data?.snapshot_hash?.slice(0, 12) ?? capData.snapshot_hash.slice(0, 12)}…`}
              jsonData={capData}
              jsonTitle={`CapabilityMap v${capMapQuery.data?.version ?? 1} Raw JSON`}
            />
          </div>
        )}
      </div>
    </div>
  );
}
