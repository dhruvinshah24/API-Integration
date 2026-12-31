import { apiRequest } from "./client";
import type { WorkspaceMembership } from "../types/api";

export function fetchWorkspaces(): Promise<WorkspaceMembership[]> {
  return apiRequest<WorkspaceMembership[]>("/api/v1/workspaces", {
    includeWorkspace: false,
  });
}
