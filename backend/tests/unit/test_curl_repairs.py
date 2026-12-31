"""Positive and negative controls for single-handle Laravel GET repairs."""

import json
from hashlib import sha256

import pytest

from app.core.config import Settings
from app.schemas.capability_map import (
    AnalysisCoverageSummary,
    CapabilityMap,
    FrameworkDetectionSummary,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
)
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.ai.base import AIProvenanceError
from app.services.analysis.curl_proof import register_repair_clients
from app.services.analysis.dispatch_flow import enrich_dispatch
from app.services.analysis.site_evidence import collect_sites
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.curl_repairs import ENCODING, RESPONSE, RULES
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.plan_review import (
    build_plan_facts,
    needs_investigation,
    planned_behavior_check,
)
from app.services.spec.normalizer import build_service_spec_bundle, compute_doc_bundle_hash

FILE = "app/Http/Controllers/LibraryController.php"
SYMBOL = r"App\Http\Controllers\LibraryController::lookup"
PHP = rb"""<?php
namespace App\Http\Controllers;
class LibraryController {
public function lookup(Request $input) {
    $term = $input::get('keyword');
    $term = htmlspecialchars($term);
    $target = 'https://catalog.example.org/books?filter='.$term;
    $h = curl_init($target);
    curl_setopt_array($h, array(CURLOPT_RETURNTRANSFER => true));
    $result = curl_exec($h);
    curl_close($h);
    $result = json_decode($result);
    $entries = $result->books;
    return $entries;
}
}"""
ROUTES = "app/Http/routes.php"


def inspect(
    code: bytes = PHP, method: bytes = b"lookup", issue: str | None = None
) -> CapabilityMap:
    paths = {
        FILE: code,
        ROUTES: b"<?php\nRoute::get('catalog','LibraryController@" + method + b"');",
    }
    hashes = {k: sha256(v).hexdigest() for k, v in paths.items()}
    idx = RepositoryIndex(
        snapshot_hash="0" * 64,
        edges=[],
        warnings=[],
        observations=collect_sites(paths, hashes, "repo"),
        symbols=[
            IndexedSymbol(
                path=FILE, kind="method", start=4, end=len(code.splitlines()) - 1, name=SYMBOL
            )
        ],
        files=[
            IndexedFile(
                path=k,
                module="app",
                state="parsed",
                role="controller" if k == FILE else "routes",
                sha256=v,
            )
            for k, v in hashes.items()
        ],
    )
    cap = CapabilityMap(
        repo_source_id="repo",
        snapshot_hash=idx.snapshot_hash,
        framework_detection=FrameworkDetectionSummary(primary_framework="laravel"),
        coverage=AnalysisCoverageSummary(
            total_files_in_archive=2,
            analyzed_php_files=2,
            excluded_files_count=0,
            truncated=issue == "truncated",
        ),
        repository_index=idx,
    )
    enrich_dispatch(idx, paths, "repo", True)
    if issue == "duplicate":
        idx.symbols *= 2
    if issue == "second":
        idx.observations *= 2
    if issue == "changed":
        paths[FILE] += b" "
    if issue == "stale":
        idx.snapshot_hash = "2" * 64
    register_repair_clients(cap, paths)
    return cap


def contract(
    required: bool = True, key: str = "books", host: str = "catalog.example.org"
) -> ServiceSpec:
    raw = json.dumps(
        {
            "openapi": "3.0.1",
            "info": {"title": "Book service", "version": "1"},
            "servers": [{"url": "https://" + host}],
            "paths": {
                "/books": {
                    "get": {
                        "parameters": [
                            {
                                "name": "filter",
                                "in": "query",
                                "required": required,
                                "schema": {"type": "string"},
                            }
                        ],
                        "responses": {
                            "200": {
                                "description": "Results",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {
                                                key: {"type": "array", "items": {"type": "string"}}
                                            },
                                            "required": [key],
                                        }
                                    }
                                },
                            },
                            "503": {"description": "Unavailable"},
                        },
                    }
                }
            },
        }
    ).encode()
    _, doc = extract_openapi_document(
        raw, source_id="5066feb4-37c4-454d-ad99-f31a6f4ec480", filename="library.json"
    )
    return build_service_spec_bundle(
        parsed_results=[doc], doc_bundle_hash=compute_doc_bundle_hash([sha256(raw).hexdigest()])
    )


def match(spec: ServiceSpec, cap: CapabilityMap, version: str = "gap-rules-1.26") -> GapMatrix:
    return GapMatcher(
        rules_version=version,
        engine_version=Settings(
            _env_file=None, app_env="test", ai_provider="mock"
        ).gap_engine_version,
    ).build_gap_matrix(
        spec=spec,
        capability_map=cap,
        service_spec_id="spec",
        service_spec_version=1,
        doc_bundle_hash=spec.doc_bundle_hash,
        capability_map_id="cap",
        capability_map_version=1,
        snapshot_hash=cap.snapshot_hash,
    )


def repairs(matrix: GapMatrix) -> dict[str, GapItem]:
    return {i.matching_rule_id: i for i in matrix.items if i.matching_rule_id in RULES}


def test_bound_repair_requires_matching_contract_and_exact_scope() -> None:
    cap = inspect()
    spec = contract()
    matrix = match(spec, cap)
    found = repairs(matrix)
    assert set(found) == RULES
    facts = build_plan_facts(spec, matrix, cap, {FILE, ROUTES})
    for rule, item in found.items():
        rid = item.requirement_id
        assert not needs_investigation(rid, facts)
        (anchor,) = facts.scope_by_requirement[rid]
        assert (anchor.file_path, anchor.symbol) == (FILE, SYMBOL)
        check = planned_behavior_check(rid, facts)
        assert ("parameter:query:filter" if rule == ENCODING else "status:503") in check.assertions
    assert not repairs(match(spec, cap, "gap-rules-1.25"))
    found[ENCODING].matching_rule_id = RESPONSE
    with pytest.raises(AIProvenanceError):
        build_plan_facts(spec, matrix, cap, {FILE, ROUTES})


@pytest.mark.parametrize("issue", ["truncated", "changed", "duplicate", "stale", "second"])
def test_no_scope_on_incomplete_or_ambiguous_input(issue: str) -> None:
    assert not inspect(issue=issue).external_http_clients


def test_no_scope_for_wrong_route_or_different_handle_or_method() -> None:
    assert not inspect(method=b"store").external_http_clients
    assert not inspect(PHP.replace(b"curl_exec($h)", b"curl_exec($other)")).external_http_clients
    assert not inspect(
        PHP.replace(b"CURLOPT_RETURNTRANSFER", b"CURLOPT_POST=>1,CURLOPT_RETURNTRANSFER")
    ).external_http_clients


def test_proof_does_not_license_other_edits() -> None:
    cap = inspect()
    assert not repairs(match(contract(host="other.example.org"), cap))
    assert set(repairs(match(contract(required=False), cap))) == {RESPONSE}
    assert set(repairs(match(contract(key="authors"), cap))) == {ENCODING}
    encoded = inspect(PHP.replace(b"htmlspecialchars", b"rawurlencode"))
    assert ENCODING not in repairs(match(contract(), encoded))
    guarded = inspect(PHP.replace(b"curl_close", b"if (!$result) return [];\n    curl_close"))
    assert RESPONSE not in repairs(match(contract(), guarded))


@pytest.mark.parametrize(
    "tamper", ["wrong_method", "unrelated", "no_checks", "weakened", "no_acceptance"]
)
def test_single_scoped_step_and_reject_tampered_review(tamper: str) -> None:
    from app.schemas.ai import IntegrationPlanDraft
    from app.services.planning.plan_compiler import compile_reviewed_plan
    from app.services.planning.plan_review import validate_plan_review

    cap = inspect()
    spec = contract()
    matrix = match(spec, cap)
    facts = build_plan_facts(spec, matrix, cap, {FILE, ROUTES})
    draft = IntegrationPlanDraft.model_validate(
        {
            "executive_summary": "Review the catalog contract",
            "current_capabilities_summary": "Inventory lookup",
            "api_integration_steps": [],
            "testing_strategy": {
                "framework_test_runner": "phpunit",
                "unit_tests": ["Send lookup"],
                "mock_integration_tests": ["Fake lookup"],
                "contract_checks": ["Check response"],
                "regression_scope": ["Library"],
            },
            "complexity_estimate": {
                "level": "medium",
                "estimated_person_days_range": "Not estimated",
                "is_estimate": True,
                "estimate_disclaimer": "Advisory estimate only.",
            },
        },
        context={"allow_investigation_only": True},
    )
    plan = compile_reviewed_plan(draft, facts)
    validate_plan_review(plan, facts)
    (step,) = plan.api_integration_steps
    assert step.affected_files == [FILE] and not step.depends_on
    assert set(step.target_requirement_ids) == {
        row.requirement_id for row in repairs(matrix).values()
    }
    assert plan.plan_review is not None
    (review,) = plan.plan_review.steps
    assert {r.symbol for r in review.scope} == {SYMBOL}
    assert len(review.checks) == 2
    if tamper == "wrong_method":
        review.scope[0].symbol = SYMBOL + "Elsewhere"
    elif tamper == "unrelated":
        step.affected_files.append(ROUTES)
    elif tamper == "no_checks":
        review.checks.pop()
    elif tamper == "weakened":
        review.checks[0].scenario = "Check for success"
    else:
        step.acceptance_criteria.clear()
    with pytest.raises(AIProvenanceError):
        validate_plan_review(plan, facts)


def test_report_reconciles_only_proven_handle_sites() -> None:
    from app.schemas.capability_map import DynamicConstructRecord
    from app.services.planning.gap_matcher import _dynamic_notes

    cap = inspect()
    cap.coverage.unresolved_dynamic_constructs = [
        DynamicConstructRecord(
            file_path=FILE, line=line, kind="dynamic_http_target", reason="Unverified handle."
        )
        for line in (8, 10, 20)
    ]
    matrix = match(contract(), cap)
    notes = _dynamic_notes(cap)
    assert all(note in matrix.coverage_limitations for note in notes)
    assert all("Static route and handle linked" in n for n in notes[:2])
    assert "Unverified handle" in notes[2]


def test_inferred_client_does_not_grant_edit_authority() -> None:
    cap = inspect()
    cap.external_http_clients[0].confidence = "inferred"
    assert not repairs(match(contract(), cap))


def test_clean_request_and_verified_status_path_do_not_create_work() -> None:
    fixed = PHP.replace(b"htmlspecialchars", b"rawurlencode").replace(
        b"curl_close", b"if (curl_getinfo($h,CURLINFO_HTTP_CODE) != 200) return [];\n    curl_close"
    )
    assert not inspect(fixed).external_http_clients
