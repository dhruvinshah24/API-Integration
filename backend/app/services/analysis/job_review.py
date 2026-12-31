"""Join snapshot-indexed Laravel job sites for review. No execution or HTTP evidence."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from tree_sitter import Node, Parser

from app.core.logging import redact_string
from app.schemas.capability_map import CapabilityMap, IndexedSymbol
from app.services.analysis.dispatch_flow import _dead, _owner_node
from app.services.analysis.lifecycle import PHP, src, walk

_DISPATCH = {
    r"uses Illuminate\Foundation\Queue\Queueable",
    r"uses Illuminate\Foundation\Bus\Dispatchable",
}


def _method(tree: Node, symbol: IndexedSymbol) -> Node | None:
    matches = [
        n
        for n in walk(tree, "method_declaration")
        if n.start_point.row + 1 == symbol.start
        and n.end_point.row + 1 == symbol.end
        and src(n.child_by_field_name("name")) == symbol.name.partition("::")[2]
    ]
    if len(matches) != 1:
        return None
    if any(
        n.type == "static_modifier" or (n.type == "visibility_modifier" and src(n) != "public")
        for n in matches[0].named_children
    ):
        return None
    return matches[0]


def review_paths(cap: CapabilityMap, sources: dict[str, str]) -> tuple[str, ...]:
    """Report synchronous dispatch and direct typed receivers as static candidates only."""
    index = cap.repository_index
    if (
        not index
        or cap.framework_detection.primary_framework != "laravel"
        or cap.coverage.truncated
        or index.snapshot_hash != cap.snapshot_hash
    ):
        return ()
    eligible = {
        f.path
        for f in index.files
        if f.state == "parsed"
        and f.role != "test"
        and not re.search(r"(^|/)(?:tests?|mocks?|fixtures?|vendor)/", f.path, re.I)
        and f.path in sources
        and f.sha256 == hashlib.sha256(sources[f.path].encode()).hexdigest()
    }
    symbols: dict[str, list[IndexedSymbol]] = defaultdict(list)
    imports: dict[tuple[str, str], list[str]] = defaultdict(list)
    for s in index.symbols:
        if s.kind == "import":
            for alias in s.links:
                imports[s.path, alias.lower()].append(s.name)
        else:
            symbols[s.name.lower()].append(s)

    def unique(name: str) -> IndexedSymbol | None:
        found = symbols.get(name.lower(), [])
        return found[0] if len(found) == 1 and found[0].path in eligible else None

    parser = Parser(PHP)
    trees: dict[str, Node] = {}
    budget = 4_194_304

    def method(s: IndexedSymbol) -> Node | None:
        nonlocal budget
        if s.path not in trees:
            raw = sources[s.path].encode()
            if len(raw) > min(budget, 262144):
                return None
            budget -= len(raw)
            trees[s.path] = parser.parse(raw).root_node
        tree = trees[s.path]
        return None if tree.has_error else _method(tree, s)

    result: list[str] = []
    inspected = 0
    for e in index.edges:
        sync = e.kind == "observed" and e.target == "dispatchSync"
        if not sync and (e.kind != "typed_call" or not e.source.endswith("::handle")):
            continue
        caller = unique(e.source)
        owner = e.source.partition("::")[0]
        cls = unique(owner)
        if (
            not caller
            or not cls
            or caller.path != e.path
            or cls.path != e.path
            or not caller.start <= e.line <= caller.end
        ):
            continue
        inspected += 1
        if inspected > 128 or len(result) >= 24:
            break
        fn = method(caller)
        if not fn:
            continue
        kind = "scoped_call_expression" if sync else "member_call_expression"
        calls = [
            n
            for n in walk(fn, kind)
            if n.start_point.row + 1 == e.line
            and _owner_node(n) == fn
            and not _dead(n)
            and src(n.child_by_field_name("name")) == e.target.split("::")[-1]
        ]
        if len(calls) != 1:
            continue
        node = calls[0]
        if sync:
            scope = src(node.child_by_field_name("scope"))
            if not re.fullmatch(r"\\?\w+(?:\\\w+)*", scope):
                continue
            if scope.startswith("\\"):
                targets = [scope[1:]]
            else:
                targets = imports.get((e.path, scope.lower()), [])
                if not targets and "\\" not in scope:
                    targets = [owner.rpartition("\\")[0] + "\\" + scope]
            if len(targets) != 1:
                continue
            job = unique(targets[0])
            if (
                not job
                or job.kind != "class"
                or not _DISPATCH.intersection(job.links)
                or any(link.startswith("extends ") for link in job.links)
                or symbols.get((job.name + "::dispatchSync").lower())
            ):
                continue
            target = unique(job.name + "::handle")
            if not target or target.path != job.path:
                continue
            via = "dispatchSync"
        else:
            if not _DISPATCH.intersection(cls.links):
                continue
            name = src(node.child_by_field_name("object"))
            if not name.startswith("$") or name[1:] not in caller.parameters:
                continue
            if len(caller.types) != len(caller.parameters):
                continue
            receiver = caller.types[caller.parameters.index(name[1:])]
            if not receiver or receiver != e.target.partition("::")[0]:
                continue
            # A prior reference could have changed or aliased the injected argument.
            body = fn.child_by_field_name("body")
            if not body or any(
                src(n) == name and n.start_byte < node.start_byte
                for n in walk(body, "variable_name")
            ):
                continue
            definition = unique(receiver)
            target = unique(e.target)
            if (
                not definition
                or definition.kind != "class"
                or not target
                or (definition.path != target.path)
            ):
                continue
            via = "typed parameter " + name
        if not method(target):
            continue
        if (
            not all("app" in path.split("/") for path in (e.path, target.path))
            or e.path.partition("app/")[0] != target.path.partition("app/")[0]
        ):
            continue
        result.append(
            redact_string(
                f"Static job path · {e.path}:{e.line} · {e.source} → {via} → "
                f"{target.name} ({target.path}:{target.start}). "
                "Conditional execution and provider dispatch remain unverified."
            )
        )
    return tuple(dict.fromkeys(result))
