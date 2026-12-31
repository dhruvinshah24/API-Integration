import { apiRequest, apiRequestWithHeaders } from "./client";
import type {
  DocumentationListResponse,
  DocumentationSource,
  Job,
  ServiceSpecificationResponse,
} from "../types/api";

export async function uploadDocumentationFile(
  caseId: string,
  file: File
): Promise<{ source: DocumentationSource; deduplicated: boolean }> {
  const formData = new FormData();
  formData.append("file", file);
  const { data, headers } = await apiRequestWithHeaders<DocumentationSource>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/documentation`,
    { method: "POST", body: formData }
  );
  return {
    source: data,
    deduplicated: headers.get("X-Document-Deduplicated") === "true",
  };
}

export async function fetchDocumentationUrl(
  caseId: string,
  url: string
): Promise<{ source: DocumentationSource; deduplicated: boolean }> {
  const { data, headers } = await apiRequestWithHeaders<DocumentationSource>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/documentation/url`,
    { method: "POST", body: { url } }
  );
  return {
    source: data,
    deduplicated: headers.get("X-Document-Deduplicated") === "true",
  };
}

export function listDocumentation(
  caseId: string,
  query = "",
  limit = 200,
  offset = 0
): Promise<DocumentationListResponse> {
  const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (query.trim()) {
    qs.set("q", query.trim());
  }
  return apiRequest<DocumentationListResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/documentation?${qs.toString()}`
  );
}

export function enqueueAnalyseDocs(
  caseId: string,
  idempotencyKey: string,
  maxAttempts = 3
): Promise<Job> {
  return apiRequest<Job>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/analyse-docs`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: { max_attempts: maxAttempts },
    }
  );
}

export function getServiceSpec(
  caseId: string,
  version?: number
): Promise<ServiceSpecificationResponse> {
  const qs = version !== undefined ? `?version=${version}` : "";
  return apiRequest<ServiceSpecificationResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/service-spec${qs}`
  );
}
