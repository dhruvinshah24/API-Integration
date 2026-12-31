"""Bounded outbound observations. These cannot establish execution or authorize edits."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from tree_sitter import Node, Parser

from app.schemas.capability_map import CodeEvidenceRef, RequestObservation
from app.services.analysis.lifecycle import PHP, compact, literal, src, walk
from app.services.analysis.redaction import redact_php_evidence
from app.services.analysis.request_lineage import args, line

_VERBS = {"GET", "POST", "PATCH", "DELETE", "PUT", "HEAD"}
_FACADE = re.compile(r"use\s+Illuminate\\Support\\Facades\\Http\s*;", re.I)
_SKIP = {
    "test",
    "tests",
    "mocks",
    "mock",
    "fixtures",
    "fixture",
    "stubs",
    "stub",
    "vendor",
    "examples",
    "spec",
}
_SIMULATED = re.compile(r"(?:::|->)\s*(?:fake(?:Sequence)?|mock|swap|stub)\s*\(", re.I)


def _name(n: Node) -> str:
    return src(
        n.child_by_field_name("function" if n.type == "function_call_expression" else "name")
    )


def _shape(text: str) -> tuple[str | None, str, list[str]] | None:
    if len(text) > 1500 or "\\" in text or "#" in text:
        return None
    # Variable values are never copied into the map. Preserve segment boundaries.
    text = re.sub(r"\{\$[\w>-]+\}|\$\w+(?:->\w+)*|%[sd]", "{}", text)
    if text.startswith("{}/"):
        text = text[2:]
    try:
        u = urlsplit(text)
        if (
            u.username
            or u.password
            or u.fragment
            or (u.netloc and u.scheme not in ("http", "https"))
        ):
            return None
        if u.netloc and (not u.hostname or not re.fullmatch(r"[\w.-]+", u.hostname) or u.port == 0):
            return None
        if u.scheme and not u.netloc:
            return None
        origin = f"{u.scheme}://{u.netloc.lower()}" if u.netloc else None
    except ValueError:
        return None
    path = u.path.strip("/")
    if redact_php_evidence(path, max_length=512) != path or re.search(
        r"(?:^|/)[A-Za-z0-9_-]{32,}(?:/|$)", path
    ):
        return None
    if (
        not path
        or len(path) > 512
        or not all(
            re.fullmatch(r"[a-zA-Z0-9_.~-]{1,64}|\{\}", part) and part not in (".", "..")
            for part in path.split("/")
        )
    ):
        return None
    keys = [part.partition("=")[0] for part in u.query.split("&")]
    return origin, "/" + path, [k for k in keys if re.fullmatch(r"[\w.-]{1,60}", k)][:40]


def _target(expr: Node, assigns: dict[str, list[Node]], depth: int = 0) -> str:
    if depth > 6:
        return ""
    if expr.type in {"string", "encapsed_string"}:
        return src(expr)[1:-1]
    if expr.type == "variable_name":
        writes = assigns.get(src(expr), [])
        if (
            len(writes) == 1
            and writes[0].end_byte < expr.start_byte
            and writes[0].parent
            and writes[0].parent.type == "assignment_expression"
        ):
            return _target(writes[0], assigns, depth + 1)
    if expr.type == "function_call_expression" and _name(expr) == "sprintf":
        values = args(expr)
        if values and values[0].type in {"string", "encapsed_string"}:
            pat = src(values[0])[1:-1]
            if len(re.findall(r"%[sd]", pat)) == len(values) - 1:
                return pat
    if expr.type == "binary_expression" and src(expr.child_by_field_name("operator")) == ".":
        left = expr.child_by_field_name("left")
        right = expr.child_by_field_name("right")
        if left and right:
            prefix = _target(left, assigns, depth + 1)
            suffix = _target(right, assigns, depth + 1)
            if not suffix and right.type in ("variable_name", "member_access_expression"):
                suffix = "{}"
            return prefix + suffix if prefix and suffix else ""
    return ""


def _fields(expr: Node | None) -> list[str]:
    if expr is None:
        return []
    if _name(expr) == "array_filter" and args(expr):
        expr = args(expr)[0]
    if expr.type != "array_creation_expression":
        return []
    return [
        literal(e.named_children[0])
        for e in expr.named_children
        if e.type == "array_element_initializer"
        and len(e.named_children) == 2
        and literal(e.named_children[0])
    ][:32]


def _owner(fn: Node) -> str:
    node = fn.parent
    while node:
        if node.type == "class_declaration":
            return _name(node) + "::" + _name(fn)
        node = node.parent
    return _name(fn)


def _parameters(fn: Node) -> list[Node]:
    group = fn.child_by_field_name("parameters")
    return [p for p in group.named_children if p.type == "simple_parameter"] if group else []


def _helper(fn: Node) -> tuple[list[str], int, int, int | None, str, Node] | None:
    """Resolve a direct forwarding helper, including its default verb."""
    params = _parameters(fn)
    names = [src(p.child_by_field_name("name")) for p in params]
    for call in walk(fn, "member_call_expression"):
        verb = _name(call)
        av = args(call)
        if verb not in names or not av or src(av[0]) not in names:
            continue
        receiver = call.child_by_field_name("object")
        if not receiver or receiver.type != "variable_name":
            continue
        bindings = [
            x
            for x in walk(fn, "assignment_expression")
            if src(x.child_by_field_name("left")) == src(receiver) and x.end_byte < call.start_byte
        ]
        if not bindings or not any(
            src(n.child_by_field_name("scope")) == "Http"
            for n in walk(bindings[0], "scoped_call_expression")
        ):
            continue
        if any(
            not compact(x).startswith(src(receiver) + "=" + src(receiver) + "->")
            for x in bindings[1:]
        ):
            continue
        mi = names.index(verb)
        if any(
            src(x.child_by_field_name("left")) in {verb, src(av[0])}
            for x in walk(fn, "assignment_expression", "augmented_assignment_expression")
        ):
            continue
        default = params[mi].child_by_field_name("default_value")
        body_index = names.index(src(av[1])) if len(av) > 1 and src(av[1]) in names else None
        return (
            names,
            names.index(src(av[0])),
            mi,
            body_index,
            literal(default).upper() if default else "",
            call,
        )
    return None


def _facade(call: Node) -> bool:
    if call.type == "return_statement" and call.named_children:
        call = call.named_children[0]
    while call.type == "member_call_expression":
        obj = call.child_by_field_name("object")
        if not obj:
            return False
        call = obj
    return (
        call.type == "scoped_call_expression" and src(call.child_by_field_name("scope")) == "Http"
    )


def _wrapped_request(receiver: Node | None) -> bool:
    # A wrapper around a facade builder is a lead only. A random argument
    # mentioning Http elsewhere in the method does not make it a transport.
    while receiver and receiver.type == "member_call_expression":
        receiver = receiver.child_by_field_name("object")
    if not receiver or receiver.type != "function_call_expression":
        return False
    values = args(receiver)
    return bool(values and _facade(values[0]))


def _guard(n: Node, fn: Node) -> Node | None:
    parent = n.parent
    while parent and parent != fn:
        if parent.type in {
            "anonymous_function",
            "arrow_function",
            "function_definition",
            "method_declaration",
        }:
            return None
        if parent.type in {"if_statement", "else_if_clause", "conditional_expression"}:
            return parent.child_by_field_name("condition")
        parent = parent.parent
    return None


def _conditional_header(factory: Node, ret: Node) -> Node | None:
    # Link the conditional write to the headers variable used by this factory.
    for part in walk(ret, "member_call_expression", "scoped_call_expression"):
        values = args(part)
        if _name(part) != "withHeaders" or not values or values[0].type != "variable_name":
            continue
        name = src(values[0])
        writes = [
            x
            for x in walk(factory, "assignment_expression")
            if x.end_byte < ret.start_byte and src(x.child_by_field_name("left")).startswith(name)
        ]
        for write in reversed(writes):
            lhs = write.child_by_field_name("left")
            if not lhs or src(lhs) == name:
                break
            if compact(lhs).lower() in {
                name + "['authorization']",
                name + '["authorization"]',
            } and _guard(write, factory):
                return write
    return None


def _adjacent_update(call: Node) -> Node | None:
    stmt = call.parent
    if not stmt or stmt.type != "expression_statement":
        return None
    after = stmt.next_named_sibling
    if not after or after.type != "expression_statement" or not after.named_children:
        return None
    write = after.named_children[0]
    if write.type == "member_call_expression" and _name(write) in {
        "save",
        "update",
        "updateOrCreate",
    }:
        return write
    return None


def collect_sites(
    snapshot: dict[str, bytes], hashes: dict[str, str], repo: str
) -> list[RequestObservation]:
    """Bound memory by parsing one file at a time in each pass."""
    parser = Parser(PHP)
    helpers: dict[str, tuple[list[str], int, int, int | None, str, CodeEvidenceRef]] = {}
    seen: Counter[str] = Counter()
    result: list[RequestObservation] = []

    def ref(path: str, fn: Node, n: Node) -> CodeEvidenceRef:
        return CodeEvidenceRef(
            repo_source_id=repo,
            file_path=path,
            line_start=line(n),
            line_end=n.end_point.row + 1,
            symbol_name=_owner(fn),
            extraction_method="php_ast",
            confidence="inferred",
        )

    for pass_number in range(2):
        for path, data in snapshot.items():
            if len(result) >= 512:
                return result
            if (
                set(PurePosixPath(path.lower()).parts) & _SKIP
                or path.lower().endswith("test.php")
                or hashlib.sha256(data).hexdigest() != hashes.get(path)
            ):
                continue
            if pass_number == 0 and b"function" not in data:
                continue
            if (
                pass_number
                and b"->" not in data
                and b"curl_exec" not in data
                and b"Http::" not in data
                and not helpers
            ):
                continue
            tree = parser.parse(data)
            root = tree.root_node
            if root.has_error or _SIMULATED.search(src(root)):
                continue
            facade = any(_FACADE.fullmatch(src(n)) for n in walk(root, "namespace_use_declaration"))
            if not pass_number:
                for fn in walk(root, "function_definition"):
                    key = _name(fn).lower()
                    seen[key] += 1
                    if (
                        facade
                        and fn.end_byte - fn.start_byte <= 65536
                        and not _SIMULATED.search(src(fn))
                    ):
                        match = _helper(fn)
                        if match:
                            names, i, m, body_index, default, call = match
                            helpers[key] = (names, i, m, body_index, default, ref(path, fn, call))
                continue
            methods = list(walk(root, "method_declaration", "function_definition"))
            factories: dict[str, list[tuple[Node, Node]]] = {}
            if facade:
                for fn in methods:
                    if fn.type != "method_declaration" or _SIMULATED.search(src(fn)):
                        continue
                    returns = list(walk(fn, "return_statement"))
                    if len(returns) == 1 and _facade(returns[0]):
                        factories.setdefault(_owner(fn), []).append((fn, returns[0]))
            for fn in methods:
                if fn.end_byte - fn.start_byte > 65536 or _SIMULATED.search(src(fn)):
                    continue
                assigns: dict[str, list[Node]] = {}
                for x in walk(fn, "assignment_expression", "augmented_assignment_expression"):
                    right = x.child_by_field_name("right")
                    if right:
                        assigns.setdefault(src(x.child_by_field_name("left")), []).append(right)
                for call in walk(
                    fn,
                    "member_call_expression",
                    "scoped_call_expression",
                    "function_call_expression",
                ):
                    if len(result) >= 512:
                        return result
                    name = _name(call)
                    verb = name.upper()
                    if verb not in _VERBS and name != "curl_exec" and name.lower() not in helpers:
                        continue
                    evidence = [ref(path, fn, call)]
                    context: list[str] = []
                    payload = None
                    if call.type == "function_call_expression" and name == "curl_exec":
                        av = args(call)
                        if len(av) != 1 or av[0].type != "variable_name":
                            continue
                        handle = src(av[0])
                        init = assigns.get(handle, [])
                        if (
                            len(init) != 1
                            or _name(init[0]) != "curl_init"
                            or init[0].end_byte >= call.start_byte
                            or not args(init[0])
                        ):
                            continue
                        # Restrict default GET inference to a linear handle lifetime.
                        if (
                            not call.parent
                            or not init[0].parent
                            or call.parent.parent is None
                            or init[0].parent.parent is None
                            or call.parent.parent.parent != init[0].parent.parent.parent
                        ):
                            continue
                        between = (fn.text or b"")[
                            init[0].end_byte - fn.start_byte : call.start_byte - fn.start_byte
                        ].decode("utf8", "replace")
                        if handle in between and not re.fullmatch(
                            r";\s*curl_setopt_array\(\s*"
                            + re.escape(handle)
                            + r"\s*,\s*(?:array\(|\[)\s*"
                            r"(?:CURLOPT_(?:RETURNTRANSFER|USERAGENT)\s*=>\s*"
                            r"(?:1|true|'[^']*'|\"[^\"]*\")\s*,?\s*){1,2}"
                            r"[\]\)]\s*\);\s*(?:\$\w+\s*=\s*)?",
                            between,
                        ):
                            continue
                        verb = "GET"
                        target = args(init[0])[0]
                        evidence.append(ref(path, fn, init[0]))
                        kind = "cURL handle"
                    elif (
                        call.type == "function_call_expression"
                        and name.lower() in helpers
                        and seen[name.lower()] == 1
                    ):
                        names, i, m, body_index, default, forward = helpers[name.lower()]
                        group = call.child_by_field_name("arguments")
                        if not group:
                            continue
                        passed: dict[int, Node] = {}
                        valid = True
                        for argument in group.named_children:
                            if argument.type == "comment":
                                continue
                            label = argument.child_by_field_name("name")
                            if (
                                argument.type != "argument"
                                or not argument.named_children
                                or (label and "$" + src(label) not in names)
                                or argument.named_children[-1].type == "variadic_unpacking"
                            ):
                                valid = False
                                break
                            pos = names.index("$" + src(label)) if label else len(passed)
                            if pos in passed or pos >= len(names):
                                valid = False
                                break
                            passed[pos] = argument.named_children[-1]
                        if not valid or i not in passed:
                            continue
                        target = passed[i]
                        verb = literal(passed[m]).upper() if m in passed else default
                        payload = passed.get(body_index) if body_index is not None else None
                        evidence.append(forward)
                        kind = "forwarding helper"
                    elif verb in _VERBS and facade and call.type != "function_call_expression":
                        av = args(call)
                        if not av:
                            continue
                        target = av[0]
                        payload = av[1] if len(av) > 1 else None
                        receiver = call.child_by_field_name("object")
                        if (
                            receiver
                            and receiver.type == "member_call_expression"
                            and src(receiver.child_by_field_name("object")) == "$this"
                        ):
                            found = factories.get(
                                _owner(fn).partition("::")[0] + "::" + _name(receiver), []
                            )
                            if len(found) != 1:
                                continue
                            factory, ret = found[0]
                            evidence.append(ref(path, factory, ret))
                            header = _conditional_header(factory, ret)
                            if header:
                                evidence.append(ref(path, factory, header))
                                context.append(
                                    f"Factory line {line(header)} "
                                    "conditionally sets Authorization. "
                                    "Verify credential availability."
                                )
                            kind = "Laravel HTTP client factory"
                        elif _facade(call) or _wrapped_request(receiver):
                            kind = "Laravel HTTP chain"
                        else:
                            continue
                    else:
                        continue
                    if verb not in _VERBS:
                        continue
                    shape = _shape(_target(target, assigns))
                    if not shape:
                        continue
                    origin, route, keys = shape
                    guard = _guard(call, fn)
                    if guard:
                        evidence.append(ref(path, fn, guard))
                        context.append(
                            f"Check the enclosing condition at line {line(guard)} "
                            "before assuming dispatch."
                        )
                    after = _adjacent_update(call)
                    if after:
                        evidence.append(ref(path, fn, after))
                        context.append(
                            f"A following {_name(after)} call at line {line(after)} "
                            "needs review for local state changes "
                            "after an uncertain remote outcome."
                        )
                    source = target
                    if target.type == "variable_name" and len(assigns.get(src(target), [])) == 1:
                        source = assigns[src(target)][0]
                    if source.type == "function_call_expression" and _name(source) == "sprintf":
                        evidence.append(ref(path, fn, source))
                        resolvers = [
                            n
                            for n in walk(source, "member_call_expression")
                            if src(n.child_by_field_name("object")) == "$this"
                            and re.fullmatch(r"[a-zA-Z_]\w{0,49}", _name(n))
                        ]
                        if len(resolvers) == 1:
                            context.append(
                                f"Check the URL argument returned by {_name(resolvers[0])}() "
                                f"at line {line(resolvers[0])}, including fallback values."
                            )
                    fields = _fields(payload)
                    if verb == "GET":
                        keys = list(dict.fromkeys(keys + fields))
                        fields = []
                    result.append(
                        RequestObservation(
                            method=verb,
                            origin=origin,
                            path_shape=route,
                            transport=kind,
                            query_keys=keys,
                            body_keys=fields,
                            evidence=evidence,
                            review_context=context,
                        )
                    )
    return result
