import { apiRequest } from "./client";
import type { WorkflowStateResponse, WorkflowTransitionRequest } from "../types/api";

export function getWorkflowState(caseId: string): Promise<WorkflowStateResponse> {
  return apiRequest<WorkflowStateResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/workflow`
  );
}

export function transitionWorkflowState(
  caseId: string,
  payload: WorkflowTransitionRequest
): Promise<WorkflowStateResponse> {
  return apiRequest<WorkflowStateResponse>(
    `/api/v1/integrations/${encodeURIComponent(caseId)}/workflow/transitions`,
    {
      method: "POST",
      body: payload,
    }
  );
}
