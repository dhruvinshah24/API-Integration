import { useMemo, useState } from "react";
import type { RepositoryIndex } from "../../types/api";

export function AnalysisProgress({ step, percent }: { step?: string | null; percent: number }) {
  const match = /^php_batch_(\d+)_of_(\d+)$/.exec(step ?? "");
  return <span className="mono" role="status">
    {percent}%{match ? ' · PHP batch processed ' + match[1] + '/' + match[2] :
      step === "indexing_symbols_and_modules" ? " · Indexing modules and callers" : ""}
  </span>;
}

export function RepositoryInventory({ index }: { index: RepositoryIndex }) {
  const [query, setQuery] = useState("");
  const [moduleName, setModuleName] = useState("");
  const [limit, setLimit] = useState(40);
  const { modules, rows, eligible, parsed } = useMemo(() => {
    const files = new Map(index.files.map(f => [f.path, f]));
    const modules = new Map<string, { eligible: number; parsed: number }>();
    let parsed = 0, eligible = 0;
    const rows = index.files.map(f => {
      const counts = modules.get(f.module) ?? { eligible: 0, parsed: 0 };
      if (!["metadata", "excluded"].includes(f.state)) {
        counts.eligible++;
        eligible++;
        if (f.state === "parsed") { counts.parsed++; parsed++; }
      }
      modules.set(f.module, counts);
      return { path: f.path, detail: [f.role, f.state, f.namespace, f.reason].filter(Boolean).join(" · ") };
    });
    for (const s of index.symbols) {
      rows.push({ path: s.path, detail: [s.kind, s.name, "L" + s.start + "–" + s.end, ...(s.links ?? [])].join(" · ") });
    }
    for (const e of index.edges) {
      rows.push({ path: e.path, detail: [e.kind, e.confidence, e.source + " → " + e.target, "L" + e.line].join(" · ") });
    }
    return { modules, eligible, parsed, rows: rows.map(r => ({ ...r, module: files.get(r.path)?.module })) };
  }, [index]);
  const needle = query.trim().toLowerCase();
  const results = useMemo(() => rows.filter(r => (!moduleName || r.module === moduleName)
    && (r.path + " " + r.detail).toLowerCase().includes(needle)), [rows, needle, moduleName]);
  return <details className="planning-disclosure">
    <summary>Repository inventory · {index.files.length} files · {eligible ? `${parsed}/${eligible} eligible PHP files fully parsed (${Math.floor(100 * parsed / eligible)}%)` : "No eligible PHP files"}</summary>
    <p>Excludes metadata and ignored files from the parsing rate. Static calls can be inferred. They do not prove runtime behavior.</p>
    {index.warnings.map(w => <p key={w}>{w}</p>)}
    <label>Module and PHP coverage
      <select value={moduleName} onChange={e => { setModuleName(e.target.value); setLimit(40); }}>
        <option value="">All modules ({modules.size})</option>
        {Array.from(modules, ([name, n]) => <option key={name} value={name}>
          {name} · {n.eligible ? n.parsed + "/" + n.eligible + " parsed" : "no eligible PHP"}
        </option>)}
      </select>
    </label>
    <label>Find a file, symbol, caller or exclusion
      <input type="search" value={query} onChange={e => { setQuery(e.target.value); setLimit(40); }} />
    </label>
    <p role="status">{results.length} matching entries · showing {Math.min(limit, results.length)}</p>
    <ul style={{overflowWrap:"anywhere"}}>
      {results.slice(0, limit).map((r, i) => <li key={i}><code>{r.path}</code> · {r.detail}</li>)}
    </ul>
    {results.length > limit && <button type="button" onClick={() => setLimit(limit + 40)}>Show more results</button>}
  </details>;
}
