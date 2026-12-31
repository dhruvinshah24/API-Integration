"""Bounded observations, never proof of response conformance or storage success."""

import re

from tree_sitter import Node

from app.schemas.capability_map import CodeEvidenceRef, LaravelReceiver, RepositoryIndex
from app.services.analysis.lifecycle import body, compact, literal, src, walk


def response_facts(
    method: Node,
    call: Node,
    symbol: str,
    methods: dict[str, list[tuple[str, Node]]],
    index: RepositoryIndex,
    ev: CodeEvidenceRef,
    proof: LaravelReceiver | None,
) -> list[str]:
    observations: list[str] = []
    assignments = [
        n
        for n in walk(method, "assignment_expression")
        if n.start_byte < call.start_byte and n.end_byte >= call.end_byte
    ]
    if len(assignments) != 1:
        return []
    binding = assignments[0]
    variable = src(binding.child_by_field_name("left"))
    if not re.fullmatch(r"\$\w+", variable):
        return []
    if proof and proof.callback_offset is not None:
        links = [
            x
            for x in index.callback_links
            if x.path == ev.file_path
            and x.site.value
            and x.site.value.offset == proof.callback_offset
            and x.status == "possible"
        ]
        if (
            len(links) != 1
            or not links[0].invocation
            or not (links[0].invocation.return_line or links[0].invocation.return_reference)
        ):
            return []
    data = ""
    dto = ""
    result = ""
    for statement in body(method):
        if statement.end_byte <= binding.end_byte:
            continue
        if statement.start_byte < binding.start_byte:
            if any(
                not list(walk(c, "throw_expression"))
                or list(walk(c, "assignment_expression", "return_statement"))
                for c in walk(statement, "catch_clause")
            ):
                return []
            continue
        text = compact(statement)
        at = f"{ev.file_path}:{statement.start_point.row + 1}"
        if re.match(r"if\(!" + re.escape(variable) + r"->successful\(\)\)\{throw", text):
            observations.append(f"{at} rejects unsuccessful HTTP responses (2xx range only).")
        elif match := re.fullmatch(r"(\$\w+)=" + re.escape(variable) + r"->json\(\);", text):
            data = match[1]
            observations.append(f"{at} decodes JSON.")
        elif data and text.startswith("if(!is_array(" + data + ")") and "{throw" in text:
            keys = [
                literal(n.named_children[-1])
                for n in walk(statement, "subscript_expression")
                if src(n.named_children[0]) == data
            ]
            for key in sorted(set(keys)):
                if key and f"!is_array({data}['{key}'])" in text:
                    observations.append(f"{at} checks the {key} array, not its full schema.")
        elif data and (
            match := re.fullmatch(r"(\$\w+)=\w+::(\w+)\(" + re.escape(data) + r"\);", text)
        ):
            possible = [
                e.target
                for e in index.edges
                if e.source == symbol
                and e.kind == "typed_call"
                and e.line == statement.start_point.row + 1
                and e.target.endswith("::" + match[2])
            ]
            if len(possible) != 1 or len(methods.get(possible[0], [])) != 1:
                break
            dto = possible[0]
            result = match[1]
            file, fn = methods[dto][0]
            observations.append(
                f"{at} passes decoded data to {dto} ({file}:{fn.start_point.row + 1})."
            )
            fields = [
                literal(x.named_children[0])
                for n in walk(fn, "scoped_call_expression")
                if src(n.child_by_field_name("scope")) == "self"
                for x in walk(n, "argument")
                if len(x.named_children) == 1 and literal(x.named_children[0])
            ]
            if fields:
                observations.append(
                    "DTO helper column arguments (review optional values): "
                    + ", ".join(dict.fromkeys(fields[:20]))
                )
        elif result and text == "return" + result + ";":
            break
        elif result and text.startswith("if(" + result + "->") and "===[]){throw" in text:
            observations.append(f"{at} rejects an empty result collection.")
        else:
            return observations
    else:
        return observations
    if not proof or not dto:
        return observations
    for trail in proof.entries:
        edge = trail[-1]
        if edge.target != symbol or len(methods.get(edge.source, [])) != 1:
            continue
        path, caller = methods[edge.source][0]
        writes = [
            n
            for n in walk(caller, "assignment_expression")
            if n.start_point.row + 1 == edge.line
            and compact(n.named_children[-1]).endswith("->" + symbol.split("::")[-1] + "()")
        ]
        if len(writes) != 1:
            continue
        name = src(writes[0].named_children[0])
        if not re.fullmatch(r"\$\w+", name):
            continue
        for loop in walk(caller, "foreach_statement"):
            if loop.start_byte <= writes[0].end_byte or not compact(loop).startswith(
                "foreach(" + name + "->"
            ):
                continue
            if any(
                writes[0].end_byte <= n.start_byte < loop.start_byte and src(n) == name
                for n in walk(caller, "variable_name")
            ):
                continue
            for write in walk(loop, "member_call_expression"):
                match = re.fullmatch(
                    r"(\w+)::query\(\)->updateOrCreate\(\['(\w+)'=>\$(\w+)->.*?\],\$\3->(\w+)\(\),?\)",
                    compact(write),
                )
                if match and "as$" + match[3] + ")" in compact(loop):
                    observations.append(
                        f"{path}:{write.start_point.row + 1} {match[1]} "
                        f"updateOrCreate keyed by {match[2]} via {match[4]}(). "
                        "Check partial saves, stale rows and other writers."
                    )
            for delete in walk(caller, "member_call_expression"):
                if (
                    delete.start_byte > loop.end_byte
                    and src(delete.child_by_field_name("name")) == "delete"
                ):
                    observations.append(
                        f"{path}:{delete.start_point.row + 1} separate delete site. "
                        "Verify pruning scope and failure behavior."
                    )
    return list(dict.fromkeys(observations))[:16]
