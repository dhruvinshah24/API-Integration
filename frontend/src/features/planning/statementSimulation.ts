// Pure, offline simulation. The UI accepts only the bundled synthetic document.
export const scenarios = [
  "Success", "Invalid login", "Missing token", "Invalid input", "Invalid PDF",
  "Oversized PDF", "HTTP 400", "HTTP 401", "HTTP 500", "Timeout", "Duplicate", "Malformed reply",
] as const;
export type Scenario = typeof scenarios[number];

export function syntheticStatement() {
  const text = "BT /F1 14 Tf 48 720 Td (Synthetic bank statement - demonstration only) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
    "<< /Length " + text.length + " >>\nstream\n" + text + "\nendstream",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let doc = "%PDF-1.4\n";
  const offsets = objects.map((obj, i) => {
    const offset = doc.length;
    doc += (i + 1) + " 0 obj\n" + obj + "\nendobj\n";
    return String(offset).padStart(10, "0") + " 00000 n \n";
  });
  return doc + "xref\n0 6\n0000000000 65535 f \n" + offsets.join("") +
    "trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n" + doc.length + "\n%%EOF\n";
}

export function simulate(scenario: Scenario, pdf: string, alreadySubmitted = false) {
  const steps: string[] = [];
  const fail = (message: string) => ({ steps, message, id: null });
  if (scenario === "Duplicate" || alreadySubmitted) return fail("Duplicate blocked locally. No resubmission.");
  if (scenario === "Invalid input") return fail("Select a valid statement format.");
  if (scenario === "Oversized PDF" || pdf.length > 7_500_000) return fail("Document exceeds the demo limit.");
  if (scenario === "Invalid PDF" || pdf !== syntheticStatement()) return fail("Only the synthetic PDF is allowed.");
  const body = { case: { format_type: "MSME", files: [
    { name: "synthetic.pdf", resource: "data:application/pdf;base64," + btoa(pdf) },
  ] } };
  if (JSON.stringify(body).length > 10_000_000) return fail("Request exceeds the demo limit.");
  steps.push("Synthetic PDF validated · MSME · inline resource");
  const fakeLogin = (email: string) => email.endsWith("@example.invalid") && scenario !== "Invalid login"
    ? { status: 200, authToken: scenario === "Missing token" ? null : Symbol("demo") }
    : { status: 500, authToken: null };
  const session = fakeLogin("supplier@example.invalid");
  steps.push("Mock POST /auth/login · HTTP " + session.status);
  if (!session.authToken) return fail("Authentication failed. No case submitted.");
  const fakeCase = (bearer: symbol, input: typeof body) => {
    if (bearer !== session.authToken || scenario === "HTTP 401") return { status: 401 };
    if (!input.case.files[0].resource.startsWith("data:application/pdf;base64,") || scenario === "HTTP 400")
      return { status: 400 };
    if (scenario === "HTTP 500") return { status: 500 };
    if (scenario === "Timeout") return { status: null };
    return { status: 200, id: scenario === "Malformed reply" ? undefined : "DEMO-CASE-001" };
  };
  const result = fakeCase(session.authToken, body);
  steps.push("Mock POST /case · " + (result.status ? "HTTP " + result.status : "timeout"));
  if (!result.id || result.status !== 200) return fail("No confirmed reference. Reconcile before retrying.");
  return { steps, message: "Simulated reference", id: result.id };
}
