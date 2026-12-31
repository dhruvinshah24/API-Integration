import { describe, expect, it, vi } from "vitest";
import { scenarios, simulate, syntheticStatement } from "../features/planning/statementSimulation";

describe("Offline statement walkthrough", () => {
  it.each(scenarios)("handles %s without any HTTP", scenario=>{
    const network=vi.spyOn(globalThis,"fetch").mockRejectedValue(new Error("Network forbidden"));
    try {
      const result=simulate(scenario,syntheticStatement());
      expect(network).not.toHaveBeenCalled();
      expect(JSON.stringify(result)).not.toMatch(/@example|password|authToken|base64|%PDF|Bearer/i);
      if (scenario === "Success") {
        expect(result.id).toBe("DEMO-CASE-001");
        expect(result.steps.slice(1)).toEqual(["Mock POST /auth/login · HTTP 200","Mock POST /case · HTTP 200"]);
      } else {
        expect(result.id).toBeNull();
        if(["Invalid PDF","Oversized PDF","Invalid input","Duplicate"].includes(scenario))expect(result.steps).toHaveLength(0);
        if(["Invalid login","Missing token"].includes(scenario))expect(result.steps.join(" ")).not.toContain("/case");
        if(scenario.startsWith("HTTP "))expect(result.steps[2]).toContain(scenario);
      }
    } finally {network.mockRestore();}
  });
  it("rejects arbitrary files, oversized input and actual second submits",()=>{
    expect(simulate("Success","%PDF-other").steps).toEqual([]);
    expect(simulate("Success","x".repeat(7500001)).steps).toEqual([]);
    expect(simulate("Success",syntheticStatement(),true).steps).toEqual([]);
  });
});
