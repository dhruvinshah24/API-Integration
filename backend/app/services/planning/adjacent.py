"""Bounded review leads from the pinned PHP index. Never scope or provider coverage."""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap, IndexedSymbol
from app.schemas.documentation import ServiceSpec


def adjacent_workflow(
    cap: CapabilityMap, spec: ServiceSpec, paths: set[str]
) -> tuple[str, ...]:
    index = cap.repository_index
    if not index or index.snapshot_hash != cap.snapshot_hash or len(spec.base_urls) != 1:
        return ()
    base = spec.base_urls[0].url
    if not re.fullmatch(r"https://[\w.-]+(?:/[\w.-]+)*/?", base):
        return ()
    prefix = urlsplit(base).path.rstrip("/")
    operations = {(e.method.upper(), prefix + e.path): e.path for e in spec.endpoints
                  if re.fullmatch(r"/[A-Za-z0-9_./-]{1,140}", e.path)}
    parsed = {f.path for f in index.files if f.state == "parsed" and f.path in paths
              and re.fullmatch(r"app/(?:\w+/)*\w+\.php", f.path)}
    names = Counter(s.name.casefold() for s in index.symbols if s.kind in {"method", "class"})
    declared = {s.name: s for s in index.symbols if s.path in parsed
                and s.kind in {"method", "class"} and names[s.name.casefold()] == 1
                and re.fullmatch(r"[A-Za-z_][\w\\]*(?:::\w+)?", s.name)
                and 0 < s.start <= s.end}

    def cite(symbol: IndexedSymbol, line: int | None = None) -> str:
        return f"{symbol.path}:{line or symbol.start} {symbol.name.split(chr(92))[-1]}"

    roots: dict[str, str] = {}
    for obs in index.observations:
        path = operations.get((obs.method, obs.path_shape))
        if not path or not re.fullmatch(r"https?://[\w.-]+\.invalid", obs.origin or ""):
            continue
        for ref in obs.evidence:
            if ref.repo_source_id != cap.repo_source_id or not ref.symbol_name:
                continue
            hits = [s for s in declared.values() if s.kind == "method" and s.path == ref.file_path
                    and s.start <= ref.line_start <= ref.line_end <= s.end
                    and ref.symbol_name in {s.name, s.name.split("\\")[-1]}]
            if len(hits) == 1:
                roots[hits[0].name] = (
                    f"Local example for {obs.method} {path} at {cite(hits[0], ref.line_start)}. "
                    "The .invalid host cannot establish provider support."
                )
    if not roots:
        return ()
    notes = list(dict.fromkeys(roots.values()))[:4]
    edges = [e for e in index.edges if e.source in declared
             and declared[e.source].path == e.path
             and declared[e.source].start <= e.line <= declared[e.source].end]
    seen = set(roots)
    for _ in range(3):
        parents = set()
        for e in edges:
            if e.kind != "typed_call" or e.target not in seen or e.source in seen:
                continue
            note = (f"Indexed caller · {cite(declared[e.source], e.line)} → "
                    f"{cite(declared[e.target])}.")
            if note not in notes and len(notes) < 10:
                notes.append(note)
                parents.add(e.source)
        if not parents:
            break
        seen.update(parents)
    for name in sorted(seen):
        source = declared[name]
        for parameter in source.types:
            if parameter and parameter in declared and declared[parameter].path.startswith(
                "app/Models/"
            ):
                notes.append(f"Review {cite(declared[parameter])}, typed input to {cite(source)}. "
                             "Check its migration, ownership, unique claim and reconciliation "
                             "before adding another ledger. Do not replay an uncertain write.")
        if not name.endswith("::handle") or not source.path.startswith("app/Jobs/"):
            continue
        job = name.split("::")[0]
        for e in edges:
            if (e.kind == "typed_call" and e.source == name
                    and e.target in declared and e.target not in seen):
                notes.append(f"Related job call · {cite(source, e.line)} → "
                                 f"{cite(declared[e.target])}. Check side effects separately.")
            if e.kind != "observed" or e.target not in {"dispatchSync", "dispatch"}:
                continue
            imports = [s for s in index.symbols if s.kind == "import" and s.path == e.path
                       and s.name == job and s.links == [job.split("\\")[-1]]]
            site = f"{e.path}:{e.line} {job.split(chr(92))[-1]}::{e.target} "
            if len(imports) == 1 and any(x.startswith(site) for x in index.scheduling_sites):
                notes.append(f"Dispatch candidate · {cite(declared[e.source], e.line)} uses "
                             f"{e.target} for {cite(source)}. Verify the branch and transaction "
                             "boundary. Do not infer a background worker from a job class.")
    return tuple(dict.fromkeys(notes))[:16]
