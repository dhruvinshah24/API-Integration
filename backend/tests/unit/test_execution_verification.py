"""Post-execution findings must be grounded independently of sandbox success."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError
from app.schemas.ai import GapStatus
from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.schemas.documentation import ServiceSpec
from app.schemas.execution_validation import ExecutionValidationResult, ValidationCheck
from app.schemas.planning import GapMatrix
from app.services.analysis import AstRunnerTransientError
from app.services.execution_verification import (
    VerificationInputs,
    behavioral_report,
    compare_requirements,
    verify_final_commit,
)
from evaluation.run import replay


@pytest.fixture(scope="module")
def inputs() -> VerificationInputs:
    case = next(row for row in replay("v1", "none")[0]["cases"] if row["case"] == "payments")
    return VerificationInputs(
        ServiceSpec.model_validate(case["documentation"]["spec"]),
        GapMatrix.model_validate(case["gap_matrix"]),
        CapabilityMap.model_validate(case["repository"]["capability_map"]),
        "f" * 64,
    )


def receipt(*checks: ValidationCheck, commit: str = "a" * 40) -> ExecutionValidationResult:
    return ExecutionValidationResult(
        step_id="STEP-01",
        step_commit=commit,
        status="passed",
        repair_attempt=0,
        checks=list(checks),
    )


def test_static_change_classifies_partial_resolution_regression_and_unknown(
    inputs: VerificationInputs,
) -> None:
    original = inputs.original
    final = original.model_copy(deep=True)
    source = next(row for row in final.items if row.code_evidence)
    partial, resolved, regression, uncertain, unsupported = final.items[:5]
    baseline = original.model_copy(deep=True)
    statuses: list[GapStatus] = [
        "missing", "partially_implemented", "already_implemented", "missing", "missing"
    ]
    for row, status in zip(
        baseline.items,
        statuses,
        strict=False,
    ):
        row.status = status
    partial.status = "partially_implemented"
    partial.code_evidence = source.code_evidence
    resolved.status = "already_implemented"
    resolved.code_evidence = source.code_evidence
    regression.status = "missing"
    uncertain.status = "undetermined"
    unsupported.status = "already_implemented"
    unsupported.code_evidence = []
    comparison = compare_requirements(original, baseline, final)
    by_id = {row["requirement_id"]: row for row in comparison}
    assert [by_id[row.requirement_id]["outcome"] for row in final.items[:5]] == [
        "partially_resolved",
        "resolved",
        "regressed",
        "indeterminate",
        "indeterminate",
    ]
    assert by_id[resolved.requirement_id]["behavioral_evidence"] == "requirement_not_verified"
    assert by_id[resolved.requirement_id]["static_final_evidence"][0]["file_path"]
    assert by_id[partial.requirement_id]["baseline_status"] == original.items[0].status


def test_behavioral_receipts_distinguish_all_four_states() -> None:
    full = behavioral_report(
        [
            receipt(ValidationCheck(kind="tests", status="passed", code="ok"), commit="b" * 40),
            receipt(ValidationCheck(kind="tests", status="failed", code="test_failure")),
            receipt(ValidationCheck(kind="tests", status="skipped", code="no_offline_tests")),
            receipt(ValidationCheck(kind="lint", status="passed", code="ok")),
        ],
        "a" * 40,
    )
    assert [row["suite_checks"][0]["status"] for row in full] == [
        "passed",
        "failed",
        "unavailable",
        "not_executed",
    ]
    assert full[0]["exact_final_commit"] is False
    assert all(row["requirement_attribution"] == "unavailable" for row in full)


def test_analysis_unavailable_never_resolves_requirements_with_passing_tests(
    inputs: VerificationInputs,
) -> None:
    git, runner = MagicMock(), MagicMock()
    git.ref.return_value = "a" * 40
    git.tree.return_value = {"Client.php": "c" * 40}
    git.blob.return_value = b"<?php"
    runner.run_scan.side_effect = AstRunnerTransientError("offline")
    output = verify_final_commit(
        git,
        "b" * 40,
        "a" * 40,
        Settings.model_construct(),
        inputs,
        [receipt(ValidationCheck(kind="tests", status="passed", code="ok"))],
        runner=runner,
    )
    assert output["analysis_status"] == "unavailable"
    assert output["outcomes"] == {"indeterminate": len(inputs.original.items)}
    assert output["behavioral_tests"][0]["suite_checks"][0]["status"] == "passed"


def test_stale_head_rejected_before_or_after_snapshot_scan(inputs: VerificationInputs) -> None:
    git, runner = MagicMock(), MagicMock()
    git.tree.return_value = {}
    runner.run_scan.side_effect = AstRunnerTransientError("offline")
    git.ref.return_value = "d" * 40
    settings = Settings.model_construct(gap_rules_version=inputs.original.rules_version)
    args = (git, "b" * 40, "a" * 40, settings, inputs, [receipt()])
    with pytest.raises(ConflictError, match="validated final"):
        verify_final_commit(*args, runner=runner)
    runner.run_scan.assert_not_called()
    git.ref.side_effect = ["a" * 40, "d" * 40]
    with pytest.raises(ConflictError, match="changed during"):
        verify_final_commit(*args, runner=runner)
    runner.run_scan.assert_called_once()


def test_fresh_capability_uses_exact_materialized_git_tree(inputs: VerificationInputs) -> None:
    git, runner = MagicMock(), MagicMock()
    head = "a" * 40
    git.ref.return_value = head
    git.tree.return_value = {"Client.php": "c" * 40}
    git.blob.return_value = b"<?php\n"

    def scan(**kwargs: Any) -> PhpAstScannerResult:
        assert kwargs["allowed_relative_paths"] == {"Client.php"}
        assert Path(kwargs["snapshot_dir"], "Client.php").read_bytes() == b"<?php\n"
        return PhpAstScannerResult(
            ast_schema_version="1.0",
            php_runtime_version="8.4",
            nikic_version="5.10.0",
            target_php_version=kwargs["target_php_version"],
            scanned_files_count=1,
            total_records_count=0,
            files=[{"relative_path": "Client.php", "line_count": 1}],
        )

    runner.run_scan.side_effect = scan
    settings = Settings.model_construct(gap_rules_version=inputs.original.rules_version)
    output = verify_final_commit(
        git,
        "b" * 40,
        head,
        settings,
        inputs,
        [receipt()],
        runner=runner,
    )
    git.tree.assert_called_once_with(head)
    assert output["analysis_status"] == "complete"
    assert output["final_commit"] == head and output["final_capability_sha256"]
    assert output["receipt_sha256"] and output["pinned_spec_fingerprint"] == "f" * 64
    assert output["regressions"]


def test_matcher_upgrade_rescores_saved_capabilities_without_overwriting_history(
    inputs: VerificationInputs,
) -> None:
    historical = inputs.original.model_copy(deep=True, update={"rules_version": "old-rules"})
    first = historical.items[0]
    live_status = inputs.original.items[0].status
    first.status = "missing" if live_status != "missing" else "already_implemented"
    historical_status = first.status
    linked = VerificationInputs(
        inputs.spec, historical, inputs.original_capability, inputs.spec_fingerprint
    )
    git, runner = MagicMock(), MagicMock()
    head, baseline = "a" * 40, "b" * 40
    git.ref.return_value = head
    git.tree.side_effect = lambda commit: (
        dict.fromkeys(
            {
                evidence.file_path
                for item in inputs.original.items
                for evidence in item.code_evidence
            },
            "c" * 40,
        )
        if commit == baseline
        else {}
    )
    runner.run_scan.side_effect = AstRunnerTransientError("offline")
    report = verify_final_commit(
        git,
        baseline,
        head,
        Settings.model_construct(),
        linked,
        [receipt()],
        runner=runner,
    )
    assert report["baseline_rescored"]
    row = next(
        row for row in report["requirements"] if row["requirement_id"] == first.requirement_id
    )
    assert row["baseline_status"] == historical_status
    assert row["comparison_baseline_status"] == live_status
    assert first.status == historical_status
