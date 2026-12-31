"""Bind review evidence to the exact request expression and its lexical consumers.

A caller and an independently checked transport are both required for static binding.
Response and write observations never certify a successful provider interaction.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterator
from functools import lru_cache

from tree_sitter import Node, Parser

from app.schemas.capability_map import (
    CodeEvidenceRef,
    DispatchFact,
    RepositoryIndex,
    RequestObservation,
)
from app.services.analysis.lifecycle import PHP, compact, literal, src, walk
from app.services.analysis.request_lineage import args, line
from app.services.analysis.site_evidence import (
    _FACADE,
    _SIMULATED,
    _SKIP,
    _name,
    _owner,
    _shape,
    _target,
)

_CALLS = ("member_call_expression", "scoped_call_expression", "function_call_expression")
_BOUNDARIES = {"anonymous_function", "arrow_function", "method_declaration", "function_definition"}
_BUILDERS = {
    "withHeaders",
    "withToken",
    "acceptJson",
    "asJson",
    "timeout",
    "connectTimeout",
    "retry",
    "withUserAgent",
}
_WRITES = {"update", "save", "updateOrCreate", "create", "insert", "upsert"}


def _owner_node(n: Node) -> Node | None:
    parent = n.parent
    while parent and parent.type not in _BOUNDARIES:
        parent = parent.parent
    return parent


def _scope(n: Node) -> Iterator[Node]:
    todo = list(reversed(n.named_children))
    while todo:
        x = todo.pop()
        if x.type not in _BOUNDARIES:
            yield x
            todo.extend(reversed(x.named_children))


def _dead(n: Node) -> bool:
    while n.parent:
        parent = n.parent
        if parent.type in {"if_statement", "while_statement", "conditional_expression"}:
            cond = parent.child_by_field_name("condition")
            if cond and compact(cond).strip("()").lower() in {"false", "0", "null", "true", "1"}:
                return True
        if parent.type == "compound_statement":
            for prior in parent.named_children:
                if prior.start_byte >= n.start_byte:
                    break
                if (
                    prior.type == "return_statement"
                    or prior.type == "expression_statement"
                    and prior.named_children
                    and prior.named_children[0].type in {"throw_expression", "exit_statement"}
                ):
                    return True
        n = parent
    return False


def _ref(repo: str, path: str, node: Node, symbol: str) -> CodeEvidenceRef:
    return CodeEvidenceRef(
        repo_source_id=repo,
        file_path=path,
        line_start=line(node),
        line_end=node.end_point.row + 1,
        symbol_name=symbol,
        extraction_method="php_ast",
        confidence="inferred",
    )


def _record(site: RequestObservation, kind: str, text: str, ref: CodeEvidenceRef) -> None:
    if len(site.flow) >= 24 or any(
        x.summary == text
        and x.ref.file_path == ref.file_path
        and x.ref.line_start == ref.line_start
        for x in site.flow
    ):
        return
    site.flow.append(DispatchFact(kind=kind, summary=text, ref=ref))


def _plain_receiver(node: Node) -> bool:
    while node.type == "member_call_expression":
        if _name(node) not in _BUILDERS:
            return False
        parent = node.child_by_field_name("object")
        if not parent:
            return False
        node = parent
    return (
        node.type == "scoped_call_expression"
        and src(node.child_by_field_name("scope")) == "Http"
        and _name(node) in _BUILDERS
    )


def _linear_value(expr: Node, call: Node, scope: Node) -> Node | None:
    if expr.type != "variable_name":
        return expr
    writes = [
        v
        for v in _scope(scope)
        if v.type
        in {
            "assignment_expression",
            "augmented_assignment_expression",
            "reference_assignment_expression",
        }
        and src(v.child_by_field_name("left")) == src(expr)
    ]
    if len(writes) != 1 or writes[0].type != "assignment_expression":
        return None
    var = writes[0]
    if not var.parent or not var.parent.parent or var.end_byte >= call.start_byte:
        return None
    block = var.parent.parent
    if block.type != "compound_statement" or call.end_byte > block.end_byte:
        return None
    between = (scope.text or b"")[
        var.end_byte - scope.start_byte : call.start_byte - scope.start_byte
    ]
    if src(expr).encode() in between:
        return None
    return var.child_by_field_name("right")


def _literal_route(expr: Node) -> bool:
    # Only literal URL templates. Dynamic values are never treated as confirmed mappings.
    if expr.type == "function_call_expression" and _name(expr) == "sprintf" and args(expr):
        fmt = args(expr)[0]
        return (
            fmt.type in {"string", "encapsed_string"}
            and "$" not in src(fmt)
            and len(args(expr)) == len(re.findall(r"%[sd]", src(fmt))) + 1
        )
    if expr.type == "binary_expression":
        first = expr
        while first.type == "binary_expression":
            left = first.child_by_field_name("left")
            if not left:
                return False
            first = left
        return (
            first.type in {"string", "encapsed_string"}
            and "?" in src(first)
            and "$" not in src(first).split("?")[0]
        )
    return expr.type in {"string", "encapsed_string"} and not (
        src(expr).startswith("'") and "$" in src(expr)
    )


def _url_inputs(site: RequestObservation, target: Node, fn: Node, call: Node) -> None:
    """Capture URL structure only. Never store literal query values or credential material."""
    from app.schemas.capability_map import UrlInputs

    template = _target(target, {})
    template = re.sub(r"\{\$[\w>-]+\}|\$\w+(?:->\w+)*|%[sd]", "{}", template)
    if not template or len(template) > 1500 or "\\" in template or "#" in template:
        return
    if site.transport != "cURL handle" and (len(args(call)) != 1 or site.method != "GET"):
        return
    if target.type == "function_call_expression" and (
        not args(target) or "%" in re.sub(r"%[sd]", "", template)
    ):
        return
    # Never mistake single-quoted PHP variables or literal printf placeholders for input.
    if target.type != "function_call_expression" and re.search(r"%[sd]", src(target)):
        return
    if target.type == "binary_expression" and any(
        "$" in src(x) for x in walk(target, "string", "encapsed_string")
    ):
        return
    path, _, query = template.partition("?")
    if path.count("{}") != site.path_shape.count("{}"):
        return
    fixed: list[str] = []
    dynamic: list[str] = []
    escaped: list[str] = []
    for part in query.split("&") if query else ():
        key, sep, value = part.partition("=")
        if not sep or key in fixed + dynamic or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", key):
            return
        if value == "{}":
            dynamic.append(key)
        elif re.fullmatch(r"[A-Za-z0-9._~-]{1,64}", value):
            fixed.append(key)
        else:
            return
    if len(fixed + dynamic) > 40 or sorted(fixed + dynamic) != sorted(site.query_keys):
        return
    anchor = site.evidence[0]
    refs = [_ref(anchor.repo_source_id, anchor.file_path, target, _owner(fn))]
    # Prove direct output-context confusion rather than inferring it from a nearby call.
    if target.type == "binary_expression":
        for expr in walk(target, "binary_expression"):
            left = expr.child_by_field_name("left")
            right = expr.child_by_field_name("right")
            if not left or not right or right.type != "variable_name":
                continue
            name = re.search(r"[?&]([A-Za-z0-9_-]+)=$", _target(left, {}))
            if not name or name[1] not in dynamic:
                continue
            writes = [
                v
                for v in _scope(fn)
                if v.type
                in {
                    "assignment_expression",
                    "augmented_assignment_expression",
                    "reference_assignment_expression",
                }
                and src(v.child_by_field_name("left")) == src(right)
                and v.end_byte < expr.start_byte
            ]
            if not writes or writes[-1].type != "assignment_expression":
                continue
            last = writes[-1]
            rhs = last.child_by_field_name("right")
            if (
                not rhs
                or rhs.type != "function_call_expression"
                or _name(rhs) not in {"htmlentities", "htmlspecialchars"}
                or not args(rhs)
                or src(args(rhs)[0]) != src(right)
                or not last.parent
                or not last.parent.parent
                or last.parent.parent.type != "compound_statement"
                or last.parent.parent.end_byte < target.end_byte
                or last.parent.type != "expression_statement"
                or any(
                    v.start_byte > last.end_byte
                    and v.start_byte < target.start_byte
                    and v.type in {"goto_statement", "named_label_statement"}
                    for v in _scope(fn)
                )
                or _dead(last)
                or src(right).encode()
                in (fn.text or b"")[
                    last.end_byte - fn.start_byte : right.start_byte - fn.start_byte
                ]
            ):
                continue
            escaped.append(name[1])
            refs.append(_ref(anchor.repo_source_id, anchor.file_path, rhs, _owner(fn)))
    site.url_inputs = UrlInputs(
        literal_keys=fixed, dynamic_keys=dynamic, html_escaped=escaped, evidence=refs
    )


def _transport(site: RequestObservation, call: Node, fn: Node, root: Node) -> bool:
    scope = _owner_node(call)
    if not site.origin or scope != fn or not args(call) or _dead(call):
        return False
    if len(list(walk(root, "namespace_definition"))) > 1 or re.search(
        r"\b(?:Fake|Mock|Stub)\w*(?:Client|Service)\b", _owner(fn), re.I
    ):
        return False
    if site.transport == "cURL handle":
        if _name(call) != "curl_exec" or site.method != "GET":
            return False
        handle = args(call)[0]
        init = next(
            (
                n
                for n in _scope(fn)
                if n.type == "function_call_expression"
                and _name(n) == "curl_init"
                and line(n) == site.evidence[1].line_start
            ),
            None,
        )
        if (
            not init
            or not init.parent
            or not args(init)
            or src(init.parent.child_by_field_name("left")) != src(handle)
        ):
            return False
        # collect_sites already excludes handle escapes, overrides and resets.
        if re.search(r"function\s+(?:[\w\\]+\s+as\s+)?curl_(?:exec|init)\b", src(root), re.I):
            return False
        target = _linear_value(args(init)[0], init, fn)
    else:
        if _name(call).upper() != site.method or not any(
            _FACADE.fullmatch(src(n)) for n in walk(root, "namespace_use_declaration")
        ):
            return False
        receiver = call.child_by_field_name("object")
        if site.transport == "Laravel HTTP client factory":
            if not receiver or not fn.parent:
                return False
            methods = [
                n
                for n in fn.parent.named_children
                if n.type == "method_declaration" and _name(n) == _name(receiver)
            ]
            if len(methods) != 1:
                return False
            factory = methods[0]
            returns = [n for n in _scope(factory) if n.type == "return_statement"]
            if (
                len(returns) != 1
                or _dead(returns[0])
                or not returns[0].named_children
                or not _plain_receiver(returns[0].named_children[0])
            ):
                return False
        elif site.transport != "Laravel HTTP chain" or not (
            (receiver and _plain_receiver(receiver))
            or call.type == "scoped_call_expression"
            and src(call.child_by_field_name("scope")) == "Http"
        ):
            return False
        target = _linear_value(args(call)[0], call, fn)
    if not target or not _literal_route(target) or "{}" in src(target):
        return False
    if site.transport != "cURL handle" and any(
        x.type == "argument" and x.child_by_field_name("name") is not None
        for x in (call.child_by_field_name("arguments") or call).named_children
    ):
        return False
    shape = _shape(_target(target, {}))
    if not shape or shape[:2] != (site.origin, site.path_shape):
        return False
    _url_inputs(site, target, fn, call)
    return True


def _assign(n: Node) -> str:
    parent = n.parent
    if (
        not parent
        or parent.type != "assignment_expression"
        or parent.child_by_field_name("right") != n
    ):
        return ""
    lhs = parent.child_by_field_name("left")
    return src(lhs) if lhs and lhs.type == "variable_name" else ""


def _response(
    site: RequestObservation, call: Node, path: str, repo: str, *, shared: bool = False
) -> None:
    var = _assign(call)
    fn = _owner_node(call)
    if not fn or not var:
        return
    symbol = _owner(fn) if fn.type != "anonymous_function" else "closure"
    scope = list(_scope(fn))
    if not shared:
        # No branch merge across independent assignments of the same variable.
        block = call.parent.parent if call.parent else None
        block = block.parent if block else None
        if not block or block.type != "compound_statement":
            return
        scope = list(_scope(block))

    def mark(kind: str, text: str, n: Node) -> None:
        _record(site, kind, text, _ref(repo, path, n, symbol))

    # A helper can have both with-body and bodyless forms of one dynamic verb.
    start = call.end_byte
    if shared:
        variants = [n for n in scope if n.type == "member_call_expression" and _assign(n) == var]
        if not variants or any(
            compact(n.child_by_field_name("object") or n) != src(call.child_by_field_name("object"))
            or _name(n) != _name(call)
            or not args(n)
            or src(args(n)[0]) != src(args(call)[0])
            for n in variants
        ):
            return
        start = max(n.end_byte for n in variants)
    seen: set[str] = set()
    decoded = ""
    decode_end = 0
    for n in scope:
        if n.start_byte < start:
            continue
        if n.type in {
            "assignment_expression",
            "augmented_assignment_expression",
            "reference_assignment_expression",
        }:
            lhs = src(n.child_by_field_name("left"))
            right = n.child_by_field_name("right")
            if lhs == var:
                if (
                    right
                    and site.transport == "cURL handle"
                    and not decoded
                    and right.type == "function_call_expression"
                    and _name(right) == "json_decode"
                    and args(right)
                    and src(args(right)[0]) == var
                ):
                    mark(
                        "response",
                        "Decodes the cURL result as JSON. Check transport errors "
                        "and HTTP status before consuming it.",
                        right,
                    )
                    # Consecutive statements only. A separate status check, guard,
                    # alternative branch or decode target invalidates this finding.
                    exec_stmt = call.parent.parent if call.parent else None
                    close = exec_stmt.next_named_sibling if exec_stmt else None
                    decode_stmt = n.parent
                    read_stmt = decode_stmt.next_named_sibling if decode_stmt else None
                    if (
                        close
                        and args(call)
                        and compact(close) == "curl_close(" + src(args(call)[0]) + ");"
                        and close.next_named_sibling == decode_stmt
                        and read_stmt
                        and re.match(r"\$\w+=" + re.escape(var) + r"->", compact(read_stmt))
                    ):
                        mark(
                            "unchecked",
                            "The handle closes before decoding. A property is read "
                            "without an intervening status or shape guard.",
                            read_stmt,
                        )
                    decoded = var
                    decode_end = right.end_byte
                    seen.add("decode")
                    continue
                break
            if lhs == decoded:
                decoded = ""
        if (
            n.type == "member_call_expression"
            and src(n.child_by_field_name("object")) == var
            and _name(n) not in seen
        ):
            key = _name(n)
            if key in {
                "failed",
                "successful",
                "throw",
                "ok",
                "status",
                "clientError",
                "serverError",
            }:
                mark(
                    "response",
                    f"Calls {key}() on this response. Check status-specific behavior.",
                    n,
                )
                seen.add(key)
            if key == "json":
                mark("response", "Reads JSON from this response.", n)
                seen.add(key)
        if (
            n.type == "member_call_expression"
            and src(n.child_by_field_name("object")) == var
            and _name(n) == "json"
            and not args(n)
            and _assign(n)
        ):
            decoded = _assign(n)
            decode_end = n.end_byte
        if (
            n.type == "function_call_expression"
            and decoded
            and _name(n) in {"is_array", "isset"}
            and args(n)
            and src(args(n)[0]) == decoded
            and "guard" not in seen
        ):
            mark(
                "response",
                "Checks decoded data shape. Verify each required response field separately.",
                n,
            )
            seen.add("guard")
        if (
            n.type == "function_call_expression"
            and _name(n) == "json_decode"
            and args(n)
            and src(args(n)[0]) == var
            and _assign(n)
            and "decode" not in seen
        ):
            decoded = _assign(n)
            decode_end = n.end_byte
            mark("response", "Decodes this response as JSON. Verify handling of invalid JSON.", n)
            seen.add("decode")
        if n.type in {"if_statement", "conditional_expression"}:
            cond = n.child_by_field_name("condition")
            if not cond:
                continue
            branch = compact(cond)
            if not re.search(
                re.escape(var) + r"->(?:failed|successful|status|ok|serverError|clientError)\(",
                branch,
            ):
                continue
            status = re.search(re.escape(var) + r"->status\(\)===?([1-5]\d\d)\b", branch)
            if status:
                mark(
                    "error",
                    f"Explicit HTTP {status[1]} condition. Verify its exact error contract.",
                    cond,
                )
            if (
                n.type == "conditional_expression"
                and branch == var + "->failed()"
                and src(n.child_by_field_name("body")) == "null"
                and n.parent
                and n.parent.type == "return_statement"
            ):
                mark(
                    "error",
                    "The failure branch returns null. Verify how callers "
                    "distinguish absence from provider failure.",
                    n,
                )
            if any(x.type == "throw_expression" for x in _scope(n)):
                mark(
                    "error",
                    "The response branch contains a throw. Check which errors reach the caller.",
                    cond,
                )
    if decoded and decode_end:
        _writes(site, decode_end, scope, decoded, path, repo, symbol)


def _writes(
    site: RequestObservation,
    decode_end: int,
    scope: list[Node],
    decoded: str,
    path: str,
    repo: str,
    symbol: str,
) -> None:
    # Value flow only. A nearby save on a different object is not evidence.
    values = {decoded}
    dirty: set[str] = set()
    for n in scope:
        if n.start_byte < decode_end:
            continue
        if (
            n.type == "foreach_statement"
            and len(n.named_children) >= 3
            and src(n.named_children[0]) in values
        ):
            item = n.named_children[1]
            if item.type == "pair":
                item = item.named_children[-1]
            if item.type == "variable_name":
                values.add(src(item))
        if n.type == "assignment_expression":
            left = n.child_by_field_name("left")
            right = n.child_by_field_name("right")
            if not left or not right:
                continue
            root = left
            while root.type == "subscript_expression" and root.named_children:
                root = root.named_children[0]
            # Do not treat the array index as the value.
            origin = right
            while (
                origin.type in {"subscript_expression", "member_access_expression"}
                and origin.named_children
            ):
                origin = origin.named_children[0]
            if (
                origin.type == "array_creation_expression"
                and len(origin.named_children) == 1
                and origin.named_children[0].named_children
            ):
                origin = origin.named_children[0].named_children[-1]
            linked = src(origin) in values
            if root.type == "member_access_expression" and linked:
                dirty.add(src(root.child_by_field_name("object")))
            elif root.type == "variable_name":
                if root == left:
                    if (
                        src(root) == decoded
                        and right.type == "function_call_expression"
                        and _name(right) == "json_decode"
                        and args(right)
                        and src(args(right)[0]) == decoded
                    ):
                        continue
                    dirty.discard(src(root))
                    values.discard(src(root))
                if linked:
                    values.add(src(root))
        if (
            n.type == "member_call_expression"
            and _name(n) == "save"
            and src(n.child_by_field_name("object")) in dirty
        ):
            _record(
                site,
                "write",
                "A model populated along the decoded-data path calls "
                "save(). Test field mapping, duplicate handling and rollback.",
                _ref(repo, path, n, symbol),
            )


def _header(site: RequestObservation, call: Node, path: str, repo: str) -> None:
    # Never infer credentials from nested requests in the body or retry callbacks.
    node: Node | None = call.child_by_field_name("object")
    while node and node.type in {"scoped_call_expression", "member_call_expression"}:
        n = node
        node = n.child_by_field_name("object")
        if _name(n) == "withToken" or (
            _name(n) == "withHeaders"
            and args(n)
            and "authorization"
            in {
                literal(x.named_children[0]).lower()
                for x in args(n)[0].named_children
                if x.type == "array_element_initializer" and x.named_children
            }
        ):
            _record(
                site,
                "auth",
                "The call supplies an authorization header. Verify the "
                "credential source and lifetime.",
                _ref(repo, path, n, site.evidence[0].symbol_name or "request"),
            )
            break


def _helper_context(site: RequestObservation, root: Node, path: str, repo: str) -> None:
    ref = site.evidence[1]
    calls = [
        x
        for x in walk(root, "member_call_expression")
        if line(x) == ref.line_start and _name(x).startswith("$") and args(x)
    ]
    if len(calls) != 1:
        return
    call = calls[0]
    fn = _owner_node(call)
    if not fn:
        return
    receiver = src(call.child_by_field_name("object"))

    def mark(kind: str, text: str, node: Node) -> None:
        _record(site, kind, text, _ref(repo, path, node, _owner(fn)))

    for n in _scope(fn):
        if n.end_byte >= call.start_byte:
            continue
        if n.type == "assignment_expression" and src(n.child_by_field_name("left")) == receiver:
            for branch in walk(n, "conditional_expression"):
                body = branch.child_by_field_name("body")
                alt = branch.child_by_field_name("alternative")
                if (
                    not body
                    or not alt
                    or _name(body) != _name(alt)
                    or body.type != "scoped_call_expression"
                    or alt.type != body.type
                ):
                    continue
                if not all(src(v.child_by_field_name("scope")) == "Http" for v in (body, alt)):
                    continue
                if len(args(body)) != len(args(alt)):
                    extra = max((body, alt), key=lambda v: len(args(v)))
                    if any(
                        re.search("token|credential", _name(c), re.I)
                        for c in walk(args(extra)[-1], *_CALLS)
                    ):
                        mark(
                            "auth",
                            "One client branch receives a token argument and the other "
                            "omits it. Verify both branches and how the HTTP builder sets headers.",
                            branch,
                        )
        if n.type == "if_statement":
            cond = n.child_by_field_name("condition")
            if (
                cond
                and compact(cond).strip("()")
                in {f"strtolower({_name(call)})==='get'", f'strtolower({_name(call)})==="get"'}
                and any(
                    _name(x) == "retry" and src(x.child_by_field_name("object")) == receiver
                    for x in walk(n, "member_call_expression")
                )
            ):
                mark(
                    "dispatch",
                    "The helper has a GET-only retry branch. Keep write "
                    "retries separate and reconcile uncertain outcomes.",
                    cond,
                )
    _response(site, call, path, repo, shared=True)


def enrich_dispatch(
    index: RepositoryIndex, sources: dict[str, bytes], repo: str, complete: bool
) -> None:
    """Second pass over indexed, hash-checked sites. Never imports application code."""
    files = {i.path: i for i in index.files}
    parser = Parser(PHP)
    scanned: set[str] = set()

    @lru_cache(maxsize=8)
    def parsed(path: str) -> Node | None:
        if path not in scanned and len(scanned) >= 128:
            return None
        scanned.add(path)
        data = sources.get(path)
        if (
            not data
            or path not in files
            or len(data) > 1_048_576
            or hashlib.sha256(data).hexdigest() != files[path].sha256
        ):
            return None
        if set(path.lower().split("/")) & _SKIP or path.lower().endswith("test.php"):
            return None
        root = parser.parse(data).root_node
        return None if root.has_error or _SIMULATED.search(src(root)) else root

    methods = [i for i in index.symbols if i.kind == "method"]
    counts = Counter(i.name.lower() for i in methods)
    # Cache a single file of nodes at a time.
    by_file: dict[str, list[Node]] = {}
    for site in index.observations:
        site.flow.clear()
        site.url_inputs = None
        anchor = site.evidence[0]
        path = anchor.file_path
        root = parsed(path)
        if not root:
            continue
        if path not in by_file:
            by_file.clear()
            by_file[path] = list(walk(root, "method_declaration", "function_definition"))
        fns = [
            v
            for v in by_file[path]
            if line(v) <= anchor.line_start <= v.end_point.row + 1
            and _owner(v) == anchor.symbol_name
        ]
        if len(fns) != 1:
            continue
        fn = fns[0]
        if site.transport in {"cURL handle", "forwarding helper"} and len(site.evidence) < 2:
            continue
        calls = [
            v
            for v in walk(fn, *_CALLS)
            if line(v) == anchor.line_start
            and v.end_point.row + 1 == anchor.line_end
            and (
                _name(v).upper() == site.method
                if site.transport.startswith("Laravel")
                else _name(v) == "curl_exec"
                if site.transport == "cURL handle"
                else v.type == "function_call_expression"
                and _name(v) == site.evidence[1].symbol_name
            )
        ]
        if len(calls) != 1 or _dead(calls[0]):
            continue
        call = calls[0]
        _response(site, call, path, repo)
        _header(site, call, path, repo)
        if site.transport == "forwarding helper" and len(site.evidence) > 1:
            helper = site.evidence[1].file_path
            helper_root = parsed(helper)
            if helper_root:
                _helper_context(site, helper_root, helper, repo)
        if site.transport == "Laravel HTTP client factory" and len(site.evidence) > 1:
            for proof in site.evidence[2:]:
                if proof.symbol_name == site.evidence[1].symbol_name and any(
                    "conditionally sets Authorization" in note for note in site.review_context
                ):
                    _record(
                        site,
                        "auth",
                        "The factory conditionally assigns Authorization. Test "
                        "configured and missing credentials separately.",
                        proof,
                    )
        after = (
            call.parent.next_named_sibling
            if call.parent and call.parent.type == "expression_statement"
            else None
        )
        if (
            after
            and after.type == "expression_statement"
            and after.named_children
            and _name(after.named_children[0]) in _WRITES
        ):
            _record(
                site,
                "write",
                "A write follows the request. Check whether an exception "
                "or ambiguous result can leave local state behind.",
                _ref(repo, path, after, _owner(fn)),
            )
        method = [
            s.name
            for s in methods
            if s.path == path and s.start == line(fn) and s.name.split("\\")[-1] == _owner(fn)
        ]
        if len(method) != 1 or counts[method[0].lower()] != 1:
            continue
        target = method[0]
        typ, _, member = target.partition("::")
        # Follow the exact class, member, source line and receiver. No short-name matching.
        for edge in index.edges:
            if (
                edge.kind != "typed_call"
                or edge.target != target
                or edge.source == target
                or edge.path != path
                or edge.source.partition("::")[0] != typ
            ):
                continue
            local = [
                x
                for x in walk(root, "member_call_expression")
                if line(x) == edge.line
                and _name(x) == member
                and src(x.child_by_field_name("object")) == "$this"
                and not _dead(x)
            ]
            if len(local) != 1:
                continue
            invoke = local[0]
            parent = _owner_node(invoke)
            if (
                not parent
                or parent.type != "method_declaration"
                or _owner(parent) != edge.source.split("\\")[-1]
            ):
                continue
            if any(
                src(v) in {"private", "protected"}
                for v in parent.named_children
                if v.type == "visibility_modifier"
            ):
                continue
            _record(
                site,
                "caller",
                "A public method calls this client method. Check entry conditions and cache hits.",
                _ref(repo, path, invoke, edge.source),
            )
            assign = _assign(invoke)
            statement = invoke.parent.parent if invoke.parent else None
            following = statement.next_named_sibling if statement else None
            if (
                assign
                and following
                and following.type == "expression_statement"
                and following.named_children
            ):
                write = following.named_children[0]
                if _name(write) in _WRITES and any(
                    src(x) == assign for x in walk(write, "variable_name")
                ):
                    _record(
                        site,
                        "write",
                        "The caller passes the returned value into a write. "
                        "Reconcile remote success if that write fails.",
                        _ref(repo, path, write, edge.source),
                    )
        if (
            not complete
            or not site.origin
            or len(index.observations) >= 512
            or not _transport(site, call, fn, root)
        ):
            continue
        _record(
            site,
            "transport",
            "Verified the HTTP receiver, method and URL template in the same scope.",
            anchor,
        )
        if any(x.kind == "caller" for x in site.flow):
            continue
        if any(
            src(v) in {"private", "protected"}
            for v in fn.named_children
            if v.type == "visibility_modifier"
        ):
            continue
        for ctor in methods:
            if (
                not ctor.name.endswith("::__construct")
                or typ not in (ctor.types or [])
                or counts[ctor.name.lower()] != 1
            ):
                continue
            caller = parsed(ctor.path)
            if not caller:
                continue
            for prop, t in zip(ctor.parameters or [], ctor.types or [], strict=False):
                if t != typ or not re.fullmatch(r"\w+", prop):
                    continue
                promoted = [
                    v
                    for v in walk(caller, "property_promotion_parameter")
                    if line(v) >= ctor.start
                    and line(v) <= ctor.end
                    and src(v.child_by_field_name("name")) == "$" + prop
                    and re.search(r"\breadonly\b", src(v))
                ]
                if len(promoted) != 1:
                    continue
                for inv in walk(caller, "member_call_expression"):
                    if (
                        _name(inv) != member
                        or compact(inv.child_by_field_name("object") or inv) != "$this->" + prop
                        or _dead(inv)
                    ):
                        continue
                    owner = next(
                        (
                            s
                            for s in methods
                            if s.path == ctor.path
                            and s.start <= line(inv) <= s.end
                            and s.name.partition("::")[0] == ctor.name.partition("::")[0]
                        ),
                        None,
                    )
                    if not owner or not owner.name.endswith("::handle"):
                        continue
                    _record(
                        site,
                        "caller",
                        "A typed, readonly injected client is called inside "
                        "handle(). Verify event or job registration.",
                        _ref(repo, ctor.path, inv, owner.name),
                    )
                    parent = inv.parent
                    while parent and parent.type not in _BOUNDARIES:
                        if parent.type == "member_call_expression" and _name(parent) in _WRITES:
                            _record(
                                site,
                                "write",
                                "The client result feeds a caller write. Check failed "
                                "lookups before replacing stored values.",
                                _ref(repo, ctor.path, parent, owner.name),
                            )
                            break
                        parent = parent.parent
        if typ.startswith("App\\Http\\Controllers\\") and typ.count("\\") == 3:
            for file in index.files:
                if (
                    file.role != "routes"
                    or file.state != "parsed"
                    or not file.path.endswith("app/Http/routes.php")
                ):
                    continue
                routes = parsed(file.path)
                if not routes:
                    continue
                for route in walk(routes, "scoped_call_expression"):
                    if (
                        src(route.child_by_field_name("scope")) != "Route"
                        or _name(route) not in {"get", "post", "put", "patch", "delete"}
                        or len(args(route)) != 2
                        or _dead(route)
                    ):
                        continue
                    action = args(route)[1]
                    if (
                        action.type == "string"
                        and src(action)[1:-1] == typ.split("\\")[-1] + "@" + member
                    ):
                        _record(
                            site,
                            "caller",
                            "A legacy Laravel route targets this controller action. "
                            "Verify routing and middleware at runtime.",
                            _ref(repo, file.path, route, "Route::" + _name(route)),
                        )
