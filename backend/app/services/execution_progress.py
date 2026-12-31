"""Workspace-scoped, read-only progress for the execution monitor."""

import json
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.core.logging import redact_string
from app.db.models import ExecutionRun, IntegrationCase, IntegrationPlan
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.execution import (
    ExecutionPreflightBlocker,
    ExecutionProgress,
    ExecutionStepProgress,
)
from app.services.execution import ExecutionService, PreflightError
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, ExecutionGit
from app.services.execution_steps import step_ref, step_supporting_tests
from app.services.execution_validation_record import get_validation, validation_ref
from app.services.execution_workspace import execution_parent
from app.services.storage.service import StorageService


def read_execution_progress(
    db: Session, settings: Settings, workspace_id: UUID, case_id: UUID, run_id: UUID
) -> ExecutionProgress:
    execution = ExecutionService(db, settings)
    run = execution.get(workspace_id, case_id, run_id, lock_for_read=True)
    case = db.get(IntegrationCase, case_id)
    plan = db.get(IntegrationPlan, run.plan_id)
    if case is None or plan is None or plan.case_id != case_id or plan.workspace_id != workspace_id:
        raise NotFoundError("The execution plan was not found.")
    blocker = None
    if run.status == "initialized":
        try:
            execution.recheck_initialized_inputs(case, run)
        except PreflightError as exc:
            blocker = ExecutionPreflightBlocker(
                error_code=exc.error_code, detail=redact_string(exc.message)
            )

    fresh = run.status == "initialized" and blocker is None
    empty = ExecutionProgress(
        head_commit=None,
        steps=[],
        inputs_current=fresh,
        can_apply_next_step=fresh,
        preflight_blocker=blocker,
    )
    if run.status in {"initializing", "failed"} or run.cleaned_at is not None:
        return empty
    try:
        history = _read_git_progress(settings, run, plan)
    except (ConflictError, ValidationDomainError, OSError):
        if blocker is not None:
            return empty
        raise
    if history is None:
        return empty
    baseline, head, steps = history
    return ExecutionProgress(
        head_commit=head,
        steps=steps,
        inputs_current=fresh,
        can_apply_next_step=fresh
        and (
            head == baseline
            or any(
                step.commit == head
                and step.validation is not None
                and step.validation.status == "passed"
                and step.validation.step_id == step.step_id
                for step in steps
            )
        ),
        preflight_blocker=blocker,
    )


def _read_git_progress(
    settings: Settings, run: ExecutionRun, plan: IntegrationPlan
) -> tuple[str, str, list[ExecutionStepProgress]] | None:
    storage = StorageService(settings.storage_root)
    parent = execution_parent(storage, run.workspace_id)
    directory = storage.resolve_safe_path(f"workspaces/{run.workspace_id}/executions/{run.id}/git")
    if directory != parent / str(run.id) / "git":
        raise ConflictError("The execution workspace path is invalid.")
    if not directory.exists():
        return None
    git = ExecutionGit(directory)
    refs = {}
    for line in git.run(
        "for-each-ref",
        "--format=%(objectname) %(refname)",
        BASELINE_REF,
        EXECUTION_REF,
        "refs/iap/steps",
    ).splitlines():
        oid, name = line.split(b" ", 1)
        refs[name.decode("ascii")] = git.oid(oid)
    baseline, head = refs.get(BASELINE_REF), refs.get(EXECUTION_REF)
    expected = f"IAP approved snapshot {run.snapshot_hash}".encode()
    if (
        not baseline
        or not head
        or git.run("show", "-s", "--format=%B", baseline).strip() != expected
    ):
        raise ConflictError("The Git baseline does not match the approved snapshot.")
    draft = IntegrationPlanDraft.model_validate(plan.plan_json)
    steps = []
    for step in draft.api_integration_steps:
        commit = refs.get(step_ref(step.step_id))
        if commit is None:
            continue
        metadata = json.loads(git.run("show", "-s", "--format=%B", commit))
        if metadata["step_id"] != step.step_id or metadata["baseline_commit"] != baseline:
            raise ConflictError("The step does not match the approved snapshot.")
        receipt = get_validation(git, commit)
        if receipt is not None:
            receipt.checks = [
                check.model_copy(update={"files": [redact_string(path) for path in check.files]})
                for check in receipt.checks
            ]
        steps.append(
            ExecutionStepProgress(
                step_id=step.step_id,
                commit=commit,
                files=[redact_string(path) for path in metadata["changed_files"]],
                validation=receipt,
                can_revalidate=(
                    commit == head
                    and receipt is not None
                    and git.ref(
                        validation_ref(
                            commit, scoped_tests=bool(step_supporting_tests(draft, step.step_id))
                        )
                    ) is None
                ),
            )
        )
    return baseline, head, steps
