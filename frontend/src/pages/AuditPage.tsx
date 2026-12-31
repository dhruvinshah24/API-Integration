import { useQuery } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { useState } from "react";
import { ApiError } from "../api/client";
import { listIntegrations } from "../api/integrations";
import { useAuth } from "../auth/AuthContext";
import { EmptyState } from "../components/ui/EmptyState";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { TableSkeleton } from "../components/ui/LoadingSkeleton";
import { AuditTab } from "../features/audit/AuditTab";

export function AuditPage() {
  const { selectedWorkspaceId } = useAuth();
  const [selectedCaseId, setSelectedCaseId] = useState<string>("");

  const casesQuery = useQuery({
    queryKey: ["integrations", selectedWorkspaceId, { limit: 100, offset: 0 }],
    queryFn: () => listIntegrations({ limit: 100, offset: 0 }),
    enabled: Boolean(selectedWorkspaceId),
  });

  const cases = casesQuery.data?.items ?? [];
  const effectiveCaseId =
    cases.some((c) => c.id === selectedCaseId) ? selectedCaseId : (cases[0]?.id ?? "");

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">Activity / Audit</h1>
          <p className="page-subtitle">
            Inspect immutable audit events for an integration case in the active workspace.
          </p>
        </div>
      </div>

      {casesQuery.isLoading ? (
        <div className="panel">
          <TableSkeleton rows={4} />
        </div>
      ) : casesQuery.isError ? (
        <ErrorBanner
          message={
            casesQuery.error instanceof ApiError
              ? casesQuery.error.detail
              : "Failed to load integration cases."
          }
          onRetry={() => void casesQuery.refetch()}
        />
      ) : cases.length === 0 ? (
        <div className="panel">
          <EmptyState
            icon={<Activity size={28} />}
            title="No integration cases in this workspace"
            description="Create an integration case first to view its immutable audit trail."
          />
        </div>
      ) : (
        <>
          <div className="panel" style={{ marginBottom: 16 }}>
            <div className="field" style={{ maxWidth: 420 }}>
              <label className="field-label" htmlFor="audit-case-select">
                Integration Case
              </label>
              <select
                id="audit-case-select"
                className="select"
                value={effectiveCaseId}
                onChange={(e) => setSelectedCaseId(e.target.value)}
              >
                {cases.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.title} ({c.status})
                  </option>
                ))}
              </select>
            </div>
          </div>

          {effectiveCaseId && <AuditTab caseId={effectiveCaseId} />}
        </>
      )}
    </div>
  );
}
