"""Apply a complete approved step as one isolated Git commit."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError
from app.db.models import CapabilityMapRecord, GapMatrixRecord, ServiceSpecification
from app.schemas.ai import IntegrationPlanDraft, PlanStepDraft, SupportingTestScope
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.schemas.structured_patch import PatchResult, StructuredPatchRequest
from app.services.execution import ApprovedInput, ExecutionService
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, ExecutionGit, open_execution_git
from app.services.execution_patch import validate_patches
from app.services.execution_reuse import analyze_reuse
from app.services.execution_validation_record import get_validation
from app.services.execution_workspace import execution_parent
from app.services.planning.endpoint_targets import verify_target_source
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.storage.service import StorageService
from app.services.supporting_test_source import verify_supporting_test_source


def step_ref(step_id: str) -> str:
    return "refs/iap/steps/" + hashlib.sha256(step_id.encode()).hexdigest()


def step_supporting_tests(
    draft: IntegrationPlanDraft, step_id: str
) -> tuple[SupportingTestScope, ...]:
    if draft.plan_review is not None:
        for record in draft.plan_review.steps:
            if record.step_id == step_id:
                return tuple(record.supporting_tests)
    return ()


@dataclass(frozen=True)
class OpenStep:
    inputs: ApprovedInput
    draft: IntegrationPlanDraft
    step: PlanStepDraft
    git: ExecutionGit
    baseline: str
    head: str
    ref: str


def require_validated_dependencies(opened: OpenStep, *, at_commit: str) -> None:
    for dependency in opened.step.depends_on:
        dependency_commit = opened.git.ref(step_ref(dependency))
        if dependency_commit is None:
            raise ConflictError("Apply the step's approved dependencies first.")
        receipt = get_validation(opened.git, dependency_commit)
        if receipt is None or receipt.step_id != dependency or receipt.status != "passed":
            raise ConflictError("Validate the step's approved dependencies successfully first.")
        opened.git.run("merge-base", "--is-ancestor", dependency_commit, at_commit)


def open_step(
    db: Session,
    settings: Settings,
    *,
    workspace_id: UUID,
    case_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    step_id: str,
) -> OpenStep:
    inputs = ExecutionService(db, settings).lock_initialized_inputs(
        workspace_id, case_id, run_id, actor_id
    )
    draft = IntegrationPlanDraft.model_validate(inputs.plan.plan_json)
    step = next((item for item in draft.api_integration_steps if item.step_id == step_id), None)
    if step is None:
        raise NotFoundError("The requested step was not found in the approved plan.")
    git, baseline, head = open_run_git(settings, workspace_id, run_id, inputs)
    return OpenStep(inputs, draft, step, git, baseline, head, step_ref(step_id))


def open_run_git(
    settings: Settings, workspace_id: UUID, run_id: UUID, inputs: ApprovedInput
) -> tuple[ExecutionGit, str, str]:
    storage = StorageService(settings.storage_root)
    root = execution_parent(storage, workspace_id) / str(run_id)
    source = storage.resolve_safe_path(f"workspaces/{workspace_id}/executions/{run_id}/source")
    if source != root / "source" or not source.is_dir():
        raise ConflictError("The initialized snapshot directory is unavailable.")
    git = open_execution_git(settings, root, inputs.archive, inputs.paths)
    baseline, head = git.ref(BASELINE_REF), git.ref(EXECUTION_REF)
    if not baseline or not head:
        raise ConflictError("Isolated Git baseline is unavailable.")

    return git, baseline, head


def apply_execution_step(
    db: Session,
    settings: Settings,
    *,
    workspace_id: UUID,
    case_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    step_id: str,
    request: StructuredPatchRequest,
) -> PatchResult:
    opened = open_step(
        db,
        settings,
        workspace_id=workspace_id,
        case_id=case_id,
        run_id=run_id,
        actor_id=actor_id,
        step_id=step_id,
    )
    inputs, draft, step = opened.inputs, opened.draft, opened.step
    git, baseline, head, ref = opened.git, opened.baseline, opened.head, opened.ref
    request_digest = canonical_sha256(request.model_dump(mode="json", exclude_none=True))
    repair_attempt = 0
    previous = git.ref(ref)
    if previous:
        metadata = json.loads(git.run("show", "-s", "--format=%B", previous))
        if metadata.pop("request_digest") == request_digest:
            return PatchResult.model_validate(
                {**metadata, "step_commit": previous, "replayed": True}
            )
        if request.repair_of is None:
            raise ConflictError("This step already has a different committed patch.")
        if request.repair_of != previous or previous != head:
            raise ConflictError("Repairs require the current step commit at the execution head.")
        receipt = get_validation(git, previous)
        if receipt is None or receipt.step_id != step_id or receipt.status != "failed":
            raise ConflictError("Repairs require a failed validation of the current step commit.")
        repair_attempt = receipt.repair_attempt + 1
        if repair_attempt > 2:
            raise ConflictError("This step has reached its two-repair limit.")
    elif request.repair_of is not None:
        raise ConflictError("A repair requires an applied step.")
    require_validated_dependencies(opened, at_commit=head)
    if previous is None and head != baseline:
        head_receipt = get_validation(git, head)
        if (
            head_receipt is None
            or head_receipt.status != "passed"
            or not any(item.step_id == head_receipt.step_id for item in draft.api_integration_steps)
            or git.ref(step_ref(head_receipt.step_id)) != head
        ):
            raise ConflictError(
                "Validate the current execution head successfully before applying another step."
            )

    cap_row = db.get(CapabilityMapRecord, inputs.plan.capability_map_id)
    gap_row = db.get(GapMatrixRecord, inputs.plan.gap_matrix_id)
    spec_row = db.get(ServiceSpecification, inputs.plan.service_spec_id)
    if cap_row is None or gap_row is None or spec_row is None:
        raise ConflictError("The step's approved analysis inputs are unavailable.")
    cap = CapabilityMap.model_validate(cap_row.map_json)
    gap = GapMatrix.model_validate(gap_row.matrix_json)
    spec = ServiceSpec.model_validate(spec_row.spec_json)
    requirements = [
        item for item in gap.items if item.requirement_id in step.target_requirement_ids
    ]
    tree = git.tree(head)
    baseline_tree = git.tree(baseline)
    reuse = analyze_reuse(
        git,
        tree,
        cap,
        requirements,
        [base.url for base in spec.base_urls],
        baseline_tree=baseline_tree,
    )
    tests = step_supporting_tests(draft, step_id)
    changes = validate_patches(
        git, tree, step, draft.proposed_file_changes, request, reuse,
        supporting_tests=tests, baseline_paths=set(baseline_tree),
    )
    verify_target_source(draft, step_id, changes)
    for test in tests:
        path = test.file_path
        before = git.blob(baseline_tree[path]) if path in baseline_tree else None
        candidate_source = changes[path] if path in changes else git.blob(tree[path])
        verify_supporting_test_source(settings, test, before, candidate_source)
    metadata = {
        "step_id": step_id,
        "baseline_commit": baseline,
        "changed_files": sorted(changes),
        "reuse": [finding.model_dump(mode="json") for finding in reuse],
        "repair_attempt": repair_attempt,
    }
    after = git.commit(
        changes,
        parent=head,
        message=json.dumps({**metadata, "request_digest": request_digest}, sort_keys=True).encode(),
    )
    git.publish_step(ref, head, after, repair=repair_attempt > 0)
    return PatchResult.model_validate({**metadata, "step_commit": after})
