"""Independent first-pass expectations. No network, repository execution or persisted runs."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import DynamicConstructRecord
from app.schemas.documentation import ParameterSpec
from app.services.ai.base import AIInvalidResponseError
from app.services.planning.design_package import design_view
from app.services.planning.first_pass import MappedProposal, first_pass, verify_design
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_laravel_layout import COMPOSER, project
from tests.unit.test_native_providers import MODELS, envelope, request, wire

RULES = "gap-rules-1.17"


@pytest.mark.parametrize("name", ["gemini", "anthropic"])
def test_provider_identity(name: str) -> None:
    data = envelope(name, "{}")
    provider = wire(name, lambda _: httpx.Response(200, json=data))
    assert provider.generate_structured_json(request(name)).metadata["reported_model"] is None
    field = "modelVersion" if name == "gemini" else "model"
    data[field] = MODELS[name] + "-001"
    assert (
        provider.generate_structured_json(request(name)).metadata["reported_model"] == data[field]
    )
    data[field] = MODELS[name] + "-lite"
    with pytest.raises(AIInvalidResponseError, match="different model"):
        provider.generate_structured_json(request(name))


@pytest.mark.parametrize("root", ["", "Package/"])
def test_first_pass_links_each_requirement(root: str) -> None:
    _, spec, cap, _, files = project(root)
    gap = _match(spec, cap, rules_version=RULES)
    result = first_pass(gap, spec, cap, files, "Review", root + "composer.json", COMPOSER)
    assert gap.summary.total_requirements == gap.summary.missing == 6
    assert all(i.doc_evidence and i.explanation for i in gap.items)
    assert {p.role for p in result.proposals} == {
        "client",
        "request",
        "service",
        "controller",
        "test",
    }
    assert all(isinstance(p, MappedProposal) and "Inferred" in p.basis for p in result.proposals)
    view = design_view(gap, result)
    assert len(view["trace"]) == 6
    assert {row["disposition"] for row in view["trace"]} == {"investigation"}
    assert not {"steps", "approved_files"} & view.keys()
    for item in gap.items:
        rid = item.requirement_id
        (section,) = [s for s in result.sections if rid in s.requirements]
        assert any(check.startswith(rid) for check in section.checks)
        assert any(
            isinstance(p, MappedProposal) and rid in p.requirements for p in result.proposals
        )
    with pytest.raises(ValidationDomainError):
        verify_design(replace(result, sections=result.sections[:-1]), gap, files, root)
    with pytest.raises(ValidationDomainError):
        verify_design(replace(result, proposals=result.proposals[::-1]), gap, files, root)


@pytest.mark.parametrize("failure", ["bootstrap", "composer", "partial", "dynamic", "unknown"])
def test_unestablished_architecture_keeps_questions(failure: str) -> None:
    _, spec, cap, _, files = project()
    composer = COMPOSER
    if failure == "bootstrap":
        files.remove("bootstrap/app.php")
    elif failure == "composer":
        composer = "{}"
    elif failure == "partial":
        cap.coverage.truncated = True
    elif failure == "dynamic":
        cap.coverage.unresolved_dynamic_constructs.append(
            DynamicConstructRecord(
                file_path="app/Fixture.php", line=3, kind="http", reason="unresolved dispatch"
            )
        )
    else:
        cap.framework_detection.primary_framework = "generic_php"
        composer = '{"autoload":{"psr-4":{"Other\\\\":"src/"}}}'
    gap = _match(spec, cap, rules_version=RULES)
    result = first_pass(gap, spec, cap, files, "Review", "composer.json", composer)
    assert not result.proposals and result.questions
    assert "Incomplete draft" in result.evidence[0]
    assert len(design_view(gap, result)["trace"]) == gap.summary.total_requirements


def test_conflicting_duplicate_and_provenance() -> None:
    _, spec, cap, _, files = project()
    ep = spec.endpoints[0]
    other = ep.model_copy(deep=True)
    other.evidence[0].filename = "second.yaml"
    spec.endpoints.append(other)
    snapshot = spec.model_dump()
    gap = _match(spec, cap, rules_version=RULES)
    assert spec.model_dump() == snapshot
    assert gap.summary.total_requirements == gap.summary.missing == 6
    endpoint = next(i for i in gap.items if i.category == "endpoint")
    assert len(endpoint.doc_evidence) == 2
    other.operation_id = "differentAction"
    conflict = _match(spec, cap, rules_version=RULES)
    assert conflict.summary.total_requirements == 6
    row = next(i for i in conflict.items if i.category == "endpoint")
    assert row.status == "requires_investigation"
    assert row.matching_rule_id == "RULE-SOURCE-DISAGREEMENT"
    result = first_pass(conflict, spec, cap, files, "Review", "composer.json", COMPOSER)
    assert not result.proposals and any("duplicate" in q for q in result.questions)


def test_reserved_origin_preserves_real_operation() -> None:
    _, spec, cap, _, files = project()
    fake = spec.endpoints[0].model_copy(deep=True)
    fake.server_urls = ["https://training.invalid.:443"]
    fake.path = "/training"
    fake.operation_id = "training"
    spec.endpoints.append(fake)
    gap = _match(spec, cap, rules_version=RULES)
    assert gap.summary.total_requirements == 10
    simulated = [i for i in gap.items if "/training" in i.service_spec_fact.fact_key]
    assert len(simulated) == 4
    assert all(i.status == "requires_investigation" for i in simulated)
    assert gap.summary.missing == 6
    result = first_pass(gap, spec, cap, files, "Review", "composer.json", COMPOSER)
    assert all(
        isinstance(p, MappedProposal)
        and not set(p.requirements).intersection(i.requirement_id for i in simulated)
        for p in result.proposals
    )


def test_optional_and_conditional_fields_and_missing_security() -> None:
    _, spec, cap, _, files = project()
    spec.auth_schemes.clear()
    ep = spec.endpoints[0]
    ep.auth_scheme_names.clear()
    ep.parameters.append(ParameterSpec(name="X-Mode", location="header", confidence="inferred"))
    assert ep.request_body
    ep.request_body.schemas_by_content_type["application/json"]["oneOf"] = [{}, {}]
    gap = _match(spec, cap, rules_version=RULES)
    result = first_pass(gap, spec, cap, files, "Review", "composer.json", COMPOSER)
    assert any("public or inherited" in q for q in result.questions)
    assert any("alternatives" in q for q in result.questions)
    assert "X-Mode (requiredness unconfirmed)" in str(result.sections)
    assert not any(i.category == "authentication" for i in gap.items)


@pytest.mark.parametrize("framework", ["laravel", "generic_php"])
def test_nonstandard_package_observed_transport(framework: str) -> None:
    _, spec, cap, _, files = project()
    idx = cap.repository_index
    assert idx
    cap.framework_detection.primary_framework = framework  # type: ignore[assignment]
    files.remove("app/Fixture.php")
    target = "src/Transport/LegacyClient.php"
    files.add(target)
    idx.files[-1].path = target
    idx.files[-1].role = "client"
    idx.symbols[0].path = target
    idx.symbols[0].name = r"Acme\Transport\LegacyClient"
    composer = json.loads(COMPOSER)
    if framework == "generic_php":
        composer.pop("require")
        files = {target, "composer.json"}
        idx.files = idx.files[-1:]
    composer["autoload"]["psr-4"] = {"Acme\\": "src/"}
    gap = _match(spec, cap, rules_version=RULES)
    result = first_pass(gap, spec, cap, files, "Review", "composer.json", json.dumps(composer))
    assert len(result.proposals) == (1 if framework == "generic_php" else 5)
    first = result.proposals[0]
    assert isinstance(first, MappedProposal)
    assert first.path == "src/Transport/CopperlineClient.php"
    assert first.symbol == r"Acme\Transport\CopperlineClient::send"
    assert target in first.basis and "Observed" in first.basis
    assert gap.summary.missing == 6


def test_get_without_inputs_does_not_generate_request_validator() -> None:
    from app.services.ingestion.openapi_parser import extract_openapi_document

    doc = {
        "openapi": "3.0.3",
        "info": {"title": "Tree Index", "version": "1.0"},
        "paths": {
            "/trees": {
                "get": {
                    "responses": {
                        "200": {"description": "OK"},
                        "401": {"description": "Denied"},
                    }
                }
            }
        },
    }
    _, parsed = extract_openapi_document(
        json.dumps(doc).encode(), source_id="origin", filename="api.json"
    )
    _, spec, cap, _, files = project()
    spec.endpoints = parsed.endpoints
    spec.title = "Tree Index"
    spec.auth_schemes = []
    gap = _match(spec, cap, rules_version=RULES)
    assert gap.summary.total_requirements == gap.summary.missing == 3
    design = first_pass(gap, spec, cap, files, "Index", "composer.json", COMPOSER)
    assert [p.role for p in design.proposals] == ["client", "service", "controller", "test"]
    assert "GET /trees" in str(design.sections)
    assert "401 lacks a body schema" in str(design.questions)
    assert "Bearer" not in str(design)
    assert "Copperline" not in str(design)


def test_postman_conditional_and_offline_exports() -> None:
    import io

    from docx import Document

    from app.services.planning.reports import ReportContext, design_report
    from tests.unit.test_postman_operation_evidence import _parse

    _, spec, cap, _, files = project()
    spec.endpoints = _parse().endpoints
    spec.auth_schemes = []
    gap = _match(spec, cap, rules_version=RULES)
    assert gap.summary.total_requirements == gap.summary.missing == 4
    design = first_pass(gap, spec, cap, files, "Documents", "composer.json", COMPOSER)
    assert "mandatory if kind = CREDIT" in str(design.questions)
    assert "401 lacks a body schema" in str(design.questions)
    context = ReportContext("Review", "Documents", spec.title, "example.zip")
    md = design_report(context, gap, design, 1, markdown=True).decode()
    word = Document(io.BytesIO(design_report(context, gap, design, 1, markdown=False)))
    assert r"batch.files\[\].resource" in md
    for report in (md.replace(r"\[\]", "[]"), "\n".join(p.text for p in word.paragraphs)):
        assert "batch.files[].resource" in report
        assert "401 lacks a body schema" in report
        assert "never-print" not in report
        assert all(row.requirement_id in report for row in gap.items)


def test_reviewed_custom_namespace_still_investigation_only() -> None:
    from app.services.planning.developer_review import ReviewRequest, compile_revision, prompts

    _, spec, cap, _, files = project()
    idx = cap.repository_index
    assert idx
    idx.symbols[0].name = r"Vendor\Web\Fixture"
    composer = json.loads(COMPOSER)
    composer["autoload"]["psr-4"] = {"Vendor\\Web\\": "app/"}
    gap = _match(spec, cap, rules_version=RULES)
    design = first_pass(gap, spec, cap, files, "Review", "composer.json", json.dumps(composer))
    payload = ReviewRequest.model_validate(
        {
            "digest": design.digest(),
            "revision": 0,
            "action": "generate",
            "components": [
                {
                    "role": p.role,
                    "path": p.path,
                    "responsibility": p.purpose,
                    "decision": "confirmed",
                    "comment": "",
                }
                for p in design.proposals
            ],
            "questions": [
                {"key": p["key"], "answer": "", "decision": "unresolved", "comment": ""}
                for p in prompts(design)
            ],
        }
    )
    reviewed = compile_revision(design, gap, cap, files, payload, [])
    plan = reviewed["plan"]
    assert plan["approved"] is False and plan["executable"] is False
    assert plan["status"] == "review_only" and len(plan["open"]) == len(design.questions)
    assert r"Vendor\Web\Clients\CopperlineClient" in reviewed["components"][0]["symbol"]
    assert len(plan["trace"]) == 6
    assert all(row["disposition"] == "investigation" for row in plan["trace"])
    payload.components[0].path = "other/Clients/CopperlineClient.php"
    with pytest.raises(ValidationDomainError):
        compile_revision(design, gap, cap, files, payload, [])


@pytest.mark.parametrize(
    "case", ["standard", "package", "postman", "partial", "dynamic", "no-bootstrap"]
)
def test_isolated_mock_first_generation(case: str) -> None:
    from app.core.config import Settings
    from app.services.ai.context_builder import build_secure_planning_context
    from app.services.ai.mock_provider import MockAIProvider
    from app.services.ai.prompts import build_default_prompt_registry
    from app.services.ai.review_coordinator import InvestigationOnlyError, coordinate_plan_review
    from app.services.planning.first_pass import advisory_only, planning_notes
    from app.services.planning.plan_compiler import compile_reviewed_plan
    from app.services.planning.plan_review import build_plan_facts
    from tests.unit.test_plan_self_review import MemoryLedger
    from tests.unit.test_postman_operation_evidence import _parse

    root = "Package/" if case == "package" else ""
    _, spec, cap, _, files = project(root)
    if case == "postman":
        spec.endpoints = _parse().endpoints
        spec.auth_schemes = []
    if case == "partial":
        cap.coverage.truncated = True
    if case == "dynamic":
        cap.coverage.unresolved_dynamic_constructs.append(
            DynamicConstructRecord(
                file_path="app/Fixture.php", line=3, kind="http", reason="unknown"
            )
        )
    if case == "no-bootstrap":
        files.remove("bootstrap/app.php")
    gap = _match(spec, cap, rules_version=RULES)
    facts = planning_notes(build_plan_facts(spec, gap, cap, files), spec, cap)
    context = build_secure_planning_context(
        integration_title=case,
        integration_goal="Prepare integration",
        spec=spec,
        capability_map=cap,
        gap_matrix=gap,
        operation_evidence=facts.operation_evidence,
        planning_facts=facts,
        repo_manifest_files=files,
        context_version="review-v3",
    )
    ledger = MemoryLedger()
    provider = MockAIProvider()
    settings = Settings.model_construct(ai_provider="mock", ai_model="mock-planner-v1")
    with pytest.raises(InvestigationOnlyError) as stop:
        coordinate_plan_review(
            provider=provider,
            settings=settings,
            context=context,
            template=build_default_prompt_registry().get("integration_plan_draft"),
            facts=facts,
            compile_plan=lambda d: compile_reviewed_plan(d, facts),
            ledger=ledger,
            check_abort=lambda: None,
        )
    assert len(provider.calls) == len(ledger.results) == 2
    assert provider.calls[0].metadata["review_stage"] == "initial"
    assert provider.calls[1].metadata["prompt_template_id"] == "integration_plan_critic"
    assert all(
        r["response_provider"] == "mock"
        and r["response_model"] == "mock-planner-v1"
        and len(r["output_schema_sha256"]) == 64
        for r in ledger.results
    )
    draft = stop.value.draft
    assert draft.plan_review and not draft.plan_review.steps
    assert "Snapshot only" in str(draft.plan_review.analysis_notes)
    rows = draft.plan_review.dispositions
    assert len(rows) == len(gap.items) == (4 if case == "postman" else 6)
    assert {r.requirement_id for r in rows} == {i.requirement_id for i in gap.items}
    assert all(r.kind == "investigation" for r in rows)
    design = first_pass(
        gap, spec, cap, files, "Prepare integration", root + "composer.json", COMPOSER
    )
    if case in ("standard", "package", "postman"):
        assert advisory_only(gap, draft) and len(design.proposals) == 5
    else:
        assert not design.proposals and "Incomplete draft" in design.evidence[0]
    if case == "partial":
        assert gap.summary.undetermined == 6


def test_budget_retains_all_actionable_rows_and_audits_preview_limit() -> None:
    from app.schemas.ai import DeveloperGuidance
    from app.services.ai.context_builder import build_secure_planning_context
    from app.services.planning.plan_review import ScopeAnchor, build_plan_facts

    _, spec, cap, _, files = project()
    base = spec.endpoints[0]
    spec.endpoints = [
        base.model_copy(
            deep=True, update={"path": f"/v1/payments{i}", "operation_id": f"create{i}"}
        )
        for i in range(14)
    ]
    gap = _match(spec, cap, rules_version=RULES)
    assert gap.summary.total_requirements == gap.summary.missing == 58
    facts = build_plan_facts(spec, gap, cap, files)
    guidance = {}
    for i, item in enumerate(gap.items):
        if item.category != "request_payload":
            continue
        rid = item.requirement_id
        facts.scope_by_requirement[rid] = (
            ScopeAnchor("app/Fixture.php", rf"App\Fixture::send{i}", rid),
        )
        guidance[rid] = DeveloperGuidance(
            operation=item.service_spec_fact.fact_key,
            current=[],
            related=[],
            instructions=["Check amount and currency"],
            examples=[],
            responses=[],
            authentication="BearerAuth",
            testing=["Compare captured requests"],
        )
    assert len(guidance) == 14
    ctx = build_secure_planning_context(
        integration_title="Large",
        integration_goal="Review the contract",
        spec=spec,
        capability_map=cap,
        gap_matrix=gap,
        operation_evidence=facts.operation_evidence,
        planning_facts=facts,
        developer_guidance=guidance,
        repo_manifest_files=files,
        context_version="review-v3",
        max_context_chars=32000,
        max_input_tokens=8000,
    )
    brief = json.loads(
        next(
            line
            for line in ctx.user_content.splitlines()
            if line.startswith("PLANNING_BRIEF_JSON: ")
        ).split(": ", 1)[1]
    )
    assert {r["requirement_id"] for r in brief["gap_items"]} == set(facts.actionable)
    assert ctx.truncated and ctx.char_count <= 32000 and ctx.estimated_input_tokens <= 8000
    assert 0 < len(brief["scoped_evidence_preview"]) <= 12
    assert any("scoped previews" in s for s in ctx.omitted_fields)
