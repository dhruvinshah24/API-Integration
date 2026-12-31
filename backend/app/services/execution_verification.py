"""Read-only post-execution comparison of a pinned contract and an exact Git tree."""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationDomainError
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.execution_validation import ExecutionValidationResult
from app.schemas.planning import GapItem, GapMatrix
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    DockerPhpAstRunner,
    PhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.services.analysis.batches import scan_repository
from app.services.analysis.repository_index import attach_index
from app.services.execution_git import EXECUTION_REF, ExecutionGit
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import (
    is_safe_relative_repo_path,
    validate_gap_matrix_provenance,
)
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.repository.zip_security import RepoIncludedFile, ZipInspectionResult

_SCORE = {
    "conflicting_implementation": -1,
    "missing": 0,
    "partially_implemented": 1,
    "already_implemented": 2,
}
_STABLE_TIME = datetime(2000, 1, 1, tzinfo=UTC)
ANALYSIS_FAILURES = (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    OSError,
    ValidationDomainError,
)


@dataclass(frozen=True)
class VerificationInputs:
    spec: ServiceSpec
    original: GapMatrix
    original_capability: CapabilityMap
    spec_fingerprint: str


def _status(before: GapItem | None, after: GapItem | None) -> str:
    if before and after and before.status == after.status == "optional_unselected":
        return "unchanged"
    if before is None or after is None or before.status not in _SCORE or after.status not in _SCORE:
        return "indeterminate"
    prior, current = _SCORE[before.status], _SCORE[after.status]
    if current < prior:
        return "regressed"
    if current == prior:
        return "unchanged"
    if after.status == "already_implemented":
        return "resolved" if after.code_evidence else "indeterminate"
    return "partially_resolved" if current > 0 and after.code_evidence else "indeterminate"


def compare_requirements(
    original: GapMatrix,
    comparable: GapMatrix,
    final: GapMatrix | None,
) -> list[dict[str, Any]]:
    """Join authoritative requirement IDs and retain the historical status for every row."""
    old = {row.requirement_id: row for row in original.items}
    prior = {row.requirement_id: row for row in comparable.items}
    now = {row.requirement_id: row for row in final.items} if final else {}
    results: list[dict[str, Any]] = []
    for rid in sorted(old.keys() | prior.keys() | now.keys()):
        historical, baseline, after = old.get(rid), prior.get(rid), now.get(rid)
        item = historical or after or baseline
        if item is None:
            raise ValueError("No evidence row for the joined requirement.")
        results.append(
            {
                "requirement_id": rid,
                "requirement": item.service_spec_fact.fact_key,
                "section": item.service_spec_fact.spec_section,
                "baseline_status": historical.status if historical else None,
                "comparison_baseline_status": baseline.status if baseline else None,
                "final_status": after.status if after else None,
                "outcome": _status(baseline, after),
                "behavioral_evidence": "requirement_not_verified",
                "baseline_rule": baseline.matching_rule_id if baseline else None,
                "final_rule": after.matching_rule_id if after else None,
                "static_baseline_evidence": [
                    ref.model_dump(mode="json", exclude={"excerpt"})
                    for ref in baseline.code_evidence
                ]
                if baseline
                else [],
                "static_final_evidence": [
                    ref.model_dump(mode="json", exclude={"excerpt"}) for ref in after.code_evidence
                ]
                if after
                else [],
                "spec_evidence": [
                    ref.model_dump(mode="json", exclude={"excerpt"}) for ref in item.doc_evidence
                ],
            }
        )
    return results


def behavioral_report(receipts: list[ExecutionValidationResult], head: str) -> list[dict[str, Any]]:
    report = []
    for receipt in receipts:
        statuses = {
            "passed": "passed",
            "failed": "failed",
            "skipped": "unavailable",
            "error": "unavailable",
        }
        tests = [
            {"status": statuses[check.status], "code": check.code, "version": check.tool_version}
            for check in receipt.checks
            if check.kind == "tests"
        ] or [{"status": "not_executed", "code": "no_test_check_in_receipt", "version": None}]
        report.append(
            {
                "step_id": receipt.step_id,
                "commit": receipt.step_commit,
                "exact_final_commit": receipt.step_commit == head,
                "suite_checks": tests,
                "requirement_attribution": "unavailable",
            }
        )
    return report


def _scan(
    git: ExecutionGit,
    head: str,
    settings: Settings,
    runner: PhpAstRunner,
) -> tuple[CapabilityMap, set[str]]:
    tree = git.tree(head)
    if len(tree) > settings.max_repo_extracted_files:
        raise ValidationDomainError("Post-execution snapshot exceeds its file limit.")
    file_hashes = {}
    inspection = ZipInspectionResult()
    total = 0
    with tempfile.TemporaryDirectory(prefix="iap-post-execution-") as tmp:
        root = Path(tmp).resolve() / "source"
        root.mkdir()
        root.chmod(0o755)
        for path, oid in sorted(tree.items()):
            target = root / path
            if (
                not is_safe_relative_repo_path(path)
                or PurePosixPath(path).as_posix() != path
                or any(
                    PureWindowsPath(part).is_reserved()
                    or part.endswith((".", " "))
                    or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
                    for part in path.split("/")
                )
                or not target.resolve().is_relative_to(root)
            ):
                raise ValidationDomainError("Unsafe post-execution snapshot path.")
            data = git.blob(oid)
            total += len(data)
            if (
                len(data) > settings.max_repo_single_file_bytes
                or total > settings.max_repo_total_uncompressed_bytes
            ):
                raise ValidationDomainError("Post-execution snapshot exceeds its byte limit.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
            target.chmod(0o644)
            file_hashes[path] = oid
            inspection.included_files.append(
                RepoIncludedFile(path, len(data), hashlib.sha256(data).hexdigest())
            )
        allowed = set(tree)
        repo_id = f"execution:{head}"
        project = root
        top = {path.split("/", 1)[0] for path in allowed}
        if len(top) == 1:
            (wrapper,) = top
            if f"{wrapper}/composer.json" in allowed:
                project = root / wrapper
        composer = inspect_composer_manifest(
            project, repo_source_id=repo_id, evidence_prefix=project.relative_to(root).as_posix()
        )
        static_config = inspect_static_config_files(
            root, included_paths=sorted(allowed), repo_source_id=repo_id
        )
        # Keep the immutable Git tree identity distinct from byte digests used by binding.
        # Batch cache belongs to this temporary scan only.
        ast = scan_repository(
            runner, settings.model_copy(update={"storage_root": Path(tmp) / "cache"}),
            root=root, case_id=uuid.uuid4(), job_id=uuid.uuid4(), attempt=1,
            manifest={item.relative_path: item.sha256 for item in inspection.included_files},
            target=composer.parser_target_version, check=lambda: None, progress=lambda *_: None,
        )
    adapter = select_framework_adapter(
        ast_result=ast, composer=composer, config_result=static_config
    )
    cap = adapter.build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash=canonical_sha256(file_hashes),
        total_files_in_archive=len(tree),
        excluded_files_count=0,
        ast_result=ast,
        composer=composer,
        config_result=static_config,
    )
    attach_index(cap, ast, inspection)
    return cap.model_copy(update={"commit_sha": head}), allowed


def _match(
    matcher: GapMatcher,
    inputs: VerificationInputs,
    capability: CapabilityMap,
    allowed: set[str] | None,
) -> GapMatrix:
    original = inputs.original
    cap_id = canonical_sha256(capability.model_dump(mode="json"))
    final = matcher.build_gap_matrix(
        service_spec_id=original.service_spec_id,
        service_spec_version=original.service_spec_version,
        doc_bundle_hash=original.doc_bundle_hash,
        spec=inputs.spec,
        capability_map_id=cap_id,
        capability_map_version=1,
        snapshot_hash=capability.snapshot_hash,
        capability_map=capability,
        generated_at=_STABLE_TIME,
    )
    validate_gap_matrix_provenance(
        matrix=final,
        expected_service_spec_id=original.service_spec_id,
        expected_doc_bundle_hash=original.doc_bundle_hash,
        expected_capability_map_id=cap_id,
        expected_snapshot_hash=capability.snapshot_hash,
        expected_repo_source_id=capability.repo_source_id,
        valid_doc_source_ids={ref.source_id for row in original.items for ref in row.doc_evidence}
        | {str(row["source_id"]) for row in inputs.spec.source_summary if "source_id" in row},
        capability_map=capability,
        allowed_repo_files=allowed,
    )
    return final


def verify_final_commit(
    git: ExecutionGit,
    baseline: str,
    head: str,
    settings: Settings,
    inputs: VerificationInputs,
    receipts: list[ExecutionValidationResult],
    *,
    runner: PhpAstRunner | None = None,
) -> dict[str, Any]:
    """Keep verification informational without changing delivery or acceptance policy."""
    if git.ref(EXECUTION_REF) != head or not any(
        row.step_commit == head and row.status == "passed" for row in receipts
    ):
        raise ConflictError("Post-execution verification requires the validated final Git commit.")
    original = inputs.original
    matcher = GapMatcher(
        engine_version=settings.gap_engine_version,
        rules_version=settings.gap_rules_version,
    )
    comparable = original
    capability = None
    final = None
    unavailable = None
    try:
        if (original.engine_version, original.rules_version) != (
            settings.gap_engine_version,
            settings.gap_rules_version,
        ):
            comparable = _match(
                matcher, inputs, inputs.original_capability, set(git.tree(baseline))
            )
        capability, allowed = _scan(git, head, settings, runner or DockerPhpAstRunner(settings))
        final = _match(matcher, inputs, capability, allowed)
    except ANALYSIS_FAILURES as exc:
        unavailable = type(exc).__name__
    if git.ref(EXECUTION_REF) != head:
        raise ConflictError("The final Git commit changed during post-execution verification.")
    rows = compare_requirements(original, comparable, final)
    return {
        "schema_version": "1.0",
        "analysis_status": "unavailable" if final is None else "complete",
        "unavailable_code": unavailable,
        "baseline_commit": baseline,
        "final_commit": head,
        "pinned_spec_id": original.service_spec_id,
        "pinned_spec_version": original.service_spec_version,
        "pinned_spec_fingerprint": inputs.spec_fingerprint,
        "doc_bundle_hash": original.doc_bundle_hash,
        "original_gap_fingerprint": original.input_fingerprint,
        "original_matcher": {"engine": original.engine_version, "rules": original.rules_version},
        "comparison_matcher": {
            "engine": settings.gap_engine_version,
            "rules": settings.gap_rules_version,
        },
        "repository_parser_version": settings.repo_parser_version,
        "parser_runtime": capability.framework_detection.parser_runtime_php_version
        if capability
        else None,
        "parser_dependency": capability.framework_detection.nikic_parser_version
        if capability
        else None,
        "baseline_rescored": comparable is not original,
        "final_capability_sha256": canonical_sha256(capability.model_dump(mode="json"))
        if capability
        else None,
        "final_gap_fingerprint": final.input_fingerprint if final else None,
        "final_coverage": capability.coverage.model_dump(mode="json") if capability else None,
        "receipt_sha256": canonical_sha256(
            [receipt.model_dump(mode="json", exclude={"replayed"}) for receipt in receipts]
        ),
        "behavioral_tests": behavioral_report(receipts, head),
        "requirements": rows,
        "outcomes": dict(Counter(row["outcome"] for row in rows)),
        "regressions": [row["requirement_id"] for row in rows if row["outcome"] == "regressed"],
        "unresolved": [
            row["requirement_id"]
            for row in rows
            if row["final_status"] not in {"already_implemented", "optional_unselected"}
            or row["outcome"] == "indeterminate"
        ],
    }
