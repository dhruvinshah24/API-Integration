"""No authority for advisory architecture, including on unfamiliar providers."""

from __future__ import annotations

import io
import uuid

import pytest
from docx import Document

from app.core.errors import ValidationDomainError
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.laravel_design import build_design, eligible_design
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.reports import ReportContext, design_report
from evaluation.run import replay
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_phase4_1_gap_matrix import _make_base_cap, _make_base_spec
from tests.unit.test_postman_operation_evidence import _parse

PEER = "app/Clients/Legacy.php"


def test_optional_header_review_preserves_original_evidence_and_required_headers() -> None:
    from app.services.planning.evidence_review import header_wording

    _, _, gap = sources()
    item = gap.items[0].model_copy(deep=True, update={
        "category": "http_header", "status": "missing", "matching_rule_id": "RULE-HDR-MISSING",
        "explanation": "Missing required header Accept",
    })
    item.service_spec_fact.details_json.update(header_name="Accept", required=False)
    reviewed = header_wording(item)
    assert reviewed.requirement_id == item.requirement_id
    assert reviewed.status == item.status
    assert "required header" not in reviewed.explanation
    assert "does not establish failure" in reviewed.risk_or_impact
    assert "default headers" in reviewed.recommended_next_action
    assert item.explanation == "Missing required header Accept"
    item.service_spec_fact.details_json["required"] = True
    assert header_wording(item) == item


def test_partial_design_boundaries_require_actual_evidence() -> None:
    from app.services.planning.evidence_review import review_notes

    login = {"method": "POST", "path": "/auth/login", "responses": [
        {"status_code": "500", "description": "invalid-credentials", "confidence": "inferred"},
        {"status_code": "401", "confidence": "documented"},
    ]}
    case = {"method": "POST", "path": "/case"}
    goal = "Partial source slice. Proposed supplier intake."
    notes = " ".join(review_notes(goal, {"endpoints": [login, case]}, {"app/Models/Supplier.php"}))
    assert "partial repository snapshot" in notes and "ownership" in notes
    assert "HTTP 500" in notes and "HTTP 401" in notes and "separate scope" in notes
    assert not review_notes("Upload", {"endpoints": [case]}, set())
    extra = {"method": "GET", "path": "/result"}
    assert "separate scope" not in " ".join(
        review_notes(goal, {"endpoints": [login, case, extra]}, set())
    )


def sources() -> tuple[ServiceSpec, CapabilityMap, GapMatrix]:
    spec = _make_base_spec(str(uuid.uuid4()), title="Copperline Billing")
    cap = _make_base_cap(
        str(uuid.uuid4()),
        routes=[],
        external_http_clients=[],
        auth_and_middleware=[],
        responses_and_errors=[],
        validation_rules=[],
        repository_index={
            "snapshot_hash": "b" * 64,
            "files": [{"path": PEER, "state": "parsed", "role": "client", "module": "billing"}],
            "symbols": [
                {
                    "kind": "class",
                    "path": PEER,
                    "name": r"App\Clients\Legacy",
                    "start": 3,
                    "end": 12,
                }
            ],
            "edges": [],
            "warnings": [],
        },
    )
    return spec, cap, _match(spec, cap, rules_version="gap-rules-1.16")


def test_design_is_separate_and_complete() -> None:
    spec, cap, gap = sources()
    sample = next(c for c in replay("v1", "mock")[0]["cases"] if c["case"] == "payments")
    candidate = IntegrationPlanDraft.model_validate(sample["plan"]["draft"])
    assert not eligible_design(gap, candidate)
    compiled = compile_reviewed_plan(candidate, build_plan_facts(spec, gap, cap, {PEER}))
    assert eligible_design(gap, compiled)
    design = build_design(gap, spec, cap, {PEER}, "Bill account")
    assert len(design.proposals) == 1
    assert design.proposals[0].path == "app/Clients/CopperlineClient.php"
    assert compiled.plan_review and not compiled.plan_review.steps
    assert not compiled.proposed_file_changes and not compiled.api_integration_steps
    context = ReportContext("Billing", "Bill account", spec.title, "example.zip")
    md = design_report(context, gap, design, 1, markdown=True).decode()
    doc = Document(io.BytesIO(design_report(context, gap, design, 1, markdown=False)))
    word = "\n".join(p.text for p in doc.paragraphs)
    for text in [word, md]:
        assert (
            "Design only" in text
            and "Fake HTTP 422" in text
            and "amount (integer, required)" in text
        )
        assert design.digest() in text
        for item in gap.items:
            if item.status != "already_implemented":
                assert text.count(item.requirement_id) == 1
    compiled.plan_review.dispositions.pop()
    with pytest.raises(ValidationDomainError):
        eligible_design(gap, compiled)


def test_design_package_has_one_safe_trace_for_each_requirement() -> None:
    import csv
    import zipfile

    from app.services.planning.design_package import FILES, design_view, enrich_design, render

    spec, cap, gap = sources()
    original = build_design(gap, spec, cap, {PEER}, "Bill account")
    design = enrich_design(original)
    assert original.digest() != design.digest()
    assert original.version == "laravel-design-v1"
    assert design_view(gap, design)["digest"] == design.digest()
    assert all("convention:" in p.purpose for p in design.proposals)
    context = ReportContext("<script>alert(0)</script>", "", spec.title, "example.zip")
    gap.items[0].requirement_description = "=1+1"
    with zipfile.ZipFile(io.BytesIO(render("package.zip", context, gap, design, 1, "job"))) as z:
        assert set(z.namelist()) == {v[0] for k, v in FILES.items() if k != "package.zip"}
        assert b"<script>" not in z.read("START-HERE.html")
        rows = list(csv.DictReader(io.StringIO(
            z.read("Requirement-Traceability.csv").decode("utf-8-sig")
        )))
        assert rows[0]["description"] == "'=1+1"
        assert [r["id"] for r in rows] == [i.requirement_id for i in gap.items]
        assert all(r["job"] == "job" for r in rows)
        technical = z.read("Technical-Report.md").decode()
        assert all(i.requirement_id in technical for i in gap.items)
        report = Document(io.BytesIO(z.read("Gap-Analysis-Report.docx")))
        assert design.digest() in "\n".join(p.text for p in report.paragraphs)
        for filename in ["Technical-Report.md", "Implementation-Plan.md", "START-HERE.html"]:
            assert design.digest().encode() in z.read(filename)


def test_ambiguous_or_collision_never_suggests_path() -> None:
    spec, cap, gap = sources()
    assert not build_design(gap, spec, cap, set(), "").proposals
    assert not build_design(
        gap, spec, cap, {PEER, "app/clients/COPPERLINECLIENT.php"}, ""
    ).proposals
    assert cap.repository_index
    cap.repository_index.snapshot_hash = "d" * 64
    with pytest.raises(ValidationDomainError):
        build_design(gap, spec, cap, {PEER}, "")


def test_no_design_for_existing_operation() -> None:
    spec = _make_base_spec(str(uuid.uuid4()))
    cap = _make_base_cap(str(uuid.uuid4()))
    with pytest.raises(ValidationDomainError, match="No missing"):
        build_design(_match(spec, cap), spec, cap, set(), "")


def test_token_dependency_requires_actual_variable_binding() -> None:
    spec, cap, _ = sources()
    login = _parse().endpoints[0]
    spec.endpoints.append(login)
    spec.auth_schemes[0].description = "Uses {{sessionId}}"
    gap = _match(spec, cap, rules_version="gap-rules-1.16")
    design = build_design(gap, spec, cap, {PEER}, "")
    assert design.sections[1].title.startswith("Authentication prerequisite")
    assert design.sections[1].title in design.sections[2].after
    spec.auth_schemes[0].description = "Uses {{different}}"
    other = build_design(_match(spec, cap, rules_version="gap-rules-1.16"), spec, cap, {PEER}, "")
    assert all(len(s.after) <= 1 for s in other.sections)
    assert design.digest() != other.digest()
