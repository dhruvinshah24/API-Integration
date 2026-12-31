"""Unrelated service names, alternate layouts and negative evidence controls."""

import json
from dataclasses import replace
from typing import Any

import pytest

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import IndexedFile, IndexedSymbol, ServiceCapability
from app.services.ingestion.postman_parser import extract_postman_document
from app.services.planning.first_pass import MappedProposal, first_pass, verify_design
from app.services.planning.integration_boundary import production_map
from app.services.planning.provenance_validator import build_capability_index
from app.services.planning.workflow_guidance import _mapping
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_laravel_layout import COMPOSER, project

RULES = "gap-rules-1.18"


@pytest.mark.parametrize("root", ["", "Acme/"])
def test_testcase_is_neither_service_nor_feature_suite(root: str) -> None:
    _, spec, cap, _, files = project(root)
    spec.endpoints[0].path = "/case"
    idx = cap.repository_index
    assert idx
    cap.services = []
    for name in ["TestCase", "Unit/ParserTest", "Feature/IntakeTest"]:
        path = root + "tests/" + name + ".php"
        files.add(path)
        idx.files.append(IndexedFile(path=path, role="test", state="parsed", module="test"))
        symbol = "Tests\\" + name.replace("/", "\\")
        idx.symbols.append(IndexedSymbol(path=path, kind="class", name=symbol, start=4, end=11))
        cap.services.append(
            ServiceCapability(
                file_path=path,
                class_fqn=symbol,
                implementation_status="unknown",
                confidence="inferred",
            )
        )
    old = _match(spec, cap, rules_version="gap-rules-1.17")
    assert old.items[2].matching_rule_id == "RULE-EP-NAME-ONLY-GUARD"
    gap = _match(spec, cap, rules_version=RULES)
    assert gap.items[2].status == "missing"
    composer = json.loads(COMPOSER)
    composer["autoload-dev"] = {"psr-4": {"Tests\\": "tests/"}}
    result = first_pass(
        gap, spec, cap, files, "Assess", root + "composer.json", json.dumps(composer)
    )
    assert result.proposals[-1].path == "tests/Feature/CopperlineIntegrationTest.php"
    cap.services.append(
        cap.services[0].model_copy(
            update={
                "file_path": root + "app/Services/CaseManager.php",
                "class_fqn": r"App\Services\CaseManager",
            }
        )
    )
    registry = build_capability_index(cap)
    clean, filtered = production_map(cap, registry)
    assert len(clean.services) == 1 and filtered.service_ids == registry.service_ids[-1:]
    assert len(cap.services) == 4
    assert _match(spec, cap, rules_version=RULES).items[2].status == "requires_investigation"


@pytest.mark.parametrize("source", ["inherited", "explicit", "different", "distinct"])
def test_token_flow_does_not_generalize_to_explicit_exchange(source: str) -> None:
    _, spec, cap, _, files = project()
    auth = {
        "type": "bearer",
        "bearer": [{"key": "token", "value": "{{sessionId}}", "type": "string"}],
    }
    req: dict[str, Any] = {"method": "POST", "url": "https://example.test/sessions"}
    if source == "explicit":
        req["auth"] = auth
    field = "other" if source == "different" else "sessionId"
    issue = {
        "name": "Issue",
        "request": req,
        "response": [{"code": 200, "body": '{"sessionId":"private-value"}'}],
        "event": [
            {
                "listen": "test",
                "script": {
                    "exec": [
                        "const r = pm.response.json();",
                        'pm.collectionVariables.set("' + field + '", r.sessionId);',
                    ]
                },
            }
        ],
    }
    send: dict[str, Any] = {
        "name": "Send",
        "request": {
            "method": "POST",
            "url": "https://example.test/batches",
            "body": {"mode": "raw", "raw": '{"resource":"hidden"}'},
        },
    }
    raw = {
        "info": {
            "name": "Parcel",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "auth": auth,
        "item": [
            {
                "name": "Transfer",
                "item": [send],
                "description": "| Parameter | Type | Description | Required |\n"
                "| --- | --- | --- | --- |\n"
                "| resource | string | data:application/pdf;base64,JVBE | Yes |",
            },
            {"name": "Security", "item": [issue], "description": "Token valid for up to 3 hours."},
        ],
    }
    if source == "distinct":
        send["request"]["auth"] = {
            "type": "bearer",
            "bearer": [{"key": "token", "value": "{{otherSecret}}", "type": "string"}],
        }
    parsed = extract_postman_document(
        json.dumps(raw).encode(), source_id="doc", filename="spec.json"
    )
    spec.endpoints = parsed.endpoints
    spec.auth_schemes = parsed.auth_schemes
    gap = _match(spec, cap, rules_version=RULES)
    conflicts = [i for i in gap.items if i.matching_rule_id == "RULE-TOKEN-BOOTSTRAP"]
    if source != "inherited":
        assert not conflicts
        return
    assert len(conflicts) == 1 and conflicts[0].status == "requires_investigation"
    design = first_pass(gap, spec, cap, files, "Transfer", "composer.json", COMPOSER)
    _, login, submit = design.sections
    assert login.title == "Authentication prerequisite · POST /sessions"
    assert login.title in submit.after and "3 hours" in str(login.actions)
    assert "Bootstrap authentication is unresolved" in str(login.actions)
    assert "Unresolved discrepancy" in str(login.actions)
    assert "Send no inherited" not in str(login.actions)
    assert "Apply the operation's security contract" not in str(login.actions)
    assert "Bearer scheme" in str(submit.actions)
    assert "until bootstrap authentication is confirmed" in str(login.checks)
    historical = first_pass(
        gap, spec, cap, files, "Transfer", "composer.json", COMPOSER,
        version="evidence-design-v5",
    )
    assert "Send no inherited" in str(historical.sections[1].actions)
    assert historical.digest() != design.digest()
    assert "data:application/pdf;base64," in str(submit.actions)
    assert "private-value" not in str(design) and "hidden" not in str(design)
    client = design.proposals[0]
    assert isinstance(client, MappedProposal)
    assert set(client.requirements) == {i.requirement_id for i in gap.items}
    broken = replace(client, requirements=login.requirements)
    with pytest.raises(ValidationDomainError, match="Incomplete client"):
        verify_design(replace(design, proposals=(broken, *design.proposals[1:])), gap, files, "")
    with pytest.raises(ValidationDomainError, match="Unlinked"):
        verify_design(
            replace(design, sections=(*design.sections[:2], replace(submit, after=()))),
            gap,
            files,
            "",
        )


def test_mapping_never_guesses_secrets_or_conditional_amounts() -> None:
    fields: dict[str, dict[str, Any]] = {
        "batch.category": {"enum": ["STANDARD", "PLUS"]},
        "batch.amount": {"x-postman-condition": "mandatory if kind = CREDIT"},
        "batch.password": {},
        "batch.files[].resource": {"x-postman-data-uri-prefix": "data:application/pdf;base64,"},
    }
    options = {
        "tier": {"Account.tier"},
        "amount": {"Account.amount"},
        "password": {"Account.password"},
        "bytes": {"File.bytes"},
    }
    rules = {"tier": {"STANDARD", "PLUS"}, "line": {"CREDIT", "CASH"}}
    result = str(_mapping(fields, options, rules, True))
    assert "Account.tier" in result and "File.bytes" in result and "exactly once" in result
    assert "Account.amount" not in result and "Account.password" not in result
    assert "Hold batch.amount" in result and "line" in result
    options["tier"].add("Invoice.tier")
    assert "Confirm source of batch.category" in str(_mapping(fields, options, rules, True))


def test_pinned_workflow_is_advisory_and_does_not_read_test_service_facts() -> None:
    from app.schemas.capability_map import SourceEdge
    from app.services.planning.workflow_guidance import ground

    design, spec, cap, _, _ = project("Depot/")
    idx = cap.repository_index
    assert idx
    sources = {}
    for role, symbol, line in [
        ("model", r"App\Models\Parcel::pieces", "return $this->hasMany(Piece::class);"),
        (
            "service",
            r"App\Services\Intake::stage",
            "DB::transaction(function() {\n"
            "if (!$row->release || !$row->pieces()->exists()) return;\n"
            "$row->status = $step === 'check' ? 'pending' : 'available';\n});",
        ),
        ("controller", r"App\Http\Controllers\Parcels::store", "$this->service->stage();"),
        ("test", r"Tests\Feature\WorkflowTest::test_store", "Http::assertNothingSent();"),
        ("request", r"App\Http\Requests\CreateParcel::rules", "'class' => ['in:BASIC,PLUS'],"),
    ]:
        path = "Depot/" + symbol.split("::")[0].replace("\\", "/") + ".php"
        sources[path] = line
        idx.files.append(IndexedFile(path=path, role=role, state="parsed", module="depot"))
        idx.symbols.append(IndexedSymbol(name=symbol, kind="method", path=path, start=1, end=5))
    from app.schemas.capability_map import CodeEvidenceRef, CodeRouteCapability

    handler = r"App\Http\Controllers\Parcels::store"
    cap.routes = [
        CodeRouteCapability(
            implementation_status="explicitly_implemented",
            confidence="documented",
            method="POST",
            path="/deliveries",
            handler_symbol=handler,
            evidence=[
                CodeEvidenceRef(
                    file_path="Depot/routes/web.php",
                    line_start=3,
                    line_end=3,
                    repo_source_id=cap.repo_source_id,
                    extraction_method="php_ast",
                    confidence="documented",
                )
            ],
        )
    ]
    idx.edges = [
        SourceEdge(
            source=handler,
            target=r"App\Services\Intake::stage",
            kind="typed_call",
            path="Depot/App/Http/Controllers/Parcels.php",
            line=1,
            confidence="inferred",
        )
    ]
    result = ground(design, cap, spec, sources, "Preserve intake and prevent duplicates.")
    for term in [
        "POST /deliveries",
        "Intake::stage",
        "pending",
        "available",
        "release",
        "Parcel::pieces",
        "WorkflowTest::test_store",
        "CreateParcel::rules",
        "simultaneous submissions",
        "authorized parent",
    ]:
        assert term in str(result)
    assert "reviewer action" not in str(result)
    assert "specific application record ID" in str(result)
    assert "same business identity" not in str(result)
    assert "one atomic database claim per key" in str(result)
    assert "Block replay until reconciled" in str(result)
    assert "Two applications for the same business" in str(result)
    assert "Parcel::pieces" not in str(ground(design, cap, spec, {}, "Review"))


@pytest.mark.parametrize("parents", [0, 1, 2])
def test_document_identity_requires_unique_owner(parents: int) -> None:
    from app.services.planning.workflow_guidance import _submission_scope

    owners = [(f"Domain\\Claim{i}::attachments", "Attachment") for i in range(parents)]
    fields = {"bytes": {"Attachment.bytes (src/Attachment.php:3)"}}
    mapping = ["Attachment.bytes (src/Attachment.php:3) → data:application/pdf;base64,"]
    key = _submission_scope(owners, fields, mapping)
    if parents == 1:
        assert "Claim0 ID plus the approved attachment-set version" in key
        assert "document IDs and content digests" in key
        assert "reordering alone preserves the key" in key
    else:
        assert "specific application record ID" in key and "Claim" not in key
    assert "Claim" not in _submission_scope(owners, fields, [])
