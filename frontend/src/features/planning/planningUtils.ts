import { ApiError } from "../../api/client";
import type { EpistemicStatus, GapStatus } from "../../types/api";

export function newPlanningIdempotencyKey(prefix = "plan"): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function isNotFoundError(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

export function getErrorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.detail;
  if (err instanceof Error && err.message) return err.message;
  return "Unexpected error occurred.";
}

export function extractJobErrorDetail(errorJson: Record<string, unknown> | null): string | null {
  if (!errorJson) return null;
  const msg = errorJson.message;
  if (typeof msg === "string" && msg.trim()) return msg;
  const code = errorJson.error_code ?? errorJson.code;
  if (typeof code === "string" && code.trim()) return code;
  return null;
}

export function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString();
}

export function shortHash(value: string | null | undefined, length = 12): string {
  if (!value) return "—";
  if (value.length <= length) return value;
  return `${value.slice(0, length)}…`;
}

export const EPISTEMIC_LABELS: Record<EpistemicStatus, string> = {
  verified_fact: "Verified fact",
  inferred_from_evidence: "Inferred from evidence",
  assumption: "Assumption",
  recommendation: "Recommendation",
};

export const GAP_STATUS_OPTIONS: Array<{ value: GapStatus; label: string }> = [
  { value: "missing", label: "Missing" },
  { value: "partially_implemented", label: "Partially implemented" },
  { value: "conflicting_implementation", label: "Conflicting implementation" },
  { value: "requires_investigation", label: "Requires investigation" },
  { value: "optional_unselected", label: "Optional inputs" },
  { value: "undetermined", label: "Undetermined" },
  { value: "already_implemented", label: "Already implemented" },
];
