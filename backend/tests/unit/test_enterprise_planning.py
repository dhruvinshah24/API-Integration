"""Regression cases for the indexed gap-rules-1.12 planning boundary."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import (
    CapabilityMap,
    CodeRouteCapability,
    IndexedFile,
    IndexedSymbol,
    PhpAstScannerResult,
    RepositoryIndex,
    SourceEdge,
)
from app.schemas.documentation import ServiceSpec
from app.services.ai.base import AIProvenanceError
from app.services.analysis import batches
from app.services.ingestion.openapi_parser import _compose_schema
from app.services.planning.developer_guide import with_developer_guidance
from app.services.planning.gap_matcher import _incomplete_contract
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts, validate_plan_review
from app.services.planning.test_candidates import existing_payload_tests
from tests.fixtures_typed import required, sparse
from tests.unit.test_developer_guide import CLIENT, TEST, _inputs
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_mixed_source_plan_accuracy import _draft


def test_composition_retains_nested_constraints_and_blocks_alternatives() -> None:
    fields = {"zone": {"type": "string", "enum": ["east", "west"]}}
    schema = _compose_schema(
        {
            "allOf": [
                {"properties": fields, "required": ["zone"]},
                {"required": ["slot"], "properties": {"slot": {"type": "integer", "minimum": 1}}},
            ]
        }
    )
    assert schema["required"] == ["zone", "slot"]
    assert schema["properties"]["zone"]["enum"] == ["east", "west"]
    assert not _incomplete_contract(schema)
    assert _incomplete_contract({"properties": {"slot": {"anyOf": [{}, {}]}}})
    assert _incomplete_contract(
        _compose_schema({"allOf": [{"type": "integer"}, {"type": "string"}]})
    )


def indexed() -> tuple[ServiceSpec, CapabilityMap, dict[str, str], str]:
    spec, cap, _, sources, rid = _inputs()
    call = cap.external_http_clients[0]
    required(call.outbound_flow).payload_complete = True
    cap.repository_index = RepositoryIndex(
        snapshot_hash=cap.snapshot_hash,
        files=[IndexedFile(path=CLIENT, module="store", role="client", state="parsed")],
        symbols=[
            IndexedSymbol(
                path=CLIENT,
                name=call.caller_symbol,
                kind="method",
                start=1,
                end=40,
                parameters=["priority"],
            )
        ],
        edges=[],
        warnings=[],
    )
    return spec, cap, sources, rid


def test_dynamic_body_does_not_imply_an_absent_field() -> None:
    spec, cap, _, rid = indexed()
    required(cap.external_http_clients[0].outbound_flow).payload_complete = False
    row = next(
        x
        for x in _match(spec, cap, rules_version="gap-rules-1.12").items
        if x.requirement_id == rid
    )
    assert row.status == "requires_investigation"
    assert "dynamic" in row.explanation


def test_incomplete_matrix_and_cross_snapshot_index_rejected() -> None:
    spec, cap, sources, _ = indexed()
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    required(cap.repository_index).snapshot_hash = "foreign"
    with pytest.raises(AIProvenanceError, match="snapshot"):
        build_plan_facts(spec, matrix, cap, set(sources))
    required(cap.repository_index).snapshot_hash = cap.snapshot_hash
    matrix.items.pop()
    with pytest.raises(AIProvenanceError, match="account"):
        build_plan_facts(spec, matrix, cap, set(sources))


def test_late_test_match_and_analysis_notes_are_bound() -> None:
    spec, cap, sources, rid = indexed()
    test = cap.http_fake_tests[0]
    cap.http_fake_tests[:0] = [
        test.model_copy(update={"url": f"https://other.test/{n}"}) for n in range(130)
    ]
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    tests = existing_payload_tests(facts, cap, frozenset(), sources)
    assert [t.file_path for t in tests] == [TEST]
    facts = with_developer_guidance(facts, cap, spec, sources, tests)
    plan = compile_reviewed_plan(_draft(), facts, discovered_tests=tests)
    assert "1/1 eligible" in required(plan.plan_review).analysis_notes[0]
    required(plan.plan_review).analysis_notes.clear()
    with pytest.raises(AIProvenanceError, match="Analysis scope"):
        validate_plan_review(plan, facts)
    required(cap.repository_index).symbols.append(required(cap.repository_index).symbols[0])
    assert not build_plan_facts(spec, matrix, cap, set(sources)).scope_by_requirement.get(rid)


def test_restart_keeps_only_complete_authenticated_unchanged_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batches, "BATCH_SIZE", 2)
    calls = []
    case = uuid4()
    manifest = {"a.php": "a", "b.php": "b", "c.php": "c"}

    class Runner:
        def run_scan(self, **kw: object) -> PhpAstScannerResult:
            raise AssertionError("Expected batch scanning")

        def scan_batch(self, **kw: Any) -> PhpAstScannerResult:
            calls.append(kw["start"])
            return PhpAstScannerResult(
                ast_schema_version="1",
                php_runtime_version="8.3",
                nikic_version="5",
                target_php_version="8.3",
                scanned_files_count=len(kw["allowed_relative_paths"]),
                total_records_count=2,
                files=[
                    {"relative_path": p, "line_count": 1}
                    for p in sorted(kw["allowed_relative_paths"])
                ],
            )

    def scan(attempt: int) -> PhpAstScannerResult:
        def progress(*_: object) -> None:
            if attempt == 1:
                raise InterruptedError

        return batches.scan_repository(
            Runner(),
            Settings(_env_file=None, storage_root=tmp_path),
            case_id=case,
            root=tmp_path,
            manifest=manifest,
            target="8.3",
            job_id=uuid4(),
            attempt=attempt,
            check=lambda: None,
            progress=progress,
        )

    with pytest.raises(InterruptedError):
        scan(1)
    blob = next(tmp_path.rglob("*.bin"))
    assert b"a.php" not in blob.read_bytes()
    assert scan(2).scanned_files_count == 3
    assert calls == [0, 2]
    blob.write_bytes(b"corrupt")
    scan(3)
    assert calls == [0, 2, 0]
    manifest["c.php"] = "changed"
    scan(4)
    assert calls == [0, 2, 0, 2]


def test_competing_servers_for_same_operation_are_not_merged_as_verified() -> None:
    import json

    from app.services.ingestion.openapi_parser import extract_openapi_document
    from app.services.spec.normalizer import build_service_spec_bundle

    docs = []
    for n, host in enumerate(["api.demopay.test", "other.test"]):
        api = {
            "openapi": "3.0.3",
            "info": {"title": host, "version": "1.0"},
            "servers": [{"url": "https://" + host}],
            "paths": {
                "/v1/reservations": {
                    "post": {
                        "parameters": [
                            {
                                "in": "header",
                                "name": "X-Tenant",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ],
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {"priority": {"type": "string"}},
                                        "required": ["priority"],
                                    }
                                }
                            },
                        },
                        "responses": {"201": {"description": "Created"}},
                    }
                }
            },
        }
        docs.append(
            extract_openapi_document(
                json.dumps(api).encode(), source_id=f"s{n}", filename=f"{host}.json"
            )[1]
        )
    spec = build_service_spec_bundle(parsed_results=docs, doc_bundle_hash="a" * 64)
    assert any(c.field_path.endswith(".contract") and len(c.evidence) >= 2 for c in spec.conflicts)
    _, cap, _, _ = indexed()
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    rows = [i for i in matrix.items if "/v1/reservations" in i.service_spec_fact.fact_key]
    assert len(rows) == 4
    assert all(i.status == "requires_investigation" and "disagree" in i.explanation for i in rows)


def test_route_to_final_injection_must_be_unique_and_direct() -> None:
    from types import SimpleNamespace as Obj

    from app.services.analysis.adapters.generic_php import GenericPhpAdapter

    _, cap, _, _ = indexed()
    call = cap.external_http_clients[0]
    client = required(call.caller_symbol).split("::")[0]

    def cls(name: str, method: str) -> SimpleNamespace:
        return Obj(
            fqn=name,
            is_final=True,
            is_abstract=False,
            kind="class",
            methods=[Obj(name=method, visibility="public", is_static=False)],
        )

    site = Obj(
        symbol_name="Controller::store",
        first_receiver=client,
        direct_receiver=None,
        method_name="reserve",
        dispatch_path="direct",
        is_dynamic_target=False,
        line_start=2,
        line_end=2,
        excerpt=None,
    )
    source = Obj(
        relative_path="app/Controller.php",
        parse_errors=[],
        version_compatibility_mismatch=False,
        declarations=[cls(client, "reserve"), cls("Controller", "store")],
        transactions=[],
        method_calls=[site],
    )
    ast = sparse(PhpAstScannerResult, truncated=False, files=[source])
    route = sparse(CodeRouteCapability,
        handler_symbol=site.symbol_name, is_dynamic_path=False, evidence=list(call.evidence)
    )

    def reach(routes: list[CodeRouteCapability]) -> str:
        call.callable_reachability = "unverified_entry"
        GenericPhpAdapter._link_route_dependencies(ast, cap.repo_source_id, routes, [call], [])
        return call.callable_reachability

    assert reach([route]) is None
    assert reach([route, route]) == "unverified_entry"
    site.dispatch_path = "conditional"
    assert reach([route]) == "unverified_entry"
    site.dispatch_path = "direct"
    source.declarations[0].is_final = False
    assert reach([route]) == "unverified_entry"


def test_empty_request_is_not_a_mapping_authorization() -> None:
    spec, cap, sources, rid = indexed()
    call = cap.external_http_clients[0]
    call.payload_fields = []
    required(call.outbound_flow).payload_sources = {}
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    row = next(x for x in matrix.items if x.requirement_id == rid)
    assert row.status == "requires_investigation"
    assert "input source" in row.explanation
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    assert not facts.operation_evidence[rid].missing_payload_fields


def test_budget_failure_cannot_silently_drop_actionable_contract_rows() -> None:
    from app.services.ai.base import AIContextOverflowError
    from app.services.ai.context_builder import build_secure_planning_context

    spec, cap, sources, _ = indexed()
    matrix = _match(spec, cap, rules_version="gap-rules-1.12")
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    with pytest.raises(AIContextOverflowError, match="exceeds limit"):
        build_secure_planning_context(
            integration_title="Reservations",
            integration_goal="Book a slot",
            spec=spec,
            capability_map=cap,
            gap_matrix=matrix,
            operation_evidence=facts.operation_evidence,
            planning_facts=facts,
            max_context_chars=2000,
            context_version="review-v3",
        )


def test_route_witness_survives_fan_in_and_tests_are_not_production_consumers() -> None:
    from app.schemas.capability_map import SourceEdge
    from app.services.analysis.repository_index import OperationPaths

    def edge(source: str, target: str, path: str, kind: str="typed_call") -> SourceEdge:
        return SourceEdge(
            source=source, target=target, path=path, line=2, kind=kind, confidence="inferred"
        )

    graph = RepositoryIndex(
        snapshot_hash="one",
        files=[],
        warnings=[],
        symbols=[
            IndexedSymbol(name=s, kind="method", start=1, end=5, path="app/Code.php")
            for s in ["Store::place", "Book::submit", "Client::book"]
        ],
        edges=[
            *[edge(f"Caller{n}::sync", "Book::submit", f"app/A{n}.php") for n in range(120)],
            edge("Store::place", "Book::submit", "app/Z.php"),
            edge("Book::submit", "Client::book", "app/B.php"),
            edge("POST /orders", "Store::place", "routes/web.php", "route"),
            edge("FlowTest::test_sends", "Client::book", "tests/Feature/FlowTest.php"),
        ],
    )
    notes = OperationPaths(graph).describe("Client::book")
    assert "POST /orders" in notes[0]
    assert any("Store::place → Book::submit" in line for line in notes)
    assert any("additional incoming" in line for line in notes)
    assert any("Test reference" in line for line in notes)
    assert not any("Shared Client::book" in line or "route not verified" in line for line in notes)
