"""Bounded Laravel/Guzzle source joins for the opt-in offline engineering review.

No environment access. A deployment-dependent route can justify local review,
never a verified host, new credentials or an automated provider write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from tree_sitter import Node, Parser

from app.schemas.documentation import ServiceSpec
from app.services.analysis.lifecycle import PHP, body, src, walk
from app.services.planning.request_evidence import servers

NAME = r"[A-Za-z_][A-Za-z_0-9]*"
VAR = rf"\${NAME}"


@dataclass(frozen=True)
class Method:
    path: str
    name: str
    node: Node

    @property
    def owner(self) -> str:
        return self.name.rsplit("::", 1)[0]

    @property
    def line(self) -> int:
        return self.node.start_point.row + 1

    def cite(self, node: Node | None = None) -> str:
        return f"{self.path}:{self.line if node is None else node.start_point.row + 1} {self.name}"


@dataclass(frozen=True)
class Site:
    transport: Method
    node: Node
    library: str
    verb: str
    address: str
    parameters: str
    auth: str


@dataclass(frozen=True)
class Binding:
    operation: str
    certainty: str
    source: str
    site: Site


def methods(path: str, data: bytes) -> list[Method]:
    if (
        len(data) > 1_500_000
        or not path.endswith(".php")
        or re.search(
            r"(?i)(^|/)(tests?|fixtures?|stubs?|vendor|mocks?|examples?)/|(?:Test|Fake|Mock)\.php$",
            path,
        )
    ):
        return []
    root = Parser(PHP).parse(data).root_node
    spaces = [
        src(x.child_by_field_name("name"))
        for x in root.named_children
        if x.type == "namespace_definition"
    ]
    classes = [x for x in root.named_children if x.type == "class_declaration"]
    if root.has_error or len(spaces) != 1 or len(classes) != 1:
        return []
    cls = classes[0]
    owner = spaces[0] + "\\" + src(cls.child_by_field_name("name"))
    return [
        Method(path, owner + "::" + src(n.child_by_field_name("name")), n)
        for n in body(cls)
        if n.type == "method_declaration"
    ]


def imports(m: Method) -> dict[str, str]:
    node = m.node
    while node.parent:
        node = node.parent
    names = {}
    for part in node.named_children:
        if part.type == "namespace_use_declaration":
            match = re.fullmatch(r"use\s+([\w\\]+)(?:\s+as\s+(\w+))?;", src(part))
            if match:
                full = match[1].strip("\\")
                names[match[2] or full.split("\\")[-1]] = full
    return names


def literal(value: str) -> str:
    return value[1:-1] if re.fullmatch(r"""(['"])[a-zA-Z0-9.:/_~-]+\1""", value) else ""


def constants(m: Method) -> dict[str, str]:
    parent = m.node.parent
    if not parent:
        return {}
    defs = {}
    for item in parent.named_children:
        if item.type == "const_declaration":
            for element in walk(item, "const_element"):
                if len(element.named_children) == 2:
                    name, v = element.named_children
                    defs["self::" + src(name)] = literal(src(v))
    return defs


def inside(node: Node, m: Method) -> bool:
    while node != m.node:
        if (
            node.type
            in {"anonymous_function", "arrow_function", "function_definition", "anonymous_class"}
            or not node.parent
        ):
            return False
        node = node.parent
    return True


def args(node: Node) -> list[str]:
    a = node.child_by_field_name("arguments")
    return [src(x) for x in a.named_children if x.type == "argument"] if a else []


def sites(m: Method) -> list[Site]:
    names = imports(m)
    result = []
    for n in walk(m.node, "member_call_expression", "scoped_call_expression"):
        verb = src(n.child_by_field_name("name")).lower()
        if verb not in {"post", "patch", "get", "put", "delete", "request"} or not inside(n, m):
            continue
        vals = args(n)
        if not vals:
            continue
        head = n
        chain = []
        while head.type == "member_call_expression":
            chain.append(src(head.child_by_field_name("name")))
            obj = head.child_by_field_name("object")
            if not obj:
                break
            head = obj
        if head.type == "scoped_call_expression":
            alias = src(head.child_by_field_name("scope"))
            if names.get(alias) != r"Illuminate\Support\Facades\Http":
                continue
            chain.append(src(head.child_by_field_name("name")))
            if verb == "request" or set(chain[1:]) - {
                "acceptJson",
                "withHeaders",
                "withToken",
                "connectTimeout",
                "timeout",
                "asJson",
            }:
                continue
            library = "Laravel Http"
        else:
            if not re.fullmatch(VAR, src(head)) or len(chain) != 1:
                continue
            params = m.node.child_by_field_name("parameters")
            if not params:
                continue
            typed = [
                x for x in params.named_children if src(x.child_by_field_name("name")) == src(head)
            ]
            if len(typed) != 1 or names.get(src(typed[0].child_by_field_name("type"))) not in {
                r"GuzzleHttp\Client",
                r"GuzzleHttp\ClientInterface",
            }:
                continue
            if re.search(re.escape(src(head)) + r"\s*=", src(m.node)):
                continue
            if verb == "request":
                verb = literal(vals.pop(0)).lower()
            if verb != "get" or not vals:
                continue
            library = "Guzzle"
        if re.search(r"::(?:fake|stubUrl|swap)\s*\(", src(m.node)):
            continue
        auth = (
            "Bearer supplied"
            if "withToken" in chain
            else (
                "Authorization header supplied"
                if "withHeaders" in chain
                and re.search(r"""['"]Authorization['"]\s*=>""", src(n), re.I)
                else "Authentication not established"
            )
        )
        result.append(
            Site(m, n, library, verb.upper(), vals[0], vals[1] if len(vals) > 1 else "", auth)
        )
    return result


def config_ref(key: str, files: dict[str, bytes]) -> str:
    namespace, _, field = key.partition(".")
    if not re.fullmatch(NAME, namespace) or not re.fullmatch(NAME, field):
        return ""
    paths = [
        k for k in files if k == f"config/{namespace}.php" or k.endswith(f"/config/{namespace}.php")
    ]
    if len(paths) != 1:
        return ""
    tree = Parser(PHP).parse(files[paths[0]]).root_node
    if tree.has_error:
        return ""
    matches = [
        x
        for x in walk(tree, "array_element_initializer")
        if len(x.named_children) == 2
        and literal(src(x.named_children[0])) == field
        and x.parent
        and x.parent.parent
        and x.parent.parent.type == "return_statement"
    ]
    if len(matches) != 1:
        return ""
    expr = matches[0].named_children[-1]
    env = re.fullmatch(
        r"""env\(['"]([A-Z_0-9]+)['"]\s*,\s*(['"][\w.-]+/[\w.-]+['"])\)""", src(expr)
    )
    if not env:
        return ""
    return (
        f"{paths[0]}:{expr.start_point.row + 1} config({key}) via {env[1]} "
        "with a two-segment default. Confirm overrides."
    )


def bind(site: Site, spec: ServiceSpec, files: dict[str, bytes]) -> Binding | None:
    addr = site.address
    value = literal(addr) or constants(site.transport).get(addr, "")
    config = re.fullmatch(
        r"""(['"]https://[\w./:-]+['"])\s*\.\s*config\(['"]([\w.]+)['"]\)\s*\.\s*(['"]/[\w/-]+['"])""",
        addr,
    )
    env = re.fullmatch(
        r"""env\(['"]([A-Z_0-9]+)['"]\)\s*\.\s*(['"]/[\w/-]+['"])(?:\s*\.\s*(\$this->\w+\[['"]\w+['"]\]))?""",
        addr,
    )
    matches = []
    for ep in spec.endpoints:
        if ep.method.upper() != site.verb:
            continue
        origins = servers(spec, ep)
        if len(origins) != 1:
            continue
        u = urlsplit(origins[0])
        if u.scheme != "https" or not u.hostname or u.username or u.query or u.fragment:
            continue
        path = origins[0].rstrip("/") + "/" + ep.path.lstrip("/")
        op = f"{site.verb} {ep.path}"
        if value and path == value:
            matches.append(
                Binding(
                    op, "literal", addr if addr.startswith("self::") else "literal target", site
                )
            )
        elif config:
            proof = config_ref(config[2], files)
            if proof and re.fullmatch(
                re.escape(literal(config[1])) + r"\{\w+\}/\{\w+\}" + re.escape(literal(config[3])),
                path,
            ):
                matches.append(Binding(op, "configured", proof, site))
        elif env:
            tail = literal(env[2])
            if (
                re.search(re.escape(tail) + (r"\{\w+\}" if env[3] else "") + "$", ep.path)
                and len(tail.strip("/")) >= 3
            ):
                matches.append(
                    Binding(
                        op, "candidate", f"{env[1]} + {tail} (origin and prefix unverified)", site
                    )
                )
    return matches[0] if len(matches) == 1 else None
