import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  enqueueAnalyseDocs,
  fetchDocumentationUrl,
  getServiceSpec,
  listDocumentation,
  uploadDocumentationFile,
} from "../../api/documentation";
import { listJobs } from "../../api/jobs";
import { useAuth } from "../../auth/AuthContext";
import { StatusBadge } from "../../components/ui/StatusBadge";
import type { DocEvidenceRef, DocumentationListResponse } from "../../types/api";
import { ServiceSpecViewer } from "./ServiceSpecViewer";
import { SourceExtractionList } from "./SourceExtractionList";

function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `docs-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function fetchAllDocumentationSections(caseId: string): Promise<DocumentationListResponse> {
  const pageSize = 200;
  const maxSections = 1000;
  const first = await listDocumentation(caseId, "", pageSize, 0);
  if (first.total_sections <= first.sections.length || first.sections.length === 0) {
    return first;
  }
  const seenIds = new Set(first.sections.map((s) => s.id));
  const allSections = [...first.sections];
  for (let offset = pageSize; offset < first.total_sections && allSections.length < maxSections; offset += pageSize) {
    const nextPage = await listDocumentation(caseId, "", pageSize, offset);
    if (nextPage.sections.length === 0) {
      break;
    }
    let added = 0;
    for (const sec of nextPage.sections) {
      if (!seenIds.has(sec.id)) {
        seenIds.add(sec.id);
        allSections.push(sec);
        added += 1;
      }
    }
    if (added === 0) {
      break;
    }
  }
  return {
    sources: first.sources,
    sections: allSections,
    total_sections: first.total_sections,
  };
}

interface DocumentationTabProps {
  caseId: string;
  highlightSourceId?: string | null;
}

interface FailedUploadItem {
  filename: string;
  message: string;
}

interface UploadSummaryState {
  uploaded: string[];
  failed: FailedUploadItem[];
}

export function DocumentationTab({ caseId, highlightSourceId }: DocumentationTabProps) {
  const { selectedWorkspaceId, canWrite } = useAuth();
  const queryClient = useQueryClient();

  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [urlInput, setUrlInput] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [uploadSummary, setUploadSummary] = useState<UploadSummaryState | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [userExpandedSourceIds, setUserExpandedSourceIds] = useState<Set<string> | null>(null);
  const [highlightedSourceId, setHighlightedSourceId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const trackedJobIdRef = useRef<string | null>(null);
  const handledTerminalKeyRef = useRef<string | null>(null);
  const prevJobStatusRef = useRef<string | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documentation", selectedWorkspaceId, caseId],
    queryFn: () => fetchAllDocumentationSections(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
  });

  const specQuery = useQuery({
    queryKey: ["service-spec", selectedWorkspaceId, caseId, "latest"],
    queryFn: () => getServiceSpec(caseId),
    enabled: Boolean(selectedWorkspaceId && caseId),
    retry: false,
  });

  const jobsQuery = useQuery({
    queryKey: ["jobs", selectedWorkspaceId, { caseId, jobType: "analyse_docs" }],
    queryFn: () => listJobs({ caseId, jobType: "analyse_docs", limit: 10, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId && caseId),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const hasActiveDocJob = items.some(
        (j) =>
          j.job_type === "analyse_docs" &&
          (j.status === "queued" || j.status === "running")
      );
      return hasActiveDocJob ? 2000 : false;
    },
  });

  const latestDocJob = useMemo(
    () => (jobsQuery.data?.items ?? []).find((j) => j.job_type === "analyse_docs") ?? null,
    [jobsQuery.data]
  );

  const sources = useMemo(() => docsQuery.data?.sources ?? [], [docsQuery.data]);
  const sections = docsQuery.data?.sections ?? [];
  const hasServiceSpec = Boolean(specQuery.data);

  useEffect(() => {
    const curStatus = latestDocJob?.status ?? null;
    const prevStatus = prevJobStatusRef.current;
    prevJobStatusRef.current = curStatus;

    if (!latestDocJob) {
      return;
    }

    const isTerminal =
      curStatus === "succeeded" || curStatus === "failed" || curStatus === "cancelled";
    if (!isTerminal) {
      return;
    }

    const terminalKey = `${latestDocJob.id}:${curStatus}`;
    const transitionedFromActive = prevStatus === "queued" || prevStatus === "running";
    const matchesTrackedJob = trackedJobIdRef.current === latestDocJob.id;

    if (
      (transitionedFromActive || matchesTrackedJob) &&
      handledTerminalKeyRef.current !== terminalKey
    ) {
      handledTerminalKeyRef.current = terminalKey;
      trackedJobIdRef.current = null;
      void queryClient.invalidateQueries({
        queryKey: ["documentation", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["service-spec", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["integration", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["audit", selectedWorkspaceId, caseId],
      });
    }
  }, [latestDocJob, selectedWorkspaceId, caseId, queryClient]);

  const effectiveExpandedSourceIds = useMemo(() => {
    if (userExpandedSourceIds !== null) {
      return userExpandedSourceIds;
    }
    if (!hasServiceSpec) {
      return new Set(sources.map((s) => s.id));
    }
    return new Set(
      sources
        .filter(
          (s) =>
            s.parse_status === "failed" || s.parse_status === "needs_ocr_or_manual_review"
        )
        .map((s) => s.id)
    );
  }, [userExpandedSourceIds, hasServiceSpec, sources]);

  const uploadMutation = useMutation({
    mutationFn: async (files: File[]): Promise<UploadSummaryState> => {
      const uploaded: string[] = [];
      const failed: FailedUploadItem[] = [];
      for (const file of files) {
        try {
          const result = await uploadDocumentationFile(caseId, file);
          uploaded.push(
            result.deduplicated ? `${file.name} (already uploaded)` : file.name
          );
        } catch (err) {
          failed.push({
            filename: file.name,
            message: err instanceof Error ? err.message : "Upload failed.",
          });
        }
      }
      return { uploaded, failed };
    },
    onSuccess: (summary) => {
      setUploadSummary(summary);
      setActionError(null);
      setActionSuccess(null);
      if (summary.uploaded.length > 0) {
        setSelectedFiles([]);
        if (fileInputRef.current) {
          fileInputRef.current.value = "";
        }
        void queryClient.invalidateQueries({
          queryKey: ["documentation", selectedWorkspaceId, caseId],
        });
        void queryClient.invalidateQueries({
          queryKey: ["integration", selectedWorkspaceId, caseId],
        });
        void queryClient.invalidateQueries({
          queryKey: ["audit", selectedWorkspaceId, caseId],
        });
      }
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "Documentation upload failed.");
    },
  });

  const urlMutation = useMutation({
    mutationFn: (url: string) => fetchDocumentationUrl(caseId, url),
    onSuccess: (res) => {
      setActionError(null);
      setUploadSummary(null);
      setActionSuccess(
        res.deduplicated
          ? `URL document "${res.source.original_filename}" matched an existing source (deduplicated).`
          : `Fetched URL documentation "${res.source.original_filename}". Click "Run Documentation Analysis" to extract and merge.`
      );
      setUrlInput("");
      void queryClient.invalidateQueries({
        queryKey: ["documentation", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["integration", selectedWorkspaceId, caseId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["audit", selectedWorkspaceId, caseId],
      });
    },
    onError: (err) => {
      setActionSuccess(null);
      setActionError(err instanceof Error ? err.message : "URL fetch failed.");
    },
  });

  const analyseMutation = useMutation({
    mutationFn: () => enqueueAnalyseDocs(caseId, newIdempotencyKey()),
    onSuccess: (job) => {
      setActionError(null);
      setUploadSummary(null);
      trackedJobIdRef.current = job.id;
      setActionSuccess(
        "Documentation analysis queued. Extracting each document individually and building the unified Service Specification..."
      );
      void queryClient.invalidateQueries({ queryKey: ["jobs", selectedWorkspaceId] });
      void queryClient.invalidateQueries({
        queryKey: ["integration", selectedWorkspaceId, caseId],
      });
    },
    onError: (err) => {
      setActionSuccess(null);
      setActionError(err instanceof Error ? err.message : "Failed to start documentation analysis.");
    },
  });

  const handleToggleSource = (sourceId: string) => {
    setUserExpandedSourceIds((prev) => {
      const base = prev ? new Set(prev) : new Set(effectiveExpandedSourceIds);
      if (base.has(sourceId)) {
        base.delete(sourceId);
      } else {
        base.add(sourceId);
      }
      return base;
    });
  };

  const handleExpandAllSources = () => {
    setUserExpandedSourceIds(new Set(sources.map((s) => s.id)));
  };

  const handleCollapseAllSources = () => {
    setUserExpandedSourceIds(new Set());
  };

  const handleInspectEvidence = (ev: DocEvidenceRef) => {
    if (!ev.source_id) {
      return;
    }
    setSearchInput("");
    setUserExpandedSourceIds((prev) => {
      const base = prev ? new Set(prev) : new Set(effectiveExpandedSourceIds);
      base.add(ev.source_id);
      return base;
    });
    setHighlightedSourceId(ev.source_id);
    const targetEl = document.getElementById(`doc-source-${ev.source_id}`);
    if (targetEl && typeof targetEl.scrollIntoView === "function") {
      targetEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  };

  useEffect(() => {
    if (!highlightSourceId) return;
    if (!sources.some((s) => s.id === highlightSourceId)) return;
    setSearchInput("");
    setUserExpandedSourceIds((prev) => {
      const base = prev ? new Set(prev) : new Set<string>();
      base.add(highlightSourceId);
      return base;
    });
    setHighlightedSourceId(highlightSourceId);
    const targetEl = document.getElementById(`doc-source-${highlightSourceId}`);
    if (targetEl && typeof targetEl.scrollIntoView === "function") {
      targetEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [highlightSourceId, sources]);

  const activeDocJobRunning =
    latestDocJob !== null &&
    (latestDocJob.status === "queued" || latestDocJob.status === "running");

  const hasPendingUploadedSources = sources.some((s) => s.parse_status === "uploaded");
  const allSourcesFailed = sources.length > 0 && sources.every((s) => s.parse_status === "failed");
  const hasPdfOrProseOnly =
    sources.length > 0 &&
    !hasServiceSpec &&
    !allSourcesFailed &&
    !hasPendingUploadedSources &&
    !activeDocJobRunning;

  const latestDocError =
    latestDocJob?.error_json && typeof latestDocJob.error_json.message === "string"
      ? latestDocJob.error_json.message
      : null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      {actionError && (
        <div className="alert alert-error" role="alert" style={{ marginBottom: 0 }}>
          <span>{actionError}</span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActionError(null)}
          >
            Dismiss
          </button>
        </div>
      )}
      {actionSuccess && (
        <div className="alert alert-info" role="status" style={{ marginBottom: 0 }}>
          <span>{actionSuccess}</span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActionSuccess(null)}
          >
            Dismiss
          </button>
        </div>
      )}

      {uploadSummary && uploadSummary.uploaded.length > 0 && (
        <div className="alert alert-success" role="status" style={{ marginBottom: 0 }}>
          <div>
            <strong>
              Uploaded {uploadSummary.uploaded.length} documentation file
              {uploadSummary.uploaded.length === 1 ? "" : "s"}
            </strong>
            : {uploadSummary.uploaded.join(", ")}. Click &quot;Run Documentation Analysis&quot; to process.
          </div>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setUploadSummary(null)}
          >
            Dismiss
          </button>
        </div>
      )}

      {uploadSummary && uploadSummary.failed.length > 0 && (
        <div className="alert alert-error" role="alert" style={{ marginBottom: 0 }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <strong>
              {uploadSummary.failed.length} file
              {uploadSummary.failed.length === 1 ? "" : "s"} could not be uploaded
              {uploadSummary.uploaded.length > 0 ? " (valid files were preserved)" : ""}
            </strong>
            {uploadSummary.failed.map((item) => (
              <span key={item.filename}>
                <strong>{item.filename}:</strong> {item.message}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Area A — Document Upload & Analysis Controls */}
      <div className="panel">
        <div className="panel-header" style={{ flexWrap: "wrap" }}>
          <div>
            <h2 className="panel-title">Documentation Upload &amp; Processing</h2>
            <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
              Upload multiple OpenAPI, Postman, Markdown, HTML, or PDF files to extract and merge one unified Service Specification.
            </div>
          </div>
          {canWrite && (
            <button
              type="button"
              className="btn btn-primary"
              disabled={sources.length === 0 || analyseMutation.isPending || activeDocJobRunning}
              onClick={() => analyseMutation.mutate()}
            >
              {analyseMutation.isPending || activeDocJobRunning
                ? "Analysing Documents..."
                : hasServiceSpec
                ? "Re-run Documentation Analysis"
                : "Run Documentation Analysis"}
            </button>
          )}
        </div>

        <div className="panel-body">
          {!canWrite ? (
            <div className="alert alert-info" style={{ marginBottom: 0 }}>
              Viewer role is read-only. Uploading documentation or running analysis requires developer or admin access.
            </div>
          ) : (
            <div className="grid-2">
              <div
                className="field input-dropzone"
                onDragOver={(event) => event.preventDefault()}
                onDrop={(event) => {
                  event.preventDefault();
                  if (uploadMutation.isPending) return;
                  const files = Array.from(event.dataTransfer.files);
                  if (files.length === 0) return;
                  if (fileInputRef.current) fileInputRef.current.value = "";
                  setSelectedFiles(files);
                }}
              >
                <label htmlFor="doc-files" className="field-label">
                  Select documentation files
                </label>
                <input
                  ref={fileInputRef}
                  id="doc-files"
                  type="file"
                  multiple
                  accept=".json,.yaml,.yml,.pdf,.md,.markdown,.html,.htm"
                  className="input"
                  disabled={uploadMutation.isPending}
                  aria-describedby="doc-file-formats"
                  style={{ paddingTop: 6 }}
                  onChange={(e) => {
                    const list = e.target.files ? Array.from(e.target.files) : [];
                    setSelectedFiles(list);
                  }}
                />
                <span className="field-hint" id="doc-file-formats">
                  Drop files here or browse for OpenAPI, Postman, Markdown, HTML, or PDF.
                </span>
                {selectedFiles.length > 0 && (
                  <ul className="input-file-queue" aria-label="Selected documentation files">
                    {selectedFiles.map((file, index) => (
                      <li key={`${file.name}-${index}`}>{file.name}</li>
                    ))}
                  </ul>
                )}
                <div style={{ marginTop: 8 }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={selectedFiles.length === 0 || uploadMutation.isPending}
                    onClick={() => uploadMutation.mutate(selectedFiles)}
                  >
                    {uploadMutation.isPending
                      ? "Uploading..."
                      : `Upload Selected Documentation${
                          selectedFiles.length > 0 ? ` (${selectedFiles.length})` : ""
                        }`}
                  </button>
                </div>
              </div>

              <div className="field" style={{ marginBottom: 0 }}>
                <label htmlFor="doc-url-input" className="field-label">
                  Or fetch HTTPS documentation URL
                </label>
                <div style={{ display: "flex", gap: 8 }}>
                  <input
                    id="doc-url-input"
                    type="url"
                    className="input"
                    placeholder="https://docs.provider.example/openapi.yaml"
                    value={urlInput}
                    onChange={(e) => setUrlInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn"
                    disabled={!urlInput.trim() || urlMutation.isPending}
                    onClick={() => urlMutation.mutate(urlInput.trim())}
                  >
                    {urlMutation.isPending ? "Fetching..." : "Fetch URL"}
                  </button>
                </div>
                <span className="field-hint">
                  Fetches external documentation safely without enabling SSRF to private hosts.
                </span>
              </div>
            </div>
          )}

          {latestDocJob &&
            (latestDocJob.status === "queued" ||
              latestDocJob.status === "running" ||
              latestDocJob.status === "failed") && (
              <div
                className={
                  latestDocJob.status === "failed"
                    ? "alert alert-error"
                    : "alert alert-info"
                }
                style={{ marginTop: 14, marginBottom: 0 }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <StatusBadge status={latestDocJob.status} />
                  <span>
                    {latestDocJob.status === "failed"
                      ? latestDocError || "Documentation analysis could not complete."
                      : `Processing uploaded documentation (${latestDocJob.progress_pct}%)${
                          latestDocJob.current_step
                            ? ` · ${latestDocJob.current_step.replaceAll("_", " ")}`
                            : ""
                        }`}
                  </span>
                </div>
              </div>
            )}
        </div>
      </div>

      {/* Area C — Primary Result: Unified Service Specification */}
      {specQuery.data ? (
        <ServiceSpecViewer
          specRecord={specQuery.data}
          onInspectEvidence={handleInspectEvidence}
        />
      ) : hasPdfOrProseOnly ? (
        <div className="panel" data-testid="pdf-only-notice-panel">
          <div className="panel-header">
            <h3 className="panel-title">Unified Service Specification</h3>
            <span className="badge badge-warn">Awaiting Structured Endpoints</span>
          </div>
          <div className="panel-body">
            <div className="alert alert-info" style={{ marginBottom: 0 }}>
              <span>
                Your PDF or prose documents were extracted cleanly into Individual Document Extractions below. Because no structured OpenAPI or Postman endpoint definitions were present, a final API specification was not invented. Upload an OpenAPI or Postman specification to generate the combined Service Specification.
              </span>
            </div>
          </div>
        </div>
      ) : allSourcesFailed ? (
        <div className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Unified Service Specification</h3>
            <span className="badge badge-danger">No Valid Sources</span>
          </div>
          <div className="panel-body">
            <div className="alert alert-error" style={{ marginBottom: 0 }}>
              <span>
                All uploaded documents failed processing. Inspect the error details in Individual Document Extractions below and upload a valid document to build a Service Specification.
              </span>
            </div>
          </div>
        </div>
      ) : (
        <div className="panel">
          <div className="panel-header">
            <h3 className="panel-title">Unified Service Specification</h3>
            <span className="badge">Not Generated Yet</span>
          </div>
          <div className="panel-body" style={{ color: "var(--text-muted)", fontSize: 13 }}>
            {sources.length === 0
              ? "Upload provider documentation files above and run Documentation Analysis to produce one combined Service Specification."
              : "Documents uploaded. Click \"Run Documentation Analysis\" above to extract individual facts and generate the combined Service Specification."}
          </div>
        </div>
      )}

      {/* Area B — Secondary Verification: Individual Document Extractions */}
      <SourceExtractionList
        sources={sources}
        sections={sections}
        sourceSummary={specQuery.data?.spec_json?.source_summary ?? []}
        searchQuery={searchInput}
        onSearchQueryChange={setSearchInput}
        expandedSourceIds={effectiveExpandedSourceIds}
        highlightedSourceId={highlightedSourceId}
        onToggleSource={handleToggleSource}
        onExpandAll={handleExpandAllSources}
        onCollapseAll={handleCollapseAllSources}
      />
    </div>
  );
}
