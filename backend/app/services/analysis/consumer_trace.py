"""Follow a response into one consumer. Refuse ambiguous or unbound source joins."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from tree_sitter import Node

from app.schemas.documentation import EndpointSpec
from app.services.analysis.framework_flow import VAR, Binding, Method, args, imports, inside, sites
from app.services.analysis.lifecycle import src, walk


@dataclass(frozen=True)
class Evidence:
    kind: str
    method: Method
    node: Node
    detail: str
    fields: tuple[str, ...] = ()
    linked: tuple[str, ...] = ()


def assignment(call: Node) -> str:
    p = call.parent
    if not p or p.type != "assignment_expression" or p.child_by_field_name("right") != call:
        return ""
    name = src(p.child_by_field_name("left"))
    return name if re.fullmatch(VAR, name) else ""


def statement(node: Node) -> Node | None:
    while node.parent and node.parent.type != "compound_statement":
        node = node.parent
    return node if node.type == "expression_statement" else None


def following(node: Node) -> Node | None:
    s = statement(node)
    if not s:
        return None
    n = s.next_named_sibling
    while n and n.type == "comment":
        n = n.next_named_sibling
    return n


def ok_schema(ep: EndpointSpec) -> dict[str, Any]:
    good = [x for x in ep.responses if x.status_code.startswith("2")]
    if len(good) != 1 or good[0].status_code != "200":
        return {}
    values = good[0].schemas_by_content_type
    if set(values) != {"application/json"}:
        return {}
    schema = values["application/json"]
    if schema.get("nullable") or set(schema) & {"oneOf", "anyOf", "allOf", "$ref", "not"}:
        return {}
    return schema


def consume(bound: Binding, ep: EndpointSpec, functions: dict[str, Method]) -> Evidence | None:
    s = bound.site
    m = s.transport
    if s.node.parent and s.node.parent.type == "expression_statement":
        if s.verb in {"PATCH", "PUT", "POST"}:
            return Evidence(
                "discarded_write",
                m,
                s.node,
                "The HTTP call is a standalone statement. Its response is "
                "discarded. No status or remote identifier reaches this caller.",
            )
        return None
    schema = ok_schema(ep)
    var = assignment(s.node)
    if not var or not schema or s.verb != "GET" or bound.certainty == "candidate":
        return None
    # A returned response can flow into a direct caller only through a unique helper.
    carrier = s.node
    links = []
    returned = [n for n in walk(m.node, "return_statement") if inside(n, m)]
    if len(returned) == 1 and re.fullmatch(
        r"return\s+" + re.escape(var) + r"\s*;", src(returned[0])
    ):
        if not src(m.node).lstrip().startswith("private ") or len(sites(m)) != 1:
            return None
        if len(re.findall(re.escape(var) + r"\s*=(?!=)", src(m.node))) != 1:
            return None
        calls = [
            (f, node)
            for f in functions.values()
            if f.owner == m.owner
            for node in walk(f.node, "member_call_expression")
            if inside(node, f)
            and src(node.child_by_field_name("object")) == "$this"
            and src(node.child_by_field_name("name")) == m.name.split("::")[-1]
        ]
        if len(calls) != 1:
            return None
        m, carrier = calls[0]
        var = assignment(carrier)
        if not var or following(carrier) is None:
            return None
        links.append(m.cite(carrier))
    decodes = []
    for n in walk(m.node, "assignment_expression"):
        if n.start_byte <= carrier.end_byte or not inside(n, m):
            continue
        rhs = n.child_by_field_name("right")
        if not rhs or not re.fullmatch(VAR, src(n.child_by_field_name("left"))):
            continue
        expr = re.sub(r"\s+", "", src(rhs))
        expected = (
            {var + "->json()", var + "->throw()->json()"}
            if s.library == "Laravel Http"
            else {f"json_decode((string){var}->getBody(),true)"}
        )
        if expr in expected:
            decodes.append(n)
    if len(decodes) != 1:
        return None
    n = decodes[0]
    if not n.parent or n.parent.type != "expression_statement":
        return None
    if carrier != s.node and following(carrier) != n.parent:
        return None
    between = (m.node.text or b"")[
        carrier.end_byte - m.node.start_byte : n.start_byte - m.node.start_byte
    ].decode()
    if re.search(
        re.escape(var)
        + r"\s*=(?!=)|json_decode|->json\(|->body\(|->getBody\(|\b(?:validate|assert)\s*\(",
        between,
    ):
        return None
    if carrier == s.node and len(sites(m)) != 1:
        return None
    data = src(n.child_by_field_name("left"))
    nxt = following(n)
    if not nxt:
        return None
    if schema.get("type") == "array":
        if nxt.type != "if_statement" or not re.fullmatch(
            r"if\(!is_array\("
            + re.escape(data)
            + r"\)\|\|empty\("
            + re.escape(data)
            + r"\)\)\{break;\}",
            re.sub(r"\s+", "", src(nxt)),
        ):
            return None
        return Evidence(
            "invalid_page",
            m,
            n,
            "Malformed JSON or a non-array result is treated as normal end of "
            "pagination. A caller can mark an incomplete sync successful.",
            linked=tuple(links),
        )
    if schema.get("type") != "object" or not isinstance(schema.get("required"), list):
        return None
    if nxt.type not in {"expression_statement", "return_statement"}:
        return None
    if re.search(
        r"\b(?:isset|empty|is_array|array_key_exists|validate|assert|is_object)\b|\?",
        src(nxt).split("=>", 1)[0],
    ):
        return None
    fields = []
    for x in walk(nxt, "subscript_expression"):
        if (
            not inside(x, m)
            or not x.parent
            or x.parent.type in {"binary_expression", "assignment_expression", "isset_expression"}
        ):
            continue
        match = re.fullmatch(re.escape(data) + r"""\[['"](\w+)['"]\]""", src(x))
        if not match or match[1] not in schema["required"]:
            continue
        if "??" in src(x.parent) or re.search(
            r"\b(?:isset|empty|array_key_exists|is_string)\(", src(x.parent)
        ):
            continue
        fields.append(match[1])
    if not fields:
        return None
    return Evidence(
        "unguarded_fields",
        m,
        n,
        "Decoded success data reaches required offsets without a shape "
        "check. HTTP success alone does not guarantee a valid object.",
        tuple(dict.fromkeys(fields)),
        tuple(links),
    )


def callers(job: Method, functions: dict[str, Method]) -> list[tuple[Method, Node]]:
    result = []
    for method in functions.values():
        if "dispatch" not in src(method.node):
            continue
        for n in walk(method.node, "scoped_call_expression"):
            if not inside(n, method) or src(n.child_by_field_name("name")) != "dispatch":
                continue
            cls = src(n.child_by_field_name("scope"))
            if imports(method).get(cls) == job.owner and len(args(n)) == 1:
                result.append((method, n))
    return result


def identity(bound: Binding, functions: dict[str, Method]) -> Evidence | None:
    site = bound.site
    if site.verb not in {"PUT", "PATCH"}:
        return None
    member = re.search(r"""\$this->(\w+)\[['"]id['"]\]$""", site.address)
    param = re.search(r"/\{(\w+)\}$", bound.operation)
    if not member or not param or param[1] in {"id", "local_id"}:
        return None
    m = site.transport
    ctor = functions.get(m.owner + "::__construct")
    if not ctor:
        return None
    transfer = re.fullmatch(
        r"\{\s*\$this->" + member[1] + r"\s*=\s*(\$\w+);\s*\}",
        src(ctor.node.child_by_field_name("body")),
    )
    if not transfer or src(ctor.node.child_by_field_name("parameters")) != "(" + transfer[1] + ")":
        return None
    if re.search(r"\$this->" + member[1] + r"\b[^;\n]*=(?!=)", src(m.node)):
        return None
    linked = callers(m, functions)
    trails = [
        _source(producer, dispatch, ctor, param[1], functions) for producer, dispatch in linked
    ]
    if not trails or not all(trails):
        return None
    first = trails[0]
    if not first or any(x and x.detail != first.detail for x in trails):
        return None
    refs = tuple(
        dict.fromkeys(ref for t in trails if t for ref in (t.method.cite(t.node), *t.linked))
    )
    return Evidence(first.kind, first.method, first.node, first.detail, first.fields, refs)


def _source(
    producer: Method, dispatch: Node, ctor: Method, slot: str, functions: dict[str, Method]
) -> Evidence | None:
    arg = args(dispatch)[0]
    if not re.fullmatch(VAR, arg):
        return None
    writes = [
        n
        for n in walk(producer.node, "assignment_expression")
        if inside(n, producer) and src(n.child_by_field_name("left")) == arg
    ]
    if len(writes) != 1 or writes[0].end_byte >= dispatch.start_byte:
        return None
    block = statement(writes[0])
    target = statement(dispatch)
    if not block or not target or block.parent != target.parent:
        return None
    gap = (producer.node.text or b"")[
        block.end_byte - producer.node.start_byte : target.start_byte - producer.node.start_byte
    ].decode()
    if arg in gap:
        return None
    entries = [
        x
        for x in walk(writes[0], "array_element_initializer")
        if re.match(r"""['"]id['"]\s*=>""", src(x))
    ]
    if len(entries) != 1:
        return None
    value = src(entries[0].named_children[-1])
    ref = re.fullmatch(r"(\$\w+)->id", value)
    if not ref:
        return None
    model = re.search(
        r"(\w+)\s+" + re.escape(ref[1]) + r"\b",
        src(producer.node.child_by_field_name("parameters")),
    )
    if not model:
        return None
    entity = imports(producer).get(model[1])
    if not entity or not any(f.owner == entity for f in functions.values()):
        return None
    extra = []
    for f in functions.values():
        if imports(f).get(model[1]) != entity:
            continue
        for call in walk(f.node, "scoped_call_expression", "object_creation_expression"):
            expr = src(call)
            if expr.startswith(
                ("new " + model[1] + "(", model[1] + "::updateOrCreate(", model[1] + "::find(")
            ):
                extra.append(f.cite(call))
    return Evidence(
        "remote_identity",
        producer,
        entries[0],
        f"The controller supplies {value} from {entity} via dispatch to the "
        f"remote {{{slot}}} slot. The local primary key is not proof of a "
        "remote mapping. Reconcile locally created and webhook-origin "
        "records separately.",
        (slot,),
        tuple(dict.fromkeys([producer.cite(dispatch), ctor.cite(), *extra])),
    )
