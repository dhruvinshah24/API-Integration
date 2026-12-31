import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { getAcceptedLocalUpdate, getExecutionArtifact, getExecutionChangeMatrix, recordExecutionDecision } from "../../api/execution";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import type { ExecutionDecision, ExecutionDelivery, ExecutionRun } from "../../types/api";
import { newPlanningIdempotencyKey } from "../planning/planningUtils";
import { DeliveryVerification } from "./DeliveryVerification";
import {
  applyLocalUpdate, clearLocalHandoff, loadLocalHandoff, localUpdateAvailable, pickLocalProject,
  saveLocalHandoff, type LocalDirectory,
} from "./localUpdate";

type ReviewAction = ExecutionDecision["decision"];
const labels = {
  accepted: "Accept delivery",
  rejected: "Reject delivery",
  closed: "Close run",
} as const;
const artifactLabels: Record<string, string> = {
  "final.diff": "Final diff",
  "change-matrix.json": "Change matrix",
  "validation-summary.json": "Validation and requirement verification",
  "security-report.json": "Security report",
  "rollback.patch": "Rollback patch",
};

export function ExecutionReview({ caseId, workspaceId, run, delivery, decision, canDecide, canClose, canWrite }: {
  caseId: string;
  workspaceId: string;
  run: ExecutionRun;
  delivery: ExecutionDelivery | null;
  decision: ExecutionDecision | null;
  canDecide: boolean;
  canClose: boolean;
  canWrite?: boolean;
}) {
  const queryClient = useQueryClient();
  const [action, setAction] = useState<ReviewAction>();
  const [reason, setReason] = useState("");
  const [reviewedDigest, setReviewedDigest] = useState<string>();
  const binding = `${workspaceId}/${caseId}/${run.id}/${delivery?.diff_sha256 ?? ""}`;
  const [local, setLocal] = useState<{ binding: string; folder: LocalDirectory }>();
  const [acceptOnly, setAcceptOnly] = useState(false);
  const [pickerError, setPickerError] = useState<string>();
  const folder = local?.binding === binding ? local.folder : undefined;
  const supported = localUpdateAvailable();
  const accepted = decision?.decision === "accepted";
  const handoffKey = ["local-delivery-handoff", binding] as const;
  const handoff = useQuery({
    queryKey: handoffKey,
    queryFn: async () => (await loadLocalHandoff(binding)) ?? null,
    enabled: Boolean(supported && accepted && delivery && canWrite),
    retry: false,
  });
  const startedWrite = useRef<string>();
  const writeBack = useMutation({
    mutationFn: async ({ directory, expected }: { directory: LocalDirectory; expected: ExecutionDelivery }) => {
      const bundle = await getAcceptedLocalUpdate(caseId, run.id);
      if (bundle.head_commit !== expected.head_commit || bundle.diff_sha256 !== expected.diff_sha256) {
        throw new Error("The accepted update differs from the reviewed delivery.");
      }
      await applyLocalUpdate(directory, bundle, binding);
      await saveLocalHandoff(binding, { directory, applied: true });
      queryClient.setQueryData(handoffKey, { directory, applied: true });
    },
  });
  const { mutate: updateFolder } = writeBack;
  useEffect(() => {
    if (!accepted || !delivery || !canWrite || !handoff.data || handoff.data.applied
        || startedWrite.current === binding) return;
    const directory = handoff.data.directory;
    let active = true;
    void directory.queryPermission?.({ mode: "readwrite" }).then((permission) => {
      if (active && permission === "granted" && startedWrite.current !== binding) {
        startedWrite.current = binding;
        updateFolder({ directory, expected: delivery });
      }
    }).catch(() => undefined);
    return () => { active = false; };
  }, [accepted, binding, canWrite, delivery, handoff.data, updateFolder]);
  const key = useRef<{ payload: string; value: string }>();
  const pending = useMutation({
    mutationFn: async ({ chosen, note, directory }: { chosen: ReviewAction; note: string; directory?: LocalDirectory }) => {
      if (chosen === "accepted" && supported) {
        if (directory) await saveLocalHandoff(binding, { directory, applied: false });
        else await clearLocalHandoff(binding);
      }
      const digest = chosen === "closed" ? undefined : delivery?.diff_sha256;
      const payload = JSON.stringify([chosen, note, digest]);
      if (key.current?.payload !== payload) key.current = { payload, value: newPlanningIdempotencyKey("delivery") };
      return recordExecutionDecision(
        caseId, run.id, run.execution_binding_digest, chosen, note, key.current.value, digest,
      );
    },
    onSuccess: (result, { directory }) => {
      if (result.decision === "accepted" && directory && delivery) {
        startedWrite.current = binding;
        updateFolder({ directory, expected: delivery });
      }
      queryClient.setQueryData(["executions", workspaceId, caseId, run.id, "decision"], result);
      setAction(undefined);
    },
    onSettled: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ["executions", workspaceId, caseId] }),
      queryClient.invalidateQueries({ queryKey: ["integration", workspaceId, caseId] }),
      queryClient.invalidateQueries({ queryKey: ["integrations", workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ["audit", workspaceId, caseId] }),
    ]),
  });
  const canRecord = canDecide && delivery !== null && reviewedDigest === delivery.diff_sha256;
  const actionAvailable = action === "closed" ? canClose : canRecord;
  const acceptanceReady = action !== "accepted" || Boolean(folder || acceptOnly);
  const choose = (next: ReviewAction) => {
    setAction(next);
    setReason("");
    setAcceptOnly(false);
    pending.reset();
  };
  const selectFolder = async (apply: boolean) => {
    setPickerError(undefined);
    try {
      const directory = await pickLocalProject();
      setLocal({ binding, folder: directory });
      setAcceptOnly(false);
      if (apply && delivery) {
        await saveLocalHandoff(binding, { directory, applied: false });
        startedWrite.current = binding;
        updateFolder({ directory, expected: delivery });
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setPickerError("The browser could not open the project folder. Check its folder permissions and try again.");
    }
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!action || !actionAvailable || !acceptanceReady || pending.isPending || (action !== "accepted" && !reason.trim())) return;
    pending.mutate({ chosen: action, note: reason.trim(), directory: folder });
  };

  return <div className="execution-review">
    {decision && <div className="execution-confirm" role="status">
      <strong>Delivery decision recorded: {decision.decision}</strong>
      <p>{new Date(decision.decided_at).toLocaleString()}</p>
      {decision.reason && <p>{decision.reason}</p>}
      {decision.closeout_evidence && <p>Blocker: {decision.closeout_evidence.blocker_code.replaceAll("_", " ")}.</p>}
      {decision.expected_diff_sha256 && <p>Reviewed diff <code>{decision.expected_diff_sha256}</code></p>}
    </div>}
    {accepted && delivery && canWrite && supported &&
      <div className="execution-actions">
        <button type="button" className="btn" disabled={writeBack.isPending}
          onClick={() => void selectFolder(true)}>
          {handoff.data && !handoff.data.applied ? "Resume local project update" : "Apply accepted changes to local folder"}
        </button>
      </div>}
    {accepted && delivery && canWrite && supported && handoff.isSuccess &&
      !handoff.data?.applied && !writeBack.isSuccess && !writeBack.isPending &&
      <p className="execution-note">{handoff.data
        ? `Update pending for ${handoff.data.directory.name}. If the browser asks for access again, select the same project folder.`
        : "This browser has no saved local update for this delivery. Choose the original project folder to apply or verify the accepted files."}</p>}
    {accepted && delivery && canWrite && !supported &&
      <p className="execution-note">Open this delivery in Chrome or Edge to choose a writable local folder.</p>}
    {writeBack.isPending && <p role="status">Checking and updating the selected project…</p>}
    {!writeBack.isPending && !writeBack.isError && (writeBack.isSuccess || handoff.data?.applied) &&
      <p role="status">The local project was verified against the accepted PHP files. Refresh your Laravel app.</p>}
    {handoff.isError && <p className="execution-note">Could not read the saved local update. Choose the original project folder to retry.</p>}
    {writeBack.error && <ErrorBanner message={writeBack.error.message} />}
    {pickerError && <ErrorBanner message={pickerError} />}
    {delivery && <>
      <DeliveryVerification caseId={caseId} workspaceId={workspaceId} delivery={delivery} />
      <DeliveryFiles key={delivery.diff_sha256} caseId={caseId} runId={run.id} workspaceId={workspaceId}
        delivery={delivery} canDecide={canDecide && !decision} reviewed={canRecord}
        onReviewed={() => setReviewedDigest(delivery.diff_sha256)} />
    </>}
    {!decision && !action && (canRecord || canClose) && <div className="execution-actions">
      {canRecord && <>
        <button type="button" className="btn btn-primary" onClick={() => choose("accepted")}>Accept delivery</button>
        <button type="button" className="btn" onClick={() => choose("rejected")}>Reject delivery</button>
      </>}
      {canClose && <button type="button" className="btn" onClick={() => choose("closed")}>Close run</button>}
    </div>}
    {!decision && action && <form className="execution-confirm" onSubmit={submit} aria-label="Confirm delivery decision">
      <strong>{labels[action]}?</strong>
      <p>{action === "accepted" ? "Acceptance records your approval of this validated delivery."
        : action === "rejected" ? "Rejection records your reason and releases the execution slot."
        : "Closeout records the blocker, preserves available evidence, and releases the execution slot."}</p>
      {action !== "closed" && delivery && <p>Reviewed diff <code>{delivery.diff_sha256}</code></p>}
      {action === "accepted" && <div className="execution-actions">
        {supported && <button type="button" className="btn" disabled={pending.isPending} onClick={() => void selectFolder(false)}>
          {folder ? "Change local project folder" : "Choose local project folder to update after acceptance"}
        </button>}
        {!supported && <p>To accept and update in one step, open this delivery in Chrome or Edge with writable folder access.</p>}
        {folder && <>
          <span>Apply to {folder.name} after acceptance</span>
        </>}
        <label>
          <input type="checkbox" checked={acceptOnly} disabled={pending.isPending} onChange={(event) => {
            setAcceptOnly(event.target.checked);
            if (event.target.checked) setLocal(undefined);
          }} /> Accept only and leave the original project files as they are
        </label>
      </div>}
      {action !== "accepted" && <label className="execution-select">
        {action === "rejected" ? "Rejection reason" : "Closeout reason"}
        <input required maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>}
      {!actionAvailable && <p role="alert">This action is unavailable for the current run state.</p>}
      {pending.error && <ErrorBanner message={pending.error.message} />}
      <div className="execution-actions">
        <button type="submit" className="btn btn-primary"
          disabled={!actionAvailable || !acceptanceReady || pending.isPending || (action !== "accepted" && !reason.trim())}>
          {pending.isPending ? "Recording…" : action === "accepted" && folder ? "Accept and update original project"
            : `Confirm ${action === "accepted" ? "acceptance" : action === "rejected" ? "rejection" : "closeout"}`}
        </button>
        <button type="button" className="btn" disabled={pending.isPending} onClick={() => setAction(undefined)}>Cancel</button>
      </div>
    </form>}
  </div>;
}

function filePath(block: string) {
  const lines = block.split("\n");
  const header = lines.find((line) => line.startsWith("+++ ") && line !== "+++ /dev/null")
    ?? lines.find((line) => line.startsWith("--- "));
  const path = header?.slice(4).split("\t", 1)[0].trimEnd() ?? "";
  const unquoted = path.startsWith('"') ? path.slice(1, -1) : path;
  return unquoted.slice(2).replace(/(?:\\[0-7]{3})+/g, (octets) =>
    decodeURIComponent(octets.replace(/\\([0-7]{3})/g, (_, byte: string) =>
      `%${Number.parseInt(byte, 8).toString(16).padStart(2, "0")}`)));
}

function DeliveryFiles({ caseId, workspaceId, runId, delivery, canDecide, reviewed, onReviewed }: {
  caseId: string; workspaceId: string; runId: string; delivery: ExecutionDelivery;
  canDecide: boolean; reviewed: boolean; onReviewed: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState("");
  const [path, setPath] = useState("");
  const [page, setPage] = useState(0);
  const key = ["executions", workspaceId, caseId, runId, "review", delivery.diff_sha256] as const;
  const diff = useQuery({
    queryKey: [...key, "diff"],
    queryFn: async () => (await getExecutionArtifact(caseId, runId, "final.diff")).text(),
    enabled: open,
    staleTime: Infinity,
  });
  const matrix = useQuery({
    queryKey: [...key, "matrix"],
    queryFn: () => getExecutionChangeMatrix(caseId, runId),
    enabled: open,
    staleTime: Infinity,
  });
  const download = useMutation({
    mutationFn: async (name: string) => {
      const blob = await getExecutionArtifact(caseId, runId, name);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });
  const files = matrix.data?.files.filter((file) => !step || file.step_ids.includes(step)) ?? [];
  const paths = new Set(files.map((file) => file.path));
  const blocks = diff.data?.split(/(?=^diff --git )/m).filter(Boolean) ?? [];
  const visible = !path && !step ? blocks : blocks.filter((block) => path ? filePath(block) === path : paths.has(filePath(block)));
  const lines = visible.join("").split("\n");
  const perPage = 320;
  const lastPage = Math.max(0, Math.ceil(lines.length / perPage) - 1);

  return <>
    <details className="execution-artifacts">
      <summary>Delivery artifacts</summary>
      <div className="execution-artifact-list">
        {Object.keys(delivery.artifacts).map((name) => <button type="button" className="btn btn-sm"
          key={name} disabled={download.isPending} onClick={() => download.mutate(name)}>
          <Download size={14} aria-hidden="true" /> {artifactLabels[name] ?? name}
        </button>)}
      </div>
      {download.error && <ErrorBanner message={download.error.message} />}
    </details>
    <details className="execution-diff-panel" onToggle={(event) => { if (event.currentTarget.open) setOpen(true); }}>
      <summary>Review unified diff</summary>
      <p className="execution-note">Review the saved changes from <code>{delivery.baseline_commit.slice(0, 12)}</code> to <code>{delivery.head_commit.slice(0, 12)}</code>.</p>
      {(diff.isLoading || matrix.isLoading) && <p role="status">Loading delivery changes…</p>}
      {diff.error && <ErrorBanner message={diff.error.message} onRetry={() => void diff.refetch()} />}
      {matrix.error && <ErrorBanner message={matrix.error.message} onRetry={() => void matrix.refetch()} />}
      {diff.isSuccess && matrix.isSuccess && <>
        <div className="execution-actions">
          <label className="execution-select">Implementation step
            <select value={step} onChange={(event) => {
              setStep(event.target.value);
              setPath("");
              setPage(0);
            }}>
              <option value="">All steps</option>
              {matrix.data.steps.map((item) => <option key={item.step_id}>{item.step_id}</option>)}
            </select>
          </label>
          <label className="execution-select">Changed file
            <select value={path} onChange={(event) => {
              setPath(event.target.value);
              setPage(0);
            }}>
              <option value="">All changed files</option>
              {files.map((file) => <option key={file.path}>{file.path}</option>)}
            </select>
          </label>
        </div>
        {step && <p className="execution-note">Requirements: {matrix.data.steps.find((item) => item.step_id === step)?.requirement_ids.join(", ") || "None listed"}</p>}
        {visible.length ? <pre className="execution-diff" aria-label="Unified diff" tabIndex={0}>
          {lines.slice(page * perPage, (page + 1) * perPage).map((line, i) => <span key={i} className={
            line.startsWith("+") && !line.startsWith("+++") ? "execution-add"
              : line.startsWith("-") && !line.startsWith("---") ? "execution-remove"
              : line.startsWith("@@") ? "execution-hunk" : undefined
          }>{line}{"\n"}</span>)}
        </pre> : <p>No diff lines match this view.</p>}
        {lastPage > 0 && <div className="execution-actions">
          <button type="button" className="btn btn-sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous lines</button>
          <span>Page {page + 1} of {lastPage + 1}</span>
          <button type="button" className="btn btn-sm" disabled={page === lastPage} onClick={() => setPage(page + 1)}>Next lines</button>
        </div>}
        {canDecide && <button className="btn execution-validate" type="button" disabled={reviewed} onClick={onReviewed}>
          {reviewed ? "Diff reviewed" : "Mark diff reviewed"}
        </button>}
      </>}
    </details>
  </>;
}
