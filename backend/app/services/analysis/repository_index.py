"""Snapshot-bound repository inventory and advisory edges. Never grants edit scope."""

import hashlib
from collections import Counter, defaultdict, deque
from pathlib import PurePosixPath

from app.schemas.capability_map import (
    AstMethodCall,
    AstStaticCall,
    CapabilityMap,
    IndexedFile,
    IndexedSymbol,
    PhpAstScannerResult,
    RepositoryIndex,
    SourceEdge,
    is_phpunit_test_path,
)
from app.services.analysis.batches import PHP_SUFFIXES
from app.services.analysis.call_resolution import resolve_callbacks
from app.services.analysis.laravel_bindings import LaravelBindings, bind_transports
from app.services.repository.zip_security import ZipInspectionResult

_ROLES = {
    "controllers": "controller",
    "services": "service",
    "integrations": "client",
    "clients": "client",
    "models": "model",
    "repositories": "repository",
    "entity": "entity",
    "dto": "dto",
    "requests": "request",
    "validators": "validator",
    "middleware": "middleware",
    "routes": "routes",
    "jobs": "job",
    "events": "event",
    "listeners": "listener",
    "providers": "provider",
    "config": "configuration",
    "migrations": "migration",
    "support": "utility",
    "shared": "shared",
    "resources": "resource",
    "fixtures": "fixture",
    "factories": "factory",
    "subscribers": "subscriber",
    "infrastructure": "infrastructure",
}
_ACTIONS = {
    "validate",
    "validated",
    "authorize",
    "save",
    "update",
    "create",
    "insert",
    "persist",
    "increment",
    "decrement",
    "flush",
    "transaction",
    "commit",
    "rollback",
    "dispatch",
    "dispatchsync",
    "event",
    "listen",
    "json",
    "status",
    "throw",
    "throwif",
    "failed",
    "successful",
    "witherrors",
    "with",
    "retry",
    "timeout",
    "connecttimeout",
    "error",
    "warning",
    "report",
    "redact",
    "bind",
    "singleton",
    "fake",
    "assertsent",
    "assertnothingsent",
    "withtoken",
    "withheaders",
    "asjson",
}


def _role(path: str) -> str:
    p = PurePosixPath(path.lower())
    if p.suffix in {".md", ".docx", ".txt", ".pdf", ".rst"}:
        return "documentation"
    if p.suffix in {".js", ".ts", ".tsx", ".jsx", ".css", ".vue", ".html"} or path.endswith(
        ".blade.php"
    ):
        return "frontend"
    if p.name.startswith("composer.") or p.suffix in {".yaml", ".yml", ".ini"}:
        return "configuration"
    if "tests" in p.parts or is_phpunit_test_path(path):
        return "test"
    for part in reversed(p.parts[:-1]):
        if part in _ROLES:
            return _ROLES[part]
        if part + "s" in _ROLES:
            return _ROLES[part + "s"]
    for role in sorted(set(_ROLES.values())):
        if p.stem.endswith(role):
            return role
    return "php" if path.lower().endswith(PHP_SUFFIXES) else "other"


def module(path: str) -> str:
    parts = path.split("/")[:-1]
    for i, name in enumerate(parts[:-1]):
        if name.lower() in {"modules", "packages", "domains", "bundles"}:
            return "/".join(parts[: i + 2])
    return "/".join(parts[:2]) or "(root)"


def attach_index(
    cap: CapabilityMap, ast: PhpAstScannerResult, archive: ZipInspectionResult
) -> None:
    by_path = {f.relative_path: f for f in ast.files}
    if len(by_path) != len(ast.files):
        raise ValueError("Duplicate AST file identity")
    files: list[IndexedFile] = []
    symbols: list[IndexedSymbol] = []
    edges: list[SourceEdge] = []
    for excluded in archive.excluded_files:
        path = excluded.relative_path
        files.append(
            IndexedFile(
                path=path,
                module=module(path),
                role=_role(path),
                state="excluded",
                reason=excluded.reason,
            )
        )
    for item in archive.included_files:
        path = item.relative_path
        f = by_path.get(path)
        state = "parsed"
        if not path.lower().endswith(PHP_SUFFIXES):
            state = "metadata"
        elif not f:
            state = "not_scanned"
        elif f.parse_errors:
            state = "parse_error"
        elif f.version_compatibility_mismatch:
            state = "version_mismatch"
        elif ast.truncated:
            state = "partial_scan"
        files.append(
            IndexedFile(
                path=path,
                module=module(path),
                role=_role(path),
                state=state,
                structural_scan=ast._survey.get(path),
                sha256=item.sha256,
                namespace=f.namespace if f else None,
            )
        )
        if not f or f.parse_errors:
            continue
        for imp in f.use_imports:
            symbols.append(
                IndexedSymbol(
                    name=imp.fqn,
                    kind="import",
                    path=path,
                    start=imp.line_start,
                    end=imp.line_end,
                    links=[imp.alias],
                )
            )
        for fn in f.functions:
            symbols.append(
                IndexedSymbol(
                    name=fn.fqn,
                    kind="function",
                    path=path,
                    start=fn.line_start,
                    end=fn.line_end,
                    parameters=[p.name for p in fn.params],
                    types=[p.type_hint for p in fn.params],
                    returns=fn.return_type,
                )
            )
        for cls in f.declarations:
            links = (
                ([f"extends {cls.extends}"] if cls.extends else [])
                + [f"implements {n}" for n in cls.implements]
                + [f"uses {n}" for n in cls.traits_used]
            )
            symbols.append(
                IndexedSymbol(
                    name=cls.fqn,
                    kind=cls.kind,
                    path=path,
                    start=cls.line_start,
                    end=cls.line_end,
                    links=links,
                )
            )
            for prop in cls.properties:
                symbols.append(
                    IndexedSymbol(
                        name=f"{cls.fqn}::$" + prop.name,
                        kind="property",
                        path=path,
                        start=prop.line_start,
                        end=prop.line_end,
                        types=[prop.type_hint],
                    )
                )
            for const in cls.constants:
                symbols.append(
                    IndexedSymbol(
                        name=f"{cls.fqn}::{const.name}",
                        kind="constant",
                        path=path,
                        start=const.line_start,
                        end=const.line_end,
                    )
                )
            for m in cls.methods:
                symbols.append(
                    IndexedSymbol(
                        name=f"{cls.fqn}::{m.name}",
                        kind="method",
                        path=path,
                        start=m.line_start,
                        end=m.line_end,
                        parameters=[p.name for p in m.params],
                        types=[p.type_hint for p in m.params],
                        returns=m.return_type,
                    )
                )
                for p in m.params:
                    if p.is_promoted:
                        symbols.append(
                            IndexedSymbol(
                                name=f"{cls.fqn}::$" + p.name,
                                kind="property",
                                path=path,
                                start=m.line_start,
                                end=m.line_end,
                                types=[p.type_hint],
                            )
                        )
    files.sort(key=lambda x: x.path)
    symbols.sort(key=lambda x: (x.path, x.start, x.name))
    definitions = {s.name: s for s in symbols if s.kind in {"method", "function"}}
    counts = Counter(s.name for s in symbols if s.kind != "import")
    bindings = LaravelBindings(ast)
    unresolved = 0
    for f in ast.files:
        if f.parse_errors:
            continue
        calls: list[AstMethodCall | AstStaticCall] = [*f.method_calls, *f.static_calls]
        for call in calls:
            source = call.symbol_name or ""
            owner = definitions.get(source)
            if not owner or owner.path != f.relative_path or counts[source] != 1:
                continue
            if not owner.start <= call.line_start <= call.line_end <= owner.end:
                continue
            if call.is_dynamic_target:
                unresolved += 1
                continue
            name = call.method_name
            args: list[str | None] = []
            if isinstance(call, AstMethodCall):
                receiver = call.local_receiver_class or call.direct_receiver
                if call.object_expr == "$this":
                    receiver = source.partition("::")[0]
                elif call.object_expr.startswith("$") and call.object_expr[1:] in owner.parameters:
                    receiver = owner.types[owner.parameters.index(call.object_expr[1:])]
                if call.app_receiver:
                    receiver = call.app_receiver
                if (
                    receiver and call.object_expr != "$this"
                    and not is_phpunit_test_path(f.relative_path)
                    and (call.app_receiver or bindings.blocked(f.relative_path, receiver))
                ):
                    if call.app_receiver or call.direct_receiver or call.first_receiver:
                        receiver = bindings.public_target(f.relative_path, receiver, name)
                    else:
                        receiver = None
                args = call.argument_names
            else:
                receiver = call.class_name
            target = f"{receiver}::{name}"
            if receiver and counts[receiver] == 1 and counts[target] == 1 and target in definitions:
                edges.append(
                    SourceEdge(
                        source=source,
                        target=target,
                        path=f.relative_path,
                        line=call.line_start,
                        kind="typed_call",
                        arguments=args,
                        confidence="inferred",
                    )
                )
            elif name.lower() in _ACTIONS:
                fields = call.array_keys if name.lower() in {"validate", "update", "create"} else []
                edges.append(
                    SourceEdge(
                        source=source,
                        target=name,
                        path=f.relative_path,
                        line=call.line_start,
                        kind="observed",
                        fields=fields,
                        confidence="documented",
                    )
                )
            else:
                unresolved += 1
    for route in cap.routes:
        target = (route.handler_symbol or "").replace("@", "::").lstrip("\\")
        if counts[target] == 1 and target in definitions and not route.is_dynamic_path:
            for ref in route.evidence:
                edges.append(
                    SourceEdge(
                        source=f"{route.method} {route.path}",
                        target=target,
                        path=ref.file_path,
                        line=ref.line_start,
                        kind="route",
                        confidence=route.confidence,
                        fields=route.middleware,
                    )
                )
    if any(x.state == "not_scanned" for x in files):
        cap.coverage.truncated = True
        cap.coverage.limitations.append("Eligible PHP files were absent from the parser result.")
    if ast._survey:
        cap.coverage.truncated = True
        cap.coverage.limitations = list(
            dict.fromkeys([*cap.coverage.limitations, *ast.truncation_reasons])
        )
    warnings = list(dict.fromkeys([*cap.coverage.limitations, *ast.truncation_reasons]))
    if unresolved:
        warnings.append(
            f"{unresolved} method sites lack a local target or are dynamic. "
            "External libraries and dynamic dispatch may hide consumers."
        )
    if any(n > 1 for n in counts.values()):
        warnings.append("Duplicate symbol definitions cannot establish unique call paths.")
    callback_links = resolve_callbacks(
        ast,
        {
            i.path for i in files
            if i.state == "parsed" and i.path in ast._snapshot
            and hashlib.sha256(ast._snapshot[i.path]).hexdigest() == i.sha256
        },
        warnings,
        bindings,
    )
    bind_transports(cap.external_http_clients, callback_links, edges)
    warnings.extend(sorted(bindings.warnings))
    cap.repository_index = RepositoryIndex(
        callback_links=callback_links,
        snapshot_hash=cap.snapshot_hash,
        files=files,
        symbols=symbols,
        edges=sorted(edges, key=lambda e: (e.path, e.line, e.target)),
        warnings=warnings,
    )

    from app.services.analysis.site_evidence import collect_sites

    review_sources = ast._snapshot or ast._review_snapshot
    if ast._review_snapshot:
        cap.coverage.limitations.append(
            "Partial source snapshot. Candidate sites can guide review only. "
            "Cross-file dispatch and absence are unverified."
        )
    cap.repository_index.observations = collect_sites(
        review_sources,
        {item.relative_path: item.sha256 for item in archive.included_files},
        cap.repo_source_id,
    )

    from app.services.analysis.dispatch_flow import enrich_dispatch

    enrich_dispatch(
        cap.repository_index, review_sources, cap.repo_source_id,
        complete=bool(ast._snapshot) and not cap.coverage.truncated,
    )
    from app.services.analysis.provider_flow import resolve_providers

    resolve_providers(cap.repository_index, review_sources, cap.repo_source_id)
    if ast._snapshot and not cap.coverage.truncated:
        from app.services.analysis.lifecycle import enrich
        from app.services.analysis.request_lineage import analyze_requests

        enrich(cap, ast._snapshot)
        analyze_requests(cap, ast._snapshot)
        from app.services.analysis.curl_proof import register_repair_clients

        register_repair_clients(cap, ast._snapshot)


class OperationPaths:
    """Bounded incoming traversal. Observations are not attributed to a specific HTTP response."""

    def __init__(self, index: RepositoryIndex) -> None:
        self.incoming: dict[str, list[SourceEdge]] = defaultdict(list)
        self.actions: dict[str, list[SourceEdge]] = defaultdict(list)
        self.methods = {s.name: s for s in index.symbols if s.kind == "method"}
        for edge in index.edges:
            if edge.kind == "observed":
                self.actions[edge.source].append(edge)
            else:
                self.incoming[edge.target].append(edge)

        # Compute reachability once, before applying per-operation presentation limits.
        # This is an advisory ranking only. It cannot promote a GapMatrix finding.
        children: dict[str, list[str]] = defaultdict(list)
        self.routed: dict[str, int] = {}
        for edge in index.edges:
            if edge.kind == "route":
                self.routed[edge.target] = 0
            elif edge.kind == "typed_call" and not is_phpunit_test_path(edge.path):
                children[edge.source].append(edge.target)
        pending = deque(self.routed)
        while pending:
            parent = pending.popleft()
            for child in children[parent]:
                if child not in self.routed:
                    self.routed[child] = self.routed[parent] + 1
                    pending.append(child)

    def review_consumers(self, symbol: str) -> list[str]:
        """Bounded, advisory regression probes. Co-location is not control flow."""
        notes: list[str] = []
        queue = deque([symbol])
        seen: set[str] = set()
        while queue and len(seen) < 24 and len(notes) < 16:
            target = queue.popleft()
            if target in seen or target not in self.methods:
                continue
            seen.add(target)
            method = self.methods[target]
            for edge in self.actions[target][:32]:
                action = edge.target.lower()
                site = f"{target} ({edge.path}:{edge.line})"
                if action == "retry":
                    notes.append(
                        f"{site} calls retry. Fake a transient failure then success. "
                        "Check attempt count, request identity and duplicate effects."
                    )
                elif action in {"save", "update", "increment", "insert", "persist"}:
                    notes.append(
                        f"{site} calls {edge.target}. Test rejection and malformed success. "
                        "Reload state and verify no premature success or duplicate writes."
                    )
                elif action == "validated":
                    for hint in method.types:
                        rules = self.methods.get(f"{hint}::rules")
                        if rules and _role(rules.path) == "request":
                            notes.append(
                                f"{site} calls validated. Inspect {rules.name} "
                                f"({rules.path}:{rules.start}) before duplicating validation. "
                                "Verify paths bypassing the HTTP handler separately."
                            )
                elif action == "transaction":
                    notes.append(f"{site} calls transaction. Test rollback on provider failure.")
            incoming = [e for e in self.incoming[target] if e.kind == "typed_call"]
            for caller in incoming[:12]:
                if is_phpunit_test_path(caller.path):
                    notes.append(
                        f"Existing test candidate {caller.source} ({caller.path}:{caller.line}). "
                        "Inspect assertions and extend if relevant. Execution unverified."
                    )
                else:
                    if _role(caller.path) == "job":
                        notes.append(
                            f"Job caller {caller.source} ({caller.path}:{caller.line}). "
                            "Test redelivery after timeout and inputs bypassing HTTP checks."
                        )
                    queue.append(caller.source)
            if len(incoming) > 12 or len(self.actions[target]) > 32:
                notes.append(f"Inspect additional callers or effects for {target} in the index.")
        if queue or len(notes) > 16:
            notes = notes[:15] + ["Consumer review bounded. Inspect remaining sites manually."]
        return notes

    def describe(self, symbol: str) -> list[str]:
        if symbol not in self.methods:
            return []
        queue = [symbol]
        seen: set[str] = set()
        links = []
        notes = []
        while queue and len(seen) < 40:
            target = queue.pop(0)
            if target in seen:
                continue
            seen.add(target)
            callers = sorted(
                self.incoming[target],
                key=lambda e: (
                    e.kind != "route",
                    self.routed.get(e.source, 1_000_000),
                    is_phpunit_test_path(e.path),
                    _role(e.path) not in {"job", "listener"},
                    e.path,
                    e.line,
                ),
            )
            consumers = {
                e.source
                for e in callers
                if e.kind == "typed_call" and not is_phpunit_test_path(e.path)
            }
            if len(consumers) > 1:
                notes.append(
                    f"Shared {target} · {len(consumers)} potential production callers. "
                    "Regression-test the affected consumers."
                )
            # Show at most four unranked branches per node. Keep deeper routes in scope.
            limit = min(8, 4 + sum(e.source in self.routed for e in callers))
            for edge in callers[:limit]:
                args = []
                for arg, param in zip(
                    edge.arguments, self.methods[target].parameters, strict=False
                ):
                    if arg:
                        args.append(f"${arg} → ${param}")
                detail = ", ".join(args or edge.fields)
                label = "Route" if edge.kind == "route" else "Static call"
                if is_phpunit_test_path(edge.path):
                    label = "Test reference"
                links.append(
                    f"{label} ({edge.confidence}) {edge.source} → {target} "
                    f"{detail} · {edge.path}:{edge.line}"
                )
                if (
                    edge.kind == "typed_call"
                    and (edge.source in self.routed or target == symbol)
                    and not is_phpunit_test_path(edge.path)
                ):
                    queue.append(edge.source)
                elif edge.kind == "typed_call" and self.incoming.get(edge.source):
                    notes.append(
                        f"Further callers of {edge.source} are available in the repository index."
                    )
            if len(callers) > limit:
                notes.append(
                    f"Inspect {len(callers) - limit} additional incoming sites for {target} "
                    "in the repository index."
                )
            observed = self.actions[target]
            if observed:
                values = [
                    e.target + "(" + ", ".join(e.fields) + f") L{e.line}" for e in observed[:12]
                ]
                notes.append(
                    f"Same method only · {target} · {self.methods[target].path} · "
                    + ", ".join(values)
                    + (" · further sites omitted" if len(observed) > 12 else "")
                )
        if queue:
            notes.append("Call graph traversal limit reached. Inspect remaining callers manually.")
        if symbol not in self.routed:
            notes.append("Entry route not verified. Check framework wiring or queued entry points.")
        ordered = sorted(
            reversed(links),
            key=lambda line: (not line.startswith("Route"), line.startswith("Test reference")),
        )
        return list(dict.fromkeys([*ordered, *notes]))
