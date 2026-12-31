"""Closed PHP repair recipes. No provider text is interpolated as code."""

from __future__ import annotations

import re
from typing import Any

from tree_sitter import Parser

from app.schemas.capability_map import RequestObservation
from app.schemas.structured_patch import PatchHunk
from app.services.analysis.lifecycle import PHP, walk

_IDENTIFIER = re.compile(r"[A-Za-z_][a-zA-Z0-9_]{0,79}")
_TYPES = {
    "integer": "is_int",
    "boolean": "is_bool",
    "string": "is_string",
    "array": "is_array",
    "number": "is_numeric",
    "object": "is_object",
}


def require(test: object, message: str) -> None:
    if not test:
        raise ValueError(message)


def _valid(variable: str, key: str, schema: dict[str, Any]) -> str:
    require(_IDENTIFIER.fullmatch(key), "Unsupported property")
    kind = str(schema.get("type"))
    require(kind in _TYPES, "Unresolved property type")
    field = f"{variable}->{key}"
    rule = f"!{_TYPES[kind]}({field})"
    if schema.get("nullable"):
        rule = f"({field} !== null && {rule})"
    return f"!property_exists({variable}, '{key}') || {rule}"


def _guard(var: str, conditions: list[str], prefix: str) -> list[str]:
    return [
        prefix + "if (!is_object(" + var + ")",
        *[prefix + "    || " + line for line in conditions],
        prefix + ") {",
        prefix + "    throw new \\UnexpectedValueException('Invalid provider response.');",
        prefix + "}",
    ]


def _flat_rows(body: str) -> tuple[str, str, list[str]] | None:
    """Recognize an offset built by counting object properties instead of records."""
    counter = re.search(r"if\s*\(\s*(\$\w+)\s*==\s*\d+\s*\)", body)
    if not counter:
        return None
    store = re.search(r"(\$\w+)\[(\$\w+)\]\[(\$\w+)\]\s*=\s*(\$\w+)->(\$\w+)\s*;", body)
    if not store:
        return None
    dest, index, key, row, prop = store.groups()
    position = counter[1]
    compact = re.sub(r"\s+", "", re.sub(r"(?m)^\s*//.*$", "", body))
    require(
        key == prop
        and f"foreach({row}as{key}=>" in compact
        and f"{position}++;if(" in compact
        and re.sub(r"\s+", "", counter[0]) + "{" + index + "++;" + position + "=0;}" in compact,
        "Unverified row boundary",
    )
    fields = sorted(set(re.findall(re.escape(dest) + r"\[\$\w+\]\['(\w+)'\]", body)))
    require(fields and body.count(counter[0]) == 1, "Ambiguous collection consumer")
    return counter[0], f"if ({position} == count((array) {row}))", fields


def render(
    raw: bytes,
    start: int,
    end: int,
    site: RequestObservation,
    member: str | None,
    schema: dict[str, Any],
    *,
    encode: bool,
    observed: frozenset[str],
) -> list[PatchHunk]:
    """Refuse ambiguous syntax and additional fixes without a failing probe."""
    text = raw.decode()
    tree = Parser(PHP).parse(raw)
    matches = [
        n
        for n in walk(tree.root_node, "method_declaration")
        if n.type == "method_declaration"
        and n.start_point.row + 1 == start
        and n.end_point.row + 1 == end
    ]
    require(not tree.root_node.has_error and len(matches) == 1, "Method declaration mismatch")
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    method = "".join(lines[start - 1 : end])
    patches = []

    def edit(line: int, old: str, new: str) -> None:
        require(
            start < line < end
            and old in "".join(lines[line - 1 : end])
            and old in method
            and text.count(old) == 1,
            "Stale or ambiguous method context",
        )
        patches.append(PatchHunk(search_block=old, replace_block=new))

    if encode:
        require("query" in observed and site.url_inputs, "Missing pre-fix query evidence")
        if not site.url_inputs:
            raise ValueError("Missing URL evidence")
        at = site.url_inputs.evidence[1].line_start
        old = lines[at - 1].strip()
        token = re.fullmatch(
            r"(\$\w+)\s*=\s*(?:htmlentities|htmlspecialchars)\(\s*\1(?:,\s*(?:ENT_QUOTES|'UTF-8'|false))*\);",
            old,
        )
        if not token:
            raise ValueError("Unrecognized encoding expression")
        variable = token[1]
        require(
            len(re.findall(re.escape(variable) + r"\b", method)) == 4, "Input reused outside URL"
        )
        pad = lines[at - 1][: lines[at - 1].index(old)]
        edit(
            at,
            old,
            newline.join(
                [
                    f"if (!is_string({variable})) {{",
                    pad + "    throw new \\InvalidArgumentException('Expected a string query.');",
                    pad + "}",
                    pad + f"{variable} = rawurlencode({variable});",
                ]
            ),
        )
    if not member:
        return patches
    require("response" in observed, "Missing pre-fix response evidence")
    line = site.evidence[0].line_start
    lhs = re.fullmatch(r"(\$\w+)\s*=\s*curl_exec\(\s*(\$\w+)\s*\);", lines[line - 1].strip())
    if not lhs:
        raise ValueError("No verified dispatch")
    output, handle = lhs.groups()
    require("$iapStatus" not in method and "$iapRow" not in method, "Variable collision")
    props = schema["properties"]
    conditions = [_valid(output, k, props[k]) for k in schema["required"]]
    before = lines[line : line + 2]
    pad = before[0][: len(before[0]) - len(before[0].lstrip())]
    block = [
        f"$iapStatus = curl_getinfo({handle}, CURLINFO_HTTP_CODE);",
        before[0].strip(),
        f"if ({output} === false || $iapStatus !== 200) {{",
        "    throw new \\RuntimeException('Provider request failed.');",
        "}",
        before[1].strip(),
        *_guard(output, conditions, ""),
    ]
    grouping = _flat_rows(method)
    if grouping:
        require("row_boundary" in observed, "Separate row-boundary reproduction required")
        old, replacement, fields = grouping
        row_schema = props[member]["items"]
        require(
            row_schema.get("type") == "object" and set(fields) <= set(row_schema["required"]),
            "Unknown consumer fields",
        )
        checks = [_valid("$iapRow", k, row_schema["properties"][k]) for k in fields]
        block += [
            f"foreach ({output}->{member} as $iapRow) {{",
            *_guard("$iapRow", checks, "    "),
            "}",
        ]
        offset = next(i for i in range(start, end) if old in lines[i - 1])
        edit(offset, old, replacement)
        # Do not leave a hard-coded field count in a directly preceding comment.
        pos = offset - 2
        while pos > start and not lines[pos].strip():
            pos -= 1
        comment = lines[pos]
        if re.fullmatch(r"\s*//\s*\d+\s+is the number of fields.*", comment.strip(), re.I):
            edit(pos + 1, comment, "")
    elif props[member].get("items", {}).get("type") == "object":
        raise ValueError("Object collection requires verified field consumers")
    edit(line + 1, "".join(before), "".join(pad + s + newline for s in block))
    if re.search(r"\bfinally\s*\{", method):
        require("masked_failure" in observed, "Unhandled finally semantics")
        nodes = [n for n in walk(matches[0], "try_statement") if n.type == "try_statement"]
        require(len(nodes) == 1, "Unexpected exception path")
        clauses = [n for n in nodes[0].named_children if n.type == "finally_clause"]
        require(
            len(clauses) == 1 and len(nodes[0].named_children) == 2, "Cannot rewrite catch clauses"
        )
        begin = nodes[0].start_point.row
        final = clauses[0].start_point.row
        finish = clauses[0].end_point.row
        require(
            lines[begin].strip() == "try{"
            and lines[final].strip() == "finally{"
            and lines[final - 1].strip() == lines[finish].strip() == "}"
            and finish == final + 3
            and lines[finish - 1].strip().startswith("return view(")
            and "::paginate(" in lines[final + 1]
            and not re.search(r"\b(return|goto|exit|yield)\b", "".join(lines[begin:final])),
            "Manual exception review required",
        )
        edit(begin + 1, lines[begin], "")
        tail = "".join(lines[final - 1 : finish + 1])
        edit(final, tail, "".join(lines[final + 1 : finish]))
    return patches
