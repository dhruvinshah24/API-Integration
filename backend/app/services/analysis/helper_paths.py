"""Review-only PHP helper, dispatch and persisted response evidence.

Observations are never matcher votes. Dynamic origins, execution of conditional
branches, authentication at runtime and provider outcomes remain unproven.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from tree_sitter import Node, Parser

from app.services.analysis.framework_flow import Method, args, imports, inside, literal, methods
from app.services.analysis.lifecycle import PHP, src, walk
from app.services.repair.candidate import digest
from app.services.repair.generate import require

_HTTP = r"Illuminate\Support\Facades\Http"
_NAME = r"[A-Za-z_]\w*"


@dataclass(frozen=True)
class Observation:
    operation: str
    kind: str
    chain: tuple[str, ...]
    condition: str


def route_match(expr: str, path: str) -> bool:
    """Compare a complete interpolation, with at most one compound variable."""
    if "*" in expr or expr[:1] not in {'"', "'"} or expr[-1] != expr[0]:
        return False
    address = expr[1:-1]
    if expr[0] == "'" and "$" in address:
        return False
    address = re.sub(r"\{\$\w+(?:->\w+)*\}|\$\w+", "*", address)
    if address.startswith("*/") and expr.startswith('"{$'):
        address = address[2:]
    route = address.strip("/").split("/")
    target = path.strip("/").split("/")
    extra = len(target) - len(route)
    if extra not in (0, 1) or "*" not in route:
        return False
    choices = []
    for i in range(len(route)) if extra else [0]:
        if extra and route[i] != "*":
            continue
        trial = route[:i] + ["*"] * extra + route[i:]
        if all(
            (s == "*" and re.fullmatch(r"\{\w+\}", t)) or (s != "*" and s == t)
            for s, t in zip(trial, target, strict=True)
        ):
            choices.append(i)
    return len(choices) == 1 and any(x != "*" for x in route)


def index(data: dict[str, bytes]) -> tuple[list[Method], set[str]]:
    found: dict[str, list[Method]] = defaultdict(list)
    aliases: set[str] = set()
    parser = Parser(PHP)
    for path, raw in sorted(data.items()):
        if not path.endswith(".php") or re.search(
            r"(?i)(^|/)(tests?|vendor|mocks?|fixtures?|examples?|stubs?|resources|node_modules)/|(?:Test|Fake|Mock|\.blade)\.php$",
            path,
        ):
            continue
        root = parser.parse(raw).root_node
        if root.has_error:
            continue
        # Refuse namespaced shadowing, nested declarations and function imports.
        for n in walk(root, "function_definition", "namespace_use_declaration"):
            if n.type == "namespace_use_declaration":
                if re.search(r"\bfunction\b", src(n)):
                    aliases.update(w.lower() for w in re.findall(_NAME, src(n)))
                continue
            key = src(n.child_by_field_name("name")).lower()
            if n.parent != root or any(
                z.type == "namespace_definition" for z in root.named_children
            ):
                aliases.add(key)
            else:
                found[key].append(Method(path, src(n.child_by_field_name("name")), n))
        for m in methods(path, raw):
            found[m.name.lower()].append(m)
    return (
        [group[0] for k, group in found.items() if len(group) == 1 and k not in aliases],
        {k for k, g in found.items() if len(g) > 1} | aliases,
    )


def _helper(m: Method) -> tuple[int, int, str, list[str]] | None:
    params = m.node.child_by_field_name("parameters")
    if re.search(r"::(?:fake|swap|stubUrl)\s*\(", src(m.node), re.I):
        return None
    if not params or "::" in m.name or _HTTP not in imports(m).values():
        return None
    names = [src(p.child_by_field_name("name")) for p in params.named_children]
    lines = []
    key = None
    for n in walk(m.node, "member_call_expression"):
        verb = src(n.child_by_field_name("name"))
        values = args(n)
        if not inside(n, m) or verb not in names or not values or values[0] not in names:
            continue
        var = src(n.child_by_field_name("object"))
        if not re.fullmatch(r"\$\w+", var):
            return None
        pair = (names.index(verb), names.index(values[0]), var)
        if key and key != pair:
            return None
        key = pair
        lines.append(m.cite(n))
    if not key:
        return None
    vi, pi, obj = key
    assigned = []
    for assign in walk(
        m.node,
        "assignment_expression",
        "augmented_assignment_expression",
        "reference_assignment_expression",
    ):
        left = src(assign.child_by_field_name("left"))
        if left in {names[vi], names[pi]}:
            return None
        if left == obj:
            rhs = assign.child_by_field_name("right")
            if rhs and not src(rhs).startswith(obj + "->retry("):
                assigned.append(rhs)
    if len(assigned) != 1 or not inside(assigned[0], m):
        return None
    clients = [
        node
        for node in walk(assigned[0], "scoped_call_expression")
        if imports(m).get(src(node.child_by_field_name("scope"))) == _HTTP
    ]
    if not clients or any(
        src(n.child_by_field_name("name")) in {"fake", "swap", "stubUrl"} for n in clients
    ):
        return None
    default = literal(src(params.named_children[vi].child_by_field_name("default_value")))
    return vi, pi, default, [m.cite(assigned[0]), *lines]


def _arguments(node: Node, callee: Method) -> dict[int, str]:
    params = callee.node.child_by_field_name("parameters")
    values = node.child_by_field_name("arguments")
    if not params or not values:
        return {}
    keys = [src(p.child_by_field_name("name")).lstrip("$") for p in params.named_children]
    result = {}
    named = False
    for i, a in enumerate(n for n in values.named_children if n.type == "argument"):
        key = src(a.child_by_field_name("name"))
        if key:
            if key not in keys:
                return {}
            named = True
            i = keys.index(key)
        elif named:
            return {}
        if i in result or i >= len(keys) or "..." in src(a):
            return {}
        result[i] = src(a.named_children[-1])
    return result


def _return_path(m: Method, call: Node, all_methods: list[Method]) -> list[str]:
    """Strict adjacent assign -> collection extraction -> return -> caller -> write."""
    stmt = call.parent
    if (
        not stmt
        or stmt.type != "assignment_expression"
        or stmt.child_by_field_name("right") != call
    ):
        return []
    name = src(stmt.child_by_field_name("left"))
    if not re.fullmatch(r"\$\w+", name) or not stmt.parent:
        return []
    following = stmt.parent.next_named_sibling
    if not following or following.type != "return_statement" or not inside(following, m):
        return []
    field = re.fullmatch(
        r"""return\s+\(int\)\s*"""
        + re.escape(name)
        + r"""\[['"]\w+['"]\]->get\(['"](\w+)['"]\);""",
        src(following),
    )
    if not field or not re.search(r"\bprivate\s+function\b", src(m.node)):
        return []
    links = []
    for parent in all_methods:
        if parent.owner != m.owner:
            continue
        for invocation in walk(parent.node, "member_call_expression"):
            if (
                not inside(invocation, parent)
                or src(invocation.child_by_field_name("object")) != "$this"
                or src(invocation.child_by_field_name("name")) != m.name.split("::")[-1]
            ):
                continue
            assign = invocation.parent
            if (
                not assign
                or assign.type != "assignment_expression"
                or assign.child_by_field_name("right") != invocation
                or not assign.parent
            ):
                continue
            result = src(assign.child_by_field_name("left"))
            nxt = assign.parent.next_named_sibling
            if not nxt or not re.fullmatch(r"\$\w+", result) or nxt.type != "expression_statement":
                continue
            write = nxt.named_children[0]
            if (
                write.type != "member_call_expression"
                or src(write.child_by_field_name("name")) != "update"
            ):
                continue
            values = args(write)
            if len(values) != 1:
                continue
            dest = re.fullmatch(
                r"""\[['"](\w+)['"]\s*=>\s*""" + re.escape(result) + r"""\]""", values[0]
            )
            if not dest:
                continue
            links.extend(
                [
                    m.cite(following) + " integer cast of " + field[1],
                    parent.cite(invocation),
                    parent.cite(nxt) + " update field " + dest[1],
                ]
            )
    return links


def trace(
    data: dict[str, bytes], manifest: dict[str, str], operations: list[str]
) -> list[dict[str, Any]]:
    require(
        data.keys() == manifest.keys()
        and all(digest(v) == manifest[k] for k, v in data.items())
        and len(data) <= 6000
        and sum(map(len, data.values())) <= 52428800,
        "Review source mismatch",
    )
    methods_, _ = index(data)
    helpers = {
        m.name.lower(): (m, found) for m in methods_ if "::" not in m.name and (found := _helper(m))
    }
    results = []
    macros: dict[str, list[tuple[str, bool]]] = defaultdict(list)
    for m in methods_:
        if "::macro(" not in src(m.node):
            continue
        for n in walk(m.node, "scoped_call_expression"):
            if (
                src(n.child_by_field_name("name")) != "macro"
                or not inside(n, m)
                or imports(m).get(src(n.child_by_field_name("scope"))) != _HTTP
            ):
                continue
            values = args(n)
            if len(values) == 2 and literal(values[0]):
                macros[literal(values[0])].append(
                    (
                        m.cite(n),
                        bool(
                            re.search(
                                r"""['"]Authorization['"]\s*=>\s*['"]Bearer """, values[1], re.I
                            )
                        ),
                    )
                )
    for m in methods_:
        if "::" not in m.name or re.search(r"::(?:fake|swap|stubUrl)\s*\(", src(m.node)):
            continue
        for n in walk(m.node, "function_call_expression"):
            fn = src(n.child_by_field_name("function")).lower()
            if fn not in helpers or not inside(n, m):
                continue
            target, (vi, pi, default, lines) = helpers[fn]
            vals = _arguments(n, target)
            verb = (literal(vals[vi]) if vi in vals else default).upper()
            matches = [
                op
                for op in operations
                if op.startswith(verb + " ") and route_match(vals.get(pi, ""), op.split(" ", 1)[1])
            ]
            if len(matches) != 1:
                continue
            chain = [m.cite(n), *lines]
            note = (
                "Dynamic dispatch candidate. Verify host, route expansion and effective middleware."
            )
            for label, defs in macros.items():
                if len(defs) != 1 or not defs[0][1]:
                    continue
                if not any(
                    imports(target).get(src(x.child_by_field_name("scope"))) == _HTTP
                    and src(x.child_by_field_name("name")) == label
                    for x in walk(target.node, "scoped_call_expression")
                ):
                    continue
                chain.append(defs[0][0])
                note += (
                    " A related macro contains a Bearer header. Verify both credential branches."
                )
            storage = _return_path(m, n, methods_)
            if storage:
                chain.extend(storage)
                note += (
                    " Test missing, malformed and nonpositive results before the observed "
                    "write. A cast can turn missing data into zero."
                )
            results.append(
                asdict(
                    Observation(
                        matches[0],
                        "return_to_write" if storage else "helper_dispatch",
                        tuple(chain),
                        note,
                    )
                )
            )
    for item in methods_:
        results.extend(asdict(record) for record in _closures(item, operations, methods_))
    return results


def _closures(m: Method, ops: list[str], all_methods: list[Method]) -> list[Observation]:
    if re.search(r"::(?:fake|swap|stubUrl)\s*\(", src(m.node), re.I):
        return []
    if "::" in m.name or _HTTP not in imports(m).values() or "->" not in src(m.node):
        return []
    result = []
    for call in walk(m.node, "member_call_expression"):
        verb = src(call.child_by_field_name("name")).upper()
        if verb not in {"POST", "PUT", "PATCH", "GET", "DELETE"}:
            continue
        values = args(call)
        if not values:
            continue
        matches = [
            op
            for op in ops
            if op.startswith(verb + " ") and route_match(values[0], op.split(" ", 1)[1])
        ]
        if len(matches) != 1:
            continue
        parent = call.parent
        while parent and parent.type != "anonymous_function" and parent != m.node:
            parent = parent.parent
        if not parent or parent == m.node:
            continue
        holder = parent.parent
        if (
            not holder
            or holder.type != "parenthesized_expression"
            or not holder.parent
            or holder.parent.type != "function_call_expression"
            or holder.parent.child_by_field_name("function") != holder
        ):
            continue
        roots = [
            x
            for x in walk(call, "scoped_call_expression")
            if imports(m).get(src(x.child_by_field_name("scope"))) == _HTTP
        ]
        if len(roots) != 1 or src(roots[0].child_by_field_name("name")).lower() in {
            "fake",
            "swap",
            "stuburl",
        }:
            continue
        chain = [m.cite(parent), m.cite(call)]
        for caller in all_methods:
            if "::" not in caller.name or m.name.lower() + "(" not in src(caller.node).lower():
                continue
            for c in walk(caller.node, "function_call_expression"):
                if (
                    inside(c, caller)
                    and src(c.child_by_field_name("function")).lower() == m.name.lower()
                ):
                    chain.append(caller.cite(c))
                    if len(chain) > 14:
                        break
            if len(chain) > 14:
                break
        result.append(
            Observation(
                matches[0],
                "immediate_closure",
                tuple(chain),
                "An immediately invoked closure contains a request candidate. "
                "Verify branch selection, host, response fields and retries separately. "
                "Listed callers may select a different branch.",
            )
        )
    return result


def webhook_sites(data: dict[str, bytes]) -> list[dict[str, str]]:
    """Surface direct payload-to-key use. No assumption that a local key diverges."""
    results = []
    for path, raw in sorted(data.items()):
        if b"->payload(" not in raw:
            continue
        for m in methods(path, raw):
            params = m.node.child_by_field_name("parameters")
            if not params or m.name.rsplit("::", 1)[-1] != "handle":
                continue
            names = imports(m)
            inputs = {
                src(p.child_by_field_name("name"))
                for p in params.named_children
                if "webhook" in names.get(src(p.child_by_field_name("type")), "").lower()
            }
            for n in walk(m.node, "scoped_call_expression"):
                if not inside(n, m):
                    continue
                model = names.get(src(n.child_by_field_name("scope")), "")
                op = src(n.child_by_field_name("name"))
                vals = args(n)
                if not model or not vals or op not in {"find", "findOrFail", "updateOrCreate"}:
                    continue
                source = vals[0]
                if op == "updateOrCreate":
                    match = re.fullmatch(r"""\[\s*['"]id['"]\s*=>\s*(.*?)\s*,?\s*\]""", source)
                    if not match:
                        continue
                    source = match[1]
                payload = re.fullmatch(r"""(\$\w+)->payload\(['"]([a-zA-Z0-9_.]+)['"]\)""", source)
                if not payload or payload[1] not in inputs:
                    continue
                results.append(dict(site=m.cite(n), model=model, access=op, field=payload[2]))
    return results
