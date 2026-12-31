import { apiRequest } from "./client";
import type {
  GapMatrixResponse,
  GapStatus,
  IntegrationPlanListResponse,
  IntegrationPlanResponse,
  Job,
  PlanApprovalResponse,
  PlanDecisionListResponse,
  PlanDecisionType,
  PlanStatus,
  PlanStepCommentInput,
} from "../types/api";

export function enqueueGapAnalysis(
  caseId: string,
  idempotencyKey: string,
  maxAttempts = 3,
): Promise<Job> {
  return apiRequest<Job>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/gap-analysis`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: { max_attempts: maxAttempts },
    },
  );
}

export function getGapMatrix(
  caseId: string,
  options?: {
    version?: number;
    status?: GapStatus;
    limit?: number;
    offset?: number;
  },
): Promise<GapMatrixResponse> {
  const params = new URLSearchParams();
  if (options?.version !== undefined) params.set("version", String(options.version));
  if (options?.status) params.set("status", options.status);
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.offset !== undefined) params.set("offset", String(options.offset));
  const query = params.toString();
  const suffix = query ? `?${query}` : "";
  return apiRequest<GapMatrixResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/gaps${suffix}`,
  );
}

export function enqueuePlanGeneration(
  caseId: string,
  idempotencyKey: string,
  options?: {
    maxAttempts?: number;
    promptTemplateVersion?: string | null;
    humanDeferrals?: Array<{ requirement_id: string; reason: string }>;
    expectedGapFingerprint?: string;
    implementationTargets?: string[];
    supportingTests?: Array<{
      requirement_id: string; file_path: string; action: "modify" | "create";
      test_class: string; test_methods: string[]; acceptance_by_method: Record<string, string>; reason: string;
    }>;
  },
): Promise<Job> {
  return apiRequest<Job>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: {
        max_attempts: options?.maxAttempts ?? 3,
        prompt_template_version: options?.promptTemplateVersion ?? null,
        ...(options?.humanDeferrals?.length ? {
          human_deferrals: options.humanDeferrals,
        } : {}),
        ...(options?.expectedGapFingerprint ? { expected_gap_input_fingerprint: options.expectedGapFingerprint } : {}),
        ...(options?.implementationTargets?.length ? { implementation_targets: options.implementationTargets } : {}),
        ...(options?.supportingTests?.length ? { supporting_tests: options.supportingTests } : {}),
      },
    },
  );
}

export function listPlans(
  caseId: string,
  options?: { status?: PlanStatus; limit?: number; offset?: number },
): Promise<IntegrationPlanListResponse> {
  const params = new URLSearchParams();
  if (options?.status) params.set("status", options.status);
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.offset !== undefined) params.set("offset", String(options.offset));
  const query = params.toString();
  const suffix = query ? `?${query}` : "";
  return apiRequest<IntegrationPlanListResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans${suffix}`,
  );
}

export function getCurrentPlan(caseId: string): Promise<IntegrationPlanResponse> {
  return apiRequest<IntegrationPlanResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans/current`,
  );
}

export function getPlanVersion(
  caseId: string,
  version: number,
): Promise<IntegrationPlanResponse> {
  return apiRequest<IntegrationPlanResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans/${version}`,
  );
}

export function submitPlanForReview(
  caseId: string,
  version: number,
  options?: { note?: string | null; idempotencyKey?: string },
): Promise<IntegrationPlanResponse> {
  const headers: Record<string, string> = {};
  if (options?.idempotencyKey) {
    headers["Idempotency-Key"] = options.idempotencyKey;
  }
  return apiRequest<IntegrationPlanResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans/${version}/submit`,
    {
      method: "POST",
      headers,
      body: { note: options?.note ?? null },
    },
  );
}

export function recordPlanDecision(
  caseId: string,
  version: number,
  payload: {
    decision: PlanDecisionType;
    reason?: string | null;
    step_comments?: PlanStepCommentInput[];
    expected_plan_content_hash?: string | null;
  },
  idempotencyKey: string,
): Promise<PlanApprovalResponse> {
  return apiRequest<PlanApprovalResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans/${version}/decisions`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: {
        decision: payload.decision,
        reason: payload.reason ?? null,
        step_comments: payload.step_comments ?? [],
        expected_plan_content_hash: payload.expected_plan_content_hash ?? null,
      },
    },
  );
}

export function listPlanDecisions(
  caseId: string,
  version: number,
): Promise<PlanDecisionListResponse> {
  return apiRequest<PlanDecisionListResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/plans/${version}/decisions`,
  );
}
