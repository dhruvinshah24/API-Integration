import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { listCaseAuditEvents } from "../../api/audit";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import type { AuditEvent, IntegrationPlanDraft } from "../../types/api";

function field(value: unknown, key: string): unknown {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)[key] : undefined;
}

function label(value: unknown): string | null {
  return typeof value === "string" ? value.replaceAll("_", " ") : null;
}

function reviewCall(event: AuditEvent) {
  const data = event.details_json;
  const findings = Array.isArray(data.verified_findings) ? data.verified_findings : [];
  return (
    <li key={event.id}>
      <strong>{label(data.stage) ?? "Provider call"}{typeof data.ordinal === "number" ? ` · call ${data.ordinal}` : ""}</strong>
      {" · "}{label(data.status) ?? "Reserved"}
      {typeof data.latency_ms === "number" && <> · {data.latency_ms} ms</>}
      {label(data.error_category) && <p>{label(data.error_category)}</p>}
      {findings.length > 0 && (
        <ul aria-label="Verified critique findings">
          {findings.map((finding, index) => <li key={index}>
            <strong>{label(field(finding, "severity")) ?? "Finding"}</strong>
            {" · "}{label(field(finding, "kind")) ?? "Review finding"}
            {typeof field(finding, "requirement_id") === "string" && <> · <code>{String(field(finding, "requirement_id"))}</code></>}
            {typeof field(finding, "file_path") === "string" && <> · <code>{String(field(finding, "file_path"))}</code></>}
            {label(field(finding, "resolution")) && <> · {label(field(finding, "resolution"))}</>}
          </li>)}
        </ul>
      )}
      <p className="muted">
        {[data.provider, data.model, data.prompt_version].filter((value): value is string => typeof value === "string").join(" · ")}
      </p>
    </li>
  );
}

export function PlanAIReviewHistory({ caseId, workspaceId, jobId, summary }: {
  caseId: string;
  workspaceId: string | null;
  jobId: string | null;
  summary: IntegrationPlanDraft["ai_review"];
}) {
  const [open, setOpen] = useState(false);
  const history = useInfiniteQuery({
    queryKey: ["plan-ai-history", workspaceId, caseId, jobId],
    enabled: open && Boolean(workspaceId && jobId),
    initialPageParam: 0,
    queryFn: ({ pageParam }) => listCaseAuditEvents(caseId, { limit: 100, offset: pageParam }),
    getNextPageParam: (page) => page.items.length && page.offset + page.items.length < page.total
      ? page.offset + page.items.length : undefined,
  });
  const matching = new Map<string, AuditEvent>();
  for (const event of history.data?.pages.flatMap((page) => page.items) ?? []) {
    if (event.case_id !== caseId || event.resource_type !== "job" || event.resource_id !== jobId
      || !["ai.review.call_reserved", "ai.review.call_recorded"].includes(event.event_type)) continue;
    const ordinal = event.details_json.ordinal;
    if (typeof ordinal !== "number") continue;
    const prior = matching.get(String(ordinal));
    if (!prior || event.event_type === "ai.review.call_recorded") matching.set(String(ordinal), event);
  }
  const calls = [...matching.values()].sort(
    (left, right) => Number(left.details_json.ordinal) - Number(right.details_json.ordinal),
  );

  return <details className="integration-review-history" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>AI review history</summary>
    {summary?.status === "passed" ? (
      <p>AI review passed · {summary.calls} provider calls · {summary.refinements} refinements. Human approval is required before execution.</p>
    ) : <p>No AI review outcome was saved for this plan version.</p>}
    {!jobId && <p>This version has no linked generation job.</p>}
    {open && jobId && workspaceId && (
      <>
        {history.isPending && <p role="status">Loading review history…</p>}
        {history.isError && <ErrorBanner message="AI review history is unavailable." onRetry={() => void history.refetch()} />}
        {calls.length > 0 && <ol aria-label="AI provider calls">{calls.map(reviewCall)}</ol>}
        {history.isSuccess && !history.hasNextPage && calls.length === 0 && (
          <p>No AI review events were recorded for this generation job.</p>
        )}
        {history.hasNextPage && <button type="button" className="btn btn-sm" disabled={history.isFetchingNextPage}
          onClick={() => void history.fetchNextPage()}>
          {history.isFetchingNextPage ? "Loading…" : "Search older audit events"}
        </button>}
      </>
    )}
  </details>;
}
