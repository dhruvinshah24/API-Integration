"""Snapshot-bound PHP request facts. A constructed argument is not a wire guarantee."""

import hashlib
import re
from collections import defaultdict
from urllib.parse import urlsplit

from tree_sitter import Node, Parser

from app.schemas.capability_map import CapabilityMap, CodeEvidenceRef, RequestSlot, RequestTrace
from app.services.analysis.lifecycle import PHP, body, literal, src, walk
from app.services.analysis.redaction import is_sensitive_identifier
from app.services.analysis.response_lineage import response_facts


def line(n: Node) -> int:
    return n.start_point.row + 1


def args(n: Node) -> list[Node]:
    group = n.child_by_field_name("arguments")
    if not group:
        return []
    result = []
    for child in group.named_children:
        if child.type == "comment":
            continue
        if child.type != "argument" or len(child.named_children) != 1:
            return []
        result.append(child.named_children[0])
    return result


def plain(n: Node) -> str:
    if n.type == "string":
        return src(n)[1:-1] if "\\" not in src(n) else ""
    if n.type in {"integer", "float", "boolean", "unary_op_expression"}:
        return src(n) if re.fullmatch(r"-?\d+(?:\.\d+)?|true|false", src(n)) else ""
    return ""


def absolute(url: str) -> bool:
    try:
        u = urlsplit(url)
        return bool(
            u.scheme in ("http", "https")
            and u.hostname
            and not u.username
            and not u.password
            and not u.query
            and not u.fragment
            and u.port != 0
            and re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::\d+)?(?:/[\w./~-]*)?", url)
            and ".." not in u.path.split("/")
        )
    except ValueError:
        return False


def fields(n: Node, depth: int = 0) -> dict[str, Node]:
    if depth > 6:
        return {}
    if (
        n.type == "function_call_expression"
        and src(n.child_by_field_name("function")) == "array_merge"
    ):
        parts = args(n)
        if not 1 <= len(parts) <= 8:
            return {}
        merged = {}
        for part in parts:
            group = fields(part, depth + 1)
            if not group:
                return {}
            merged.update(group)
        return merged
    if n.type == "binary_expression" and src(n.child_by_field_name("operator")) == "+":
        left, right = (
            fields(n.named_children[0], depth + 1),
            fields(n.named_children[-1], depth + 1),
        )
        return {**right, **left} if left and right else {}
    if n.type != "array_creation_expression" or len(n.named_children) > 128:
        return {}
    result = {}
    for item in n.named_children:
        if item.type == "comment":
            continue
        pair = [x for x in item.named_children if x.type != "comment"]
        if len(pair) != 2 or not (key := literal(pair[0])):
            return {}
        result[key] = pair[1]
    return result


def origin(expr: Node, method: Node, stop: int) -> list[Node]:
    """Only use a dominating assignment with no intervening uses or reference escapes."""
    if expr.type != "variable_name":
        return [expr]
    var = src(expr)
    if any(
        v.start_byte < stop
        for v in walk(
            method,
            "reference_assignment_expression",
            "global_declaration",
            "dynamic_variable_name",
            "augmented_assignment_expression",
        )
    ):
        return []
    if any(
        src(v) == var and v.end_byte <= stop
        for s in body(method)
        if s.start_byte <= stop < s.end_byte
        for v in walk(s, "variable_name")
    ):
        return []
    prior = [s for s in body(method) if s.end_byte <= stop]
    for s in reversed(prior):
        if not any(src(v) == var for v in walk(s, "variable_name")):
            continue
        if s.type == "if_statement":
            branches = [s.child_by_field_name(k) for k in ("body", "alternative")]
            found = []
            for b in branches:
                if b is None:
                    return []
                hits = list(walk(b, "assignment_expression"))
                if (
                    len(hits) != 1
                    or len(list(walk(b, "expression_statement"))) != 1
                    or len([v for v in walk(b, "variable_name") if src(v) == var]) != 1
                    or src(hits[0].child_by_field_name("left")) != var
                    or len(list(walk(b, "if_statement", "foreach_statement", "while_statement")))
                ):
                    return []
                found.append(hits[0].named_children[-1])
            return found
        if s.type != "expression_statement" or not s.named_children:
            return []
        a = s.named_children[0]
        if a.type != "assignment_expression" or src(a.child_by_field_name("left")) != var:
            return []
        if any(
            v.start_byte < a.start_byte
            for v in walk(
                method,
                "reference_assignment_expression",
                "global_declaration",
                "dynamic_variable_name",
            )
        ):
            return []
        return [a.named_children[-1]]
    return []


def config_values(trees: dict[str, Node]) -> dict[str, tuple[str, int, str, bool]]:
    values = {}
    for path, tree in trees.items():
        if not re.search(r"(?:^|/)config/[\w-]+\.php$", path):
            continue
        returns = [x for x in tree.named_children if x.type == "return_statement"]
        if len(returns) != 1 or not returns[0].named_children:
            continue
        todo = [(path.split("/")[-1][:-4], returns[0].named_children[0])]
        while todo:
            key, v = todo.pop()
            if key.count(".") > 6 or is_sensitive_identifier(key):
                continue
            if v.type == "array_creation_expression":
                todo.extend((key + "." + k, e) for k, e in fields(v).items())
                continue
            at = line(v)
            if v.type == "cast_expression":
                v = v.named_children[-1]
            env = (
                v.type == "function_call_expression"
                and src(v.child_by_field_name("function")) == "env"
            )
            value = plain(args(v)[1]) if env and len(args(v)) == 2 else plain(v)
            if not (absolute(value) or re.fullmatch(r"[-\w./]{1,48}", value)):
                value = ""
            if key in values:
                values[key] = ("", 0, "", True)
            else:
                values[key] = (path, at, value, env)
    return values


def option_fields(options: Node, library: str) -> list[tuple[str, str, Node]]:
    """Library-native option slots, never infer a JSON body from arbitrary bytes."""
    result = []
    group = fields(options)
    if set(group).intersection({"base_uri", "resolve", "proxy", "extra"}):
        return []
    for key, loc in (
        ("query", "query"),
        ("json", "json"),
        ("headers", "header"),
        ("form_params", "form"),
    ):
        if key not in group or (library != "guzzle" and key == "form_params"):
            continue
        for name, node in fields(group[key]).items():
            if not is_sensitive_identifier(name):
                result.append((loc, name, node))
    if library == "guzzle" and "multipart" in group:
        for item in group["multipart"].named_children[:64]:
            if len(item.named_children) != 1:
                continue
            part = fields(item.named_children[0])
            if "name" in part and "contents" in part:
                name = literal(part["name"])
                if name and not is_sensitive_identifier(name):
                    result.append(("multipart", name, part["contents"]))
    return result


def nested_fields(node: Node, prefix: str = "", depth: int = 0) -> dict[str, Node]:
    if depth >= 5:
        return {}
    result = {}
    for name, value in fields(node).items():
        if is_sensitive_identifier(name):
            continue
        full = prefix + name
        result[full] = value
        if value.type == "array_creation_expression":
            result.update(nested_fields(value, full + ".", depth + 1))
        if len(result) > 128:
            return {}
    return result


def scheduling(trees: dict[str, Node]) -> list[str]:
    """Advisory registration and queue sites only. Never add a synchronous caller."""
    entries = []
    for path, tree in sorted(trees.items()):
        if re.search(r"(?:^|/)tests?/", path, re.I):
            continue
        for node in walk(tree, "scoped_call_expression"):
            name = src(node.child_by_field_name("name"))
            if name not in {"listen", "dispatch", "dispatchAfterResponse", "dispatchSync"}:
                continue
            owner = src(node.child_by_field_name("scope"))
            if not re.fullmatch(r"[\w\\]{1,128}", owner):
                continue
            args_node = node.child_by_field_name("arguments")
            classes = (
                [
                    src(n)[:-7]
                    for n in walk(args_node, "class_constant_access_expression")
                    if re.fullmatch(r"[\w\\]{1,128}::class", src(n))
                ]
                if args_node
                else []
            )
            if name == "listen":
                effect = (
                    "candidate listener registration"
                    if len(classes) == 2
                    else "unresolved listener"
                )
            elif name == "dispatchSync":
                effect = "explicit sync candidate"
            elif node.parent and src(node.parent.child_by_field_name("name")) == "afterCommit":
                effect = "after-commit candidate"
            else:
                effect = "dispatch candidate, delivery mode unresolved"
            entries.append(
                f"{path}:{line(node)} {owner}::{name} {effect} " + " / ".join(classes[:2])
            )
            if len(entries) >= 128:
                return entries + ["Scheduling inventory capped."]
    return entries


def validation_sites(trees: dict[str, Node]) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = defaultdict(list)
    for path, tree in sorted(trees.items()):
        if not path.endswith("Controller.php") or "/tests/" in "/" + path.lower():
            continue
        for node in walk(tree, "member_call_expression"):
            if src(node.child_by_field_name("name")) != "validate":
                continue
            values = args(node)
            if not values:
                continue
            for key, v in fields(values[0]).items():
                rule = plain(v)
                match = re.fullmatch(r"(?:sometimes\|)?integer\|between:(\d+),(\d+)", rule)
                if match:
                    notes[key].append(
                        f"{path}:{line(v)} checks {match[1]}–{match[2]} on a same-name "
                        "input only. Link to every caller unverified"
                    )
    return notes


def inventory(trees: dict[str, Node]) -> dict[str, list[str]]:
    """Related source sites are leads only, never proof of a successful write or test."""
    notes: dict[str, list[str]] = defaultdict(list)
    for path, tree in sorted(trees.items()):
        if re.search(r"(?:^|/)tests?/", path, re.I):
            continue
        for n in walk(tree, "scoped_call_expression"):
            scope = src(n.child_by_field_name("scope"))
            name = src(n.child_by_field_name("name"))
            if name == "query" and scope.isidentifier():
                p = n
                while p.parent and p.parent.type == "member_call_expression":
                    p = p.parent
                operation = src(p.child_by_field_name("name"))
                if operation in {"first", "get", "updateOrCreate", "delete"}:
                    notes[scope].append(f"{path}:{line(n)} {operation}")
            if name == "create" and scope == "Schema" and "migrations/" in path:
                values = args(n)
                if values and literal(values[0]):
                    notes[literal(values[0])].append(f"{path}:{line(n)} table declaration")
    return notes


def analyze_requests(cap: CapabilityMap, snapshot: dict[str, bytes]) -> None:
    index = cap.repository_index
    if not index or cap.coverage.truncated:
        return
    if len(snapshot) > 1000 or sum(map(len, snapshot.values())) > 8388608:
        index.warnings.append("Request lineage budget reached. Review mappings manually.")
        return
    parser = Parser(PHP)
    trees = {}
    for f in index.files:
        raw = snapshot.get(f.path)
        if f.state != "parsed" or not raw or hashlib.sha256(raw).hexdigest() != f.sha256:
            continue
        root = parser.parse(raw).root_node
        if not root.has_error:
            trees[f.path] = root
    from app.services.analysis.job_review import review_paths

    index.scheduling_sites = scheduling(trees)
    if index.scheduling_sites and cap.framework_detection.primary_framework == "laravel":
        # Keep inferred job paths out of transport and execution reachability.
        index.scheduling_sites.extend(review_paths(cap, {
            path: snapshot[path].decode("utf-8", errors="replace") for path in trees
        }))
    if not cap.external_http_clients:
        return
    assets = inventory(trees)
    validations = validation_sites(trees)
    config = config_values(trees)
    writes: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for file, tree in trees.items():
        if "/tests/" in "/" + file.lower():
            continue
        for setter in walk(
            tree, "function_call_expression", "scoped_call_expression", "member_call_expression"
        ):
            if not re.match(
                r"(?:config\s*\(|Config\s*::\s*set\s*\()",
                (setter.text or b"")[:64].decode("utf-8", "ignore"),
                re.I,
            ):
                continue
            parts = args(setter)
            if parts and parts[0].type == "array_creation_expression":
                for k in list(fields(parts[0])) or ["*"]:
                    writes[k].append((file, line(setter)))
            elif "set" in src(setter)[:32].lower() and setter.type != "function_call_expression":
                writes[literal(parts[0]) if parts and literal(parts[0]) else "*"].append(
                    (file, line(setter))
                )
    methods: dict[str, list[tuple[str, Node]]] = defaultdict(list)
    locations = {
        (s.path, s.start, s.name.split("::")[-1]): s.name
        for s in index.symbols
        if s.kind == "method"
    }
    for path, tree in trees.items():
        for node in walk(tree, "method_declaration"):
            name = locations.get((path, line(node), src(node.child_by_field_name("name"))))
            if name:
                methods[name].append((path, node))
    edges = defaultdict(list)
    for edge in index.edges:
        if edge.kind == "typed_call":
            edges[edge.source, edge.line].append(edge.target)
    if len(cap.external_http_clients) > 512:
        index.warnings.append("Request site budget exceeded. Review mappings manually.")
        return
    for client in cap.external_http_clients:
        if not client.call_site_id or not client.evidence or not client.http_method:
            continue
        ev = client.evidence[0]
        path = ev.file_path
        symbol = client.caller_symbol or ""
        proof = client.transport_proof
        link = None
        if proof and proof.callback_offset is not None:
            matches = [
                x
                for x in index.callback_links
                if x.path == path
                and x.site.value
                and x.site.value.offset == proof.callback_offset
                and x.status == "possible"
            ]
            if len(matches) != 1 or not matches[0].invocation:
                continue
            link = matches[0]
            symbol = link.site.owner + "::" + link.site.caller
        if len(methods[symbol]) != 1 or methods[symbol][0][0] != path:
            continue
        method = methods[symbol][0][1]
        if method.end_byte - method.start_byte > 65536 or re.search(
            rb"(?:Http::|->)fake(?:Sequence)?\s*\(", method.text or b""
        ):
            continue
        calls = [
            n
            for n in walk(method, "member_call_expression", "scoped_call_expression")
            if src(n.child_by_field_name("name")).upper()
            == (client.php_method or client.http_method).upper()
            and hashlib.sha256(
                f"{cap.snapshot_hash}\0{path}\0{n.end_byte - 1}".encode()
            ).hexdigest()
            == client.call_site_id
        ]
        if len(calls) != 1:
            continue
        call = calls[0]
        arguments = args(call)
        if not arguments:
            continue
        key = client.target_config_key
        target = client.target_url_or_expr or ""
        anchors = [ev]
        if (
            key
            and target == "{dyn}"
            and key in config
            and "*" not in writes
            and not any(key == k or key.startswith(k + ".") for k in writes)
        ):
            file, no, target, override = config[key]
            if no:
                anchors.append(anchor(ev, file, no, None))
        if not absolute(target):
            continue
        trace = RequestTrace(
            site=client.call_site_id,
            method=client.http_method,
            url=target,
            configured=bool(key),
            evidence=anchors,
        )
        if client.client_library in {"guzzle", "symfony_http_client"}:
            if (client.php_method or "").lower() == "request":
                if plain(arguments[0]).upper() != client.http_method:
                    continue
                arguments = arguments[1:]
            if len(arguments) == 2:
                for location, field, value in option_fields(arguments[1], client.client_library):
                    trace.slots.append(
                        RequestSlot(
                            name=field,
                            location=location,
                            evidence=[anchor(ev, path, line(value), symbol)],
                        )
                    )
        elif len(arguments) == 2:
            expr = arguments[1]
            loc = "query" if client.http_method in {"GET", "HEAD"} else "json"
            if client.client_library == "guzzle":
                loc = "options"
            elif "->asForm(" in src(call):
                loc = "form"
            if (
                link
                and link.site.value
                and expr.type == "variable_name"
                and not any(
                    c.name == src(expr)[1:] and c.origin == "assignment" and c.mode != "reference"
                    for c in link.site.value.captures
                )
            ):
                continue
            stop = (
                proof.callback_offset
                if proof and proof.callback_offset is not None
                else call.start_byte
            )
            variants = origin(expr, method, stop)
            groups = [nested_fields(v) if loc != "query" else fields(v) for v in variants]
            for name in sorted(set().union(*(g.keys() for g in groups))):
                if is_sensitive_identifier(name):
                    continue
                vals = [g[name] for g in groups if name in g]
                value = vals[0]
                slot = RequestSlot(
                    name=name,
                    location=loc,
                    evidence=[anchor(ev, path, line(v), symbol) for v in vals],
                )
                if len(vals) != len(groups) or len({src(v) for v in vals}) != 1:
                    slot.transform = "conditional alternatives"
                    slot.conditional = True
                else:
                    describe(
                        slot,
                        value,
                        ev,
                        symbol,
                        edges.get((symbol, line(value)), []),
                        methods,
                        config,
                    )
                if slot.config_key:
                    for k, sites in writes.items():
                        if k == "*" or k == slot.config_key or slot.config_key.startswith(k + "."):
                            slot.transform += "; possible runtime configuration write"
                            slot.evidence.extend(
                                anchor(ev, file, no, None) for file, no in sites[:3]
                            )
                trace.slots.append(slot)
        trace.observations = response_facts(method, call, symbol, methods, index, ev, proof)
        for slot in trace.slots:
            if " of option via " in slot.transform and slot.name in validations:
                slot.transform += ". " + validations[slot.name][0]
        for note in list(trace.observations):
            if match := re.search(r" (\w+) updateOrCreate keyed by", note):
                model = match[1]
                table = re.sub(r"(?<!^)(?=[A-Z])", "_", model).lower() + "s"
                related = assets.get(table, [])[:2] + assets.get(model, [])[:6]
                if related:
                    trace.observations.append(
                        "Related names, verify ownership and other writers: " + "; ".join(related)
                    )
        if proof and trace.observations:
            owners = {e.source.split("::")[0] for trail in proof.entries for e in trail}
            refs = sorted(
                {
                    f.path
                    for f in index.files
                    if f.role == "test"
                    and f.path in trees
                    and any(("use " + owner + ";").encode() in snapshot[f.path] for owner in owners)
                }
            )
            if refs:
                trace.observations.append("Review existing tests (not run): " + ", ".join(refs[:4]))
        trace.digest = trace.compute_digest()
        client.request_trace = trace


def anchor(ev: CodeEvidenceRef, path: str, no: int, symbol: str | None) -> CodeEvidenceRef:
    return ev.model_copy(
        update=dict(file_path=path, line_start=no, line_end=no, symbol_name=symbol, excerpt=None)
    )


def describe(
    slot: RequestSlot,
    v: Node,
    ev: CodeEvidenceRef,
    symbol: str,
    targets: list[str],
    methods: dict[str, list[tuple[str, Node]]],
    config: dict[str, tuple[str, int, str, bool]],
) -> None:
    if v.type == "cast_expression":
        slot.transform = src(v.named_children[0]) + " cast"
        v = v.named_children[-1]
    if v.type == "null":
        slot.transform = "explicit null"
        slot.conditional = True
    if (
        v.type == "member_call_expression"
        and len(targets) == 1
        and len(methods.get(targets[0], [])) == 1
    ):
        path, method = methods[targets[0]][0]
        returns = list(walk(method, "return_statement"))
        if len(returns) != 1:
            return
        value = returns[0].named_children[-1]
        if value.type == "cast_expression":
            slot.transform = src(value.named_children[0]) + " cast"
            value = value.named_children[-1]
        if value.type == "parenthesized_expression":
            value = value.named_children[0]
        if value.type == "binary_expression" and src(value.child_by_field_name("operator")) == "??":
            left = value.named_children[0]
            if (
                left.type == "subscript_expression"
                and literal(left.named_children[-1]) == slot.name
            ):
                slot.transform += " of option via " + targets[0] + " with configuration fallback"
                slot.evidence.append(anchor(ev, path, line(value), targets[0]))
                v = value.named_children[-1]
    if v.type != "function_call_expression":
        return
    fn = src(v.child_by_field_name("function"))
    parts = args(v)
    if (
        fn == "implode"
        and len(parts) == 2
        and plain(parts[0]) == ","
        and parts[1].type == "array_creation_expression"
    ):
        members = [
            literal(i.named_children[0])
            for i in parts[1].named_children
            if i.type == "array_element_initializer" and len(i.named_children) == 1
        ]
        if all(members) and 0 < len(members) == len(parts[1].named_children) <= 64:
            slot.values = members
            slot.transform = "comma-joined list"
    if fn == "config" and parts and (key := literal(parts[0])) and not is_sensitive_identifier(key):
        slot.config_key = key
        if key in config:
            file, no, default, env = config[key]
            if no:
                slot.evidence.append(anchor(ev, file, no, None))
                slot.environment_override = env
                if (
                    default
                    and not absolute(default)
                    and re.fullmatch(r"[A-Za-z_/-]{1,32}|-?\d{1,4}(?:\.\d{1,6})?", default)
                ):
                    slot.values = [default]
