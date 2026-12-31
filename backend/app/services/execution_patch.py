"""Validate approved file scope and build a complete change set before Git publication."""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath, PureWindowsPath

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.schemas.ai import PlanStepDraft, ProposedFileChangeDraft, SupportingTestScope
from app.schemas.capability_map import is_phpunit_test_path
from app.schemas.structured_patch import CreateFile, ReuseFinding, StructuredPatchRequest
from app.services.execution_git import ExecutionGit

_SENSITIVE_PART = re.compile(r"(?i)(?:^|[._-])(?:secret|credentials?|password|token)(?:[._-]|$)")
_PHPUNIT_TEST_PATH = re.compile(
    r"tests/(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*Test\.php", re.ASCII
)


def safe_php_path(path: str) -> bool:
    return path.lower().endswith(".php") and all(
        part
        and not part.startswith(".")
        and not part.endswith((".", " "))
        and not PureWindowsPath(part).is_reserved()
        and part.casefold() not in {"vendor", "node_modules"}
        and not _SENSITIVE_PART.search(part)
        and not re.search(r'[<>:"|?*\\\x00-\x1f\x7f]', part)
        for part in path.split("/")
    )


def _check_text(text: str) -> None:
    if "\0" in text or redact_string(text) != text:
        raise ValidationDomainError("Patch contains unsafe text or potential credentials.")


def validate_supporting_test_path(scope: SupportingTestScope, paths: set[str]) -> None:
    path = scope.file_path
    if not safe_php_path(path) or not _PHPUNIT_TEST_PATH.fullmatch(path):
        raise ValidationDomainError("Supporting tests must use a safe PHPUnit test path.")
    expected_class = "Tests\\" + path.removeprefix("tests/").removesuffix(".php").replace("/", "\\")
    class_matches = (
        scope.test_class == expected_class
        if scope.action == "create"
        else bool(re.fullmatch(r"(?:[A-Za-z_]\w*\\)*[A-Za-z_]\w*", scope.test_class, re.ASCII))
        and scope.test_class.split("\\")[-1] == PurePosixPath(path).stem
    )
    if not class_matches or any(
        not re.fullmatch(r"test[A-Za-z0-9_]{1,116}", method) for method in scope.test_methods
    ) or len({m.casefold() for m in scope.test_methods}) != len(scope.test_methods) or (
        set(scope.acceptance_by_method) != set(scope.test_methods)
        or any(not value.strip() for value in scope.acceptance_by_method.values())
    ):
        raise ValidationDomainError("Supporting test class or methods do not match PHPUnit scope.")
    for text in (scope.reason, *scope.acceptance_by_method.values()):
        _check_text(text)
    if scope.action == "modify":
        if path not in paths:
            raise ValidationDomainError("Supporting test file does not exist in the snapshot.")
        return
    folded = path.casefold()
    for peer in paths:
        name = peer.casefold()
        if folded == name or folded.startswith(name + "/") or name.startswith(folded + "/"):
            raise ValidationDomainError("Supporting test path conflicts with the snapshot.")
        if any(
            str(a).casefold() == str(b).casefold() and a != b
            for a in PurePosixPath(path).parents for b in PurePosixPath(peer).parents
        ):
            raise ValidationDomainError("Supporting test directory casing conflicts.")


def approved_file_requirements(
    step: PlanStepDraft, proposals: list[ProposedFileChangeDraft]
) -> dict[tuple[str, str], set[str]]:
    scoped: dict[tuple[str, str], set[str]] = {}
    for item in proposals:
        requirements = set(item.requirement_ids)
        if requirements.issubset(step.target_requirement_ids):
            scoped.setdefault((item.file_path, item.action), set()).update(requirements)
    return scoped


def validate_patches(
    git: ExecutionGit,
    tree: dict[str, str],
    step: PlanStepDraft,
    proposals: list[ProposedFileChangeDraft],
    request: StructuredPatchRequest,
    reuse: list[ReuseFinding],
    *,
    supporting_tests: tuple[SupportingTestScope, ...] = (),
    baseline_paths: set[str] | None = None,
) -> dict[str, bytes]:
    allowed = set(step.affected_files)
    scoped_proposals = approved_file_requirements(step, proposals)
    must_extend = {
        finding.requirement_id for finding in reuse if finding.action == "extend_existing"
    }
    changes: dict[str, bytes] = {}
    occupied = {path.casefold() for path in tree}
    test_paths = {scope.file_path: scope for scope in supporting_tests}
    approved_snapshot = baseline_paths if baseline_paths is not None else set(tree)
    for scope in supporting_tests:
        validate_supporting_test_path(scope, approved_snapshot)
        if scope.requirement_id not in step.target_requirement_ids or scope.file_path in allowed:
            raise ValidationDomainError("Supporting test scope is unrelated to the approved step.")
    if not test_paths.keys() <= (tree.keys() | {patch.file_path for patch in request.patches}):
        raise ValidationDomainError("The approved supporting test file is missing from the step.")
    for patch in request.patches:
        path = patch.file_path
        test_scope = test_paths.get(path)
        permitted = (path, patch.operation) in scoped_proposals
        if test_scope:
            allowed_action = "modify" if request.repair_of and path in tree else test_scope.action
            if patch.operation != allowed_action:
                raise ValidationDomainError("Patch action differs from approved test scope.")
        if not safe_php_path(path) or (path not in allowed and not permitted and not test_scope):
            raise ValidationDomainError("Patch path is outside the approved PHP file scope.")
        if path in changes:
            raise ValidationDomainError("A patch request may change each file only once.")
        if isinstance(patch, CreateFile):
            if is_phpunit_test_path(path) and test_scope is None:
                raise ValidationDomainError("New PHPUnit files require approved test scope.")
            if not (permitted or test_scope):
                raise ValidationDomainError("File creation must be explicit in the approved plan.")
            folded = path.casefold()
            if folded in occupied or any(
                item.startswith(folded + "/") or folded.startswith(item + "/") for item in occupied
            ):
                raise ValidationDomainError("New file conflicts with the current Git tree.")
            if must_extend & scoped_proposals.get((path, "create"), set()):
                raise ValidationDomainError("Extend the existing integration client for this step.")
            if any(
                str(parent).casefold() == str(existing_parent).casefold()
                and parent != existing_parent
                for current in (*tree, *changes)
                for existing_parent in PurePosixPath(current).parents
                for parent in PurePosixPath(path).parents
            ):
                raise ValidationDomainError("New file conflicts with a directory's casing.")
            _check_text(patch.content)
            changes[path] = patch.content.encode()
            occupied.add(folded)
            continue
        oid = tree.get(path)
        if oid is None:
            raise ValidationDomainError("The approved file does not exist in the current tree.")
        before = git.blob(oid)
        if hashlib.sha256(before).hexdigest() != patch.expected_before_sha256:
            raise ValidationDomainError(
                "The current file hash differs from the patch precondition."
            )
        try:
            updated = before.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationDomainError("Only UTF-8 PHP files can be edited.") from exc
        for hunk in patch.hunks:
            _check_text(hunk.search_block)
            _check_text(hunk.replace_block)
            offset = updated.find(hunk.search_block)
            if offset < 0 or updated.find(hunk.search_block, offset + 1) >= 0:
                raise ValidationDomainError("Each search block must match exactly once.")
            updated = (
                updated[:offset] + hunk.replace_block + updated[offset + len(hunk.search_block) :]
            )
        _check_text(updated)
        data = updated.encode()
        if data == before or len(data) > 1_048_576:
            raise ValidationDomainError("The file change is empty or exceeds the size limit.")
        changes[path] = data
    return changes
