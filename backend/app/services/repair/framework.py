"""Review-only response guard recipes. No execution service or approval mutation."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from tree_sitter import Parser

from app.schemas.structured_patch import ModifyFile, PatchHunk, StructuredPatchRequest
from app.services.analysis.consumer_trace import ok_schema
from app.services.analysis.lifecycle import PHP, src
from app.services.execution_git import ExecutionGit
from app.services.execution_patch import safe_php_path, validate_patches
from app.services.planning.framework_review import Task, read_context, review
from app.services.repair.candidate import Bundle, _ReadOnlyBlobs, canonical, digest
from app.services.repair.generate import require
from app.services.repair.isolation import materialize, read_snapshot
from app.services.repair.security import audit


@dataclass(frozen=True)
class Proposal:
    binding: str
    plan: bytes
    request: bytes
    after: tuple[tuple[str, str], ...]

    def fingerprint(self) -> str:
        return digest(
            canonical([self.binding, digest(self.plan), digest(self.request), self.after])
        )


def guard(task: Task, schema: dict[str, object], data: bytes) -> PatchHunk:
    e = task.evidence
    require(
        e.kind in {"invalid_page", "unguarded_fields"}
        and task.binding.site.verb == "GET"
        and task.binding.certainty in {"literal", "configured"}
        and not task.plan.depends_on
        and task.plan.affected_files == [e.method.path],
        "Manual design required",
    )
    stmt = e.node.parent
    if not stmt or stmt.type != "expression_statement":
        raise ValueError("No matching assignment")
    line = stmt.start_point.row
    original = data.decode().splitlines(keepends=True)[line]
    require(original.strip() == src(stmt), "Ambiguous or multiline assignment")
    indent = original[: len(original) - len(original.lstrip())]
    lhs = src(e.node.child_by_field_name("left"))
    rhs = src(e.node.child_by_field_name("right"))
    guzzle = task.binding.site.library == "Guzzle"
    match = re.fullmatch(
        r"json_decode\(\(string\)(\$\w+)->getBody\(\),true\)"
        if guzzle
        else r"(\$\w+)->(?:throw\(\)->)?json\(\)",
        re.sub(r"\s+", "", rhs),
    )
    if match is None or match[1] == lhs:
        raise ValueError("Unsupported decode")
    handle = match[1]
    require(
        not re.search(r"\b(?:catch\s*\(\s*\\?Throwable|finally)\b", src(e.method.node)),
        "Exception review required",
    )
    cond = [handle + ("->getStatusCode()" if guzzle else "->status()") + " !== 200"]
    if e.kind == "invalid_page":
        require(not guzzle and schema.get("type") == "array", "Need exact array contract")
        cond.extend([f"!is_array({lhs})", f"!is_array(json_decode({handle}->body()))"])
    else:
        props = schema.get("properties")
        required = schema.get("required")
        if not isinstance(props, dict) or not isinstance(required, list) or not e.fields:
            raise ValueError("Missing property evidence")
        cond.append(f"!is_array({lhs})")
        for k in e.fields:
            require(
                re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]{0,79}", k) and k in required,
                "Unsupported field",
            )
            prop = props[k]
            predicate = {"string": "is_string", "integer": "is_int", "boolean": "is_bool"}.get(
                prop.get("type", "")
            )
            require(
                predicate and not set(prop) & {"allOf", "anyOf", "oneOf", "$ref", "not", "enum"},
                "Unsupported field schema",
            )
            term = f"{lhs}['{k}']"
            cond.append(f"!array_key_exists('{k}', {lhs})")
            check = f"!{predicate}({term})"
            cond.append(f"({term} !== null && {check})" if prop.get("nullable") else check)
    nl = "\r\n" if original.endswith("\r\n") else "\n"
    rows = [
        "if (" + cond[0],
        *["    || " + x for x in cond[1:]],
        ") {",
        r"    throw new \UnexpectedValueException('Invalid provider response.');",
        "}",
    ]
    require(original.endswith(nl) and data.count(original.encode()) == 1, "Unstable context")
    return PatchHunk(
        search_block=original, replace_block=original + "".join(indent + x + nl for x in rows)
    )


def assemble(
    b: Bundle, files: dict[str, bytes], pin: str, requirements: tuple[str, ...]
) -> tuple[Proposal, dict[str, bytes]]:
    checks = review(b, files, pin)
    require(
        0 < len(requirements) <= 4
        and len(set(requirements)) == len(requirements)
        and not checks.limits,
        "Invalid or incomplete selection",
    )
    by_id = {x.plan.target_requirement_ids[0]: x for x in checks.tasks}
    patches = []
    scopes = []
    changes = {}
    for rid in requirements:
        if rid not in by_id:
            raise ValueError("No confirmed defect evidence")
        task = by_id[rid]
        method = task.evidence.method
        path = method.path
        require(safe_php_path(path) and path not in changes, "Ambiguous write scope")
        (ep,) = [
            ep
            for ep in b.spec.endpoints
            if ep.method.upper() + " " + ep.path == task.binding.operation
        ]
        before = files[path]
        hunk = guard(task, ok_schema(ep), before)
        patch = ModifyFile(
            operation="modify", file_path=path, expected_before_sha256=digest(before), hunks=[hunk]
        )
        request = StructuredPatchRequest(patches=[patch])
        result = validate_patches(
            cast(ExecutionGit, _ReadOnlyBlobs({path: before})),
            b.manifest,
            task.plan,
            [],
            request,
            [],
        )
        after = result[path]
        require(
            set(result) == {path}
            and not audit(before, after)
            and not Parser(PHP).parse(after).root_node.has_error,
            "Patch integrity or security failure",
        )
        start, end = method.node.start_byte, method.node.end_byte
        require(after.startswith(before[:start]) and after.endswith(before[end:]), "Outside method")
        scopes.append([task.plan.model_dump(mode="json"), method.cite(), task.chain, task.blockers])
        patches.append(patch)
        changes[path] = after
    proposal = Proposal(
        pin,
        canonical(scopes),
        StructuredPatchRequest(patches=list(patches)).model_dump_json().encode(),
        tuple(sorted((k, digest(data)) for k, data in changes.items())),
    )
    return proposal, changes


def rehearse(
    b: Bundle, source: Path, scratch: Path, pin: str, proposal: Proposal, reviewed_hash: str
) -> Path:
    require(not scratch.resolve().is_relative_to(source.resolve()), "Unsafe destination")
    require(
        proposal.binding == pin and proposal.fingerprint() == reviewed_hash, "Unreviewed candidate"
    )
    files = read_context(source, b.manifest)
    selection = tuple(x[0]["target_requirement_ids"][0] for x in json.loads(proposal.plan))
    expected, changes = assemble(b, files, pin, selection)
    require(proposal == expected, "Unexpected changes")
    # Only eligible edited PHP files enter this private projection. The whole source
    # is still pinned and checked, including non-editable composer and CI metadata.
    require(read_context(source, b.manifest) == files, "Source drift")
    return materialize(changes, scratch)


def restore(
    b: Bundle, source: Path, edited: Path, scratch: Path, proposal: Proposal, reviewed_hash: str
) -> Path:
    require(
        proposal.fingerprint() == reviewed_hash
        and proposal.binding == b.binding()
        and not any(scratch.resolve().is_relative_to(x.resolve()) for x in [source, edited]),
        "Unsafe restore",
    )
    files = read_context(source, b.manifest)
    read_snapshot(edited, dict(proposal.after))
    return materialize({k: files[k] for k, _ in proposal.after}, scratch)
