import { apiRequest } from "./client";
import type {
  IntegrationCase,
  IntegrationCaseCreate,
  IntegrationCaseListResponse,
  IntegrationCaseUpdate,
} from "../types/api";

export interface ListIntegrationsParams {
  status?: string;
  limit?: number;
  offset?: number;
}

export function listIntegrations(
  params: ListIntegrationsParams = {}
): Promise<IntegrationCaseListResponse> {
  const search = new URLSearchParams();
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const qs = search.toString();
  return apiRequest<IntegrationCaseListResponse>(`/api/v1/integrations${qs ? `?${qs}` : ""}`);
}

export function getIntegration(caseId: string): Promise<IntegrationCase> {
  return apiRequest<IntegrationCase>(`/api/v1/integrations/${encodeURIComponent(caseId)}`);
}

export function createIntegration(payload: IntegrationCaseCreate): Promise<IntegrationCase> {
  return apiRequest<IntegrationCase>("/api/v1/integrations", {
    method: "POST",
    body: payload,
  });
}

export function updateIntegration(
  caseId: string,
  payload: IntegrationCaseUpdate
): Promise<IntegrationCase> {
  return apiRequest<IntegrationCase>(`/api/v1/integrations/${encodeURIComponent(caseId)}`, {
    method: "PATCH",
    body: payload,
  });
}
