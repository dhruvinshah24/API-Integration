"""Resolve a bounded Laravel PendingRequest builder and direct JSON returns."""

import re
from collections import defaultdict

from tree_sitter import Node

from app.schemas.capability_map import (
    CapabilityMap,
    CodeEvidenceRef,
    ExternalHttpCallCapability,
    IndexedSymbol,
    RequestFactoryEvidence,
)
from app.services.analysis.adapters.generic_php import _call_site_id
from app.services.analysis.lifecycle import body, ev, src, walk


def arguments(node: Node) -> list[str]:
    args = node.child_by_field_name("arguments")
    return [src(a) for a in args.named_children if a.type == "argument"] if args else []


def receiver(node: Node, method: str) -> Node | None:
    if node.type != "member_call_expression" or src(node.child_by_field_name("name")) != method:
        return None
    return node.child_by_field_name("object")


def direct_call(method: Node, line: int, name: str) -> Node | None:
    calls = [
        n
        for n in walk(method, "member_call_expression")
        if n.start_point.row + 1 == line and receiver(n, name)
    ]
    return calls[0] if len(calls) == 1 else None


def factory(node: Node) -> tuple[str, bool, list[str]] | None:
    statements = body(node)
    if len(statements) != 1 or statements[0].type != "return_statement":
        return None
    if (
        not any(src(n) == "private" for n in node.named_children)
        or not statements[0].named_children
    ):
        return None
    root = node
    while root.parent:
        root = root.parent
    imports = [src(i) for i in root.named_children if i.type == "namespace_use_declaration"]
    if (
        len(list(walk(root, "namespace_definition"))) > 1
        or r"use Illuminate\Support\Facades\Http;" not in imports
    ):
        return None
    cur = statements[0].named_children[0]
    bearer = False
    headers: list[str] = []
    for _ in range(10):
        if cur.type == "scoped_call_expression":
            if (
                src(cur.child_by_field_name("scope")) != "Http"
                or src(cur.child_by_field_name("name")) != "baseUrl"
                or len(arguments(cur)) != 1
            ):
                return None
            base = arguments(cur)[0]
            if re.fullmatch(r"self::\w+", base):
                if not node.parent:
                    return None
                values = [
                    src(c.named_children[-1])
                    for c in walk(node.parent, "const_element")
                    if "self::" + src(c.named_children[0]) == base
                ]
                if len(values) != 1:
                    return None
                base = values[0]
            if not re.fullmatch(r"""(['"])https://[a-zA-Z0-9.-]+(?::\d{1,5})?/?\1""", base):
                return None
            return base[1:-1].rstrip("/"), bearer, headers
        args = arguments(cur)
        name = src(cur.child_by_field_name("name"))
        if len(args) != 1 or cur.type != "member_call_expression":
            return None
        if name == "withToken" and re.fullmatch(r"\$this->\w+", args[0]):
            bearer = True
        elif name == "withHeaders":
            args_node = cur.child_by_field_name("arguments")
            if not args_node:
                return None
            arrays = list(walk(args_node, "array_creation_expression"))
            if len(arrays) != 1 or src(arrays[0]) != args[0]:
                return None
            for field in arrays[0].named_children:
                if field.named_child_count != 2:
                    return None
                key = src(field.named_children[0])
                if (
                    not re.fullmatch(r"""['"][\w-]+['"]""", key)
                    or key[1:-1].lower() == "authorization"
                ):
                    return None
                headers.append(key[1:-1])
        elif name not in {"timeout", "connectTimeout"} or not args[0].isdigit():
            return None
        parent = cur.child_by_field_name("object")
        if not parent:
            return None
        cur = parent
    return None


def fields(payload: str, method: Node) -> dict[str, str]:
    if payload.startswith("$"):
        matches = [src(s) for s in body(method) if src(s).startswith(payload + " = ")]
        if len(matches) != 1 or any(
            src(n.child_by_field_name("left")) == payload and src(n) + ";" != matches[0]
            for n in walk(method, "assignment_expression")
        ):
            return {}
        payload = matches[0].split(" = ", 1)[1].rstrip(";")
    if not re.fullmatch(r"\[(?:\s*'\w+'\s*=>\s*\$\w+(?:->\w+)?\s*,?)*\s*\]", payload):
        return {}
    return dict(re.findall(r"'(\w+)'\s*=>\s*\$(\w+)", payload))


def filtered_input(method: Node, value: str, site: Node) -> Node | None:
    """Recognize only an explicit collect(...)->filter()->implode(...) data path."""
    if not re.fullmatch(r"\$\w+", value):
        return None
    writes = [
        n
        for n in walk(method, "assignment_expression", "augmented_assignment_expression")
        if src(n.child_by_field_name("left")) == value and n.end_byte < site.start_byte
    ]
    if not writes:
        return None
    expr = writes[-1].child_by_field_name("right")
    filtered = receiver(expr, "implode") if expr else None
    if not filtered or arguments(filtered):
        return None
    collection = receiver(filtered, "filter")
    if (
        not collection
        or collection.type != "function_call_expression"
        or src(collection.child_by_field_name("function")) != "collect"
    ):
        return None
    return filtered


def resolve_factories(
    cap: CapabilityMap, methods: dict[str, Node], symbols: dict[str, IndexedSymbol]
) -> None:
    index = cap.repository_index
    if not index:
        return
    incoming = defaultdict(list)
    for edge in index.edges:
        if edge.kind == "typed_call" and edge.source in methods and edge.target in methods:
            incoming[edge.target].append(edge)

    def cite(symbol: str, n: Node) -> CodeEvidenceRef:
        return ev(cap, symbols[symbol].path, symbol, n)

    # Corroborate composite model paths using a typed caller passing the same
    # field into an explicit two-part split. Never expand an arbitrary string.
    splits: dict[tuple[str, str], list[CodeEvidenceRef]] = {}
    for callee, edges in incoming.items():
        m = methods[callee]
        if not body(m):
            continue
        first = body(m)[0]
        split = re.fullmatch(r"\[\$\w+, \$\w+\] = explode\('/', \$(\w+), 2\);", src(first))
        if not split or split[1] not in symbols[callee].parameters:
            continue
        pos = symbols[callee].parameters.index(split[1])
        for edge in edges[:32]:
            caller = edge.source
            call = direct_call(methods[caller], edge.line, callee.split("::")[-1])
            if not call or len(arguments(call)) <= pos:
                continue
            origin = field_origin(methods[caller], symbols[caller], arguments(call)[pos], call)
            if origin:
                splits[origin] = [cite(caller, call), cite(callee, first)]

    builders = {}
    for name, node in methods.items():
        if (symbols[name].returns or "").split("\\")[-1] == "PendingRequest" and not symbols[
            name
        ].parameters:
            builders[name] = factory(node)
    if not any(builders.values()):
        return
    for name, method in methods.items():
        if (
            not incoming.get(name)
            or len(incoming[name]) > 24
            or len(cap.external_http_clients) >= 256
        ):
            continue
        statements = body(method)
        if sum(1 for _ in walk(method, "return_statement")) != 1:
            continue
        if any(
            n.type in {"goto_statement", "yield_expression"}
            for n in walk(method, "goto_statement", "yield_expression")
        ):
            continue
        if not statements or statements[-1].type != "return_statement":
            continue
        ret = statements[-1]
        if ret.named_child_count != 1:
            continue
        decode = ret.named_children[0]
        throwing = receiver(decode, "json")
        if not throwing or arguments(decode) or arguments(throwing):
            continue
        send = receiver(throwing, "throw")
        if any(n.type == "variadic_placeholder" for n in walk(ret, "variadic_placeholder")):
            continue
        if not send or send.type != "member_call_expression":
            continue
        verb = src(send.child_by_field_name("name"))
        builder = send.child_by_field_name("object")
        if verb not in {"post", "put", "patch", "delete", "get"} or not builder:
            continue
        factory_name = name.split("::")[0] + "::" + src(builder.child_by_field_name("name"))
        resolved = builders.get(factory_name)
        if (
            not resolved
            or src(receiver(builder, factory_name.split("::")[-1])) != "$this"
            or arguments(builder)
        ):
            continue
        args = arguments(send)
        if len(args) not in (1, 2) or not re.fullmatch(
            r"""(['"])(?:/(?:[\w.-]+|\{\$\w+\}))+\1""", args[0]
        ):
            continue
        if args[0].startswith("'") and "$" in args[0]:
            continue
        base, bearer, headers = resolved
        route = args[0][1:-1]
        params = symbols[name].parameters
        variables = re.findall(r"\{\$(\w+)\}", route)
        if any(
            src(a.child_by_field_name("left")) in {"$" + v for v in variables}
            for a in walk(method, "assignment_expression", "augmented_assignment_expression")
        ):
            continue
        if any(v not in params for v in variables) or len(set(variables)) != len(variables):
            continue
        sources = []
        support = []
        callers = []
        for edge in incoming[name]:
            caller = edge.source
            site = direct_call(methods[caller], edge.line, name.split("::")[-1])
            if not site:
                break
            values = arguments(site)
            sources.append(cite(caller, site))
            callers.append((caller, site, values))
        if any(re.match(r"\w+\s*:", v) or v.startswith("...") for _, _, vs in callers for v in vs):
            continue
        if not sources or len(sources) != len(incoming[name]):
            continue
        segments = []
        for var in variables:
            pos = params.index(var)
            if any(pos >= len(values) for _, _, values in callers):
                break
            origins = {
                field_origin(methods[c], symbols[c], values[pos], site)
                for c, site, values in callers
            }
            # Resolve a single explicit same-namespace Eloquent relation.
            for source in list(origins):
                if source is None or source in splits:
                    continue
                typ, path = source
                relation, _, tail = path[2:].partition("->")
                relation_id = typ + "::" + relation
                rel = methods.get(relation_id)
                if not rel or not tail or len(body(rel)) != 1:
                    continue
                belongs = re.fullmatch(
                    r"return \$this->belongsTo\((\w+)::class\);", src(body(rel)[0])
                )
                if not belongs or not typ.count("\\"):
                    continue
                target_class = typ.rsplit("\\", 1)[0] + "\\" + belongs[1]
                if (target_class, "->" + tail) in splits:
                    origins.remove(source)
                    origins.add((target_class, "->" + tail))
                    support.append(cite(relation_id, rel))
            copies = 1
            if any(origin in splits for origin in origins) and len(origins) > 1:
                break
            if len(origins) == 1 and (origin := next(iter(origins))) and origin in splits:
                support.extend(splits[origin])
                copies = 2
            segments.extend([var] * copies)
            route = route.replace("{$" + var + "}", "/".join(["{dyn}"] * copies), 1)
        if "{" in route.replace("{dyn}", "") or len(route) + len(base) > 300:
            continue
        keys = fields(args[1], method) if len(args) == 2 else {}
        if any(src(n).startswith("unset(") for n in walk(method, "unset_statement")):
            keys = {}
        filtered_fields: set[str] = set()
        if len(args) == 2 and re.fullmatch(r"\$\w+", args[1]):
            for assignment in walk(method, "assignment_expression"):
                left = src(assignment.child_by_field_name("left"))
                right = src(assignment.child_by_field_name("right"))
                match = re.fullmatch(re.escape(args[1]) + r"\['(\w+)'\]", left)
                if not match or not right.startswith("$") or right[1:] not in params:
                    continue
                pos = params.index(right[1:])
                for caller, site, values in callers:
                    if pos < len(values) and (
                        filtered := filtered_input(methods[caller], values[pos], site)
                    ):
                        filtered_fields.add(match[1])
                        support.extend([cite(caller, filtered), cite(name, assignment)])
        validated = set()
        for caller, site, values in callers:
            for rule in cap.validation_origins:
                if rule.source.symbol_name != caller or not rule.enforced or not rule.result:
                    continue
                if rule.source.line_end >= site.start_point.row + 1 or rule.unresolved:
                    continue
                for key, v in keys.items():
                    if (
                        v in params
                        and params.index(v) < len(values)
                        and values[params.index(v)] == f"{rule.result}['{rule.field}']"
                    ):
                        validated.add(key)
                        support.append(rule.source)
        errors = []
        paths = [(c, site, c) for c, site, _ in callers]
        handled: set[str] = set()
        for c, _, _ in callers:
            for edge in incoming[c][:16]:
                outer = direct_call(methods[edge.source], edge.line, c.split("::")[-1])
                if outer:
                    paths.append((edge.source, outer, c))
        for caller, site, direct in paths:
            for clause in walk(methods[caller], "try_statement"):
                protected = clause.child_by_field_name("body")
                if not protected or not (
                    protected.start_byte < site.start_byte < protected.end_byte
                ):
                    continue
                for catch in clause.named_children:
                    if (
                        catch.type != "catch_clause"
                        or "RequestException" not in src(catch).split("{", 1)[0]
                    ):
                        continue
                    caught = src(catch.child_by_field_name("name"))
                    if not caught:
                        continue
                    for e in index.edges:
                        if (
                            e.source != caller
                            or e.target not in methods
                            or not (catch.start_point.row + 1 <= e.line <= catch.end_point.row + 1)
                        ):
                            continue
                        handler = methods[e.target]
                        linked = [
                            n
                            for n in walk(catch, "scoped_call_expression", "member_call_expression")
                            if src(n.child_by_field_name("name")) == e.target.split("::")[-1]
                            and arguments(n) == [caught]
                            and n.start_point.row + 1 == e.line
                        ]
                        if len(linked) != 1 or not symbols[e.target].parameters:
                            continue
                        exception = "$" + symbols[e.target].parameters[0]
                        accesses = {
                            src(n.child_by_field_name("name"))
                            for n in walk(handler, "member_call_expression")
                            if src(n.child_by_field_name("object")) == exception + "->response"
                        }
                        diagnostic = any(
                            src(n.child_by_field_name("name")) == "json"
                            and src(n.child_by_field_name("object")) == exception + "->response"
                            and arguments(n)[:1] in (["'message'"], ['"message"'])
                            for n in walk(handler, "member_call_expression")
                        )
                        if diagnostic and {"json", "status"} <= accesses:
                            handled.add(direct)
                            errors.extend([cite(caller, catch), cite(e.target, handler)])
        cap.external_http_clients.append(
            ExternalHttpCallCapability(
                client_library="laravel_http",
                http_method=verb.upper(),
                php_method=verb,
                target_url_or_expr=base + route,
                is_dynamic_target=bool(segments),
                auth_header_hints=headers,
                bearer_token=bearer,
                caller_symbol=name,
                receiver_identity=r"Illuminate\Http\Client\PendingRequest",
                call_site_id=_call_site_id(cap.snapshot_hash, symbols[name].path, send.start_byte),
                evidence=[cite(name, send)],
                invocation_evidence=sources,
                implementation_status="explicitly_implemented",
                confidence="documented",
                json_response_evidence=[cite(name, decode)],
                payload_fields=sorted(keys),
                factory_flow=RequestFactoryEvidence(
                    factory=cite(factory_name, methods[factory_name]),
                    segments=segments,
                    supporting=support,
                    error_sources=errors if all(c in handled for c, _, _ in callers) else [],
                    validated_fields=sorted(validated),
                    filtered_fields=sorted(filtered_fields),
                ),
            )
        )


def field_origin(
    method: Node, symbol: IndexedSymbol, expr: str, site: Node
) -> tuple[str, str] | None:
    for _ in range(3):
        match = re.fullmatch(r"\$(\w+)((?:->\w+)*)", expr)
        if not match:
            return None
        var = match[1]
        if var in symbol.parameters:
            if any(
                src(n.child_by_field_name("left")) == "$" + var
                for n in walk(method, "assignment_expression", "augmented_assignment_expression")
            ):
                return None
            if symbol.parameters.index(var) >= len(symbol.types):
                return None
            typ = symbol.types[symbol.parameters.index(var)]
            return (typ, match[2]) if typ and match[2] else None
        assignments = [
            a
            for a in walk(method, "assignment_expression")
            if src(a.child_by_field_name("left")) == "$" + var
        ]
        if len(assignments) != 1 or assignments[0].end_byte > site.start_byte:
            return None
        expr = src(assignments[0].child_by_field_name("right")) + match[2]
    return None
