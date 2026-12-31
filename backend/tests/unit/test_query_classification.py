"""Offline contract checks for static bindings vs optional query inputs."""
from __future__ import annotations

from types import SimpleNamespace as Stub

import pytest

from app.schemas.capability_map import (
    CapabilityMap,
    CodeEvidenceRef,
    RequestSlot,
    RequestTrace,
)
from app.schemas.documentation import ParameterSpec, ServiceSpec
from app.schemas.planning import GapItem
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.request_evidence import mapped, project
from app.services.planning.requirement_extractor import CanonicalRequirement
from tests.fixtures_typed import sparse


@pytest.mark.parametrize(
    "conditional,choices,expected",
    [(False, ["day"], True), (True, ["day"], False), (False, ["week"], False)],
)
def test_static_defaults(conditional: bool, choices: list[str], expected: bool) -> None:
    slot = RequestSlot.model_construct(
        name="period",
        location="query",
        config_key="schedule.period",
        values=["day"],
        transform="string cast",
        evidence=[sparse(CodeEvidenceRef)],
        conditional=conditional,
    )
    p = ParameterSpec(
        name="period", location="query", schema_def={"type": "string", "enum": choices}
    )
    assert mapped(slot, p) is expected


@pytest.mark.parametrize("explode", ["false", "true"])
def test_array_encoding(explode: str) -> None:
    _, spec = extract_openapi_document(
        (
            """openapi: 3.0.3
info: {title: Stock, version: '1'}
paths:
  /check:
    get:
      parameters:
        - name: fields
          in: query
          explode: """
            + explode
            + """
          schema: {type: array, items: {type: string, enum: [size, price]}}
      responses: {'200': {description: OK}}
"""
        ).encode(),
        source_id="doc",
        filename="spec.yml",
    )
    p = spec.endpoints[0].parameters[0]
    slot = RequestSlot.model_construct(
        name="fields",
        location="query",
        transform="comma-joined list",
        values=["price"],
        evidence=[sparse(CodeEvidenceRef)],
    )
    assert mapped(slot, p) is (explode == "false")


@pytest.mark.parametrize(
    "required,description,expected",
    [
        (True, "", "requires_investigation"),
        (False, "", "optional_unselected"),
        (False, "Only required for commercial subscriptions.", "requires_investigation"),
        (False, "Required when imported.", "requires_investigation"),
    ],
)
def test_optional_does_not_grant_coverage_or_hide_conditions(
    required: bool, description: str, expected: str
) -> None:
    param = Stub(
        name="region",
        location="query",
        description=description,
        required=required,
        confidence="documented",
        evidence=[Stub(format="openapi_yaml")],
    )
    ep = Stub(
        method="GET", path="/stock", server_urls=["https://stock.example.org"], parameters=[param]
    )
    trace = RequestTrace(
        site="x", method="GET", url="https://stock.example.org/stock", configured=False, evidence=[]
    )
    trace.digest = trace.compute_digest()
    client = Stub(call_site_id="x", request_trace=trace)
    req = sparse(CanonicalRequirement,
        related_conflicts=[],
        metadata={"name": "region", "location": "query"},
        fact_ref=Stub(fact_key="GET /stock region"),
    )
    item = sparse(GapItem,
        status="requires_investigation",
        matching_rule_id="fallback",
        category="request_parameter",
        uncertainty_notes=[],
        requirement_description="Region",
        service_spec_fact=Stub(details_json={}),
        doc_evidence=param.evidence,
    )
    project(
        sparse(ServiceSpec, endpoints=[ep]),
        sparse(CapabilityMap, external_http_clients=[client]),
        [req],
        [item],
        classify=True,
    )
    assert item.status == expected
