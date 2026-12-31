import { apiRequest } from "./client";
import type { AuditEventListResponse } from "../types/api";

export interface ListAuditParams {
  limit?: number;
  offset?: number;
}

export function listCaseAuditEvents(
  caseId: string,
  params: ListAuditParams = {}
): Promise<AuditEventListResponse> {
  const search = new URLSearchParams();
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const qs = search.toString();
  return apiRequest<AuditEventListResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/audit${qs ? `?${qs}` : ""}`
  );
}
