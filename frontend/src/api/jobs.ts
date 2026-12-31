import { apiRequest } from "./client";
import type { Job, JobCreateRequest, JobListResponse, JobStatus, JobType } from "../types/api";

export interface ListJobsParams {
  caseId?: string;
  status?: JobStatus;
  jobType?: JobType;
  limit?: number;
  offset?: number;
}

export function listJobs(params: ListJobsParams = {}): Promise<JobListResponse> {
  const search = new URLSearchParams();
  if (params.caseId) {
    search.set("case_id", params.caseId);
  }
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.jobType) {
    search.set("job_type", params.jobType);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.offset !== undefined) {
    search.set("offset", String(params.offset));
  }
  const qs = search.toString();
  return apiRequest<JobListResponse>(`/api/v1/jobs${qs ? `?${qs}` : ""}`);
}

export function getJob(jobId: string): Promise<Job> {
  return apiRequest<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}`);
}

export function createCaseJob(
  caseId: string,
  payload: JobCreateRequest,
  idempotencyKey: string
): Promise<Job> {
  return apiRequest<Job>(`/api/v1/integrations/${encodeURIComponent(caseId)}/jobs`, {
    method: "POST",
    body: payload,
    headers: {
      "Idempotency-Key": idempotencyKey,
    },
  });
}

export function cancelJob(jobId: string): Promise<Job> {
  return apiRequest<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

export function retryJob(jobId: string): Promise<Job> {
  return apiRequest<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
}
