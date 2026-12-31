"""Check approved Git changes, then validate a scratch copy inside the PHP sandbox."""

from __future__ import annotations

import json
import re
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.logging import redact_string
from app.db.models import ServiceSpecification
from app.schemas.documentation import ServiceSpec
from app.schemas.execution_validation import ExecutionValidationResult, ValidationCheck
from app.schemas.structured_patch import PatchResult
from app.services.execution_git import ExecutionGit
from app.services.execution_patch import approved_file_requirements, safe_php_path
from app.services.execution_steps import (
    OpenStep,
    open_step,
    require_validated_dependencies,
    step_supporting_tests,
)
from app.services.execution_validation_record import get_validation, record_validation
from app.services.php_validation_sandbox import SCOPED_VALIDATION_POLICY, PhpValidationSandbox

_SINK = re.compile(
    r"(?i)\b(eval|exec|shell_exec|passthru|system|proc_open|popen|pcntl_exec|unserialize)\s*\("
)
_URL = re.compile(r"""https?://[^\s"'<>\\)\]}]+""", re.IGNORECASE)


def _origin(value: str) -> tuple[str, str, int] | None:
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or url.hostname is None or url.username is not None:
            return None
        return (url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80))
    except ValueError:
        return None


def _security_issue(before: str, after: str, origins: set[tuple[str, str, int]]) -> bool:
    new_lines = Counter(after.splitlines()) - Counter(before.splitlines())
    if any(redact_string(line) != line for line in new_lines):
        return True
    if Counter(_SINK.findall(after.lower())) - Counter(_SINK.findall(before.lower())):
        return True
    urls = Counter(_URL.findall(after)) - Counter(_URL.findall(before))
    return any(_origin(url) not in origins for url in urls)


def _changes(old: dict[str, str], new: dict[str, str]) -> set[str]:
    return {path for path in old.keys() | new.keys() if old.get(path) != new.get(path)}


def _metadata(git: ExecutionGit, commit: str) -> PatchResult:
    metadata = json.loads(git.run("show", "-s", "--format=%B", commit))
    metadata.pop("request_digest")
    return PatchResult.model_validate({**metadata, "step_commit": commit})


def _audit_scope(
    opened: OpenStep, patch: PatchResult, tree: dict[str, str]
) -> tuple[ValidationCheck, dict[str, str]]:
    git, step = opened.git, opened.step
    parent = git.parent(patch.step_commit)
    immediate = git.tree(parent)
    base = parent
    for attempt in range(patch.repair_attempt, 0, -1):
        ancestor = _metadata(git, base)
        if (ancestor.step_id, ancestor.baseline_commit, ancestor.repair_attempt) != (
            step.step_id,
            opened.baseline,
            attempt - 1,
        ):
            raise ConflictError("Repair ancestry does not match the approved step.")
        base = git.parent(base)
    previous = git.tree(base) if base != parent else immediate
    proposals = approved_file_requirements(step, opened.draft.proposed_file_changes)
    approved = set(step.affected_files)
    tests = {
        (test.file_path, test.action)
        for test in step_supporting_tests(opened.draft, step.step_id)
    }
    changed = _changes(previous, tree) | _changes(immediate, tree)
    invalid = sorted(
        path
        for path in changed
        if not safe_php_path(path)
        or path not in tree
        or (
            (path, "modify" if path in previous else "create") not in proposals
            and (path, "modify" if path in previous else "create") not in tests
            and not (path in previous and path in approved)
        )
    )
    if (
        _changes(immediate, tree) != set(patch.changed_files)
        or invalid
        or not changed
        or not {path for path, _ in tests} <= tree.keys()
    ):
        return ValidationCheck(kind="scope", status="failed", code="scope_mismatch"), previous
    return ValidationCheck(
        kind="scope", status="passed", code="ok", files=sorted(changed)
    ), previous


def _materialize(
    root: Path, git: ExecutionGit, tree: dict[str, str], settings: Settings
) -> list[str]:
    paths = sorted(path for path in tree if safe_php_path(path))
    if len(paths) > settings.max_repo_extracted_files:
        raise ConflictError("The validation snapshot exceeds its file limit.")
    total = 0
    for path in paths:
        target = root / path
        if not target.resolve().is_relative_to(root):
            raise ConflictError("The validation snapshot path is outside its scratch directory.")
        contents = git.blob(tree[path])
        total += len(contents)
        if (
            len(contents) > settings.max_repo_single_file_bytes
            or total > settings.max_repo_total_uncompressed_bytes
        ):
            raise ConflictError("The validation snapshot exceeds its byte limit.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(contents)
        target.chmod(0o644)
    # Only the image uses this manifest, as bounded data for dependency compatibility.
    if "composer.json" in tree:
        manifest = git.blob(tree["composer.json"])
        if (
            len(manifest) > settings.max_repo_single_file_bytes
            or total + len(manifest) > settings.max_repo_total_uncompressed_bytes
        ):
            raise ConflictError("The validation snapshot exceeds its byte limit.")
        (root / "composer.json").write_bytes(manifest)
        (root / "composer.json").chmod(0o644)
    return paths


def validate_execution_step(
    db: Session,
    settings: Settings,
    *,
    workspace_id: UUID,
    case_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    step_id: str,
) -> ExecutionValidationResult:
    opened = open_step(
        db,
        settings,
        workspace_id=workspace_id,
        case_id=case_id,
        run_id=run_id,
        actor_id=actor_id,
        step_id=step_id,
    )
    git = opened.git
    commit = git.ref(opened.ref)
    if not commit:
        raise ConflictError("Apply the approved step before validation.")
    git.run("merge-base", "--is-ancestor", opened.baseline, commit)
    git.run("merge-base", "--is-ancestor", commit, opened.head)
    patch = _metadata(git, commit)
    if patch.step_id != step_id or patch.baseline_commit != opened.baseline:
        raise ConflictError("The Git step does not match the approved execution.")
    # A historical receipt can be replayed off the head. Revalidation on the head
    # writes a separate receipt under the current policy without changing Git code.
    supporting_tests = step_supporting_tests(opened.draft, step_id)
    existing = get_validation(
        git, commit, current_only=commit == opened.head, scoped_tests=bool(supporting_tests)
    )
    if existing:
        return existing.model_copy(update={"replayed": True})
    require_validated_dependencies(opened, at_commit=commit)

    spec_row = db.get(ServiceSpecification, opened.inputs.plan.service_spec_id)
    if spec_row is None:
        raise ConflictError("The approved service specification is unavailable.")
    spec = ServiceSpec.model_validate(spec_row.spec_json)
    origins = {origin for item in spec.base_urls if (origin := _origin(item.url)) is not None}
    tree = git.tree(commit)
    scope, previous = _audit_scope(opened, patch, tree)
    checks = [scope]
    if scope.status == "passed":
        flagged = []
        for path in scope.files:
            old = git.blob(previous[path]).decode("utf-8") if path in previous else ""
            new = git.blob(tree[path]).decode("utf-8")
            if _security_issue(old, new, origins):
                flagged.append(path)
        checks.append(
            ValidationCheck(
                kind="security",
                status="failed" if flagged else "passed",
                code="unsafe_diff" if flagged else "ok",
                files=flagged,
            )
        )
        if not flagged:
            container = PhpValidationSandbox(settings)
            test_symbols = [
                f"{test.test_class}::{method}"
                for test in supporting_tests
                for method in test.test_methods
            ]
            with tempfile.TemporaryDirectory(prefix="iap-php-validation-") as tmp:
                root = Path(tmp).resolve()
                root.chmod(0o755)
                paths = _materialize(root, git, tree, settings)
                checks.append(container.check(root, "lint", scope.files))
                if checks[-1].status == "passed":
                    if test_symbols:
                        checks.append(
                            container.check(root, "static", scope.files, test_symbols=test_symbols)
                        )
                    else:
                        checks.append(container.check(root, "static", scope.files))
                if checks[-1].status == "passed":
                    if any(
                        path.startswith("tests/") and path.endswith("Test.php") for path in paths
                    ):
                        if test_symbols:
                            checks.append(
                                container.check(root, "tests", [], test_symbols=test_symbols)
                            )
                        else:
                            checks.append(container.check(root, "tests", []))
                    else:
                        checks.append(
                            ValidationCheck(kind="tests", status="skipped", code="no_offline_tests")
                        )
    result = ExecutionValidationResult(
        step_id=step_id,
        step_commit=commit,
        status=(
            "error"
            if any(item.status == "error" for item in checks)
            else "failed"
            if any(item.status == "failed" for item in checks)
            else "passed"
        ),
        repair_attempt=patch.repair_attempt,
        checks=checks,
        policy=SCOPED_VALIDATION_POLICY if supporting_tests else None,
    )
    if result.status != "error":
        record_validation(git, result, scoped_tests=bool(supporting_tests))
    return result
