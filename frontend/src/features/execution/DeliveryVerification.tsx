import { useQuery } from "@tanstack/react-query";
import { getExecutionValidationSummary } from "../../api/execution";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import type {
  ExecutionBehavioralReceipt, ExecutionDelivery, ExecutionVerificationRequirement,
} from "../../types/api";

const outcomeLabels = {
  resolved: "Resolved",
  partially_resolved: "Partially resolved",
  unchanged: "Unchanged",
  regressed: "Regressed",
  indeterminate: "Indeterminate",
} satisfies Record<ExecutionVerificationRequirement["outcome"], string>;

const testLabels = {
  passed: "Passed", failed: "Failed", unavailable: "Unavailable", not_executed: "Not executed",
};

function displayStatus(value: string | null) {
  return value?.replaceAll("_", " ") ?? "Unavailable";
}

export function DeliveryVerification({ caseId, workspaceId, delivery }: {
  caseId: string;
  workspaceId: string;
  delivery: ExecutionDelivery;
}) {
  const artifact = delivery.artifacts["validation-summary.json"];
  const summary = useQuery({
    queryKey: ["executions", workspaceId, caseId, delivery.run_id, "verification",
      delivery.head_commit, delivery.execution_binding_digest, artifact?.sha256],
    queryFn: () => getExecutionValidationSummary(caseId, delivery.run_id),
    enabled: !!artifact,
    staleTime: Infinity,
  });
  const report = summary.data?.post_execution;
  const matchesDelivery = report?.final_commit === delivery.head_commit
    && report.baseline_commit === delivery.baseline_commit
    && report.execution_binding_digest === delivery.execution_binding_digest;
  const legacy = !artifact || (summary.isSuccess && !report);
  const ready = matchesDelivery && report.schema_version === "1.0";

  return <section className="delivery-verification" aria-label="Saved delivery verification">
    <h4>Delivery verification</h4>
    {legacy && <p className="execution-note">This delivery has no saved post-execution verification.</p>}
    {!legacy && summary.isPending && <p role="status">Loading saved delivery verification…</p>}
    {summary.error && <ErrorBanner message={summary.error.message} onRetry={() => void summary.refetch()} />}
    {report && !matchesDelivery && <p role="alert">Saved verification does not match this delivery’s commits or execution binding.</p>}
    {matchesDelivery && !ready && <p>Saved verification uses an unsupported report version. The original artifact is available to download.</p>}
    {ready && <>
      <p className="execution-note">Final commit <code>{report.final_commit}</code></p>
      <div className="delivery-evidence-grid">
        <div>
          <h5>Static requirement comparison</h5>
          {report.analysis_status !== "complete" ? <p>Static analysis was unavailable{report.unavailable_code
            ? ` (${displayStatus(report.unavailable_code)})` : ""}.</p> : <>
            <p className="execution-note">Spec v{report.pinned_spec_version} · Matcher {report.comparison_matcher.engine} / {report.comparison_matcher.rules}</p>
            {report.outcomes && <ul className="delivery-outcomes" aria-label="Static comparison outcomes">
              {Object.entries(outcomeLabels).map(([key, label]) => <li key={key} className="badge">
                {report.outcomes?.[key as keyof typeof outcomeLabels] ?? 0} {label.toLowerCase()}
              </li>)}
            </ul>}
          </>}
          {!!report.regressions?.length && <p className="execution-warning">Regressions: {report.regressions.join(", ")}</p>}
          {!!report.unresolved?.length && <p>Unresolved requirements: {report.unresolved.length}</p>}
          {report.requirements?.length ? <details>
            <summary>View requirement outcomes and PHP evidence</summary>
            <ul className="execution-findings">{report.requirements.map((row) => <li key={row.requirement_id}>
              <strong>{row.requirement_id} · {outcomeLabels[row.outcome]}</strong>
              <p>{row.requirement} · {row.section}</p>
              <p>Baseline: {displayStatus(row.baseline_status)} · Final: {displayStatus(row.final_status)}</p>
              {row.baseline_status !== row.comparison_baseline_status &&
                <p>Baseline under current matcher: {displayStatus(row.comparison_baseline_status)}</p>}
              {row.static_final_evidence.length > 0 && <ul>{row.static_final_evidence.map((ref, index) =>
                <li key={index}><code>{ref.file_path}:{ref.line_start}{ref.line_end !== ref.line_start && `–${ref.line_end}`}</code>
                  {ref.symbol_name && <> · <code>{ref.symbol_name}</code></>}
                </li>)}</ul>}
            </li>)}</ul>
          </details> : <p className="execution-note">No requirement comparisons were saved.</p>}
        </div>
        <BehavioralVerification commit={report.final_commit} receipts={report.behavioral_tests ?? []}
          historical={report.historical_behavioral_tests} />
      </div>
    </>}
  </section>;
}

function BehavioralVerification({ commit, receipts, historical }: {
  commit: string;
  receipts: ExecutionBehavioralReceipt[];
  historical?: ExecutionBehavioralReceipt[] | null;
}) {
  const final = receipts.filter((receipt) => receipt.exact_final_commit && receipt.commit === commit);
  const older = [...receipts, ...(historical ?? [])].filter((receipt) => receipt.commit !== commit);
  return <div>
    <h5>Behavioral test results</h5>
    <p className="execution-note">Suite receipts are tied to their tested commits. Requirement-level test attribution is unavailable.</p>
    {final.length ? <BehavioralResults receipts={final} /> : <p>No behavioral test results were saved for the final commit.</p>}
    {older.length > 0 && <details>
      <summary>Behavioral test results from earlier commits ({older.length})</summary>
      <BehavioralResults receipts={older} />
    </details>}
    {historical === null && <p>Historical test receipts are unavailable.</p>}
  </div>;
}

function BehavioralResults({ receipts }: { receipts: ExecutionBehavioralReceipt[] }) {
  return <ul className="execution-findings">{receipts.map((receipt, i) => <li key={`${receipt.step_id}:${receipt.commit}:${i}`}>
    <strong>{receipt.step_id}</strong> · <code>{receipt.commit}</code>
    <ul>{receipt.suite_checks.map((check, index) => <li key={index}>
      {testLabels[check.status]}{check.version && ` · ${check.version}`}
      {check.code !== "ok" && ` · ${displayStatus(check.code)}`}
    </li>)}</ul>
  </li>)}</ul>;
}
