import type { FormEvent } from "react";
import type { enqueuePlanGeneration } from "../../api/planning";
import type { GapMatrixResponse } from "../../types/api";

export function ScopedPlanForm({ gap, onGenerate }: {
  gap: GapMatrixResponse;
  onGenerate: (options: NonNullable<Parameters<typeof enqueuePlanGeneration>[2]>) => void;
}) {
  const candidates = gap.matrix_json.items.filter(({ status }) =>
    status === "partially_implemented" || status === "missing" || status === "conflicting_implementation");
  if (!candidates.length) return null;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const field = (name: string) => String(form.get(name) ?? "").trim();
    const requirement = field("requirement");
    if (!candidates.some(({ requirement_id }) => requirement_id === requirement)) return;
    const method = field("method");
    onGenerate({
      implementationTargets: [requirement],
      expectedGapFingerprint: gap.input_fingerprint,
      supportingTests: [{
        requirement_id: requirement, file_path: field("file"), action: "modify",
        test_class: field("class"), test_methods: [method],
        acceptance_by_method: { [method]: field("expectation") }, reason: field("reason"),
      }],
    });
  }

  return <details>
    <summary>Generate a focused plan with an existing PHP test</summary>
    <form className="stack" onSubmit={submit}>
      <label>Implementation requirement
        <select name="requirement" required defaultValue="">
          <option value="" disabled>Select a requirement</option>
          {candidates.map((item) => <option key={item.requirement_id} value={item.requirement_id}>
            {item.requirement_description}
          </option>)}
        </select>
      </label>
      <label>PHPUnit file<input name="file" required maxLength={240} placeholder="tests/Feature/ShipmentTest.php" /></label>
      <label>PHPUnit class<input name="class" required maxLength={240} placeholder="Tests\Feature\ShipmentTest" /></label>
      <label>Test method<input name="method" required maxLength={120} pattern="test[A-Za-z0-9_]+" /></label>
      <label>Expected behavior<textarea name="expectation" required maxLength={1000} /></label>
      <label>Why this test covers the requirement<textarea name="reason" required maxLength={600} /></label>
      <button type="submit" className="btn">Generate focused plan</button>
    </form>
  </details>;
}
