"""Controls for one-to-one static bindings and non-executable developer actions."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.planning.bound_requirements import refine
from app.services.planning.observation_review import localize
from app.services.planning.plan_review import PlanFacts, needs_investigation
from app.services.planning.reports import _review_order
from tests.fixtures_typed import sparse
from tests.unit.test_dispatch_flow import inspect_case


def review(
    source: str | None = None,
    *,
    name: str = "view",
    location: str = "query",
    schema: dict[str, Any] | None = None,
    description: str = "",
    issue: str = "",
) -> list[GapItem]:
    code = source or 'return Http::get("https://example.org/books/{$id}?view=compact");'
    index = inspect_case(code, caller=issue != "caller", corrupt=issue == "hash")
    if issue == "duplicate":
        index.observations *= 2
    cap = sparse(CapabilityMap,
        repository_index=index,
        repo_source_id="repo",
        snapshot_hash="snap",
        coverage=SimpleNamespace(
            truncated=issue == "truncated", syntax_error_files=[], version_mismatch_files=[]
        ),
    )
    host = "https://example.org"
    docs = [SimpleNamespace(format="openapi_json")]
    param = SimpleNamespace(
        name=name,
        location=location,
        required=location == "path",
        description=description,
        evidence=docs,
        confidence="documented",
        schema_def=schema or {"type": "string"},
    )
    ep = SimpleNamespace(path="/books/{id}", server_urls=[host], method="GET", parameters=[param])
    spec = sparse(ServiceSpec,
        endpoints=[ep],
        conflicts=["conflict"] if issue == "conflict" else [],
        base_urls=[SimpleNamespace(url=host, evidence=docs, confidence="documented")],
    )

    def row(category: str, key: str) -> GapItem:
        return sparse(GapItem,
            service_spec_fact=SimpleNamespace(
                fact_key=key,
                details_json={"name": name, "location": location, "required": param.required},
            ),
            category=category,
            actionable=True,
            matching_rule_id="RULE-COVERAGE-INVESTIGATE",
            status="requires_investigation",
            doc_evidence=[] if issue == "document" else docs,
            matched_capabilities=[],
            code_evidence=[],
            outbound_operations=[],
            uncertainty_notes=[],
            recommended_next_action="",
        )

    origin = row("configuration", host)
    endpoint = row("endpoint", "GET /books/{id}")
    arg = row("request_parameter", "GET /books/{id} " + name)
    response = row("response_handling", "GET /books/{id} responses")
    rows = [origin, endpoint, arg, response]
    limits = ["budget"] if issue == "budget" else []
    localize(spec, cap, rows, limits, resolve_flow=True)
    if issue == "stale":
        cap.snapshot_hash = "other"
    refine(spec, cap, rows, limits)
    return rows


def test_wire_selection_preserves_static_values_and_never_grants_edits() -> None:
    origin, endpoint, arg, response = review()
    assert origin.status == endpoint.status == arg.status == "already_implemented"
    assert response.status == "requires_investigation"
    assert not arg.outbound_operations and not arg.matched_capabilities
    assert "compact" not in arg.explanation


@pytest.mark.parametrize(
    "issue", ["budget", "caller", "hash", "duplicate", "conflict", "truncated", "document", "stale"]
)
def test_do_not_promote_unattributable_evidence(issue: str) -> None:
    origin, _, arg, _ = review(issue=issue)
    assert origin.status != "already_implemented"
    assert arg.status not in {"already_implemented", "optional_unselected"}


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "integer"},
        {"type": "string", "enum": ["tiny"]},
        {"type": "string", "format": "uuid"},
        {"type": "string", "minLength": 10},
    ],
)
def test_static_presence_does_not_prove_schema(schema: dict[str, Any]) -> None:
    arg = review(schema=schema)[2]
    assert arg.status == "partially_implemented"
    assert needs_investigation("r", sparse(PlanFacts, actionable={"r": arg}))


def test_optional_requires_unconditional_closed_input() -> None:
    assert review(name="size")[2].status == "optional_unselected"
    assert (
        review(name="size", description="Required for partner accounts.")[2].status
        == "requires_investigation"
    )
    assert (
        review('return Http::get("https://example.org/books/{$id}?q={$id}");', name="size")[
            2
        ].status
        == "requires_investigation"
    )
    assert (
        review('return Http::get("https://example.org/books/{$id}", $options);', name="size")[
            2
        ].status
        == "requires_investigation"
    )


def test_dynamic_slot_is_not_a_verified_input() -> None:
    arg = review(name="id", location="path")[2]
    assert arg.status == "partially_implemented"
    assert "segment 2" in arg.explanation
    assert needs_investigation("r", sparse(PlanFacts, actionable={"r": arg}))


@pytest.mark.parametrize(
    "assign,expected",
    [
        ("$term=htmlentities($term);", True),
        ("$term=htmlentities($term); $term=rawurlencode($term);", False),
        ("if($ok){$term=htmlspecialchars($term);}", False),
        ("$other=htmlentities($term);", False),
    ],
)
def test_encoding_is_local_to_the_value_and_assignment(assign: str, expected: bool) -> None:
    # Use a fixed path to isolate URL value tracking from slot validation.
    index = inspect_case(
        "try{"
        + assign
        + """
    $url='https://example.org/books?word='.$term.'&page='.$page;
    return Http::get($url);
    } catch (Throwable $e){return null;}"""
    )
    inputs = index.observations[0].url_inputs
    assert inputs and inputs.html_escaped == (["word"] if expected else [])


def test_duplicate_keys_or_extra_query_array_are_not_complete() -> None:
    for tail in ['?view=x&view=y"', '?view=x",$extra']:
        assert (
            review('return Http::get("https://example.org/books/{$id}' + tail + ");")[2].status
            == "requires_investigation"
        )


@pytest.mark.parametrize("check,unsafe", [("", True), ("$code=curl_getinfo($ch);", False)])
def test_read_after_decode_requires_exact_neighboring_statements(check: str, unsafe: bool) -> None:
    index = inspect_case(
        """$ch=curl_init("https://example.org/books");
    $data=curl_exec($ch);
    """
        + check
        + """
    curl_close($ch);
    $data=json_decode($data);
    $rows=$data->rows;"""
    )
    assert any(x.kind == "unchecked" for x in index.observations[0].flow) == unsafe


def test_work_order_preserves_each_review_task_once() -> None:
    inputs = [
        SimpleNamespace(category=k, actionable=k != "endpoint")
        for k in ["error_handling", "request_parameter", "endpoint", "configuration"]
    ]
    ordered = _review_order(sparse(GapMatrix, items=inputs))
    assert [i for _, group in ordered for i in group] == [inputs[3], inputs[1], inputs[0]]


def test_exact_endpoint_gets_guard_in_review_without_provider_promotion() -> None:
    from app.schemas.capability_map import DispatchFact

    idx = inspect_case()
    site = idx.observations[0]
    site.origin = None
    site.flow.append(
        DispatchFact(
            kind="auth", summary="The model guard excludes guest=true.", ref=site.evidence[0]
        )
    )
    cap = sparse(CapabilityMap, repository_index=idx, snapshot_hash="snap")
    ep = SimpleNamespace(path="/books/{id}", server_urls=["https://example.org"], method="GET")
    spec = sparse(ServiceSpec, conflicts=[], endpoints=[ep], base_urls=[])
    item = sparse(GapItem,
        category="endpoint",
        service_spec_fact=SimpleNamespace(fact_key="GET /books/{id}", details_json={}),
        doc_evidence=["doc"],
        code_evidence=site.evidence,
        matching_rule_id="RULE-REQUEST-OBSERVATION",
        actionable=True,
        status="requires_investigation",
    )
    refine(spec, cap, [item], ["partial"])
    assert "excluded record" in item.recommended_next_action
    assert item.status == "requires_investigation"
