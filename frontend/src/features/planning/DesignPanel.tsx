import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { apiRequest } from "../../api/client";
import { scenarios, simulate, syntheticStatement, type Scenario } from "./statementSimulation";
import { ReportDownload } from "./ReportDownload";
import { DeveloperReview, type Proposal } from "./DeveloperReview";
import "./design.css";

type Trace = Record<"id" | "description" | "operation" | "classification" | "risk" | "documentation" |
  "php" | "action" | "reason" | "disposition", string>;
interface Design {
  implementation_outline?: Record<"id" | "operation" | "target" | "test" | "change" |
    "check" | "after" | "gates", string>[];
  review_notes?: string[];
  objective: string;
  version?:string;
  proposals: Proposal[];
  sections: {title:string; actions:string[]; checks:string[]; requirements:string[]; after:string[]}[];
  evidence: string[];
  questions: string[];
  trace: Trace[];
  rules: string;
  digest: string;
}

function tally(rows: Trace[], kind: string, label: string) {
  const count = rows.filter(row => row.disposition === kind).length;
  return count + " " + label + (count === 1 ? "" : "s");
}

function Items({lines}: {lines:string[]}) {
  return <ul>{lines.map((line,i) => <li key={i}>{line}</li>)}</ul>;
}

function StatementDemo(){
  const [scenario, setScenario] = useState<Scenario>("Success");
  const [pdf,setPdf] = useState("");
  const [submitted,setSubmitted] = useState(false);
  const [result,setResult] = useState<ReturnType<typeof simulate>>();
  return <section className="design-demo" aria-label="Local Fiscus simulation">
    <h3>Fiscus walkthrough · Local mock only</h3>
    <p>Use a synthetic statement to try the proposed flow. No network calls, real documents or supplier records.</p>
    <div className="design-actions">
      <button className="btn" disabled={!!pdf} onClick={()=>setPdf(syntheticStatement())}>
        {pdf ? "synthetic.pdf loaded" : "Load synthetic PDF"}</button>
      <label>Scenario <select value={scenario} onChange={e=>{
        setScenario(e.target.value as Scenario);setResult(undefined);
      }}>{scenarios.map(x=><option key={x}>{x}</option>)}</select></label>
      <button className="btn btn-primary" disabled={!pdf} onClick={()=>{
        const outcome=simulate(scenario,pdf,submitted);
        setResult(outcome);if(outcome.id)setSubmitted(true);
      }}>Run mock submission</button>
      <button className="btn" onClick={()=>{setSubmitted(false);setResult(undefined);setPdf("");setScenario("Success");}}>Reset simulation</button>
    </div>
    <div role="status">{result && <><Items lines={result.steps}/><strong>{result.message} {result.id}</strong></>}</div>
  </section>;
}

export function DesignPanel({caseId, jobId, workspace}: {caseId:string; jobId:string; workspace:string|null}){
  const [filter,setFilter]=useState("");
  const query=useQuery<Design>({
    queryKey:["design",workspace,caseId,jobId],
    queryFn:()=>apiRequest<Design>("/api/v1/integrations/"+encodeURIComponent(caseId)+"/plan-designs/"+encodeURIComponent(jobId)),
    retry:false,
  });
  if(query.isError)return <div role="alert">Cannot verify this design against the current sources. <button className="btn" onClick={()=>void query.refetch()}>Retry design</button></div>;
  const d=query.data;
  if(!d)return <p role="status">Checking saved design…</p>;
  const rows=d.trace.filter(t=>Object.values(t).join(" ").toLowerCase().includes(filter.toLowerCase()));
  return <div className="design-view">
    <h3>Implementation Plan · Design only</h3>
    <p>{d.objective}</p>
    <div className="design-counts">
      <strong>{tally(d.trace, "investigation", "investigation")}</strong>
      {d.trace.some(t=>t.disposition==="proposed work") &&
        <strong>{tally(d.trace, "proposed work", "proposed work item")}</strong>}
      {d.trace.some(t=>t.disposition==="optional") &&
        <strong>{tally(d.trace, "optional", "optional input")}</strong>}
      <strong>{d.proposals.length} proposed components</strong>
      <strong>{d.sections.length} design sections</strong>
      <strong>{d.sections.reduce((n,s)=>n+s.checks.length,0)} proposed checks</strong>
      {!d.implementation_outline && <strong>0 executable changes</strong>}
    </div>
    {!!d.implementation_outline?.length && (
      <section aria-label="Proposed implementation sequence">
        <h3>Implementation sequence</h3>
        <p>Proposed files only. Verify the locations and resolve the listed questions before approval.</p>
        {d.implementation_outline.map((item, index) => (
          <details key={item.id}>
            <summary>{index + 1}. {item.operation} · {item.id}</summary>
            <p>{item.change}</p>
            <p><strong>Proposed target</strong> <code>{item.target}</code></p>
            <p><strong>Prerequisites</strong> {item.after}</p>
            <p><strong>Open in this section</strong> {item.gates}</p>
            <p><strong>Proposed test</strong> <code>{item.test}</code></p>
            <p><strong>Acceptance</strong> {item.check}</p>
          </details>
        ))}
      </section>
    )}
    {(d.version==="laravel-design-v3" || d.version==="evidence-design-v4" || d.version==="evidence-design-v5" || d.version==="evidence-design-v6" || d.version==="evidence-design-v7" || d.version==="evidence-design-v8" || d.version==="evidence-design-v9" || d.version==="evidence-design-v10") && !!d.proposals.length &&
      <DeveloperReview key={d.digest} caseId={caseId} jobId={jobId} workspace={workspace}
        digest={d.digest} proposals={d.proposals}/>}
    <h3>Generated reports</h3>
    <p>These original design reports exclude subsequent developer decisions.</p>
    <ReportDownload kind="plan-designs" caseId={caseId} version={jobId}/>
    <p>New work describes what the uploaded code did not show. An investigation asks for
      evidence before any edits can be approved.</p>
    {!!d.review_notes?.length && <><h3>Scope and open questions</h3><Items lines={d.review_notes}/></>}
    {import.meta.env.DEV && location.hostname==="127.0.0.1" &&
      d.sections.some(s=>s.title.endsWith(" · POST /auth/login")) &&
      d.sections.some(s=>s.title.endsWith(" · POST /case") && s.actions.some(a=>a.includes("data:application/pdf;base64,"))) &&
      d.sections.some(s=>s.actions.some(a=>a.includes("gateway.fiscus.ai/"))) && <StatementDemo/>}
    <h3>Decisions before implementation</h3><Items lines={d.questions}/>
    <details><summary>Static repository evidence</summary><Items lines={d.evidence}/></details>
    <h3>Proposed components</h3>
    <p>Check for existing equivalents and confirm autoloading in the complete repository before creating files.</p>
    {d.proposals.map(p=><details key={p.path}>
      <summary>{p.path}</summary>
      <code>{p.symbol}</code><p>{p.purpose}</p>
      {p.basis && <p><b>Location evidence</b> · {p.basis}</p>}
      {p.rationale && <p><b>Design rationale</b> · {p.rationale}</p>}
      {p.dependencies && <p><b>Proposed dependencies</b> · {p.dependencies.join(", ") || "None"}</p>}
      {!!p.checks?.length && <><h4>Component acceptance criteria</h4><Items lines={p.checks}/></>}
      {!!p.requirements?.length && <p>{d.trace.some(t=>
        t.disposition==="proposed work" && p.requirements?.includes(t.id))
          ? "Related requirements" : "Related investigations"} · {p.requirements.join(" · ")}</p>}
    </details>)}
    <h3>Design sequence</h3>
    {d.sections.map((section,index)=><details key={section.title}>
      <summary>{index+1}. {section.title} · {section.checks.length} checks</summary>
      {!!section.after.length && <p>After {section.after.join(" → ")}</p>}
      <Items lines={section.actions}/><h4>Acceptance checks</h4><Items lines={section.checks}/>
      <p>{section.requirements.join(" · ")}</p>
    </details>)}
    <h3>Gap Matrix · Requirement traceability</h3>
    <p>No matching PHP in this snapshot does not establish absence in the complete application.</p>
    <label>Filter requirements <input type="search" value={filter} onChange={e=>setFilter(e.target.value)} placeholder="Risk, ID, operation or status"/></label>
    <p role="status">{rows.length} of {d.trace.length} requirements</p>
    {rows.map(r=><details key={r.id} data-requirement={r.id}>
      <summary>{r.id} · {r.classification} · {r.risk} risk · {r.disposition}</summary>
      <p><b>{r.operation}</b> · {r.description}</p><p>{r.reason}</p>
      <p>Documentation · {r.documentation}</p><p>PHP · {r.php}</p><p>Proposed action · {r.action}</p>
    </details>)}
    <small>{d.rules} · Job {jobId} · SHA-256 {d.digest}</small>
  </div>;
}
