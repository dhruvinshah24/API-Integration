"""Offline comparison is never production evidence or a grant of edit authority."""

import pytest

from app.schemas.capability_map import (
    CodeEvidenceRef,
    IndexedFile,
    IndexedSymbol,
    RequestObservation,
    SourceEdge,
)
from app.schemas.documentation import BaseUrlSpec
from app.services.planning.adjacent import adjacent_workflow
from app.services.planning.evidence_review import review_notes
from app.services.planning.plan_compiler import _mapping_check
from tests.unit.test_laravel_layout import project


@pytest.mark.parametrize("mutation", ["ok", "ambiguous", "host", "path", "source", "hash", "line"])
def test_adjacent_flow_requires_pinned_local_operation(mutation: str) -> None:
    _, spec, cap, _, _ = project("")
    idx = cap.repository_index
    assert idx
    spec.base_urls = [BaseUrlSpec(url="https://example.org/v3")]
    op = spec.endpoints[0]
    op.path = "/seats"
    idx.snapshot_hash = cap.snapshot_hash if mutation != "hash" else "0" * 64
    api = r"App\SeatPort::reserve"
    caller = r"App\Desk::book"
    paths = ["app/SeatPort.php", "app/Desk.php"]
    idx.files = [IndexedFile(path=p, role="php", state="parsed", module="app") for p in paths]
    idx.symbols = [IndexedSymbol(path=p, name=s, kind="method", start=4, end=8)
                   for p, s in zip(paths, (api, caller), strict=True)]
    if mutation == "ambiguous":
        idx.symbols.append(idx.symbols[0])
    idx.edges = [SourceEdge(source=caller, target=api, path=paths[1], line=6,
                            kind="typed_call", confidence="documented")]
    idx.observations = [RequestObservation(
        method=op.method.upper(), path_shape="/v3/seats" if mutation != "path" else "/seats",
        origin="https://desk.invalid" if mutation != "host" else "https://desk.invalid.example",
        transport="laravel", body_keys=[], query_keys=[], evidence=[CodeEvidenceRef(
            file_path=paths[0], symbol_name="SeatPort::reserve", line_start=5,
            line_end=9 if mutation == "line" else 6,
            repo_source_id=cap.repo_source_id if mutation != "source" else "other",
            extraction_method="php_ast", confidence="documented",
        )],
    )]
    prior = cap.model_dump()
    result = adjacent_workflow(cap, spec, set(paths))
    if mutation == "ok":
        assert "Desk::book" in str(result) and "cannot establish" in str(result)
        idx.edges[0].kind = "observed"
        assert "Desk::book" not in str(adjacent_workflow(cap, spec, set(paths)))
        idx.edges[0].kind = "typed_call"
    else:
        assert result == ()
    assert prior == cap.model_dump()


def test_path_pair_is_not_authentication_evidence() -> None:
    assert not review_notes("", {"endpoints": [
        {"method": "POST", "path": path} for path in ("/auth/login", "/case")
    ]}, set())


def test_mapping_preserves_uncertainty_and_does_not_echo_untrusted_values() -> None:
    checks = _mapping_check("POST /reserve", {"postman_input_paths": {
        "trip.seats": {"x-postman-requirement": "yes"},
        "trip.bike": {"x-postman-requirement": "optional"},
        "trip.card": {"x-postman-requirement": "conditional",
                      "x-postman-condition": "mandatory if class = GOLD"},
        "trip.secret": {"example": "arbitrary supplied content"},
        "trip.scan": {"x-postman-requirement": "either url or scan"},
    }})
    assert "Required · trip.seats" in checks and "Optional · trip.bike" in checks
    assert "Conditional · trip.card (mandatory if class = GOLD)" in checks
    assert "Alternative · trip.scan" in checks
    assert "Unconfirmed · trip.secret" in checks and "arbitrary supplied" not in checks


def test_example_does_not_create_required_provider_fields() -> None:
    from app.services.planning.error_contracts import error_contract
    from tests.unit.test_error_contract_review import contract

    facts = contract()
    facts.actionable["R"].service_spec_fact.confidence = "inferred"
    actual = error_contract(facts, "R")
    assert actual and "example JSON" in actual and "Required fields" not in actual
