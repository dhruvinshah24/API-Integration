import { apiRequest, apiRequestWithHeaders, uploadMultipart } from "./client";
import type {
  CapabilityMapResponse,
  Job,
  RepositoryListResponse,
  RepositoryFolderLimits,
  RepositorySource,
} from "../types/api";

function folderEndpoint(caseId: string) {
  return `/api/v1/integrations/${encodeURIComponent(caseId)}/repository/folder`;
}

export function getRepositoryFolderLimits(caseId: string) {
  return apiRequest<RepositoryFolderLimits>(`${folderEndpoint(caseId)}/limits`);
}

export function uploadRepositoryFolder(caseId: string, files: File[], onProgress: (percent: number) => void) {
  const data = new FormData();
  for (const file of files) {
    data.append(`path.${encodeURIComponent(file.webkitRelativePath)}`, file, "file");
  }
  return uploadMultipart<RepositorySource>(folderEndpoint(caseId), data, onProgress);
}

export async function uploadRepositoryZip(
  caseId: string,
  file: File
): Promise<{ repository: RepositorySource; deduplicated: boolean }> {
  const formData = new FormData();
  formData.append("file", file);
  const { data, headers } = await apiRequestWithHeaders<RepositorySource>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/repository`,
    { method: "POST", body: formData }
  );
  return {
    repository: data,
    deduplicated: headers.get("X-Repository-Deduplicated") === "true",
  };
}

export function retrieveRepository(caseId: string, url: string) {
  return apiRequest<RepositorySource>(`/api/v1/integrations/${encodeURIComponent(caseId)}/repository/link`,
    { method: "POST", body: { url } });
}

export function listRepositories(caseId: string): Promise<RepositoryListResponse> {
  return apiRequest<RepositoryListResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/repository`
  );
}

export function enqueueAnalyseRepo(
  caseId: string,
  idempotencyKey: string,
  maxAttempts = 3
): Promise<Job> {
  return apiRequest<Job>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/analyse-repo`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: { max_attempts: maxAttempts },
    }
  );
}

export function getCapabilityMap(
  caseId: string,
  version?: number
): Promise<CapabilityMapResponse> {
  const qs = version !== undefined ? `?version=${version}` : "";
  return apiRequest<CapabilityMapResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/capability-map${qs}`
  );
}
