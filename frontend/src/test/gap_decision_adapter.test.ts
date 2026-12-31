import { describe, expect, it } from "vitest";
import {
  groupItemsByDecision,
  mapGapStatusToDecision,
  summarizeDecisionCounts,
} from "../features/planning/gapDecisionAdapter";
import type { GapItem, GapStatus } from "../types/api";

function makeItem(requirementId: string, status: GapStatus): GapItem {
  return {
    requirement_id: requirementId,
    requirement_description: `Requirement ${requirementId}`,
    category: "endpoint",
    service_spec_fact: {
      spec_section: "endpoints",
      fact_key: requirementId,
      summary: "Fact summary",
      details_json: {},
      confidence: "documented",
    },
    doc_evidence: [],
    matched_capabilities: [],
    code_evidence: [],
    evidence_refs: [],
    status,
    confidence: status === "requires_investigation" || status === "undetermined" ? "unknown" : "documented",
    explanation: "Deterministic explanation",
    risk_level: status === "conflicting_implementation" ? "critical" : "medium",
    risk_or_impact: "Impact note",
    recommended_next_action: "Recommended action",
    uncertainty_notes: status === "requires_investigation" ? ["Dynamic routing"] : [],
    matching_rule_id: "RULE-1",
  };
}

describe("M4 gapDecisionAdapter", () => {
  it("maps all 6 backend GapStatus values to distinct engineering decisions without altering truth", () => {
    expect(mapGapStatusToDecision("already_implemented").label).toBe("Already covered");
    expect(mapGapStatusToDecision("partially_implemented").label).toBe("Needs improvement");
    expect(mapGapStatusToDecision("missing").label).toBe("New work");
    expect(mapGapStatusToDecision("conflicting_implementation").label).toBe("Needs correction");
    expect(mapGapStatusToDecision("requires_investigation").label).toBe("Needs checking");
    expect(mapGapStatusToDecision("undetermined").label).toBe("Needs checking");
  });

  it("groups items in priority order (conflicts & investigation before missing, extend, reuse)", () => {
    const items = [
      makeItem("REQ-5", "already_implemented"),
      makeItem("REQ-4", "partially_implemented"),
      makeItem("REQ-3", "missing"),
      makeItem("REQ-2B", "undetermined"),
      makeItem("REQ-2A", "requires_investigation"),
      makeItem("REQ-1", "conflicting_implementation"),
    ];

    const grouped = groupItemsByDecision(items);
    expect(grouped.map((g) => g.descriptor.category)).toEqual([
      "fix_conflict",
      "investigate",
      "create_new",
      "extend_existing",
      "reuse_confirmed",
    ]);
    expect(grouped[1].items.map((i) => i.requirement_id)).toEqual(["REQ-2B", "REQ-2A"]);
    expect(grouped[1].items[1].uncertainty_notes).toEqual(["Dynamic routing"]);
  });

  it("aggregates summary counts cleanly", () => {
    const counts = summarizeDecisionCounts({
      total_requirements: 10,
      already_implemented: 2,
      partially_implemented: 3,
      missing: 2,
      conflicting_implementation: 1,
      requires_investigation: 1,
      undetermined: 1,
    });

    expect(counts).toEqual({
      conflicts: 1,
      investigate: 2,
      createNew: 2,
      extendExisting: 3,
      reuseConfirmed: 2,
      total: 10,
    });
  });
});
