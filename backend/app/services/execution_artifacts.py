"""Create exact forward and rollback patches and content-free review reports."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.logging import redact_string
from app.db.models import ExecutionDelivery, ExecutionRun
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.execution_delivery import ExecutionCloseoutEvidence
from app.schemas.execution_validation import ExecutionValidationResult
from app.services.execution_git import BASELINE_REF, EXECUTION_REF, ExecutionGit
from app.services.execution_patch import safe_php_path
from app.services.execution_steps import step_ref
from app.services.execution_validation_record import get_validation, list_validations
from app.services.execution_workspace import execution_parent
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.storage.service import StorageService

if TYPE_CHECKING:
    from app.services.execution_verification import VerificationInputs

ARTIFACTS = {
    "final.diff": ("final_diff", "text/x-diff"),
    "change-matrix.json": ("change_matrix", "application/json"),
    "validation-summary.json": ("validation_summary", "application/json"),
    "security-report.json": ("security_report", "application/json"),
    "rollback.patch": ("rollback_patch", "text/x-diff"),
}
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024


def _report(value: object) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()


def _patch(git: ExecutionGit, start: str, end: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix=".delivery-", dir=git.directory) as tmp:
        output = Path(tmp) / "artifact.diff"
        git.run(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--no-renames",
            "--text",
            "--full-index",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=3",
            f"--output={output.as_posix()}",
            start,
            end,
            "--",
        )
        with output.open("rb") as stream:
            return stream.read(MAX_ARTIFACT_BYTES + 1)


def _safe_download(data: bytes) -> None:
    if len(data) > MAX_ARTIFACT_BYTES:
        raise ConflictError("A delivery artifact exceeds the byte limit.")
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConflictError("Delivery artifacts must use UTF-8.") from exc
    if redact_string(value) != value:
        raise ConflictError("A delivery artifact contains recognizable sensitive content.")


def capture_closeout_evidence(
    settings: Settings, run: ExecutionRun, blocker_code: str | None
) -> ExecutionCloseoutEvidence:
    storage = StorageService(settings.storage_root)
    parent = execution_parent(storage, run.workspace_id)
    relative = f"workspaces/{run.workspace_id}/executions/{run.id}/git"
    directory = storage.resolve_safe_path(relative)
    if directory != parent / str(run.id) / "git":
        raise ConflictError("Execution evidence directory is invalid.")

    baseline = head = None
    receipts: list[ExecutionValidationResult] = []
    if directory.exists():
        git = ExecutionGit(directory)
        baseline, head = git.ref(BASELINE_REF), git.ref(EXECUTION_REF)
        receipts = list_validations(git)
        if blocker_code is None and any(
            receipt.status == "failed"
            and git.ref(step_ref(receipt.step_id)) == receipt.step_commit
            and get_validation(git, receipt.step_commit) == receipt
            for receipt in receipts
        ):
            blocker_code = "execution_validation_failed"

    if blocker_code is None:
        raise ConflictError("Closeout requires a failed current step or a blocked authorization.")
    return ExecutionCloseoutEvidence(
        blocker_code=blocker_code,
        baseline_commit=baseline,
        head_commit=head,
        validation_receipts=receipts,
    )


def assemble_delivery(
    run: ExecutionRun,
    draft: IntegrationPlanDraft,
    git: ExecutionGit,
    baseline: str,
    head: str,
    *,
    settings: Settings | None = None,
    verification: VerificationInputs | None = None,
) -> ExecutionDelivery:
    steps = draft.api_integration_steps
    if not steps:
        raise ConflictError("There are no approved implementation steps to deliver.")
    git.run("merge-base", "--is-ancestor", baseline, head)
    receipts: dict[str, ExecutionValidationResult] = {}
    for step in steps:
        commit = git.ref(step_ref(step.step_id))
        receipt = get_validation(git, commit) if commit else None
        if (
            commit is None
            or commit == baseline
            or receipt is None
            or receipt.status != "passed"
            or receipt.step_id != step.step_id
        ):
            raise ConflictError("Every approved step needs a passing validation before delivery.")
        git.run("merge-base", "--is-ancestor", baseline, commit)
        git.run("merge-base", "--is-ancestor", commit, head)
        receipts[step.step_id] = receipt
    if head not in {receipt.step_commit for receipt in receipts.values()}:
        raise ConflictError("The final Git commit must have a passing approved-step receipt.")

    validation_summary: dict[str, object] = {
        "steps": [
            receipt.model_dump(mode="json", exclude={"replayed"}) for receipt in receipts.values()
        ]
    }
    if settings is not None and verification is not None:
        from app.services.execution_verification import behavioral_report, verify_final_commit

        report = verify_final_commit(
            git, baseline, head, settings, verification, list(receipts.values())
        )
        report["execution_binding_digest"] = run.execution_binding_digest
        try:
            history = [
                receipt for receipt in list_validations(git) if receipt not in receipts.values()
            ]
            report["historical_behavioral_tests"] = behavioral_report(history, head)
            report["historical_receipt_sha256"] = canonical_sha256(
                [receipt.model_dump(mode="json", exclude={"replayed"}) for receipt in history]
            )
        except (ConflictError, ValidationError):
            report["historical_behavioral_tests"] = None
        validation_summary["post_execution"] = report
        try:
            _safe_download(_report(validation_summary))
        except ConflictError:
            # Document analysis availability without changing delivery eligibility.
            validation_summary["post_execution"] = {
                key: value
                for key, value in report.items()
                if key
                in {
                    "schema_version",
                    "baseline_commit",
                    "final_commit",
                    "pinned_spec_id",
                    "pinned_spec_version",
                    "pinned_spec_fingerprint",
                    "doc_bundle_hash",
                    "original_gap_fingerprint",
                    "comparison_matcher",
                    "receipt_sha256",
                    "execution_binding_digest",
                }
            } | {
                "analysis_status": "unavailable",
                "unavailable_code": "report_size_or_redaction_limit",
            }

    before, after = git.tree(baseline), git.tree(head)
    changed = sorted(
        path for path in before.keys() | after.keys() if before.get(path) != after.get(path)
    )
    if any(not safe_php_path(path) for path in changed):
        raise ConflictError("The final diff contains an unsupported path.")
    forward, rollback = _patch(git, baseline, head), _patch(git, head, baseline)
    _safe_download(forward)
    _safe_download(rollback)
    file_steps: dict[str, list[str]] = {}
    for step_id, receipt in receipts.items():
        original_commit = receipt.step_commit
        for _ in range(receipt.repair_attempt):
            original_commit = git.parent(original_commit)
        child = git.tree(receipt.step_commit)
        parent = git.tree(git.parent(original_commit))
        for path in child.keys() | parent.keys():
            if child.get(path) != parent.get(path):
                file_steps.setdefault(path, []).append(step_id)
    content = {
        "final.diff": forward,
        "change-matrix.json": _report(
            {
                "steps": [
                    {
                        "step_id": step.step_id,
                        "requirement_ids": step.target_requirement_ids,
                        "commit": receipts[step.step_id].step_commit,
                    }
                    for step in steps
                ],
                "files": [
                    {
                        "path": path,
                        "status": (
                            "added"
                            if path not in before
                            else "deleted"
                            if path not in after
                            else "modified"
                        ),
                        "step_ids": file_steps.get(path, []),
                        "before_sha256": (
                            hashlib.sha256(git.blob(before[path])).hexdigest()
                            if path in before
                            else None
                        ),
                        "after_sha256": (
                            hashlib.sha256(git.blob(after[path])).hexdigest()
                            if path in after
                            else None
                        ),
                    }
                    for path in changed
                ],
            }
        ),
        "validation-summary.json": _report(validation_summary),
        "security-report.json": _report(
            {
                "scope": "Approved-step changes checked by the configured validation rules.",
                "steps": [
                    {
                        "step_id": receipt.step_id,
                        "commit": receipt.step_commit,
                        "checks": [
                            check.model_dump(mode="json")
                            for check in receipt.checks
                            if check.kind in {"scope", "security"}
                        ],
                    }
                    for receipt in receipts.values()
                ],
            }
        ),
        "rollback.patch": rollback,
    }
    for data in content.values():
        _safe_download(data)
    manifest = {
        name: {
            "filename": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "byte_size": len(data),
            "media_type": ARTIFACTS[name][1],
        }
        for name, data in content.items()
    }
    return ExecutionDelivery(
        run_id=run.id,
        execution_binding_digest=run.execution_binding_digest,
        baseline_commit=baseline,
        head_commit=head,
        diff_sha256=manifest["final.diff"]["sha256"],
        artifacts=manifest,
        **{ARTIFACTS[name][0]: data for name, data in content.items()},
    )
