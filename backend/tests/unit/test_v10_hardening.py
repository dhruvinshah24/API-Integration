"""V10 negative controls across evidence, report and actor boundaries."""
from dataclasses import replace
from types import SimpleNamespace
from typing import Literal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.security import HTTPAuthorizationCredentials

from app.api import deps
from app.core.config import Settings
from app.core.errors import ForbiddenError, UnauthorizedError, ValidationDomainError
from app.db.models.auth import User
from app.schemas.capability_map import DynamicConstructRecord, SkippedFileRecord
from app.services.planning.analysis_graph import Candidate
from app.services.planning.pair_quality import audit_artifacts, bundle
from app.services.planning.reports import ReportContext
from app.services.planning.review_facts import (
    ATTEMPT,
    HOLD,
    attach,
    gates,
    mapping_line,
    verify_bound_review,
)
from tests.fixtures_typed import sparse
from tests.unit.test_one_pass_gate import specimen


def test_proposal_cannot_authorize_a_wire_value() -> None:
    d, g, *_ = specimen()
    c = Candidate(
        "POST /v1/payments",
        "Invoice.total",
        "amount",
        "number",
        "false",
        "required",
        "unknown",
        "check units",
    )
    line = mapping_line(c, d.graph, g)
    assert HOLD in line and "check units" in line and "Evidence" in line
    with pytest.raises(ValidationDomainError):
        mapping_line(replace(c, status="approved"), d.graph, g)


@pytest.mark.parametrize("file", ["gap.md", "report.md"])
@pytest.mark.parametrize("fault", ["status", "identity", "duplicate"])
def test_projection_rejects_drift(file: str, fault: str) -> None:
    d, g, *_ = specimen()
    out = bundle(ReportContext("Store", "Submit", "API", "repo.zip"), g, d, 1, "offline")
    out.pop("package.zip")
    if fault == "status":
        out[file] += "\nProposed mapping · Bill → fee · approved for dispatch\n".encode()
    elif fault == "identity":
        out[file] = out[file].replace(d.digest().encode(), b"old")
    else:
        out[file] += ("\n" + d.graph.decisions[0].line() + "\n").encode()
    with pytest.raises(ValidationDomainError):
        audit_artifacts(g, d, out, "offline")


def test_partial_snapshot_reports_parse_exclusions_dynamic_calls_and_no_safe_scope() -> None:
    d, g, s, c, *_ = specimen()
    c.coverage.excluded_files_count = 2
    c.coverage.truncated = True
    c.coverage.syntax_error_files = [
        SkippedFileRecord(file_path="app/Fee.php", reason="parse failed")
    ]
    c.coverage.unresolved_dynamic_constructs = [
        DynamicConstructRecord(
            file_path="app/Dispatch.php", line=7, kind="call", reason="dynamic receiver"
        )
    ]
    new = attach(replace(d, proposals=()), s, c, g)
    evidence = " ".join(new.evidence)
    for text in ("excluded 2", "truncated True", "Fee.php", "dynamic receiver", "Dispatch.php:7"):
        assert text in evidence
    assert "No safe component" in " ".join(new.sections[0].actions)


def test_contract_disagreements_are_blocking_even_for_nested_arrays() -> None:
    d, g, s, c, *_ = specimen()
    ep = s.endpoints[0]
    ep.description = "Table field packitems optional."
    ep.request_body.schemas_by_content_type = {
        "application/json": {
            "properties": {
                "pack_items": {"items": {"properties": {"label": {"type": "string"}}}},
                "weight": {"x-postman-condition": "mandatory if kind = large"},
                "parcel_type": {"enum": ["small", "large"]},
            }
        }
    }
    copy = ep.responses[0].model_copy
    ep.responses = [
        copy(update={"status_code": "401", "confidence": "documented"}),
        copy(
            update={
                "status_code": "500",
                "confidence": "inferred",
                "description": "Invalid credentials",
            }
        ),
        copy(
            update={
                "status_code": "201",
                "schemas_by_content_type": {
                    "application/json": {"properties": {"id": {}, "order_id": {}}}
                },
            }
        ),
    ]
    warnings = gates(s, g)
    for text in (
        "packitems",
        "pack_items",
        "parcel_type",
        "kind = large",
        "order_id",
        "500",
        "401",
    ):
        assert text in " ".join(warnings)
    assert all("Block" in x for x in warnings)
    with pytest.raises(ValidationDomainError, match="contract gates"):
        verify_bound_review(d, g, c, s, d.graph)


def test_terminal_claim_and_append_only_attempt_guard() -> None:
    d, g, s, c, *_ = specimen()
    assert any(ATTEMPT in section.actions for section in d.sections)
    for bad in ("replace history", "unknown or rejected to retry_authorized"):
        sections = tuple(
            replace(x, actions=tuple(a.replace(ATTEMPT, bad) for a in x.actions))
            for x in d.sections
        )
        with pytest.raises(ValidationDomainError):
            verify_bound_review(replace(d, sections=sections), g, c, s, d.graph)


@pytest.mark.parametrize("env", ["production", "staging"])
def test_protected_environment_rejects_missing_identity_and_seed_token(
    env: Literal["production", "staging"],
) -> None:
    settings = Settings.model_construct(app_env=env)
    db = MagicMock()
    db.get.return_value = SimpleNamespace(is_active=True, email="Dev@local.dev")
    with pytest.raises(UnauthorizedError):
        deps.get_current_user(None, settings, db)
    with (
        patch.object(deps, "decode_access_token", return_value=SimpleNamespace(user_id=uuid4())),
        pytest.raises(UnauthorizedError),
    ):
        deps.get_current_user(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="placeholder"), settings, db
        )


def test_selected_role_is_ignored_in_favor_of_workspace_membership() -> None:
    db = MagicMock()
    user = sparse(User, id=uuid4(), email="operator@example.test", role="admin")
    member = SimpleNamespace(workspace_id=uuid4(), role="viewer")
    db.execute.return_value.scalars.return_value = [member]
    actor = deps.get_current_actor(user, None, db)
    with patch.object(deps, "AuditService"), pytest.raises(ForbiddenError):
        deps.require_developer_or_admin(actor, db)
    member.role = "developer"
    assert (
        deps.require_developer_or_admin(deps.get_current_actor(user, None, db), db).user_id
        == user.id
    )
