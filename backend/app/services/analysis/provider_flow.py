"""Source-only Laravel provider and business-flow evidence.

Resolve exact receivers, not similarly named providers. Runtime model values and
conditional paths stay advisory and cannot create a binding or edit permission.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from tree_sitter import Node, Parser

from app.schemas.capability_map import CodeEvidenceRef, RepositoryIndex, RequestObservation
from app.services.analysis.dispatch_flow import _dead, _record, _ref, _scope
from app.services.analysis.lifecycle import PHP, compact, literal, src, walk
from app.services.analysis.request_lineage import args, line
from app.services.analysis.site_evidence import (
    _FACADE,
    _SIMULATED,
    _SKIP,
    _name,
    _owner,
    _parameters,
)


@dataclass(frozen=True)
class Macro:
    ref: CodeEvidenceRef
    base_arg: int
    token_arg: int | None


def _identifier(s: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_]\w{0,63}", s))


def _http(n: Node) -> bool:
    return n.type == "scoped_call_expression" and src(n.child_by_field_name("scope")) == "Http"


def _slot(v: Node) -> str:
    return src(v.child_by_field_name("name"))


def _macro(n: Node, path: str, repo: str) -> Macro | None:
    av = args(n)
    if len(av) != 2 or av[1].type != "anonymous_function" or _dead(n):
        return None
    params = [_slot(x) for x in _parameters(av[1])]
    returns = [v for v in _scope(av[1]) if v.type == "return_statement"]
    if not 1 <= len(returns) <= 4:
        return None
    bases = set()
    token = None
    for r in returns:
        if not r.named_children:
            return None
        call = r.named_children[0]
        if (
            call.type != "member_call_expression"
            or _name(call) != "baseUrl"
            or len(args(call)) != 1
        ):
            return None
        base = src(args(call)[0])
        if base not in params:
            return None
        bases.add(params.index(base))
        current = call
        while current.type == "member_call_expression":
            if _name(current) == "withHeaders" and args(current):
                for pair in args(current)[0].named_children:
                    if pair.type != "array_element_initializer" or len(pair.named_children) != 2:
                        continue
                    key, value = pair.named_children
                    if literal(key).lower() != "authorization":
                        continue
                    for param in params:
                        if src(value) == '"Bearer ' + param + '"' and r.parent and r.parent.parent:
                            guard = r.parent.parent.child_by_field_name("condition")
                            if guard and compact(guard) == "(" + param + ")":
                                token = params.index(param)
            obj = current.child_by_field_name("object")
            if not obj:
                return None
            current = obj
        if not _http(current):
            return None
    if len(bases) != 1:
        return None
    if any(
        v.type in {"assignment_expression", "augmented_assignment_expression"}
        and src(v.child_by_field_name("left")) in params
        for v in _scope(av[1])
    ):
        return None
    return Macro(_ref(repo, path, n, "Http::macro"), bases.pop(), token)


def _import(root: Node, name: str) -> str | None:
    imports = [
        s[3:-1]
        for v in walk(root, "namespace_use_declaration")
        if (s := compact(v)).endswith("\\" + name + ";") and re.fullmatch(r"use[\w\\]+;", s)
    ]
    return imports[0] if len(imports) == 1 else None


def _method(cls: Node, name: str) -> Node | None:
    matches = [
        v
        for v in (cls.child_by_field_name("body") or cls).named_children
        if v.type == "method_declaration" and _name(v) == name
    ]
    return matches[0] if len(matches) == 1 else None


def _chain(fn: Node, cls: Node) -> list[tuple[Node, Node]]:
    """Unique same-class reverse path through $this. Stop on ambiguity or cycles."""
    chain = []
    current = fn
    for _ in range(4):
        if _name(current) == "handle":
            break
        candidates = []
        for x in (cls.child_by_field_name("body") or cls).named_children:
            if x.type != "method_declaration" or x == current:
                continue
            for v in _scope(x):
                if (
                    v.type == "member_call_expression"
                    and src(v.child_by_field_name("object")) == "$this"
                    and _name(v) == _name(current)
                    and not _dead(v)
                ):
                    candidates.append((x, v))
        if len(candidates) != 1 or candidates[0] in chain:
            break
        chain.extend(candidates)
        current = candidates[0][0]
    return chain


def _propagate(fn: Node, chain: list[tuple[Node, Node]], value: str) -> str | None:
    # Only forward unchanged simple positional variables from the proven call site.
    for parent, call in chain:
        names = [_slot(n) for n in _parameters(fn)]
        if value not in names:
            return None
        pos = names.index(value)
        if len(args(call)) <= pos:
            return None
        group = call.child_by_field_name("arguments")
        if not group or any(x.child_by_field_name("name") for x in group.named_children):
            return None
        if any(
            src(v.child_by_field_name("left")) == value
            for v in _scope(fn)
            if v.type in {"assignment_expression", "augmented_assignment_expression"}
        ):
            return None
        actual = args(call)[pos]
        if actual.type != "variable_name":
            return None
        value = src(actual)
        fn = parent
    return value


def _arguments(call: Node, fn: Node) -> dict[str, Node]:
    names = [_slot(n) for n in _parameters(fn)]
    group = call.child_by_field_name("arguments")
    values: dict[str, Node] = {}
    if not group:
        return {}
    named = False
    for child in group.named_children:
        if child.type == "comment":
            continue
        if (
            child.type != "argument"
            or not child.named_children
            or child.named_children[-1].type == "variadic_unpacking"
        ):
            return {}
        label = child.child_by_field_name("name")
        if not label and (named or len(values) >= len(names)):
            return {}
        key = "$" + src(label) if label else names[len(values)]
        if key not in names or key in values:
            return {}
        named = named or bool(label)
        values[key] = child.named_children[-1]
    return values


def _provider(
    site: RequestObservation,
    root: Node,
    helper: Node,
    macros: dict[str, list[Macro | None]],
    repo: str,
) -> tuple[str, str, str, str] | None:
    """Join a dynamic request to its local builder and the builder's base argument."""
    ref = site.evidence[1]
    calls = [
        v
        for v in _scope(helper)
        if v.type == "member_call_expression"
        and line(v) == ref.line_start
        and _name(v).startswith("$")
    ]
    if len(calls) != 1:
        return None
    receiver = src(calls[0].child_by_field_name("object"))
    writes = [
        n
        for n in _scope(helper)
        if n.type == "assignment_expression"
        and n.end_byte < calls[0].start_byte
        and src(n.child_by_field_name("left")) == receiver
    ]
    if not any(_FACADE.fullmatch(src(v)) for v in walk(root, "namespace_use_declaration")):
        return None
    if not writes:
        return None
    if any(not compact(n).startswith(receiver + "=" + receiver + "->retry(") for n in writes[1:]):
        return None
    expr = writes[0].child_by_field_name("right")
    if not expr:
        return None
    if expr.type == "function_call_expression":
        wrappers = [v for v in walk(root, "function_definition") if _name(v) == _name(expr)]
        if len(wrappers) != 1 or not args(expr) or not _parameters(wrappers[0]):
            return None
        formal = _slot(_parameters(wrappers[0])[0])
        if any(
            v.type
            in {
                "assignment_expression",
                "reference_assignment_expression",
                "augmented_assignment_expression",
            }
            and src(v.child_by_field_name("left")) == formal
            for v in _scope(wrappers[0])
        ):
            return None
        returns = [v for v in _scope(wrappers[0]) if v.type == "return_statement"]
        if len(returns) != 1 or not returns[0].named_children:
            return None
        returned = returns[0].named_children[0]
        branches = (
            [returned] if returned.type != "conditional_expression" else returned.named_children[1:]
        )
        for branch in branches:
            while branch.type == "member_call_expression" and _name(branch) in {
                "timeout",
                "connectTimeout",
            }:
                obj = branch.child_by_field_name("object")
                if not obj:
                    return None
                branch = obj
            if src(branch) != formal:
                return None
        expr = args(expr)[0]
    targets = [expr] if expr.type != "conditional_expression" else expr.named_children[1:]
    if not targets or not all(_http(x) and _name(x) == _name(targets[0]) for x in targets):
        return None
    key = _name(targets[0])
    choices = macros.get(key, [])
    if len(choices) != 1 or not choices[0]:
        return None
    macro = choices[0]
    if any(
        child.child_by_field_name("name") or child.type == "variadic_unpacking"
        for v in targets
        for child in (v.child_by_field_name("arguments") or v).named_children
    ):
        return None
    if any(len(args(v)) <= macro.base_arg for v in targets):
        return None
    bases = {compact(args(v)[macro.base_arg]) for v in targets}
    if len(bases) != 1:
        return None
    field = re.fullmatch(r"(\$\w+)->([a-zA-Z_]\w{0,50})", bases.pop())
    if not field:
        return None
    var, prop = field.groups()
    if any(
        v.type
        in {
            "assignment_expression",
            "augmented_assignment_expression",
            "reference_assignment_expression",
        }
        and src(v.child_by_field_name("left")) in {var, var + "->" + prop}
        and v.start_byte < writes[0].start_byte
        for v in _scope(helper)
    ):
        return None
    params = [v for v in _parameters(helper) if _slot(v) == var]
    if len(params) != 1:
        return None
    model = src(params[0].child_by_field_name("type")).lstrip("?")
    fq = _import(root, model)
    if not fq or not _identifier(model) or not _identifier(key):
        return None
    _record(
        site,
        "origin",
        f"Http::{key} passes {model}.{prop} to baseUrl(). Confirm the selected record "
        "and host, including self-hosted overrides.",
        macro.ref,
    )
    _record(
        site,
        "origin",
        "The forwarding helper passes the same origin field through its client branches.",
        _ref(repo, ref.file_path, expr, _name(helper)),
    )
    if macro.token_arg is not None and any(len(args(v)) > macro.token_arg for v in targets):
        _record(
            site,
            "auth",
            "The token branch sets a Bearer header. Test missing credentials separately.",
            macro.ref,
        )
    condition = compact(expr.named_children[0]) if expr.type == "conditional_expression" else ""
    discriminator = condition.removeprefix(var + "->")
    # A guard excluding the public flag implies a token argument only for this
    # specific branch direction. Do not infer a usable credential or its value.
    if not (
        len(targets) == 2
        and macro.token_arg is not None
        and len(args(targets[0])) <= macro.token_arg < len(args(targets[1]))
    ):
        discriminator = ""
    else:
        token_value = args(targets[1])[macro.token_arg]
        if (
            token_value.type == "function_call_expression"
            and _identifier(_name(token_value))
            and args(token_value)
            and src(args(token_value)[0]) == var
        ):
            _record(
                site,
                "auth",
                f"The false branch supplies {_name(token_value)}() "
                "with the same provider record. Verify token expiry and failure behavior.",
                _ref(repo, ref.file_path, token_value, _name(helper)),
            )
    return (
        fq,
        var,
        prop,
        discriminator if discriminator != condition and _identifier(discriminator) else "",
    )


def _configuration(
    index: RepositoryIndex, sources: dict[str, bytes], repo: str
) -> dict[tuple[str, str], list[CodeEvidenceRef]]:
    """Only exact imported model writes with a matching property on this instance."""
    parser = Parser(PHP)
    refs: dict[tuple[str, str], list[CodeEvidenceRef]] = defaultdict(list)
    digests = {f.path: f.sha256 for f in index.files}
    for path, data in sources.items():
        if b"::create(" not in data or b"$this->" not in data or b"https://" not in data:
            continue
        if (
            set(path.lower().split("/")) & _SKIP
            or path.lower().endswith("test.php")
            or hashlib.sha256(data).hexdigest() != digests.get(path)
        ):
            continue
        root = parser.parse(data).root_node
        if (
            root.has_error
            or _SIMULATED.search(src(root))
            or len(list(walk(root, "namespace_definition"))) > 1
        ):
            continue
        for cls in walk(root, "class_declaration"):
            body = cls.child_by_field_name("body")
            if not body:
                continue
            properties = {}
            for prop in body.named_children:
                if prop.type == "property_declaration":
                    for element in walk(prop, "property_element"):
                        if re.fullmatch(
                            r"""\$\w+=['"]https://[a-zA-Z0-9.\-]+/?['"]""", compact(element)
                        ):
                            properties[compact(element).split("=")[0][1:]] = element
            if not properties:
                continue
            for fn in body.named_children:
                if fn.type != "method_declaration":
                    continue
                nodes = list(_scope(fn))
                for call in nodes:
                    if not _model_create(call) or _dead(call):
                        continue
                    fq = _import(root, src(call.child_by_field_name("scope")))
                    if not fq:
                        continue
                    payload = args(call)[0]
                    if payload.type == "variable_name":
                        assigns = [
                            v
                            for v in nodes
                            if v.type
                            in {"assignment_expression", "augmented_assignment_expression"}
                            and src(v.child_by_field_name("left")).startswith(src(payload))
                            and v.end_byte < call.start_byte
                        ]
                        if len(assigns) != 1:
                            continue
                        payload = assigns[0].child_by_field_name("right") or payload
                    if payload.type != "array_creation_expression":
                        continue
                    for pair in payload.named_children:
                        if (
                            pair.type != "array_element_initializer"
                            or len(pair.named_children) != 2
                        ):
                            continue
                        field = literal(pair.named_children[0])
                        if (
                            field in properties
                            and compact(pair.named_children[1]) == "$this->" + field
                        ):
                            refs[(fq, field)].extend(
                                [_ref(repo, path, n, _owner(fn)) for n in (pair, call)]
                            )
    return refs


def _model_create(n: Node) -> bool:
    return n.type == "scoped_call_expression" and _name(n) == "create" and len(args(n)) == 1


def _payload_methods(site: RequestObservation, body: Node, cls: Node, repo: str, path: str) -> None:
    """Keep method-derived payload values distinct from path inputs."""
    for pair in body.named_children:
        if pair.type != "array_element_initializer" or len(pair.named_children) != 2:
            continue
        left, right = pair.named_children
        field = literal(left)
        if (
            not _identifier(field)
            or field not in site.body_keys
            or right.type != "member_call_expression"
            or src(right.child_by_field_name("object")) != "$this"
            or not _identifier(_name(right))
        ):
            continue
        fn = _method(cls, _name(right))
        if not fn:
            continue
        returns = [v for v in _scope(fn) if v.type == "return_statement" and not _dead(v)]
        if not returns:
            continue
        _record(
            site,
            "mapping",
            f"Payload field {field} calls {_name(fn)}() "
            f"with {len(returns)} return site(s). Test the possible values before sending.",
            _ref(repo, path, fn, _owner(fn)),
        )


def resolve_providers(index: RepositoryIndex, sources: dict[str, bytes], repo: str) -> None:
    """All new links are advisory, including on a partial structural scan."""
    if not any(not s.origin for s in index.observations):
        return
    paths = {f.path: f.sha256 for f in index.files}
    parser = Parser(PHP)

    @lru_cache(maxsize=8)
    def tree(path: str) -> Node | None:
        raw = sources.get(path)
        if (
            not raw
            or len(raw) > 1_048_576
            or set(path.lower().split("/")) & _SKIP
            or path.lower().endswith("test.php")
        ):
            return None
        if hashlib.sha256(raw).hexdigest() != paths.get(path):
            return None
        root = parser.parse(raw).root_node
        return None if root.has_error or _SIMULATED.search(src(root)) else root

    macros: dict[str, list[Macro | None]] = defaultdict(list)
    definitions: dict[str, list[CodeEvidenceRef]] = defaultdict(list)
    classes: dict[str, list[str]] = defaultdict(list)
    registrations: dict[str, list[CodeEvidenceRef]] = defaultdict(list)
    for path, data in sources.items():
        if not re.search(rb"macro\s*\(|\bfunction\s+\w+\s*\(|::updated\s*\(", data):
            continue
        root = tree(path)
        if not root:
            continue
        namespaces = list(walk(root, "namespace_definition"))
        if len(namespaces) > 1:
            continue
        namespace = src(namespaces[0].child_by_field_name("name")) if namespaces else ""
        if b"macro" in data and any(
            _FACADE.fullmatch(src(v)) for v in walk(root, "namespace_use_declaration")
        ):
            for n in walk(root, "scoped_call_expression"):
                if _http(n) and _name(n) == "macro" and args(n):
                    key = literal(args(n)[0])
                    if _identifier(key):
                        macros[key].append(_macro(n, path, repo))
        for n in walk(root, "class_declaration"):
            classes[(namespace + "\\" if namespace else "") + _name(n)].append(path)
        if not namespace:
            for n in walk(root, "function_definition"):
                definitions[_name(n)].append(_ref(repo, path, n, _name(n)))
        if b"::updated" in data:
            for reg in walk(root, "scoped_call_expression"):
                if (
                    _name(reg) != "updated"
                    or not args(reg)
                    or args(reg)[0].type != "anonymous_function"
                ):
                    continue
                for call in _scope(args(reg)[0]):
                    if call.type != "scoped_call_expression":
                        continue
                    name = src(call.child_by_field_name("scope"))
                    fq = _import(root, name)
                    if fq:
                        registrations[fq + "::" + _name(call)].append(
                            _ref(repo, path, call, _name(call))
                        )

    config = _configuration(index, sources, repo)
    for site in index.observations:
        if site.origin or len(site.evidence) < 1:
            continue
        anchor = site.evidence[0]
        root = tree(anchor.file_path)
        if not root:
            continue
        if site.transport != "forwarding helper":
            if site.transport != "Laravel HTTP chain":
                continue
            for call in walk(root, "member_call_expression"):
                if (
                    line(call) != anchor.line_start
                    or _name(call).upper() != site.method
                    or not args(call)
                ):
                    continue
                value = src(args(call)[0])
                match = re.match(r'^"\{(\$\w+)->(\w+)\}/', value)
                if not match:
                    continue
                if not any(
                    _http(v) and args(v) and src(args(v)[0]) == match[1] + "->" + match[2]
                    for v in walk(call, "scoped_call_expression")
                ):
                    continue
                _record(
                    site,
                    "origin",
                    "Both the HTTP builder and the request URL use the same model field "
                    + match[2][:50]
                    + ". Verify the configured origin before sending credentials.",
                    anchor,
                )
            continue
        if len(site.evidence) < 2:
            continue
        forward = site.evidence[1]
        helpers = tree(forward.file_path)
        if not helpers:
            continue
        funcs = [
            v
            for v in walk(helpers, "function_definition")
            if _name(v) == forward.symbol_name
            and line(v) <= forward.line_start <= v.end_point.row + 1
        ]
        if len(funcs) != 1:
            continue
        helper = funcs[0]
        resolved = _provider(site, helpers, helper, macros, repo)
        if not resolved:
            continue
        fq, var, prop, flag = resolved
        creation = config.get((fq, prop), [])
        if len(creation) == 2:
            _record(
                site,
                "origin",
                f"The creation payload includes the editable {prop} property. A "
                "default does not establish the stored value.",
                creation[0],
            )
            _record(
                site, "origin", "Verify the created model record used by this job.", creation[1]
            )
        methods = [
            v
            for v in walk(root, "method_declaration")
            if _owner(v) == anchor.symbol_name
            and line(v) <= anchor.line_start <= v.end_point.row + 1
        ]
        if len(methods) != 1:
            continue
        fn = methods[0]
        calls = [
            v
            for v in _scope(fn)
            if v.type == "function_call_expression"
            and line(v) == anchor.line_start
            and _name(v) == forward.symbol_name
        ]
        if len(calls) != 1 or not fn.parent or not fn.parent.parent:
            continue
        cls = fn.parent.parent
        chain = _chain(fn, cls)
        top = chain[-1][0] if chain else fn
        for parent, invoke in chain:
            _record(
                site,
                "input",
                f"{_name(parent)[:50]}() calls {_name(invoke)[:50]}() along the same class path.",
                _ref(repo, anchor.file_path, invoke, _owner(parent)),
            )
        if _name(top) != "handle":
            continue
        namespaces = list(walk(root, "namespace_definition"))
        if len(namespaces) != 1:
            continue
        job = src(namespaces[0].child_by_field_name("name")) + "\\" + _name(cls)
        for meth in (cls.child_by_field_name("body") or cls).named_children:
            if meth.type != "method_declaration":
                continue
            dispatches = [
                n
                for n in _scope(meth)
                if n.type == "scoped_call_expression"
                and _name(n) == "dispatch"
                and src(n.child_by_field_name("scope")) == "self"
            ]
            origins = registrations.get(job + "::" + _name(meth), [])
            if dispatches and len(origins) == 1:
                _record(
                    site,
                    "dispatch",
                    "A model updated callback invokes a job method. Verify change "
                    "guards and queue delivery.",
                    origins[0],
                )
                _record(
                    site,
                    "dispatch",
                    "The job method contains a self-dispatch call. Verify "
                    "worker and retry settings.",
                    _ref(repo, anchor.file_path, dispatches[0], _owner(meth)),
                )
        passed = _arguments(calls[0], helper)
        if var not in passed:
            continue
        srcvar = _propagate(fn, chain, src(passed[var]))
        if not srcvar or not re.fullmatch(r"\$\w+", srcvar):
            continue
        site_call = chain[-1][1] if chain else calls[0]
        for guard in _scope(top):
            if (
                guard.type != "if_statement"
                or guard.parent != top.child_by_field_name("body")
                or guard.end_byte >= site_call.start_byte
            ):
                continue
            cond = guard.child_by_field_name("condition")
            if not cond:
                continue
            test = re.fullmatch(
                r"\(!"
                + re.escape(srcvar)
                + r"instanceof(\w+)\|\|!"
                + re.escape(srcvar)
                + r"->(\w+)\(\)\)",
                compact(cond),
            )
            if not test or _import(root, test[1]) != fq or len(classes[fq]) != 1:
                continue
            block = guard.child_by_field_name("body")
            if not block or not any(k.type == "return_statement" for k in block.named_children):
                continue
            if any(
                guard.end_byte < x.start_byte < site_call.start_byte
                and x.type
                in {
                    "assignment_expression",
                    "augmented_assignment_expression",
                    "reference_assignment_expression",
                }
                and src(x.child_by_field_name("left")).startswith(srcvar)
                for x in _scope(top)
            ):
                continue
            model_path = classes[fq][0]
            model_tree = tree(model_path)
            if not model_tree:
                continue
            for klass in walk(model_tree, "class_declaration"):
                if _name(klass) != test[1]:
                    continue
                predicate = _method(klass, test[2])
                if not predicate or not flag:
                    continue
                returns = [v for v in _scope(predicate) if v.type == "return_statement"]
                if len(returns) != 1 or not re.fullmatch(
                    r"return!\$this->" + re.escape(flag) + r"&&\$this->\w+(?:\(\)(?:===\[\])?)?;",
                    compact(returns[0]),
                ):
                    continue
                _record(
                    site,
                    "auth",
                    f"The job checks {test[2][:40]}() before the call. Verify that "
                    "this guard holds during processing.",
                    _ref(repo, anchor.file_path, cond, _owner(top)),
                )
                _record(
                    site,
                    "auth",
                    f"The model guard excludes {flag}=true. Check the token argument "
                    "on the remaining branch and test failure to obtain credentials.",
                    _ref(repo, model_path, returns[0], _owner(predicate)),
                )
        sends = [
            v
            for v in _scope(helper)
            if v.type == "member_call_expression"
            and line(v) == forward.line_start
            and _name(v).startswith("$")
            and args(v)
        ]
        if len(sends) != 1:
            continue
        forwarded = args(sends[0])
        if len(forwarded) > 1:
            body = passed.get(src(forwarded[1]))
            if (
                body
                and body.type == "function_call_expression"
                and _name(body) == "array_filter"
                and args(body)
            ):
                body = args(body)[0]
            if body and body.type == "array_creation_expression":
                _payload_methods(site, body, cls, repo, anchor.file_path)
        path_slot = src(forwarded[0])
        if path_slot not in passed:
            continue
        for variable in walk(passed[path_slot], "variable_name"):
            path_key = _propagate(fn, chain, src(variable))
            if not path_key:
                continue
            assignments = [
                v
                for v in _scope(top)
                if v.type == "assignment_expression"
                and src(v.child_by_field_name("left")) == path_key
            ]
            if len(assignments) != 1 or assignments[0].end_byte >= site_call.start_byte:
                continue
            expr = assignments[0].child_by_field_name("right")
            if not expr or expr.type != "function_call_expression" or not _identifier(_name(expr)):
                continue
            links = definitions.get(_name(expr), [])
            if len(links) != 1:
                continue
            _record(
                site,
                "input",
                f"The path argument comes from {_name(expr)[:50]}(). Verify its output "
                "segments and encoding.",
                _ref(repo, anchor.file_path, expr, _owner(top)),
            )
            _record(
                site,
                "input",
                "Inspect the path helper for empty values and multi-segment results "
                "before binding path parameters.",
                links[0],
            )
