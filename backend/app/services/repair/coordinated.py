"""Dependency-closed, offline method replacements with independent review pins.

No execution credentials, application writes, new files or schema changes. A
repository-specific recipe is a local review input, never model output.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

from tree_sitter import Parser

from app.schemas.structured_patch import ModifyFile, PatchHunk, StructuredPatchRequest
from app.services.analysis.framework_flow import methods
from app.services.analysis.lifecycle import PHP
from app.services.execution_git import ExecutionGit
from app.services.execution_patch import safe_php_path, validate_patches
from app.services.planning.framework_review import Task, read_context, review
from app.services.repair.candidate import Bundle, _ReadOnlyBlobs, canonical, digest
from app.services.repair.framework import Proposal
from app.services.repair.generate import require
from app.services.repair.isolation import materialize, read_snapshot
from app.services.repair.security import audit


@dataclass(frozen=True)
class Replacement:
    path: str
    method: str
    steps: tuple[str, ...]
    body: bytes


def closure(tasks: tuple[Task, ...], edits: tuple[Replacement, ...]) -> list[Task]:
    allowed = {task.plan.step_id: task for task in tasks}
    paths = {edit.path.casefold() for edit in edits}
    require(
        len(allowed) == len(tasks) and 2 <= len(edits) <= 4 and len(paths) == len(edits),
        "Duplicate or incomplete file group",
    )
    selected: set[str] = set()
    for edit in edits:
        require(
            safe_php_path(edit.path) and edit.steps and len(edit.steps) == len(set(edit.steps)),
            "Invalid file selection",
        )
        for sid in edit.steps:
            task = allowed.get(sid)
            if task is None:
                raise ValueError("Unknown step")
            site = task.binding.site.transport
            require(
                edit.path in task.plan.affected_files
                and (edit.path, edit.method) == (site.path, site.name),
                "Unverified method",
            )
            require(
                sid not in selected and set(task.plan.depends_on) <= selected,
                "Missing or reversed prerequisite",
            )
            selected.add(sid)
    return [allowed[sid] for edit in edits for sid in edit.steps]


def compose(
    b: Bundle, files: dict[str, bytes], pin: str, edits: tuple[Replacement, ...], dependency: bytes
) -> tuple[Proposal, dict[str, bytes]]:
    result = review(b, files, pin)
    require(not result.limits and bool(dependency), "Unverified group")
    selected = closure(result.tasks, edits)
    by_step = {task.plan.step_id: task for task in selected}
    scope = []
    outputs = {}
    patches = []
    for edit in edits:
        path = edit.path
        before = files[path]
        matches = [m for m in methods(path, before) if m.name == edit.method]
        require(len(matches) == 1, "Ambiguous symbol")
        node = matches[0].node.child_by_field_name("body")
        if not node or not edit.body.startswith(b"{") or not edit.body.endswith(b"}"):
            raise ValueError("Expected one method body")
        original = before[node.start_byte : node.end_byte]
        expected = before[: node.start_byte] + edit.body + before[node.end_byte :]
        parsed = [m for m in methods(path, expected) if m.name == edit.method]
        require(
            len(parsed) == 1
            and not Parser(PHP).parse(expected).root_node.has_error
            and before.count(original) == 1
            and original != edit.body,
            "Invalid replacement",
        )
        replaced = parsed[0].node.child_by_field_name("body")
        require(
            replaced
            and replaced.start_byte == node.start_byte
            and replaced.end_byte == node.start_byte + len(edit.body),
            "Escaped method body",
        )
        patch = ModifyFile(
            operation="modify",
            file_path=path,
            expected_before_sha256=digest(before),
            hunks=[PatchHunk(search_block=original.decode(), replace_block=edit.body.decode())],
        )
        for sid in edit.steps:
            task = by_step[sid]
            changes = validate_patches(
                cast(ExecutionGit, _ReadOnlyBlobs({path: before})),
                b.manifest,
                task.plan,
                [],
                StructuredPatchRequest(patches=[patch]),
                [],
            )
            require(
                changes == {path: expected} and not audit(before, expected),
                "Unexpected security delta",
            )
            scope.append(
                [edit.method, task.plan.model_dump(mode="json"), task.chain, task.blockers]
            )
        outputs[path] = expected
        patches.append(patch)
    request = StructuredPatchRequest(patches=list(patches)).model_dump_json().encode()
    return Proposal(
        pin,
        canonical(["offline-group-1", digest(dependency), scope]),
        request,
        tuple(sorted((k, digest(data)) for k, data in outputs.items())),
    ), outputs


def project(
    b: Bundle,
    root: Path,
    scratch: Path,
    pin: str,
    edits: tuple[Replacement, ...],
    dependency: bytes,
    candidate: Proposal,
    review_hash: str,
    *,
    rollback: Path | None = None,
) -> Path:
    require(
        candidate.fingerprint() == review_hash and candidate.binding == pin,
        "Unreviewed coordinated change",
    )
    require(
        not scratch.resolve().is_relative_to(root.resolve())
        and not scratch.is_symlink()
        and not scratch.is_junction(),
        "Unsafe scratch",
    )
    source = read_context(root, b.manifest)
    expected, outputs = compose(b, source, pin, edits, dependency)
    require(candidate == expected and read_context(root, b.manifest) == source, "Candidate drift")
    if rollback is not None:
        require(rollback.resolve().parent == scratch.resolve(), "Foreign projection")
        read_snapshot(rollback, dict(expected.after))
        outputs = {k: source[k] for k in outputs}
    return materialize(outputs, scratch)
