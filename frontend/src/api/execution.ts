import type {
  ExecutionChangeMatrix, ExecutionDecision, ExecutionDelivery, ExecutionProgress,
  ExecutionRun, ExecutionValidation, ExecutionValidationSummary,
} from "../types/api";
import { apiRequest, ApiError } from "./client";

const endpoint = (caseId: string) => `/api/v1/integrations/${encodeURIComponent(caseId)}/executions`;
const runEndpoint = (caseId: string, runId: string) => `${endpoint(caseId)}/${encodeURIComponent(runId)}`;
const stepEndpoint = (caseId: string, runId: string, stepId: string) =>
  `${runEndpoint(caseId, runId)}/steps/${encodeURIComponent(stepId)}`;
const artifactEndpoint = (caseId: string, runId: string, name: string) =>
  `${runEndpoint(caseId, runId)}/artifacts/${encodeURIComponent(name)}`;

async function optional<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export const listExecutions = (caseId: string) => apiRequest<ExecutionRun[]>(endpoint(caseId));
export const getExecutionProgress = (caseId: string, runId: string) =>
  apiRequest<ExecutionProgress>(`${runEndpoint(caseId, runId)}/progress`);

export function startExecution(caseId: string, version: number, digest: string, key: string) {
  return apiRequest<ExecutionRun>(endpoint(caseId), {
    method: "POST",
    body: { plan_version: version, expected_approval_digest: digest },
    headers: { "Idempotency-Key": key },
  });
}

export const applyExecutionPatch = (caseId: string, runId: string, stepId: string, body: unknown) =>
  apiRequest<unknown>(`${stepEndpoint(caseId, runId, stepId)}/patch`, { method: "POST", body });
export const validateExecutionStep = (caseId: string, runId: string, stepId: string) =>
  apiRequest<ExecutionValidation>(`${stepEndpoint(caseId, runId, stepId)}/validate`, { method: "POST" });

export const getExecutionDelivery = (caseId: string, runId: string) =>
  optional(apiRequest<ExecutionDelivery>(`${runEndpoint(caseId, runId)}/delivery`));
export const prepareExecutionDelivery = (caseId: string, runId: string) =>
  apiRequest<ExecutionDelivery>(`${runEndpoint(caseId, runId)}/delivery`, { method: "POST" });
export const getExecutionDecision = (caseId: string, runId: string) =>
  optional(apiRequest<ExecutionDecision>(`${runEndpoint(caseId, runId)}/decisions`));

export const getExecutionArtifact = (caseId: string, runId: string, name: string) =>
  apiRequest<Blob>(artifactEndpoint(caseId, runId, name), {
    responseType: "blob",
  });
export const getExecutionChangeMatrix = (caseId: string, runId: string) =>
  apiRequest<ExecutionChangeMatrix>(artifactEndpoint(caseId, runId, "change-matrix.json"));
export const getExecutionValidationSummary = (caseId: string, runId: string) =>
  optional(apiRequest<ExecutionValidationSummary>(artifactEndpoint(caseId, runId, "validation-summary.json")));

export type LocalUpdate = {
  head_commit: string;
  diff_sha256: string;
  composer_sha256: string;
  files: Array<{ path: string; before_sha256: string; after_sha256: string; content_base64: string }>;
};

export const getAcceptedLocalUpdate = (caseId: string, runId: string) =>
  apiRequest<LocalUpdate>(`${runEndpoint(caseId, runId)}/local-update`);

export function recordExecutionDecision(
  caseId: string, runId: string, digest: string, decision: "accepted" | "rejected" | "closed",
  reason: string, key: string, diff?: string,
) {
  const review = { execution_binding_digest: digest, reason: reason || null };
  return apiRequest<ExecutionDecision>(
    `${runEndpoint(caseId, runId)}/${decision === "closed" ? "closeout" : "decisions"}`, {
      method: "POST",
      body: decision === "closed" ? review : { ...review, decision, expected_diff_sha256: diff },
      headers: { "Idempotency-Key": key },
    },
  );
}
