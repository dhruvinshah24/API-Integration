import { apiRequest } from "./client";
import type { HealthResponse } from "../types/api";

export function fetchHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/api/v1/health", {
    skipAuth: true,
    includeWorkspace: false,
  });
}
