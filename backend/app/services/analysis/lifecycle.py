"""Bounded Laravel source joins. Only the existing typed index can authorize call edges."""

import re
from collections import Counter
from collections.abc import Iterator

import tree_sitter_php
from tree_sitter import Language, Node, Parser

from app.schemas.capability_map import (
    CallerFlow,
    CapabilityMap,
    CodeEvidenceRef,
    IndexedSymbol,
    RuleOrigin,
)

PHP = Language(tree_sitter_php.language_php())


def walk(node: Node, *types: str) -> Iterator[Node]:
    todo = [node]
    while todo:
        n = todo.pop()
        if n.type in types:
            yield n
        todo.extend(reversed(n.named_children))


def src(n: Node | None) -> str:
    if n is None:
        return ""
    return (n.text or b"").decode("utf8", "replace")


def compact(n: Node) -> str:
    return re.sub(r"\s+", "", src(n))


def body(n: Node) -> list[Node]:
    b = n.child_by_field_name("body")
    return [v for v in b.named_children if v.type != "comment"] if b else []


def literal(n: Node) -> str:
    s = src(n)
    return s[1:-1] if re.fullmatch(r"""['"][\w|:.,*-]{1,180}['"]""", s) else ""


def rules(n: Node, constants: dict[str, Node]) -> list[str]:
    if n.type == "class_constant_access_expression":
        n = constants.get(compact(n), n)
    values = (
        [n]
        if n.type != "array_creation_expression"
        else [
            e.named_children[0]
            for e in n.named_children
            if e.type == "array_element_initializer" and len(e.named_children) == 1
        ]
    )
    result = []
    for val in values:
        v = constants.get(compact(val), val)
        if literal(v):
            result.extend(literal(v).split("|"))
        elif compact(v).startswith("Rule::in("):
            arrays = list(walk(v, "array_creation_expression"))
            args = arrays[0].named_children if len(arrays) == 1 else []
            items = [literal(x.named_children[0]) for x in args if x.named_child_count == 1]
            result.append(
                "in:" + ",".join(items)
                if items and all(items) and len(items) == len(args)
                else "dynamic"
            )
        elif match := re.fullmatch(r"Rule::enum\(([\w\\]+)::class\)", compact(v)):
            result.append("enum:" + match[1])
        elif custom := re.fullmatch(r"new([\w\\]+)\(.*\)", compact(v)):
            result.append("custom:" + custom[1])
        else:
            result.append("dynamic")
    return result or ["dynamic"]


def ev(cap: CapabilityMap, path: str, name: str, n: Node) -> CodeEvidenceRef:
    return CodeEvidenceRef(
        repo_source_id=cap.repo_source_id,
        file_path=path,
        line_start=n.start_point.row + 1,
        line_end=n.end_point.row + 1,
        symbol_name=name,
        extraction_method="php_ast",
        confidence="inferred",
    )


def extract(
    cap: CapabilityMap,
    path: str,
    name: str,
    method: Node,
    local: dict[str, Node],
    constants: dict[str, Node],
    form: bool,
) -> list[RuleOrigin]:
    out = []
    statements = body(method)
    for pos, st in enumerate(statements):
        text = compact(st)
        result = None
        enforced = False
        array = None
        if (
            form
            and name.endswith("::rules")
            and len(statements) == 1
            and st.type == "return_statement"
        ):
            target = st.named_children[0] if st.named_children else None
            if target is None:
                continue
            if helper := re.fullmatch(r"\$this->(\w+)\(\)", compact(target)):
                if helper[1] not in local:
                    continue
                other = body(local[helper[1]])
                if (
                    len(other) != 1
                    or other[0].type != "return_statement"
                    or not other[0].named_children
                ):
                    continue
                target = other[0].named_children[0]
                name = name.split("::")[0] + "::" + helper[1]
            array = constants.get(compact(target), target)
            enforced = True
        elif m := re.match(
            r"(\$\w+)=(\$\w+->validate\(|(?:Validator::make|\$\w+->make|validator)\()", text
        ):
            result = m[1]
            direct = m[2].endswith("validate(")
            arrays = list(walk(st, "array_creation_expression"))
            if arrays:
                array = arrays[0]
            following = [compact(x) for x in statements[pos + 1 :]]
            enforced = direct or text.endswith(")->validate();")
            if not enforced:
                for later in following:
                    consume = re.fullmatch(
                        r"(\$\w+)=" + re.escape(result) + r"->(validated|validate)\(\);", later
                    )
                    if consume:
                        enforced = True
                        result = consume[1]
                        break
                    if later.startswith(result + "="):
                        break
                    if later.startswith(f"if({result}->fails())") and (
                        "{return" in later or "{throw" in later
                    ):
                        enforced = True
        if not array or array.type != "array_creation_expression":
            continue
        for pair in array.named_children:
            if pair.type != "array_element_initializer" or pair.named_child_count != 2:
                continue
            field, value = pair.named_children
            if not literal(field):
                continue
            parts = rules(value, constants)
            unknown = [r for r in parts if r.startswith(("dynamic", "custom:", "enum:"))]
            out.append(
                RuleOrigin(
                    field=literal(field),
                    source=ev(cap, path, name, pair),
                    rules=parts,
                    result=result,
                    enforced=enforced,
                    unresolved=unknown,
                    conditional=any(
                        r.startswith(
                            ("sometimes", "nullable", "required_", "exclude", "prohibited")
                        )
                        for r in parts
                    ),
                )
            )
    return out


def observe(flow: CallerFlow, statements: list[Node]) -> None:
    """Follow one definition, stopping at aliases that can be rebound."""
    var = flow.response
    rx = re.escape(var)
    aliases: dict[str, str] = {}
    data: set[str] = set()
    for i, n in enumerate(statements):
        text = compact(n)
        if re.search(rx + r"=(?!=)", text):
            flow.limitations.append("Response reassigned")
            return
        if n.type == "return_statement" and text == "return" + var + ";":
            flow.returned = True
        if n.type == "expression_statement" and (
            alias := re.fullmatch(r"(\$\w+)=" + rx + r";", text)
        ):
            var = alias[1]
            rx = re.escape(var)
            continue
        if alias_def := re.fullmatch(r"(\$\w+)=" + rx + r"->(status|json)\(\);", text):
            aliases[alias_def[1]] = alias_def[2]
            if alias_def[2] == "json":
                data.add(alias_def[1])
        for subscript in walk(n, "subscript_expression"):
            if (
                keypath := re.fullmatch(r"""(\$\w+)((?:\[['"]\w+['"]\])+)""", compact(subscript))
            ) and keypath[1] in data:
                flow.fields.setdefault(".".join(re.findall(r"\w+", keypath[2])), [])
        for call in walk(n, "member_call_expression"):
            if key := re.fullmatch(rx + r"""->json\(['"](\w+(?:\.\w+)*)['"]\)""", compact(call)):
                flow.fields.setdefault(key[1], [])
        if n.type == "if_statement" and not flow.status:
            cond = n.child_by_field_name("condition")
            branch = n.child_by_field_name("body")
            if not cond or not branch or n.child_by_field_name("alternative"):
                continue
            test = compact(cond)
            if i and all(
                re.fullmatch(r"\$\w+=" + rx + r"->(?:status|json)\(\);", compact(s))
                for s in statements[:i]
            ):
                for label, kind in aliases.items():
                    if kind == "status":
                        test = re.sub(re.escape(label) + r"\b", var + "->status()", test)
            action = compact(branch).strip("{}")
            if guard := re.match(r"\(" + rx + r"->status\(\)(!==|===)(2\d\d)(\|\||&&|\))", test):
                flow.status = guard[2]
                negative = guard[1] == "!=="
                flow.rejection_gate = (
                    negative
                    and guard[3] != "&&"
                    and (
                        action == "return" + var + ";"
                        or bool(
                            re.fullmatch(
                                r"""returnback\(\)->withErrors\(['"][^()]+['"]\);""", action
                            )
                        )
                    )
                )
                if i:
                    flow.rejection_gate = False
                    flow.limitations.append("Earlier response use requires review")
                if flow.rejection_gate and "withErrors(" in action:
                    flow.diagnostic = "generic"
                if (
                    not negative
                    and guard[3] != "||"
                    and len(statements) == 2
                    and compact(statements[1]) == "return" + var + ";"
                ):
                    flow.rejection_gate = True
                for field, checks in flow.fields.items():
                    for quote in ("'", '"'):
                        read = f"{var}->json({quote}{field}{quote})"
                        if f"!is_numeric({read})" in test:
                            checks.append("numeric")
                        if f"!is_string({read})" in test:
                            checks.append("string")
                        if f"trim({read})===''" in test:
                            checks.append("nonblank")
                        if test == f"({var}->status()!=={guard[2]}||!is_int({read})||{read}<0)":
                            checks.append("nonnegative_int")
                        if test == f"({var}->status()!=={guard[2]}||!is_numeric({read}))":
                            checks.append("numeric_only")
                        if read + "===" in test:
                            checks.append("literal")
            if test in (f"(!{var}->successful())", f"({var}->failed())"):
                if action == "returnfalse;" or re.fullmatch(
                    r"""thrownew[\w\\]+\(['"][^()]+['"]\);""", action
                ):
                    flow.diagnostic = "generic"
                elif action.startswith("thrownew") and var in action:
                    flow.diagnostic = "exception argument, onward handling unknown"
                elif action == "return" + var + ";":
                    flow.diagnostic = "returned response, onward handling unknown"
        for mutation in walk(n, "assignment_expression"):
            if m := re.fullmatch(r"(\$\w+->\w+)=(.+)", compact(mutation)):
                flow.mutations.append(m[1])
                for field in flow.fields:
                    if m[2] in (f"{var}->json('{field}')", f'{var}->json("{field}")'):
                        flow.fields[field].append("assigned:" + m[1])
        if n.type == "expression_statement" and "::create([" in text:
            for field in flow.fields:
                if f"{var}->json('{field}')" in text:
                    flow.fields[field].append("create")


def transaction(
    flow: CallerFlow,
    cap: CapabilityMap,
    methods: dict[str, Node],
    texts: dict[str, str],
    symbols: dict[str, IndexedSymbol],
) -> None:
    index = cap.repository_index
    if not index or not flow.returned:
        return
    for rel in cap.relationships:
        cb = rel.callback
        if not cb or not cb.returned or not cb.helper or cb.helper not in methods:
            continue
        if not any(
            e.symbol_name == cb.target
            for c in cap.external_http_clients
            if c.call_site_id == flow.call_site_id
            for e in c.invocation_evidence
        ):
            continue
        path = symbols[cb.helper].path
        helper = methods[cb.helper]
        invocation = [
            x
            for x in walk(helper, "assignment_expression")
            if x.start_point.row + 1 == cb.invocation[0]
            and compact(x).endswith("=$" + str(cb.parameter) + "()")
        ]
        if len(invocation) != 1:
            continue
        name = compact(invocation[0]).split("=")[0]
        scope = invocation[0].parent
        if not scope or not scope.parent or not re.fullmatch(r"\$\w+", name):
            continue
        tail = [x for x in scope.parent.named_children if x.start_byte > scope.end_byte]
        if any(re.search(re.escape(name) + r"=(?!=)", compact(x)) for x in tail):
            continue
        for pos, x in enumerate(tail):
            if x.type != "expression_statement":
                continue
            match = re.match(r"(\$\w+)->(\w+)=array_slice\(", compact(x))
            if not match:
                continue
            obj, attr = match.groups()
            if obj[1:] not in {c.name for c in cb.captures}:
                continue
            if pos + 1 >= len(tail) or compact(tail[pos + 1]) != obj + "->save();":
                continue
            if any(y.type != "expression_statement" for y in tail[:pos]):
                continue
            for arr in walk(x, "array_creation_expression"):
                data = {
                    compact(p.named_children[1]): literal(p.named_children[0])
                    for p in arr.named_children
                    if p.type == "array_element_initializer" and p.named_child_count == 2
                }
                http = data.get(name + "->status()")
                payload = data.get(name + "->json()")
                if not http or not payload:
                    continue
                flow.saved = True
                flow.diagnostic = "body_saved"
                flow.evidence.append(ev(cap, path, cb.helper, helper))
                flow.routes = [
                    e.source for e in index.edges if e.kind == "route" and e.target == cb.source
                ]
                for view, markup in texts.items():
                    if not view.endswith(".blade.php") or "{{--" in markup:
                        continue
                    key = (
                        view.split("resources/views/")[-1]
                        .removesuffix(".blade.php")
                        .replace("/", ".")
                    )
                    if not any(
                        f"view('{key}'," in compact(m)
                        for k, m in methods.items()
                        if symbols[k].path == path
                    ):
                        continue
                    lines = markup.splitlines()
                    for line, raw in enumerate(lines[:-3]):
                        bind = re.search(
                            r"@php\((\$\w+)=collect\(\$\w+->" + re.escape(attr) + r"\)->last\(\)\)",
                            raw,
                        )
                        if not bind:
                            continue
                        last = re.escape(bind[1])
                        error = lines[line + 2]
                        status = bind[1] + "['" + http + "']"
                        read = re.search(
                            r"data_get\(" + last + r",\s*'" + re.escape(payload) + r"\.(\w+)'\)",
                            error,
                        )
                        if read and f"@if({status}>=400)" in error:
                            flow.display_key = read[1]
                            flow.status_only_ui = (
                                lines[line + 3].startswith("@else")
                                and status in lines[line + 3]
                                and "success" in lines[line + 3].lower()
                            )
                            flow.evidence.append(
                                CodeEvidenceRef(
                                    repo_source_id=cap.repo_source_id,
                                    file_path=view,
                                    line_start=line + 1,
                                    line_end=line + 4,
                                    extraction_method="framework_adapter_laravel",
                                    confidence="inferred",
                                )
                            )


def inputs(
    flow: CallerFlow,
    cap: CapabilityMap,
    methods: dict[str, Node],
    symbols: dict[str, IndexedSymbol],
    texts: dict[str, str],
    target: str,
    call: Node,
    parents: dict[str, str],
) -> None:
    origin = symbols[flow.caller]
    types = dict(zip(origin.parameters, origin.types, strict=False))
    args = call.child_by_field_name("arguments")
    if not args:
        return
    params = symbols[target].parameters
    if len(params) != args.named_child_count:
        return
    target_body = body(methods[target])
    if not target_body or target_body[-1].type != "return_statement":
        return
    request_nodes = [
        m
        for m in walk(target_body[-1], "member_call_expression")
        if src(m.child_by_field_name("name")).lower() in {"post", "put", "patch"}
    ]
    if len(request_nodes) != 1:
        return
    payload = request_nodes[0].child_by_field_name("arguments")
    if not payload or len(payload.named_children) != 2:
        return
    if any(
        list(walk(stmt, "assignment_expression", "augmented_assignment_expression"))
        for stmt in target_body[:-1]
    ):
        return
    pairs = {
        literal(e.named_children[0]): compact(e.named_children[1])
        for e in walk(payload.named_children[1], "array_element_initializer")
        if e.named_child_count == 2
    }
    for param, arg in zip(params, args.named_children, strict=True):
        expr = compact(arg)
        keys = [k for k, v in pairs.items() if v == "$" + param and k]
        key = keys[0] if len(keys) == 1 else "@" + param
        if direct := re.fullmatch(r"(\$\w+)\[['" + '"' + r"](\w+)['" + '"' + r"]\]", expr):
            flow.origins[key] = "local array"
            assigned = [
                n
                for n in walk(methods[flow.caller], "assignment_expression")
                if compact(n).startswith(direct[1] + "=")
            ]
            if len(assigned) != 1 or not re.match(
                r"\$\w+=\$\w+->validate\(\[", compact(assigned[0])
            ):
                continue
            receiver = re.match(r"\$\w+=\$(\w+)->validate", compact(assigned[0]))
            if not receiver or types.get(receiver[1]) != r"Illuminate\Http\Request":
                continue
            if any(
                compact(x).startswith(direct[1] + "[")
                for x in walk(
                    methods[flow.caller], "assignment_expression", "augmented_assignment_expression"
                )
            ):
                continue
            for rule in cap.validation_origins:
                if (
                    rule.source.symbol_name == flow.caller
                    and rule.result == direct[1]
                    and rule.field == direct[2]
                    and rule.source.line_end < call.start_point.row + 1
                ):
                    flow.inputs[key] = rule
        elif read := re.fullmatch(r"\$(\w+)->(\w+)", expr):
            field = read[2]
            model = types.get(read[1])
            if not model or model not in symbols:
                continue
            flow.origins[key] = "persisted " + model + "::" + field
            short = model.split("\\")[-1]
            source = texts[symbols[model].path]
            if not re.search(r"\$fillable\s*=\s*\[[^\]]*" + re.escape("'" + field + "'"), source):
                continue
            writers = []
            for k, m in methods.items():
                for statement in body(m):
                    if short + "::create(" in compact(statement):
                        writers.append((k, statement))
            if len(writers) != 1:
                continue
            k, stmt = writers[0]
            result = re.fullmatch(
                r"\$\w+="
                + re.escape(short)
                + r"::create\(\$(\w+)->(validated|safe)\(\)(?:->all\(\))?(?:\+\[.*\])?\);",
                compact(stmt),
            )
            if not result:
                continue
            owner = symbols[k]
            form = dict(zip(owner.parameters, owner.types, strict=False)).get(result[1])
            if not form:
                continue
            if not cap.repository_index or not any(
                e.target == k and e.kind == "route" for e in cap.repository_index.edges
            ):
                continue
            access_name = form + "::authorize"
            access = methods.get(access_name)
            if access and [compact(a) for a in body(access)] != ["returntrue;"]:
                continue
            if any(
                form + "::" + x in methods
                for x in ("prepareForValidation", "passedValidation", "validationData", "validated")
            ):
                continue
            if sum(v.count(short + "::create(") for v in texts.values()) != 1:
                continue
            for _ in range(6):
                if form + "::rules" in methods:
                    break
                form = parents.get(form, "")
            candidates = [
                r
                for r in cap.validation_origins
                if r.field == field
                and (r.source.symbol_name or "").startswith(form + "::")
                and not r.result
            ]
            if len(candidates) != 1:
                continue
            rule = candidates[0]
            if "integer" in rule.rules and not re.search(
                r"\$casts\s*=\s*\[[^\]]*'" + field + r"'\s*=>\s*'integer'", source
            ):
                continue
            # Unknown alternate writers invalidate the persisted-value proof.
            if any(
                re.search(
                    r"->" + field + r"\s*=(?!=)|(?:->|::)(?:update|fill|forceFill|upsert|"
                    r"insertOrIgnore|saveMany|updateOrCreate)\s*\(",
                    v,
                )
                for p, v in texts.items()
                if not p.endswith(".blade.php")
            ):
                continue
            valid = True
            for path, v in texts.items():
                if re.search(r"->insert\s*\((?!\[)", v):
                    valid = False
                for insert in re.finditer(r"->insert\s*\(\s*\[([^;]*)\]\s*\)", v):
                    if "'" + field + "'" in insert[1]:
                        num = re.search("'" + field + r"'\s*=>\s*(\d+)\s*[,\\\]]", insert[1])
                        if (
                            not num
                            or "integer" not in rule.rules
                            or not valid_size(int(num[1]), rule.rules)
                        ):
                            valid = False
                        elif valid:
                            line = v.count("\n", 0, insert.start()) + 1
                            flow.evidence.append(
                                CodeEvidenceRef(
                                    repo_source_id=cap.repo_source_id,
                                    file_path=path,
                                    line_start=line,
                                    line_end=line + insert[0].count("\n"),
                                    confidence="inferred",
                                    extraction_method="framework_adapter_laravel",
                                )
                            )
            if valid:
                if access:
                    flow.evidence.append(ev(cap, symbols[access_name].path, access_name, access))
                flow.inputs[key] = rule
                flow.evidence.append(ev(cap, owner.path, k, stmt))
            flow.limitations.append(
                f"{field}: observed writes only. Verify legacy and external data."
            )
        else:
            flow.origins[key] = "transformed or unknown"


def valid_size(n: int, parts: list[str]) -> bool:
    return all(
        n >= int(x[4:]) if x.startswith("min:") else n <= int(x[4:])
        for x in parts
        if re.fullmatch(r"(min|max):\d{1,9}", x)
    )


def enrich(cap: CapabilityMap, snapshot: dict[str, bytes]) -> None:
    index = cap.repository_index
    if not index or len(cap.external_http_clients) > 256:
        return
    counts = Counter(x.name for x in index.symbols if x.kind in {"method", "class"})
    symbols = {
        x.name: x for x in index.symbols if x.kind in {"method", "class"} and counts[x.name] == 1
    }
    parents = {
        s.name: link[8:]
        for s in symbols.values()
        for link in s.links
        if link.startswith("extends ")
    }
    texts = {
        k: v.decode("utf8", "replace")
        for k, v in snapshot.items()
        if not k.startswith(("tests/", "vendor/"))
    }
    methods: dict[str, Node] = {}
    parser = Parser(PHP)
    locations = {
        (x.path, x.start, x.name.split("::")[-1]): x.name
        for x in symbols.values()
        if x.kind == "method"
    }
    for path in texts:
        if path.endswith(".blade.php"):
            continue
        root = parser.parse(snapshot[path]).root_node
        if root.has_error:
            continue
        if len(methods) > 4000 or len(cap.validation_origins) > 2000:
            cap.analysis_warnings.append("Caller-flow analysis stopped at its evidence budget.")
            return
        for cls in walk(root, "class_declaration"):
            local = {
                src(m.child_by_field_name("name")): m
                for m in walk(cls, "method_declaration")
                if m.child_by_field_name("name") is not None
            }
            constants = {
                "self::" + src(n.named_children[0]): n.named_children[-1]
                for n in walk(cls, "const_element")
                if n.named_child_count >= 2
            }
            for short, m in local.items():
                name = locations.get((path, m.start_point.row + 1, short))
                if not name:
                    continue
                methods[name] = m
                base = name.split("::")[0]
                for _ in range(6):
                    base = parents.get(base, "")
                    if base == r"Illuminate\Foundation\Http\FormRequest":
                        break
                extracted = extract(
                    cap,
                    path,
                    name,
                    m,
                    local,
                    constants,
                    base == r"Illuminate\Foundation\Http\FormRequest",
                )
                cap.validation_origins.extend(extracted)
                for rule in extracted:
                    for v in cap.validation_rules:
                        if (
                            v.target_symbol == name.removesuffix("::rules")
                            and rule.field in v.rules_by_field
                            and not rule.unresolved
                        ):
                            v.rules_by_field[rule.field] = rule.rules
    from app.services.analysis.request_factories import resolve_factories

    resolve_factories(cap, methods, symbols)
    for c in cap.external_http_clients:
        target = c.caller_symbol or ""
        if not c.call_site_id or target not in methods or c.callable_reachability:
            continue
        if sum(x.caller_symbol == target for x in cap.external_http_clients) != 1:
            continue
        incoming = [e for e in index.edges if e.kind == "typed_call" and e.target == target]
        ambiguous = any(
            e.kind == "observed"
            and e.target == target.split("::")[-1]
            and not any(
                r.handler_symbol == e.source
                and r.upstream_client_symbol
                and any(ref.line_start <= e.line <= ref.line_end for ref in r.evidence)
                and r.status_codes
                and e.target == "status"
                and symbols[target].parameters
                and 0 < e.line <= len(texts.get(e.path, "").splitlines())
                and "->status()" in texts[e.path].splitlines()[e.line - 1]
                for r in cap.responses_and_errors
            )
            and not e.path.startswith("tests/")
            for e in index.edges
        )
        if len(incoming) != 1 or ambiguous:
            if incoming:
                cap.analysis_warnings.append(
                    f"{target}: multiple or unresolved callers. Verify each path separately."
                )
            continue
        if incoming[0].source not in methods:
            continue
        # A client returning a DTO, bool or decoded JSON is not a response proxy.
        statements = body(methods[target])
        if not statements or not compact(statements[-1]).startswith("returnHttp::"):
            continue
        if not compact(statements[-1]).endswith(");"):
            continue
        expr = statements[-1].named_children
        if len(expr) != 1 or src(expr[0].child_by_field_name("name")) != c.php_method:
            continue
        edge = incoming[0]
        caller = edge.source
        method = methods[caller]
        matches = [
            (i, n)
            for i, n in enumerate(body(method))
            if n.start_point.row + 1 == edge.line and n.type == "expression_statement"
        ]
        if len(matches) != 1:
            continue
        pos, n = matches[0]
        assign = re.fullmatch(
            r"(\$\w+)=\$this->\w+->" + re.escape(target.split("::")[-1]) + r"\(.*\);", compact(n)
        )
        if not assign:
            continue
        calls = [
            x
            for x in walk(n, "member_call_expression")
            if x.child_by_field_name("name")
            and src(x.child_by_field_name("name")) == target.split("::")[-1]
        ]
        if len(calls) != 1:
            continue
        flow = CallerFlow(
            call_site_id=c.call_site_id,
            caller=caller,
            response=assign[1],
            routes=[e.source for e in index.edges if e.kind == "route" and e.target == caller],
            evidence=[ev(cap, edge.path, caller, method)],
        )
        observe(flow, body(method)[pos + 1 :])
        transaction(flow, cap, methods, texts, symbols)
        inputs(flow, cap, methods, symbols, texts, target, calls[0], parents)
        cap.caller_flows.append(flow)
