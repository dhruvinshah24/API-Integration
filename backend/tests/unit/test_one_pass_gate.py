"""Independent fault injection at the publication boundary, without provider traffic."""

import io
import json
from dataclasses import replace
from typing import Any

import pytest
from docx import Document

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import CodeEvidenceRef
from app.services.ingestion.postman_parser import extract_postman_document
from app.services.planning.analysis_graph import ACCESS, checked_graph, critique
from app.services.planning.first_pass import _check, first_pass
from app.services.planning.pair_quality import audit_artifacts, bundle
from app.services.planning.reports import ReportContext
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_laravel_layout import COMPOSER, project


def specimen() -> tuple[Any, ...]:
    _, spec, cap, gap, files = project()
    design = first_pass(
        gap,
        spec,
        cap,
        files,
        "Submit billing documents",
        "composer.json",
        COMPOSER,
        sources={"composer.json": COMPOSER},
    )
    return design, gap, spec, cap, files, "composer.json", {}


@pytest.mark.parametrize(
    ("before", "after", "error"),
    [
        (
            "No payload mappings approved.",
            "Send unresolved field for every account.",
            "mapping blocker",
        ),
        ("all material nested request fields", "just PDF bytes", "Incomplete claim"),
        ("Distinct applications", "Block submissions for the same business", "business scope"),
        (ACCESS, "The session role is sufficient.", "authorization"),
        ("append-only attempt and decision history", "mutable log", "durable invariant"),
        ("confirmed non-creation", "a local timeout", "Incomplete claim"),
        (
            "Never automatically retry an uncertain write.",
            "Automatically retry an uncertain write.",
            "Unsafe automatic",
        ),
        ("Proposed submission record ·", "Approved payload · disputed field", "Advisory input"),
    ],
)
def test_reject_broken_design(before: str, after: str, error: str) -> None:
    design, *inputs = specimen()
    broken = replace(
        design,
        sections=tuple(
            replace(s, actions=tuple(a.replace(before, after) for a in s.actions))
            for s in design.sections
        ),
    )
    assert broken != design
    with pytest.raises(ValidationDomainError, match=error):
        critique(broken, *inputs)


def test_source_filename_cannot_become_provider() -> None:
    design, *inputs = specimen()
    bad = replace(
        design,
        evidence=tuple(
            "Provider · Legacy Archive" if a.startswith("Provider ·") else a
            for a in design.evidence
        ),
    )
    with pytest.raises(ValidationDomainError, match="Provider identity"):
        critique(bad, *inputs)


def test_mock_cannot_upgrade_a_missing_operation() -> None:
    design, gap, spec, cap, files, composer, sources = specimen()
    row = gap.items[0]
    row.status = "partially_implemented"
    gap.summary.partially_implemented += 1
    gap.summary.missing -= 1
    path = "tests/Feature/OfflineBilling.php"
    files.add(path)
    row.code_evidence = [
        CodeEvidenceRef(
            file_path=path,
            line_start=1,
            line_end=1,
            repo_source_id=cap.repo_source_id,
            confidence="documented",
            extraction_method="php_ast",
        )
    ]
    design = replace(
        design,
        sections=tuple(
            replace(s, checks=(*s.checks, _check(row)))
            if row.requirement_id in s.requirements
            else s
            for s in design.sections
        ),
    )
    with pytest.raises(ValidationDomainError, match="production evidence"):
        critique(design, gap, spec, cap, files, composer, sources)


def test_authentication_cannot_consume_own_token() -> None:
    _, spec, cap, _, files = project()
    raw = {
        "info": {
            "name": "Dispatch archive",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "auth": {
            "type": "bearer",
            "bearer": [{"key": "token", "value": "{{sessionId}}", "type": "string"}],
        },
        "item": [
            {
                "name": "Issue",
                "request": {"method": "POST", "url": "https://freight.test/sessions"},
                "response": [{"code": 200, "body": '{"sessionId":"sample"}'}],
                "event": [
                    {
                        "listen": "test",
                        "script": {
                            "exec": [
                                "const r = pm.response.json();",
                                'pm.collectionVariables.set("sessionId", r.sessionId);',
                            ]
                        },
                    }
                ],
            },
            {"name": "Ship", "request": {"method": "POST", "url": "https://freight.test/loads"}},
        ],
    }
    parsed = extract_postman_document(
        json.dumps(raw).encode(), source_id="docs", filename="archive.json"
    )
    spec.endpoints = parsed.endpoints
    spec.auth_schemes = parsed.auth_schemes
    gap = _match(spec, cap, rules_version="gap-rules-1.18")
    design = first_pass(gap, spec, cap, files, "Freight", "composer.json", COMPOSER)
    entry, login, write = design.sections
    assert "Bootstrap authentication is unresolved" in str(login.actions)
    for bad in ("Use the issued token for login.", "Login is unauthenticated."):
        changed = replace(login, actions=(*login.actions, bad))
        with pytest.raises(ValidationDomainError, match="Circular"):
            critique(
                replace(design, sections=(entry, changed, write)),
                gap,
                spec,
                cap,
                files,
                "composer.json",
                {},
            )


@pytest.mark.parametrize(
    "kind",
    ["gap.md", "report.md", "report.html", "report.docx", "gap.docx", "trace.csv", "technical.md"],
)
def test_export_drift_even_when_counts_still_match(kind: str) -> None:
    design, gap, *_ = specimen()
    outputs = bundle(
        ReportContext("Station", "Upload", "Ledger", "repo.zip"), gap, design, 1, "offline"
    )
    outputs.pop("package.zip")
    if kind.endswith("docx"):
        doc = Document(io.BytesIO(outputs[kind]))
        para = next(
            p
            for p in doc.paragraphs
            if (p.text == "New work" if kind == "gap.docx" else "· investigation" in p.text)
        )
        para.text = "Already covered"
        buf = io.BytesIO()
        doc.save(buf)
        outputs[kind] = buf.getvalue()
    else:
        old = b"Classification " + "· missing".encode() if kind == "gap.md" else b"investigation"
        outputs[kind] = outputs[kind].replace(old, b"preserve")
    with pytest.raises(ValidationDomainError):
        audit_artifacts(gap, design, outputs, "offline")


def test_same_version_mutated_evidence_is_rejected() -> None:
    design, gap, *_ = specimen()
    checked_graph(gap, design)
    gap.items[0].explanation = "Changed without regeneration"
    with pytest.raises(ValidationDomainError, match="changed"):
        checked_graph(gap, design)


def test_many_operations_keep_all_dispositions_across_renderers() -> None:
    _, spec, cap, _, files = project()
    base = spec.endpoints[0]
    spec.endpoints = [
        base.model_copy(
            deep=True, update={"path": f"/dispatch/{index}", "operation_id": f"send{index}"}
        )
        for index in range(28)
    ]
    gap = _match(spec, cap, rules_version="gap-rules-1.18")
    design = first_pass(gap, spec, cap, files, "Review dispatch", "composer.json", COMPOSER)
    graph = checked_graph(gap, design)
    assert set(graph.operations) == {f"POST /dispatch/{index}" for index in range(28)}
    assert len(graph.decisions) == 114
    assert all(
        d.classification == "missing" and d.disposition == "investigation" for d in graph.decisions
    )
    assert len({d.id for d in graph.decisions}) == 114
    assert (
        len(
            bundle(
                ReportContext("Station", "Review", "Ledger", "repo.zip"), gap, design, 1, "offline"
            )
        )
        == 8
    )


def test_one_click_refuses_newer_gap_without_charging_provider() -> None:
    from unittest.mock import Mock
    from uuid import uuid4

    from app.core.errors import ConflictError
    from app.services.planning.service import PlanningService

    service = Mock(spec=PlanningService)
    gap = Mock(input_fingerprint="b" * 64)
    service.validate_plan_generation_inputs.return_value = gap, Mock(), Mock()
    with pytest.raises(ConflictError, match="changed"):
        PlanningService.enqueue_plan_generation(
            service,
            case_id=uuid4(),
            workspace_id=uuid4(),
            actor_id=uuid4(),
            endpoint="plans",
            idempotency_key="offline",
            expected_gap_input_fingerprint="a" * 64,
        )


def test_missing_component_dependency_is_blocked_without_cycle() -> None:
    design, *inputs = specimen()
    proposals = tuple(
        replace(p, dependencies=()) if p.role == "service" else p for p in design.proposals
    )
    with pytest.raises(ValidationDomainError, match="durable dependency"):
        critique(replace(design, proposals=proposals), *inputs)


def test_storage_key_order_does_not_change_design_digest() -> None:
    _, spec, cap, _, files = project()
    from tests.unit.test_postman_operation_evidence import _parse

    spec.endpoints = _parse().endpoints
    spec.auth_schemes = []
    body = spec.endpoints[0].request_body
    assert body
    schema = next(iter(body.schemas_by_content_type.values()))
    schema["properties"] = {
        "zeta": {"type": "string"},
        **schema["properties"],
        "alpha": {"type": "integer"},
    }
    gap = _match(spec, cap, rules_version="gap-rules-1.18")
    original = spec.model_dump(mode="json")
    before = first_pass(gap, spec, cap, files, "Transfer", "composer.json", COMPOSER)
    after = first_pass(
        gap,
        type(spec).model_validate_json(json.dumps(original, sort_keys=True)),
        cap,
        files,
        "Transfer",
        "composer.json",
        COMPOSER,
    )
    assert before.digest() == after.digest()
    assert list(schema["properties"])[0] == "zeta"
