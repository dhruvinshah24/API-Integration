"""Independent controls for the warehouse changes, with unrelated inputs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import NonCallableMock
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.services.ai.mock_provider import MockAIProvider
from app.services.analysis import DockerPhpAstRunner
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.developer_guide import with_developer_guidance
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.report_quality import check_draft
from app.services.spec.normalizer import build_service_spec_bundle
from tests.fixtures_typed import required
from tests.unit.test_enterprise_planning import indexed
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_mixed_source_plan_accuracy import _draft


def test_callback_inventory_and_oauth_are_not_outbound_coverage() -> None:
    spec, cap, _, _ = indexed()
    op = spec.endpoints[0]
    callback = {
        "post": {
            "requestBody": {
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["message_id"],
                            "properties": {"message_id": {"type": "string"}},
                        }
                    }
                }
            },
            "responses": {"204": {"description": "ok"}},
        }
    }
    raw = json.dumps(
        {
            "openapi": "3.0.3",
            "info": {"title": "foo", "version": "1"},
            "paths": {
                op.path: {
                    "post": {
                        "callbacks": {"receipt": {"{$request.body#/url}": callback}},
                        "responses": {"200": {"description": "ok"}},
                    }
                }
            },
            "security": [{"Flow": []}],
            "components": {
                "securitySchemes": {
                    "Flow": {
                        "type": "oauth2",
                        "flows": {
                            "clientCredentials": {
                                "tokenUrl": "https://example.test/token",
                                "scopes": {},
                            }
                        },
                    }
                }
            },
        }
    ).encode()
    _, doc = extract_openapi_document(raw, source_id="x", filename="x.json")
    spec = build_service_spec_bundle(
        parsed_results=[doc], doc_bundle_hash=hashlib.sha256(raw).hexdigest()
    )
    cap.external_http_clients[0].bearer_token = True
    gap = _match(spec, cap, rules_version="gap-rules-1.15")
    assert len(spec.endpoints) == 1
    row = next(i for i in gap.items if i.service_spec_fact.fact_key == "callback")
    assert "message_id" in row.requirement_description
    assert required(row.doc_evidence[0].schema_path).endswith(".callbacks.receipt")
    assert row.status == "requires_investigation"
    auth = [i for i in gap.items if i.category == "authentication"]
    assert len(auth) == 2 and all(i.matching_rule_id == "RULE-OAUTH-LIFECYCLE-VERIFY" for i in auth)


@pytest.mark.parametrize(
    "issue", ["extra_count", "dependency", "checks", "criteria", "scope", "guide"]
)
def test_export_refuses_drift(issue: str) -> None:
    spec, cap, sources, _ = indexed()
    matrix = _match(spec, cap, rules_version="gap-rules-1.15")
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    facts = with_developer_guidance(facts, cap, spec, sources, ())
    plan = compile_reviewed_plan(_draft(), facts)
    check_draft(matrix, plan)
    step = plan.api_integration_steps[0]
    record = required(plan.plan_review).steps[0]
    if issue == "extra_count":
        matrix.summary.undetermined += 1
    elif issue == "dependency":
        step.depends_on.append(step.step_id)
    elif issue == "checks":
        record.checks.append(record.checks[0])
    elif issue == "criteria":
        step.acceptance_criteria = ["Looks good"]
    elif issue == "scope":
        step.affected_files.append("wrong.php")
    else:
        record.guidance["unrelated"] = next(iter(record.guidance.values()))
    with pytest.raises(ValidationDomainError):
        check_draft(matrix, plan)


def test_literal_retry_vs_callback_and_return_receiver(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    php = r"""<?php
use Illuminate\Support\Facades\Http;
final class Mailer {
    public function deliver() {
        return Http::retry(2, 50)->post('https://mail.test/outbox', ['tag'=>'a']); }
    public function unknown() {
        return Http::retry(2, 50, $this->hook)->post('https://mail.test/other'); }
}
final class Desk {
    public function forward(Mailer $api) { return $api->deliver(); }
    public function invalid(Mailer $api) { $api = other(); return $api->deliver(); }
}
"""
    (tmp_path / "Mail.php").write_text(php)
    result = DockerPhpAstRunner(Settings(_env_file=None)).run_scan(
        snapshot_dir=tmp_path,
        allowed_relative_paths={"Mail.php"},
        target_php_version="8.3",
        job_id=uuid4(),
        attempt=1,
    )
    calls = result.files[0].method_calls
    sends = [c for c in calls if c.method_name == "post"]
    assert len(sends) == 2
    assert required(required(sends[0].outbound).flow).target == "https://mail.test/outbox"
    assert (
        not required(sends[1].outbound).flow
        or not required(required(sends[1].outbound).flow).target
    )
    assert [c.first_receiver for c in calls if c.method_name == "deliver"] == ["Mailer", None]


def test_offline_warehouse_preserves_scope_under_compaction(tmp_path: Path) -> None:
    from app.services.planning.report_quality import check_draft
    from evaluation.phase9.run import replay

    with pytest.raises(ValueError, match="limits"):
        replay(tmp_path, NonCallableMock(spec=[]))
    telemetry: dict[str, Any] = {}
    result = replay(tmp_path, MockAIProvider(), telemetry=telemetry)
    draft = result["draft"]
    matrix = result["matrix"]
    check_draft(matrix, draft)
    assert telemetry["scoped_preview"] and telemetry["truncated"]
    assert draft.ai_review.refinements == 0 and draft.ai_review.calls == 2
    assert len(draft.plan_review.steps) == 2
    assert all(
        s.symbol == r"App\Clients\Depot::submit" and s.file_path == "app/Clients/Depot.php"
        for record in draft.plan_review.steps
        for s in record.scope
    )
    testing = " ".join(
        t
        for record in draft.plan_review.steps
        for guide in record.guidance.values()
        for t in guide.testing
    )
    for witness in [
        "OrderRequest::rules",
        "calls retry",
        "Resubmit::handle",
        "calls save",
        "DepotTest::test_order_reference",
    ]:
        assert witness in testing
    assert "test_stock_empty" not in testing
    assert any(row.matching_rule_id == "RULE-CALLBACK-VERIFY" for row in matrix.items)
    omitted = {row.requirement_id for row in matrix.items if row.status == "optional_unselected"}
    assert omitted and omitted.isdisjoint(d.requirement_id for d in draft.plan_review.dispositions)
    assert not any(
        row.status == "already_implemented" and row.category == "authentication"
        for row in matrix.items
    )
    assert (
        sum(row.status in {"already_implemented", "optional_unselected"} for row in matrix.items)
        + len(draft.plan_review.dispositions)
        == matrix.summary.total_requirements
    )
