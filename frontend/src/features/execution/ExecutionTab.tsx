import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, GitCompare, Play, RefreshCw, ShieldCheck } from "lucide-react";
import { useRef, useState } from "react";
import {
  applyExecutionPatch, getExecutionDecision, getExecutionDelivery, getExecutionProgress,
  listExecutions, prepareExecutionDelivery, startExecution, validateExecutionStep,
} from "../../api/execution";
import { getPlanVersion } from "../../api/planning";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import type {
  ExecutionProgress, ExecutionRun, ExecutionValidation, IntegrationCase, PlanStepDraft,
} from "../../types/api";
import { newPlanningIdempotencyKey } from "../planning/planningUtils";
import { ExecutionReview } from "./ExecutionReview";
import "./execution.css";

const POLL_MS = 4000;
const checkNames = { scope: "Approved scope", security: "Security", lint: "PHP syntax", static: "Static analysis", tests: "PHPUnit" };
const checkDetails: Record<string, string> = {
  no_offline_tests: "No offline tests were found.",
  unsafe_diff: "The change triggered a security rule. Review the approved code and service origins.",
  scope_mismatch: "The change differs from the approved file scope.",
  timeout: "The sandbox timed out. Validation can be retried.",
  tests_incomplete: "PHPUnit did not complete the test suite.",
  sandbox_unavailable: "The PHP sandbox is unavailable.",
  lint_failed: "PHP reported a syntax error.",
  static_failed: "PHPStan reported an issue.",
  unsupported_dependency_profile: "The offline sandbox cannot satisfy the repository’s declared dependency versions.",
  runner_version_missing: "The sandbox could not confirm which PHPUnit version ran.",
  tests_failed: "One or more tests failed.",
};
const statusText: Record<ExecutionRun["status"], string> = {
  initializing: "Preparing snapshot", initialized: "In progress", failed: "Initialization failed",
  accepted: "Accepted", rejected: "Rejected", closed: "Closed",
};
const active = (run: ExecutionRun) => run.status === "initialized" || run.status === "initializing";
const short = (value: string) => value.slice(0, 12);

function isEligiblePhpPath(path: string): boolean {
  // Mirror the execution API's path checks for the patch picker. The API also
  // verifies the operation and the current Git tree when a patch is submitted.
  return path.toLowerCase().endsWith(".php") && path.split("/").every((part) => {
    const deviceName = part.split(".", 1)[0].trimEnd();
    return part.length > 0 && !part.startsWith(".") && !/[. ]$/.test(part)
      && !/[<>:"|?*\\]/.test(part)
      && !Array.from(part).some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127)
      && !/^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])$/i.test(deviceName)
      && !/^(?:vendor|node_modules)$/i.test(part)
      && !/(?:^|[._-])(?:secret|credentials?|password|token)(?:[._-]|$)/i.test(part);
  });
}

export function ExecutionTab({ integration, workspaceId, canWrite, onReviewPlan }: {
  integration: IntegrationCase;
  workspaceId: string;
  canWrite: boolean;
  onReviewPlan: () => void;
}) {
  const caseId = integration.id;
  const queryClient = useQueryClient();
  const root = ["executions", workspaceId, caseId] as const;
  const [selected, setSelected] = useState<string>();
  const [confirmation, setConfirmation] = useState<{ version: number; digest: string; key: string }>();
  const runs = useQuery({ queryKey: root, queryFn: () => listExecutions(caseId), refetchInterval: POLL_MS });
  const currentVersion = integration.active_plan_version;
  const currentPlan = useQuery({
    queryKey: ["execution-plan", workspaceId, caseId, currentVersion],
    queryFn: () => getPlanVersion(caseId, currentVersion!),
    enabled: currentVersion !== null && canWrite,
    retry: false,
  });
  const run = runs.data?.find((entry) => entry.id === selected) ?? runs.data?.[0];
  const approval = currentPlan.data?.approvals.find((entry) =>
    entry.decision === "approved" && entry.applicable_to_current_inputs);
  const canStart = canWrite && runs.isSuccess && currentPlan.isSuccess && !runs.data.some(active)
    && integration.status === "approved" && currentPlan.data?.is_current
    && currentPlan.data?.approval_applicable_to_current_inputs && approval;
  const start = useMutation({
    mutationFn: (request: NonNullable<typeof confirmation>) =>
      startExecution(caseId, request.version, request.digest, request.key),
    onSuccess: (result) => {
      queryClient.setQueryData<ExecutionRun[]>(root, (entries) => [
        result, ...(entries ?? []).filter((entry) => entry.id !== result.id),
      ]);
      setSelected(result.id);
      setConfirmation(undefined);
      void queryClient.invalidateQueries({ queryKey: root });
    },
    onError: () => {
      void runs.refetch();
      void currentPlan.refetch();
    },
  });
  const confirmedStillCurrent = confirmation && canStart
    && confirmation.version === approval.plan_version && confirmation.digest === approval.approval_digest;

  return <div className="execution-tab">
    <section className="panel">
      <div className="panel-header execution-header">
        <div>
          <h2 className="panel-title">Execution &amp; Delivery</h2>
          <p className="panel-subtitle">Validate approved PHP changes in an isolated snapshot and record a delivery decision.</p>
        </div>
        {canStart && !confirmation && <button type="button" className="btn btn-primary" onClick={() => {
          start.reset();
          setConfirmation({ version: approval.plan_version, digest: approval.approval_digest, key: newPlanningIdempotencyKey("execution") });
        }}><Play size={16} aria-hidden="true" /> Start execution</button>}
      </div>
      {!canWrite && <p className="execution-note">Read-only access. Developers and admins can start runs, validate changes, and record decisions.</p>}
      {runs.isLoading && <p role="status">Loading execution runs…</p>}
      {runs.error && <ErrorBanner message={runs.error.message} onRetry={() => void runs.refetch()} />}
      {currentPlan.error && !run && canWrite && <ErrorBanner message={currentPlan.error.message} onRetry={() => void currentPlan.refetch()} />}
      {runs.isSuccess && !run && !confirmation && <div className="execution-note">
        {canStart ? "No execution runs yet. The current approved plan is ready to start."
          : "No execution runs yet. An approved plan for the current inputs is required."}
        {!canStart && <button type="button" className="btn btn-sm" onClick={onReviewPlan}>Review plan</button>}
      </div>}
      {confirmation && <div className="execution-confirm" role="group" aria-label="Confirm execution">
        <strong>Start from approved plan v{confirmation.version}?</strong>
        <p>This creates an isolated snapshot for the approved implementation steps.</p>
        <p>Approval digest <code>{confirmation.digest}</code></p>
        {!confirmedStillCurrent && <p role="alert">The plan or run state changed. Refresh and review the current approval.</p>}
        {start.error && <ErrorBanner message={start.error.message} />}
        <div className="execution-actions">
          <button type="button" className="btn btn-primary" disabled={!confirmedStillCurrent || start.isPending}
            onClick={() => start.mutate(confirmation)}>{start.isPending ? "Starting…" : "Confirm start"}</button>
          <button type="button" className="btn" disabled={start.isPending} onClick={() => setConfirmation(undefined)}>Cancel</button>
        </div>
      </div>}
      {run && <label className="execution-select">
        Execution run
        <select value={run.id} onChange={(event) => setSelected(event.target.value)}>
          {runs.data?.map((entry) => <option key={entry.id} value={entry.id}>
            Plan v{entry.plan_version} · {statusText[entry.status]} · {new Date(entry.created_at).toLocaleString()}
          </option>)}
        </select>
      </label>}
    </section>
    {run && <ExecutionRunPanel key={run.id} run={run} caseId={caseId} workspaceId={workspaceId}
      canWrite={canWrite} onReviewPlan={onReviewPlan} />}
  </div>;
}

function ExecutionRunPanel({ run, caseId, workspaceId, canWrite, onReviewPlan }: {
  run: ExecutionRun; caseId: string; workspaceId: string; canWrite: boolean;
  onReviewPlan: () => void;
}) {
  const queryClient = useQueryClient();
  const key = ["executions", workspaceId, caseId, run.id] as const;
  const plan = useQuery({
    queryKey: ["execution-plan", workspaceId, caseId, run.plan_version],
    queryFn: () => getPlanVersion(caseId, run.plan_version),
    retry: false,
  });
  const progress = useQuery({
    queryKey: [...key, "progress"],
    queryFn: () => getExecutionProgress(caseId, run.id),
    refetchInterval: active(run) ? POLL_MS : false,
  });
  const delivery = useQuery({
    queryKey: [...key, "delivery"],
    queryFn: () => getExecutionDelivery(caseId, run.id),
    refetchInterval: active(run) ? POLL_MS : false,
  });
  const decision = useQuery({
    queryKey: [...key, "decision"],
    queryFn: () => getExecutionDecision(caseId, run.id),
    refetchInterval: active(run) ? POLL_MS : false,
  });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["executions", workspaceId, caseId] });
  const prepare = useMutation({
    mutationFn: () => prepareExecutionDelivery(caseId, run.id),
    onSuccess: (result) => queryClient.setQueryData([...key, "delivery"], result),
    onError: refresh,
  });
  const steps = plan.data?.plan_json.api_integration_steps ?? [];
  const proposals = plan.data?.plan_json.proposed_file_changes ?? [];
  const approvedFilesByStep = new Map(steps.map((step) => [
    step.step_id,
    [...new Set([
      ...(step.affected_files ?? []),
      ...(plan.data?.plan_json.plan_review?.steps.find((entry) => entry.step_id === step.step_id)
        ?.supporting_tests?.map((test) => test.file_path) ?? []),
      ...proposals.filter((proposal) =>
        proposal.requirement_ids.every((id) => step.target_requirement_ids?.includes(id)))
        .map((proposal) => proposal.file_path),
    ])].filter(isEligiblePhpPath),
  ]));
  const records = progress.data?.steps ?? [];
  const byStep = new Map(records.map((entry) => [entry.step_id, entry]));
  const receipts = decision.data?.closeout_evidence?.validation_receipts ?? records.flatMap((entry) => entry.validation ? [entry.validation] : []);
  const validated = records.filter((entry) => entry.validation?.status === "passed").length;
  const writable = canWrite && run.status === "initialized" && progress.isSuccess && progress.data.inputs_current;
  const blocked = run.status === "initialized" && progress.isSuccess && !progress.data.inputs_current;
  const canApplyNext = progress.data?.can_apply_next_step === true;
  const failed = records.some((entry) => entry.validation?.status === "failed");
  const archived = Boolean(run.cleaned_at);
  const stepsWithoutScope = run.status === "initialized" && !archived && progress.isSuccess
    ? steps.filter((step) =>
      !byStep.has(step.step_id) && !approvedFilesByStep.get(step.step_id)?.length).length
    : 0;

  return <>
    <section className="panel" aria-label="Execution progress">
      <div className="panel-header execution-header">
        <div><h3 className="panel-title">Execution progress</h3>
          <p className="panel-subtitle">Plan v{run.plan_version} · {statusText[run.status]}</p></div>
        <button type="button" className="btn btn-sm" onClick={refresh}><RefreshCw size={14} aria-hidden="true" /> Refresh</button>
      </div>
      {blocked && <p className="execution-warning" role="status">
        {progress.data?.preflight_blocker?.detail ?? "The approved inputs changed."}
        {" "}{canWrite ? "You can close this run and preserve its available review evidence."
          : "A developer or admin can close this run."}
      </p>}
      {writable && !canApplyNext && <p className="execution-warning" role="status">
        The current Git head must pass validation before another step can be applied.
      </p>}
      {run.status === "failed" && <p role="alert">The execution snapshot could not be prepared. Start a new run when the approved inputs are ready.</p>}
      {archived && <p className="execution-note">Workspace cleanup completed. Saved delivery artifacts and decisions are available below.</p>}
      {progress.isLoading && !archived && <p role="status">Loading step progress…</p>}
      {progress.error && !archived && <ErrorBanner message={progress.error.message} onRetry={refresh} />}
      {plan.error && <ErrorBanner message={plan.error.message} onRetry={() => void plan.refetch()} />}
      {!archived && progress.data && steps.length > 0 && <>
        <label className="execution-meter">
          <span>{validated} of {steps.length} steps validated</span>
          <progress value={validated} max={steps.length} />
        </label>
        <ol className="execution-steps" aria-label="Approved execution steps">
          {steps.map((step) => <ExecutionStep key={`${run.id}:${step.step_id}`} step={step} state={byStep.get(step.step_id)}
            approvedFiles={approvedFilesByStep.get(step.step_id) ?? []}
            writable={writable && !decision.data} caseId={caseId} runId={run.id} onChange={refresh}
            canApplyNext={canApplyNext}
            dependenciesPassed={step.depends_on.every((id) => byStep.get(id)?.validation?.status === "passed")}
            atHead={progress.data?.head_commit === byStep.get(step.step_id)?.commit} />)}
        </ol>
      </>}
      <details className="execution-auxiliary">
        <summary><ShieldCheck size={15} aria-hidden="true" /> Validation receipts and open questions</summary>
        <ValidationOverview receipts={receipts} archived={archived} />
        {!!plan.data?.plan_json.open_questions.length && <ul className="execution-findings">
          {plan.data.plan_json.open_questions.map((question) => <li key={question.question_id}>
            <strong>{question.question}</strong><br />{question.why_needed}
          </li>)}
        </ul>}
      </details>
    </section>
    <section className="panel" aria-label="Delivery review">
      <div className="panel-header execution-header">
        <h3 className="panel-title execution-icon-title"><GitCompare size={17} aria-hidden="true" /> Delivery review</h3>
        {writable && !delivery.data && !decision.data && steps.length > 0 && validated === steps.length &&
          <button type="button" className="btn btn-primary" disabled={prepare.isPending}
            onClick={() => prepare.mutate()}>{prepare.isPending ? "Preparing…" : "Prepare delivery"}</button>}
      </div>
      {delivery.isLoading && <p role="status">Loading saved delivery…</p>}
      {!delivery.data && !delivery.isLoading && <p className="execution-note">
        {stepsWithoutScope
          ? `Delivery is blocked. Plan review is required for ${stepsWithoutScope} of ${steps.length} steps with no eligible PHP files to patch.`
          : run.status === "initialized" && !archived && !decision.data
            ? "Delivery artifacts become available after every approved step passes validation and delivery is prepared."
            : "No saved delivery artifacts are available for this run."}
      </p>}
      {!delivery.data && stepsWithoutScope > 0 &&
        <button type="button" className="btn btn-sm" onClick={onReviewPlan}>Review plan scope</button>}
      {delivery.error && <ErrorBanner message={delivery.error.message} onRetry={refresh} />}
      {decision.error && <ErrorBanner message={decision.error.message} onRetry={refresh} />}
      {prepare.error && <ErrorBanner message={prepare.error.message} />}
      <ExecutionReview
        caseId={caseId} workspaceId={workspaceId} run={run} delivery={delivery.data ?? null}
        decision={decision.data ?? null}
        canDecide={writable && decision.isSuccess && delivery.isSuccess
          && progress.data?.head_commit === delivery.data?.head_commit}
        canClose={canWrite && decision.isSuccess && (blocked || (writable && failed))}
        canWrite={canWrite}
      />
    </section>
  </>;
}

function ValidationOverview({ receipts, archived }: { receipts: ExecutionValidation[]; archived: boolean }) {
  const security = receipts.flatMap((receipt) => receipt.checks.filter((check) => check.kind === "security"));
  const failures = receipts.flatMap((receipt) => receipt.checks
    .filter((check) => check.status !== "passed")
    .map((check) => ({ step: receipt.step_id, check, attempt: receipt.repair_attempt })));
  return <>
    {security.length > 0 && <p className="execution-icon-title"><CheckCircle2 size={16} aria-hidden="true" />
      {security.filter((check) => check.status === "passed").length} of {security.length} recorded security checks passed.</p>}
    {receipts.length === 0 && <p className="execution-note">
      {archived ? "Saved validation and security reports are listed in the delivery artifacts." : "Validation results appear here as steps are checked."}
    </p>}
    {failures.length > 0 && <ul className="execution-findings">
      {failures.map(({ step, check, attempt }) => <li key={`${step}:${attempt}:${check.kind}`}>
        <strong>{step} · {checkNames[check.kind]} · {check.status}</strong><br />
        {checkDetails[check.code] ?? check.code.replaceAll("_", " ")}
      </li>)}
    </ul>}
  </>;
}

function ExecutionStep({ step, state, approvedFiles, writable, dependenciesPassed, canApplyNext, atHead, caseId, runId, onChange }: {
  step: PlanStepDraft;
  state?: ExecutionProgress["steps"][number];
  approvedFiles: string[];
  writable: boolean;
  dependenciesPassed: boolean;
  canApplyNext: boolean;
  atHead: boolean;
  caseId: string;
  runId: string;
  onChange: () => void;
}) {
  const file = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState<string>();
  const savedValidation = state?.validation;
  const repair = savedValidation?.status === "failed" && savedValidation.repair_attempt < 2 && atHead;
  const patch = useMutation({
    mutationFn: async () => {
      const selected = file.current?.files?.[0];
      if (!selected || selected.size > 262_144) throw new Error("Choose a structured JSON patch up to 256 KiB.");
      const value: unknown = JSON.parse(await selected.text());
      if (!value || typeof value !== "object" || !("patches" in value) || !Array.isArray(value.patches)) {
        throw new Error("The JSON file must contain a patches array.");
      }
      return applyExecutionPatch(caseId, runId, step.step_id, repair ? { ...value, repair_of: state?.commit } : value);
    },
    onSuccess: () => {
      if (file.current) file.current.value = "";
      setFileName(undefined);
    },
    onSettled: onChange,
  });
  const validate = useMutation({
    mutationFn: () => validateExecutionStep(caseId, runId, step.step_id),
    onSettled: onChange,
  });
  const lastError = validate.data?.status === "error" && validate.data.step_commit === state?.commit
    && (!savedValidation || state?.can_revalidate) ? validate.data : undefined;
  const validation = lastError ?? savedValidation;
  const label = validation?.status === "passed" ? "Validated"
    : validation?.status === "failed" ? "Validation failed"
    : validation?.status === "error" ? "Validation error"
    : state ? "Ready to validate" : !approvedFiles.length ? "Needs plan review"
    : !dependenciesPassed ? "Waiting for prerequisites"
    : writable && !canApplyNext ? "Waiting for head validation" : "Awaiting patch";
  const tone = validation?.status === "passed" ? "badge-success"
    : validation?.status === "failed" || validation?.status === "error" ? "badge-danger" : "badge-info";

  return <li className="execution-step">
    <div className="execution-header">
      <div><strong>{step.title}</strong><p className="panel-subtitle">{step.step_id}{state && <> · <code title={state.commit}>{short(state.commit)}</code></>}</p></div>
      <span className={`badge ${tone}`}>{label}</span>
    </div>
    <details>
      <summary>Step files and checks</summary>
      {(state?.files.length || approvedFiles.length) > 0 && <ul className="execution-files">
        {(state?.files ?? approvedFiles).map((path) => <li key={path}><code>{path}</code></li>)}
      </ul>}
      {!state && !approvedFiles.length && <p>This plan step has no eligible PHP files to patch.</p>}
      {validation && <ul className="execution-findings">
        {validation.checks.map((check) => <li key={check.kind}>
          <strong>{checkNames[check.kind]}{check.tool_version && ` ${check.tool_version}`} · {check.status}</strong>
          {check.code !== "ok" && !(lastError && check.status === "error") &&
            <> — {checkDetails[check.code] ?? check.code.replaceAll("_", " ")}</>}
        </li>)}
      </ul>}
      {!dependenciesPassed && step.depends_on.length > 0 && <p>Prerequisites: {step.depends_on.join(", ")}</p>}
    </details>
    {writable && approvedFiles.length > 0 && dependenciesPassed && ((!state && canApplyNext) || repair) && <div className="execution-actions">
        <label className="execution-select">Structured patch for {step.step_id}
          <input type="file" accept=".json,application/json" ref={file}
            onChange={(event) => setFileName(event.target.files?.[0]?.name)} />
        </label>
        <button type="button" className="btn" disabled={!fileName || patch.isPending}
          onClick={() => patch.mutate()}>{patch.isPending ? "Applying…" : repair ? "Apply repair" : "Apply patch"}</button>
    </div>}
    {patch.error && <ErrorBanner message={patch.error.message} />}
    {lastError?.checks.filter((check) => check.status === "error").map((check) =>
      <ErrorBanner key={check.kind} message={checkDetails[check.code] ?? check.code.replaceAll("_", " ")} />)}
    {writable && state && dependenciesPassed && (!validation || validation.status === "error" || state.can_revalidate) &&
      <button type="button" className="btn btn-sm execution-validate" disabled={validate.isPending}
        onClick={() => validate.mutate()}>{validate.isPending ? "Validating…" : lastError ? "Retry validation"
          : state.can_revalidate ? "Revalidate step" : "Validate step"}</button>}
    {validate.error && <ErrorBanner message={validate.error.message} />}
  </li>;
}
