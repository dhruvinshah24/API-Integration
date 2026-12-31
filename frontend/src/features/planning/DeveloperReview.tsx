import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiRequest } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import "./developerReview.css";

export type Proposal = {
  root_folder?:string;
  role:string; path:string; purpose:string; symbol:string; checks:string[];
  basis:string; rationale:string; dependencies:string[]; requirements:string[];
};
type Prompt = {key:string; original:string; why:string; evidence:string[]};
type ComponentEdit = {role:string; decision:string; path:string; responsibility:string; comment:string};
type Answer = {key:string; decision:string; answer:string; comment:string};
type Revision = {
  action:string;
  revision:number; created:string; developer:string; sha256:string; design_digest:string; job:string;
  components:(ComponentEdit & {symbol:string; original_path:string; original_responsibility:string;
    blocked_by:string[]; dependencies:string[]; checks:string[]; requirements:string[]; basis:string})[];
  questions:(Answer & Prompt)[];
  plan?:{version:number; objective:string; order:string[]; open:string[];
    sequence:{title:string; after:string[]; actions:string[]; checks:string[]}[];
    trace:{id:string; operation:string; description:string; classification:string;
      disposition:string; components:string[]}[]};
};
type Reviews = {questions:Prompt[]; history:Revision[]};
type Props = {caseId:string; jobId:string; workspace:string|null; digest:string; proposals:Proposal[]};
function List({values}:{values:string[]}) {
  return <ul>{values.map((s,i)=><li key={i}>{s}</li>)}</ul>;
}

export function DeveloperReview(props:Props) {
  const {caseId,jobId,workspace,digest}=props;
  const url="/api/v1/integrations/"+encodeURIComponent(caseId)+"/plan-designs/"+encodeURIComponent(jobId)+"/reviews";
  const cacheKey=["developer-review",workspace,caseId,jobId,digest];
  const query=useQuery<Reviews>({queryKey:cacheKey,queryFn:()=>apiRequest<Reviews>(url),
    retry:false,refetchOnWindowFocus:false,refetchOnReconnect:false,refetchOnMount:"always",staleTime:0});
  if(query.isError)return <p role="alert">Review history unavailable. <button className="btn" onClick={()=>void query.refetch()}>Retry history</button></p>;
  if(!query.data||query.isFetching)return <p role="status">Checking design revisions…</p>;
  return <Editor {...props} initial={query.data} url={url} cacheKey={cacheKey}
    reload={()=>void query.refetch()}/>;
}

function Editor({proposals,initial,url,digest,cacheKey,reload}:Props & {
  initial:Reviews; url:string; cacheKey:(string|null)[]; reload:()=>void;
}) {
  const {canWrite}=useAuth();
  const client=useQueryClient();
  const [history,setHistory]=useState(initial.history);
  const latest=history.at(-1);
  const [active,setActive]=useState(0);
  const [tab,setTab]=useState(latest?.plan?"history":"components");
  const [view,setView]=useState(latest?.revision || 0);
  const [busy,setBusy]=useState(false);
  const [dirty,setDirty]=useState(false);
  const [error,setError]=useState("");
  const [notice,setNotice]=useState("");
  const [components,setComponents]=useState<ComponentEdit[]>(()=>proposals.map((p,i)=>{
    const c=latest?.components[i];
    return {role:p.role,decision:c?.decision??"pending",path:c?.path??p.path,
      responsibility:c?.responsibility??p.purpose,comment:c?.comment??""};
  }));
  const [answers,setAnswers]=useState<Answer[]>(()=>initial.questions.map(({key},i)=>{
    const a=latest?.questions[i];
    return {key,decision:a?.decision??"unresolved",answer:a?.answer??"",comment:a?.comment??""};
  }));
  const pending=components.filter(c=>c.decision==="pending").length;
  const confirmed=components.filter(c=>c.decision==="confirmed").length;
  const unresolved=answers.filter(a=>a.decision==="unresolved").length;
  const current=history.find(h=>h.revision===view);
  async function download(r:Revision,ext:string){
    setError("");
    try {
      const blob=await apiRequest<Blob>(url+"/"+r.revision+"/"+ext,{responseType:"blob"});
      const link=document.createElement("a");
      link.href=URL.createObjectURL(blob);
      link.download="reviewed-plan-v"+r.plan?.version+"."+ext;
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    }catch(e){setError(e instanceof Error?e.message:"Download failed.");}
  }
  const p=proposals[active], edit=components[active];
  const changed=()=>{setDirty(true);setError("");setNotice("");};
  const update=(fields:Partial<ComponentEdit>)=>{
    changed();setComponents(components.map((c,i)=>i===active?{...c,...fields}:c));
  };
  const answer=(index:number,fields:Partial<Answer>)=>{
    changed();setAnswers(answers.map((a,i)=>i===index?{...a,...fields}:a));
  };
  async function submit(action:"save"|"generate"){
    if(busy||!canWrite)return;
    setBusy(true);setError("");setNotice("");
    try {
      const saved=await apiRequest<Revision>(url,{method:"POST",body:{action,digest,
        revision:latest?.revision??0,components,questions:answers}});
      const next=[...history,saved];
      client.setQueryData(cacheKey,{...initial,history:next});
      setHistory(next);setView(saved.revision);setDirty(false);
      if(saved.plan)setTab("history");
      setNotice(saved.plan?"Implementation Plan v"+saved.plan.version+" saved for review only.":"Review revision "+saved.revision+" saved.");
    }catch(e){setError(e instanceof Error?e.message:"Could not save this review.");}
    finally{setBusy(false);}
  }
  return <section className="developer-review" aria-label="Developer confirmation">
    <div className="dr-heading"><div><h3>Developer confirmation</h3>
      <p>Confirm the design only. Approval and execution stay locked.</p></div>
      <div className="design-actions">
        <span>{dirty?"Unsaved changes":latest?"Saved revision "+latest.revision:"Awaiting review"}</span>
        <button className="btn" disabled={busy} onClick={()=>{
          if(!dirty||window.confirm("Discard unsaved edits and reload the saved reviews?"))reload();
        }}>Reload saved reviews</button>
      </div>
    </div>
    <div className="dr-nav" role="group" aria-label="Review pages">
      {([["components","Components · "+confirmed+"/"+components.length+" confirmed"],
      ["questions","Questions · "+unresolved+" open"],["history","Saved reviews & plans · "+history.length]]).map(([id,name])=>
        <button type="button" key={id} aria-pressed={tab===id} onClick={()=>setTab(id)}>{name}</button>)}
    </div>
    {tab==="components"&&<div className="dr-split">
      <div className="dr-picks">{components.map((c,i)=><button key={c.role} aria-pressed={active===i}
        onClick={()=>setActive(i)}>{proposals[i].path.split("/").at(-1)}
        <span data-state={c.decision}>{c.decision}</span></button>)}</div>
      <div className="dr-body">
        <strong>Proposed {p.role}</strong><p><code>{p.symbol}</code></p>
        <p>{p.basis} {p.rationale}</p>
        <details><summary>Original suggestion, dependencies and checks</summary>
          <code>{p.path}</code><p>{p.purpose}</p><p>Depends on {p.dependencies.join(", ")||"no other proposal"}</p>
          <List values={p.checks}/><small>{p.requirements.join(" · ")}</small></details>
        <fieldset disabled={!canWrite||busy}>
          <label>Proposed location<input value={edit.path} maxLength={220} onChange={e=>update({path:e.target.value})}/></label>
          <small>Change directories within {p.root_folder??(p.role==="test"?"tests/":"app/")}. Keep the filename. The namespace follows the path.</small>
          <label>Responsibility<textarea rows={3} value={edit.responsibility} maxLength={1200}
            onChange={e=>update({responsibility:e.target.value})}/></label>
          <label>Review comments<textarea rows={2} maxLength={1600} value={edit.comment} onChange={e=>update({comment:e.target.value})}/></label>
          <div className="dr-decide" role="group" aria-label="Component decision">
            {Object.entries({confirmed:"Confirm component",rejected:"Reject",pending:"Leave pending"}).map(([value,label])=>
              <button key={value} type="button" aria-pressed={edit.decision===value} onClick={()=>update({decision:value})}>{label}</button>)}
          </div>
        </fieldset>
      </div>
    </div>}
    {tab==="questions"&&<div className="dr-body">
      <p>Leave unknowns open. Developer answers are recorded as statements, never as verified API behaviour.</p>
      {initial.questions.map((q,i)=>{
        const a=answers[i];
        return <details key={q.key}><summary>{q.key} · {a.decision} · {q.original}</summary>
          <p><b>Why it matters</b> · {q.why}</p><b>Available evidence</b><List values={q.evidence}/>
          <fieldset disabled={!canWrite||busy}>
            <label>Developer decision for {q.key}<select value={a.decision} onChange={e=>answer(i,{decision:e.target.value})}>
              <option value="unresolved">Leave unresolved</option><option value="answered">Record a developer answer</option>
            </select></label>
            {a.decision==="answered"&&<label>Decision or answer for {q.key}<textarea value={a.answer} maxLength={1000}
              onChange={e=>answer(i,{answer:e.target.value})}/></label>}
            <label>Explanation or evidence for {q.key}<textarea value={a.comment} maxLength={1600}
              onChange={e=>answer(i,{comment:e.target.value})}/></label>
            {a.decision==="unresolved"&&a.answer&&<button className="btn" onClick={()=>answer(i,{answer:""})}>Clear tentative answer</button>}
          </fieldset>
        </details>;
      })}
    </div>}
    {tab==="history"&&<div className="dr-body">
      {!history.length?<p>No review saved for this design.</p>:<>
        <label>Review history<select value={view} onChange={e=>setView(Number(e.target.value))}>
          {[...history].reverse().map(h=><option key={h.revision} value={h.revision}>
            Revision {h.revision} · {h.plan?"Implementation Plan v"+h.plan.version:"Review saved"} · {new Date(h.created).toLocaleString()}
          </option>)}
        </select></label>
        {current?.plan&&<div className="design-actions">
          <button className="btn" onClick={()=>void download(current,"docx")}>Reviewed plan · Word</button>
          <button className="btn" onClick={()=>void download(current,"md")}>Reviewed plan · Markdown</button>
        </div>}
        {current&&<Saved revision={current} history={history}/>}
        <p>Editing always starts from the latest revision. Earlier records are read-only.</p>
      </>}
    </div>}
    {canWrite&&tab!=="history"&&<div className="dr-end">
      <p>{pending?pending+" components still need a decision.":"Unresolved questions will remain open."} Save before leaving. Do not enter credentials or private documents.</p>
      <div className="design-actions">
        <button className="btn" disabled={busy||!dirty} onClick={()=>void submit("save")}>Save review</button>
        <button className="btn btn-primary" disabled={busy||pending>0||!confirmed||(!dirty&&!!latest?.plan)}
          onClick={()=>void submit("generate")}>Generate reviewed plan</button>
      </div>
    </div>}
    {error&&<p role="alert" className="alert alert-error">{error}</p>}
    <div role="status">{busy?"Saving…":notice}</div>
  </section>;
}

function Saved({revision:r,history}:{revision:Revision;history:Revision[]}){
  const plan=r.plan;
  return <article className="dr-saved">
    <h3>{plan?"Implementation Plan v"+plan.version:"Component review"} · Review only</h3>
    <p>Unapproved · No execution permission. A separate verified implementation plan and explicit approval are required.</p>
    {plan&&<>
      <p>{plan.objective}</p><p><b>Design order</b> · {plan.order.join(" → ")||"Blocked"}</p>
      <p><b>Unresolved</b> · {plan.open.join(", ")||"None recorded"} · All investigation dispositions are preserved.</p>
    </>}
    <h4>Component decisions</h4>
    {r.components.map(c=><details key={c.role}><summary>{c.decision} · {c.path}{c.blocked_by.length?" · blocked":""}</summary>
      <code>{c.symbol}</code><p>{c.responsibility}</p><p>{c.basis}</p>
      <p>Original proposal · {c.original_path} · {c.original_responsibility}</p>
      <p>Comment · {c.comment||"None"}</p>
      <p>Dependencies · {c.dependencies.join(", ")||"None"}</p>
      {!!c.blocked_by.length&&<p>Missing dependencies · {c.blocked_by.join(", ")}</p>}
      <List values={c.checks}/><small>{c.requirements.join(" · ")}</small>
    </details>)}
    <h4>Decisions and open questions</h4>
    {r.questions.map(q=><details key={q.key}><summary>{q.key} · {q.decision} · {q.original}</summary>
      <p>{q.why}</p><List values={q.evidence}/><p>Developer answer · {q.answer||"Unresolved"}</p>
      <p>Supporting notes · {q.comment||"None"}</p></details>)}
    {plan&&<>
      <h4>Operation sequence and acceptance tests</h4>
      {plan.sequence.map(s=><details key={s.title}><summary>{s.title}</summary>
        <p>After · {s.after.join(", ")||"None"}</p><List values={s.actions}/><b>Test cases</b><List values={s.checks}/></details>)}
      <details><summary>Requirement mapping · {plan.trace.length}</summary>
        {plan.trace.map(row=><p key={row.id}><b>{row.id}</b> · {row.classification} · {row.disposition}<br/>
          {row.operation} · {row.description}<br/>Confirmed components · {row.components.join(", ")||"Unassigned"}</p>)}</details>
    </>}
    <details><summary>Review history and source binding</summary>
      {history.filter(h=>h.revision<=r.revision).map(h=><p key={h.revision}>Revision {h.revision} · {h.action} · {h.created} · Developer {h.developer}</p>)}
      <p>Source job · {r.job}</p><p>Design SHA-256 · {r.design_digest}</p><p>Review SHA-256 · {r.sha256}</p>
    </details>
  </article>;
}
