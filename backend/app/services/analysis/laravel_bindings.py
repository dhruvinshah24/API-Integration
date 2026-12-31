"""Conservative same-application Laravel bindings and transport witnesses."""

from collections import defaultdict

from app.schemas.capability_map import (
    AstClassLike,
    CallbackLink,
    CodeEvidenceRef,
    ExternalHttpCallCapability,
    PhpAstScannerResult,
    SourceEdge,
    is_phpunit_test_path,
)

FACTORY = r"Illuminate\Http\Client\Factory"


def _root(path: str) -> str:
    parts = path.split("/")
    return "/".join(parts[: parts.index("app")]) if "app" in parts else ""


class LaravelBindings:
    """Resolve concrete types and unconditional, unique class-pair registrations only."""

    def __init__(self, ast: PhpAstScannerResult) -> None:
        self.classes: dict[str, list[tuple[str, AstClassLike]]] = defaultdict(list)
        self.pairs: dict[tuple[str, str], list[str | None]] = defaultdict(list)
        self.warnings: set[str] = set()
        for f in ast.files:
            path = f.relative_path
            if is_phpunit_test_path(path) or f.parse_errors or f.version_compatibility_mismatch:
                continue
            for c in f.declarations:
                self.classes[c.fqn.lower()].append((path, c))
        for f in ast.files:
            if is_phpunit_test_path(f.relative_path):
                continue
            for call in f.method_calls:
                if not call.registration:
                    continue
                contract, target = call.registration
                owner, _, method = (call.symbol_name or "").partition("::")
                providers = self.classes.get(owner.lower(), [])
                if not (
                    len(providers) == 1
                    and providers[0][0] == f.relative_path
                    and providers[0][1].extends == r"Illuminate\Support\ServiceProvider"
                    and method == "register"
                    and call.dispatch_path == "direct"
                ):
                    target = None
                self.pairs[_root(f.relative_path), contract.lower()].append(target)

    def blocked(self, path: str, name: str) -> bool:
        return bool(self.pairs.get((_root(path), name.lower())))

    def concrete(self, path: str, name: str) -> str | None:
        entries = self.classes.get(name.lower(), [])
        if len(entries) != 1 or _root(entries[0][0]) != _root(path):
            return None
        cls = entries[0][1]
        bindings = self.pairs.get((_root(path), name.lower()), [])
        if not bindings:
            return cls.fqn if cls.kind == "class" and not cls.is_abstract else None
        if cls.kind == "interface" and len(bindings) == 1 and bindings[0]:
            impl = self.classes.get(bindings[0].lower(), [])
            if len(impl) == 1 and _root(impl[0][0]) == _root(path):
                concrete = impl[0][1]
                if (
                    concrete.kind == "class"
                    and not concrete.is_abstract
                    and cls.fqn in concrete.resolved_contracts
                    and not self.blocked(path, concrete.fqn)
                ):
                    return concrete.fqn
        choices = ", ".join(sorted({x or "contextual or dynamic" for x in bindings})[:8])
        self.warnings.add(
            f"Unresolved Laravel binding for {name} in {_root(path) or '.'} ({choices})."
        )
        return None

    def public_target(self, path: str, name: str, method: str) -> str | None:
        target = self.concrete(path, name)
        if not target:
            return None
        cls = self.classes[target.lower()][0][1]
        matches = [m for m in cls.methods if m.name.lower() == method.lower()]
        if len(matches) == 1 and matches[0].visibility == "public" and not matches[0].is_static:
            return target
        return None


def bind_transports(
    clients: list[ExternalHttpCallCapability],
    links: list[CallbackLink],
    edges: list[SourceEdge],
) -> None:
    """Add source evidence without promoting conditional calls to proven runtime coverage."""
    by_offset = defaultdict(list)
    for link in links:
        if link.site.value:
            by_offset[link.path, link.site.value.offset].append(link)

    incoming: dict[str, list[SourceEdge]] = defaultdict(list)
    for edge in edges:
        if edge.kind == "typed_call" and not is_phpunit_test_path(edge.path):
            incoming[edge.target].append(edge)
    for client in clients:
        proof = client.transport_proof
        if not proof or not client.evidence:
            continue
        origin = client.evidence[0]
        path = origin.file_path
        symbol = client.caller_symbol or ""
        witnesses: list[CodeEvidenceRef] = []

        def cite(file: str, line: int, owner: str,
                 witnesses: list[CodeEvidenceRef] = witnesses,
                 origin: CodeEvidenceRef = origin) -> None:
            witnesses.append(
                CodeEvidenceRef(
                    repo_source_id=origin.repo_source_id,
                    file_path=file,
                    line_start=line,
                    line_end=line,
                    symbol_name=owner,
                    extraction_method="php_ast",
                    confidence="inferred",
                )
            )

        if proof.callback_offset is not None:
            candidates = by_offset[path, proof.callback_offset]
            if len(candidates) != 1:
                continue
            link = candidates[0]
            call = link.invocation
            if link.status != "possible" or not call or not link.invocation_path:
                continue
            symbol = f"{link.site.owner}::{link.site.caller}"
            cite(path, link.site.line, symbol)
            wrapper = f"{call.owner}::{call.caller}"
            cite(link.invocation_path, call.line, wrapper)
            returned = call.return_line or call.return_reference
            if returned and returned != call.line:
                cite(link.invocation_path, returned, wrapper)
        if proof.helper and proof.helper_line:
            cite(path, proof.helper_line, symbol.partition("::")[0] + "::" + proof.helper)
        # Keep each entry chain separate, even when they join at the same physical send.
        paths = []
        pending = [(symbol, [])]  # type: list[tuple[str,list[SourceEdge]]]
        visited = 0
        while pending and visited < 64:
            current, trail = pending.pop()
            visited += 1
            owner, _, method = current.partition("::")
            if owner.endswith("Controller") or (owner.endswith("Command") and method == "handle"):
                if trail:
                    paths.append(list(reversed(trail)))
                continue
            if len(trail) >= 6:
                continue
            for edge in incoming.get(current, [])[:16]:
                if edge.source != symbol and all(e.source != edge.source for e in trail):
                    pending.append((edge.source, [*trail, edge]))
        proof.entries = paths[:16]
        for ev in witnesses:
            if ev not in client.invocation_evidence:
                client.invocation_evidence.append(ev)
