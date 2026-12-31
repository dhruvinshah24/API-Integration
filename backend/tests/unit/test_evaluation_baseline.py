"""Offline replay integrity and provenance regressions."""

from pathlib import Path

import pytest

from evaluation.run import digest, read_record, replay


def test_mock_replay_is_reproducible_and_keeps_historical_scope_claim_unverified() -> None:
    report, runtime = replay("v1", "mock")
    repeat, _ = replay("v1", "mock")
    assert report == repeat
    assert len(runtime) == 6
    assert report["real_provider"] == "not_run"
    assert all(case["plan"]["status"] == "validated" for case in report["cases"])
    assert all(
        case["repository"]["php_parser_and_adapters"] == "unmeasured" for case in report["cases"]
    )
    blocked = next(case for case in report["cases"] if case["case"] == "northstar_blocked")
    archived = blocked["historical_observations"]["northstar_blocked.execution-observation.json"]
    claim = archived["scope_claim"]
    assert (claim["verification"], claim["reported_without_eligible_php_files"]) == (
        "unverified",
        9,
    )
    assert claim["reported_total"] == 13
    assert [receipt["step_id"] for receipt in archived["receipts"]] == [
        "STEP-03",
        "STEP-04",
        "STEP-05",
    ]


def test_deterministic_only_uses_same_gap_matrices_as_mock() -> None:
    deterministic, runtime = replay("v1", "none")
    mock, _ = replay("v1", "mock")
    assert not runtime
    for actual, planned in zip(deterministic["cases"], mock["cases"], strict=True):
        assert actual["gap_matrix"] == planned["gap_matrix"]
        assert actual["plan"] == {"status": "not_requested"}


def test_frozen_record_allows_text_checkout_conversion_but_rejects_modified_data(
    tmp_path: Path,
) -> None:
    frozen = b"contract\n"
    path = tmp_path / "contract.yaml"
    record = {"path": path.name, "sha256": digest(frozen), "lf_sha256": digest(frozen)}
    path.write_bytes(b"contract\r\n")
    assert read_record(tmp_path, record) == frozen
    with pytest.raises(ValueError, match="Frozen input hash mismatch"):
        read_record(tmp_path, {"path": path.name, "sha256": digest(frozen)})
    path.write_bytes(b"changed\n")
    with pytest.raises(ValueError, match="Frozen input hash mismatch"):
        read_record(tmp_path, record)


def test_scorecard_checks_frozen_false_positives_and_isolates_mutations() -> None:
    from evaluation.score import build_report

    report = build_report()
    gap = report["gap_totals"]
    assert gap["requirement_coverage"]["numerator"] == gap["requirement_coverage"]["denominator"]
    assert gap["adjudication_exclusions"] == 9
    assert gap["false_covered"] == 0
    assert gap["critical_false_covered"] == 0
    cases = {check["id"]: check for check in report["counterexamples"]}
    assert cases["wrong-client-origin"]["kind"] == "observed"
    for counterexample in ("inbound-route", "wrong-client-origin", "header-shared-contract"):
        assert cases[counterexample]["result"] == "pass"
    assert cases["omitted-gap"]["kind"] == "controlled mutation"
    assert cases["omitted-gap"]["detail"] == {"before": 2, "after": 1, "denominator": 2}
    assert cases["wrong-dependency-order"]["result"] == "pass"
    assert cases["missing-scopes"]["result"] == "unverified"
    assert cases["lint-only"]["detail"]["requirements_resolved"] is None
    assert (
        cases["tests-unavailable"]["detail"]["receipt_observation"]["test_checks_unavailable"] == 1
    )


def test_per_class_metrics_count_missing_predictions_and_undefined_precision() -> None:
    from evaluation.score import per_class

    result = per_class(
        [
            {"expected": "missing", "observed": None},
            {"expected": "missing", "observed": "already_implemented"},
            {"expected": "already_implemented", "observed": "already_implemented"},
        ]
    )
    assert result["missing"]["recall"] == {"numerator": 0, "denominator": 2, "fraction": 0.0}
    assert result["missing"]["precision"]["fraction"] is None
    assert result["already_implemented"]["precision"]["fraction"] == 0.5
