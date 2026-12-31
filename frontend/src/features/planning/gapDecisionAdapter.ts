import type { GapItem, GapMatrixResponse, GapStatus } from "../../types/api";

export type GapDecisionCategory =
  | "fix_conflict"
  | "investigate"
  | "create_new"
  | "extend_existing"
  | "optional"
  | "reuse_confirmed";

export interface GapDecisionDescriptor {
  category: GapDecisionCategory;
  label: string;
  shortLabel: string;
  description: string;
  badgeClass: "badge-danger" | "badge-warn" | "badge-info" | "badge-success";
  priority: number;
}

const DECISION_MAP: Record<GapStatus, GapDecisionDescriptor> = {
  conflicting_implementation: {
    category: "fix_conflict",
    label: "Needs correction",
    shortLabel: "Fix Conflict",
    description: "Existing PHP behavior contradicts API documentation and must be reconciled.",
    badgeClass: "badge-danger",
    priority: 1,
  },
  requires_investigation: {
    category: "investigate",
    label: "Needs checking",
    shortLabel: "Investigate",
    description: "Dynamic, partial, or ambiguous evidence requires developer verification.",
    badgeClass: "badge-warn",
    priority: 2,
  },
  undetermined: {
    category: "investigate",
    label: "Needs checking",
    shortLabel: "Investigate",
    description: "Available repository or specification evidence is insufficient for automated proof.",
    badgeClass: "badge-warn",
    priority: 2,
  },
  missing: {
    category: "create_new",
    label: "New work",
    shortLabel: "New work",
    description: "No matching implementation exists yet; new code or config is required.",
    badgeClass: "badge-warn",
    priority: 3,
  },
  partially_implemented: {
    category: "extend_existing",
    label: "Needs improvement",
    shortLabel: "Needs improvement",
    description: "Relevant PHP components exist and can be extended to satisfy remaining requirements.",
    badgeClass: "badge-info",
    priority: 4,
  },
  optional_unselected: {
    category: "optional",
    label: "Optional inputs",
    shortLabel: "Optional",
    description: "No binding established. Include only when required by the use case.",
    badgeClass: "badge-info",
    priority: 6,
  },
  already_implemented: {
    category: "reuse_confirmed",
    label: "Already covered",
    shortLabel: "Reuse",
    description: "Verified implementation evidence satisfies this requirement and can be reused.",
    badgeClass: "badge-success",
    priority: 5,
  },
};

export const DECISION_GROUPS_ORDER: GapDecisionDescriptor[] = [
  DECISION_MAP.conflicting_implementation,
  DECISION_MAP.requires_investigation,
  DECISION_MAP.missing,
  DECISION_MAP.partially_implemented,
  DECISION_MAP.already_implemented,
  DECISION_MAP.optional_unselected,
];

export function mapGapStatusToDecision(status: GapStatus): GapDecisionDescriptor {
  return DECISION_MAP[status];
}

export interface GroupedGapDecisionBucket {
  descriptor: GapDecisionDescriptor;
  items: GapItem[];
}

export function groupItemsByDecision(items: GapItem[]): GroupedGapDecisionBucket[] {
  const buckets = new Map<GapDecisionCategory, GapItem[]>();
  for (const item of items) {
    const desc = mapGapStatusToDecision(item.status);
    const list = buckets.get(desc.category);
    if (list) {
      list.push(item);
    } else {
      buckets.set(desc.category, [item]);
    }
  }

  return DECISION_GROUPS_ORDER.filter((desc) => (buckets.get(desc.category)?.length ?? 0) > 0).map(
    (desc) => ({
      descriptor: desc,
      items: buckets.get(desc.category) ?? [],
    })
  );
}

export function summarizeDecisionCounts(summary: GapMatrixResponse["summary"]) {
  return {
    conflicts: summary.conflicting_implementation,
    investigate: summary.requires_investigation + summary.undetermined,
    createNew: summary.missing,
    extendExisting: summary.partially_implemented,
    reuseConfirmed: summary.already_implemented,
    total: summary.total_requirements,
  };
}
