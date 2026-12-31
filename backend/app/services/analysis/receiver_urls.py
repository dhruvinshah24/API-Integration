"""Join bounded $this URL recipes to unambiguous production declarations."""

from collections import defaultdict
from urllib.parse import urlsplit

from app.schemas.capability_map import (
    AstClassLike,
    OutboundFlowEvidence,
    OutboundTargetAlternative,
    PhpAstScannerResult,
    is_phpunit_test_path,
)
from app.services.analysis.provider_dispatch import DispatchIndex


class ReceiverIndex:
    def __init__(self, ast: PhpAstScannerResult):
        self.dispatch = DispatchIndex(ast)
        self.classes: dict[str, list[tuple[str, AstClassLike]]] = defaultdict(list)
        self.handlers: dict[str, list[str]] = defaultdict(list)
        self.fakes: dict[str, list[str]] = defaultdict(list)
        self.parents: set[str] = set()
        if not ast.truncated:
            for file in ast.files:
                if is_phpunit_test_path(file.relative_path):
                    for call in file.static_calls:
                        if (
                            call.class_name == r"Illuminate\Support\Facades\Http"
                            and not file.parse_errors
                        ):
                            for mock in call.mock_responses:
                                self.fakes[mock.url].append(
                                    f"{file.relative_path}:{mock.line} HTTP {mock.status} fake only"
                                )
                    continue
                for method in file.method_calls:
                    if method.handler_class and not file.parse_errors:
                        self.handlers[method.handler_class.lower()].append(
                            f"{file.relative_path}:{method.line_end} {method.symbol_name}"
                        )
                for cls in file.declarations:
                    if cls.receiver_facts and cls.receiver_facts.parent:
                        self.parents.add(cls.receiver_facts.parent.lower())
                    if not file.parse_errors:
                        self.classes[cls.fqn.lower()].append((file.relative_path, cls))

    def resolve(
        self, symbol: str | None, flow: OutboundFlowEvidence | None
    ) -> OutboundFlowEvidence | None:
        if not symbol or not flow or not flow.receiver_url or flow.target or flow.alternatives:
            return flow
        ref = flow.receiver_url
        root = symbol.split("::")[0].lower()
        if root in self.parents or "unresolved_url_expression" not in flow.uncertainty:
            return flow
        pending = [root]
        seen: set[str] = set()
        candidates = []
        writes = []
        while pending:
            name = pending.pop()
            choices = self.classes.get(name, [])
            if name in seen or len(choices) != 1 or len(seen) >= 16:
                return flow
            seen.add(name)
            path, cls = choices[0]
            facts = cls.receiver_facts
            if not facts or "*" in facts.writes or (name == root and cls.kind != "class"):
                return flow
            if facts.parent:
                pending.append(facts.parent.lower())
            pending.extend(t.lower() for t in facts.traits)
            if ref.property in facts.writes:
                writes.append((cls, facts.writes[ref.property]))
            for prop in cls.properties:
                if prop.name == ref.property:
                    if prop.is_static or prop.visibility == "public":
                        return flow
                    if name != root and prop.visibility == "private" and cls.kind != "trait":
                        return flow
                    candidates.append((cls, path, prop, facts))
        if not candidates:
            return flow
        owner, file, prop, facts = candidates[0]
        if len(candidates) > 1 and (
            owner.fqn.lower() != root or any(c.kind == "trait" for c, *_ in candidates)
        ):
            return flow
        base = prop.default_str if prop.name in facts.literal else None
        if writes:
            if len(writes) != 1 or writes[0][0].fqn.lower() != root:
                return flow
            base = writes[0][1].literal
        if not base or base.endswith("/") or "//" in urlsplit(base).path:
            return flow
        target = base + ref.suffix
        if len(target) > 300:
            return flow
        return flow.model_copy(
            update={
                "target": target,
                "origin_certainty": "definite",
                "alternatives": [OutboundTargetAlternative(value=target)],
                "uncertainty": [u for u in flow.uncertainty if u != "unresolved_url_expression"],
                "receiver_url": ref.model_copy(
                    update={
                        "provider_branch": self.dispatch.branch(symbol),
                        "handler_references": self.handlers.get(root, [])[:4],
                        "test_fakes": (
                            self.fakes.get(target, [])
                            + self.fakes.get(target.split("://", 1)[-1], [])
                        )[:8],
                        "owner": owner.fqn,
                        "file": file,
                        "declaration_line": prop.line_start,
                        "assignment_line": writes[0][1].line if writes else None,
                        "base": base,
                    }
                ),
            }
        )
