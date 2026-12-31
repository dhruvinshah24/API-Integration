"""PostgreSQL integration tests for Phase 4.2 AIServiceRunner, AiPlanRun, & AuditEvents."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from alembic.config import Config
from sqlalchemy import select, text

from alembic import command
from app.core.config import Settings
from app.core.security import hash_password
from app.db.models import (
    AiPlanRun,
    AuditEvent,
    CapabilityMapRecord,
    GapMatrixRecord,
    IntegrationCase,
    RepositorySource,
    ServiceSpecification,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.ai import (
    AIRequest,
    AISchemaValidationError,
    AIServiceRunner,
    AIUsage,
    MockAIProvider,
    build_secure_planning_context,
)
from app.services.planning import GapMatcher
from tests.unit.test_phase4_2_ai_infrastructure import _build_test_artifacts

pytestmark = pytest.mark.integration


def _alembic_config(migration_url: str) -> Config:
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    return cfg


@pytest.fixture()
def p42_db_world() -> Any:
    base = Settings(_env_file=None)
    migration_url = base.test_migration_database_url
    app_url = base.test_database_url
    assert "iap_test_db" in migration_url and "iap_test_db" in app_url

    cfg = _alembic_config(migration_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    truncate_sql = text(
        "TRUNCATE TABLE ai_plan_runs, gap_matrices, capability_maps, repository_sources, "
        "service_specifications, documentation_sections, documentation_sources, "
        "audit_events, idempotency_keys, jobs, integration_cases, "
        "workspace_members, workspaces, users RESTART IDENTITY CASCADE"
    )
    with create_db_engine(migration_url).begin() as conn:
        conn.execute(truncate_sql)

    engine = create_db_engine(app_url)
    session_factory = create_session_factory(engine)
    spec, cap, matrix = _build_test_artifacts()

    with session_factory() as s:
        user = User(
            email="p42-dev@test.local",
            hashed_password=hash_password("Phase42Test!123"),
            full_name="P42 Dev",
        )
        outsider = User(
            email="p42-other@test.local",
            hashed_password=hash_password("Phase42Test!123"),
            full_name="P42 Other",
        )
        s.add_all([user, outsider])
        s.flush()

        ws_alpha = Workspace(name="Alpha P42", slug="alpha-p42", owner_id=user.id)
        ws_beta = Workspace(name="Beta P42", slug="beta-p42", owner_id=outsider.id)
        s.add_all([ws_alpha, ws_beta])
        s.flush()
        s.add_all(
            [
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=user.id, role="developer"),
                WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
            ]
        )

        case_a = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=user.id,
            title="P42 DemoPay Case",
            goal="Implement refund integration cleanly",
        )
        s.add(case_a)
        s.flush()

        spec_row = ServiceSpecification(
            case_id=case_a.id,
            version=1,
            doc_bundle_hash=spec.doc_bundle_hash,
            spec_json=spec.model_dump(mode="json"),
        )
        repo_src = RepositorySource(
            case_id=case_a.id,
            created_by=user.id,
            origin_kind="zip_upload",
            original_filename="repo.zip",
            archive_sha256=cap.snapshot_hash,
            byte_size=1024,
            storage_rel_path="cases/repo.zip",
            parser_version="1.0.0",
            analysis_status="analysed",
        )
        s.add_all([spec_row, repo_src])
        s.flush()

        cap_row = CapabilityMapRecord(
            case_id=case_a.id,
            repository_source_id=repo_src.id,
            version=1,
            primary_framework=cap.framework_detection.primary_framework,
            snapshot_hash=cap.snapshot_hash,
            map_json=cap.model_dump(mode="json"),
        )
        s.add(cap_row)
        s.flush()

        gap_row = GapMatrixRecord(
            case_id=case_a.id,
            service_spec_id=spec_row.id,
            capability_map_id=cap_row.id,
            version=1,
            service_spec_version=1,
            capability_map_version=1,
            doc_bundle_hash=spec.doc_bundle_hash,
            snapshot_hash=cap.snapshot_hash,
            engine_version=matrix.engine_version,
            rules_version=matrix.rules_version,
            input_fingerprint=matrix.input_fingerprint,
            analysis_status="valid",
            primary_framework=matrix.primary_framework,
            summary_json=matrix.summary.model_dump(mode="json"),
            matrix_json=matrix.model_dump(mode="json"),
            is_current=True,
        )
        s.add(gap_row)
        s.commit()

        # Recompute matrix linked with real DB UUIDs cleanly
        matrix = GapMatcher().build_gap_matrix(
            service_spec_id=str(spec_row.id),
            service_spec_version=1,
            doc_bundle_hash=spec.doc_bundle_hash,
            spec=spec,
            capability_map_id=str(cap_row.id),
            capability_map_version=1,
            snapshot_hash=cap.snapshot_hash,
            capability_map=cap,
        )
        yield {
            "session_factory": session_factory,
            "user_id": user.id,
            "ws_alpha_id": ws_alpha.id,
            "ws_beta_id": ws_beta.id,
            "case_id": case_a.id,
            "gap_matrix_id": gap_row.id,
            "spec": spec,
            "cap": cap,
            "matrix": matrix,
        }

    engine.dispose()


def test_ai_runner_persists_run_audit_cost_and_repair_retry(p42_db_world: dict[str, Any]) -> None:
    session_factory = p42_db_world["session_factory"]
    spec: ServiceSpec = p42_db_world["spec"]
    cap: CapabilityMap = p42_db_world["cap"]
    matrix = p42_db_world["matrix"]
    canary_secret = "sk_live_pg_integration_canary_987654"

    ctx = build_secure_planning_context(
        integration_title="P42 DemoPay Case",
        integration_goal="Refunds",
        spec=spec,
        capability_map=cap,
        gap_matrix=matrix,
    )
    valid_draft_json = MockAIProvider().generate_structured_json(
        AIRequest(
            model="mock-planner-v1",
            system_instructions="sys",
            user_content=ctx.user_content,
            output_schema={},
            timeout_seconds=5.0,
        )
    ).raw_text

    # Script attempt 1 -> invalid JSON, attempt 2 -> valid JSON (bounded repair retry = 2 attempts)
    settings = Settings(
        _env_file=None,
        app_env="test",
        ai_provider="mock",
        ai_model="mock-planner-v1",
        ai_max_validation_attempts=2,
        ai_input_cost_per_1m_tokens_usd=1.0,
        ai_output_cost_per_1m_tokens_usd=2.0,
    )
    repair_provider = MockAIProvider(
        scripted_responses=["{not valid json", valid_draft_json],
        reported_usage=AIUsage(input_tokens=1000, output_tokens=500, total_tokens=1500),
    )

    with session_factory() as s:
        runner = AIServiceRunner(db=s, settings=settings, provider=repair_provider)
        result = runner.run_plan_draft(
            workspace_id=p42_db_world["ws_alpha_id"],
            case_id=p42_db_world["case_id"],
            gap_matrix_id=p42_db_world["gap_matrix_id"],
            gap_matrix_version=1,
            gap_input_fingerprint=matrix.input_fingerprint,
            integration_title="P42 DemoPay Case",
            integration_goal=f"Refunds with {canary_secret}",
            spec=spec,
            capability_map=cap,
            gap_matrix=matrix,
            actor_id=p42_db_world["user_id"],
        )
        s.commit()

        assert result.run_summary.status == "succeeded"
        assert result.run_summary.validation_attempts == 2
        assert result.run_summary.prompt_template_id == "integration_plan_draft"
        assert result.run_summary.prompt_template_version == "v1.0.0"
        assert result.run_summary.input_tokens == 1000
        assert result.run_summary.output_tokens == 500
        assert str(result.run_summary.estimated_cost_usd) == "0.002000"

        # Verify AiPlanRun row & absence of raw prompts/secrets in DB
        alpha_runs = s.scalars(
            select(AiPlanRun).where(AiPlanRun.workspace_id == p42_db_world["ws_alpha_id"])
        ).all()
        beta_runs = s.scalars(
            select(AiPlanRun).where(AiPlanRun.workspace_id == p42_db_world["ws_beta_id"])
        ).all()
        assert len(alpha_runs) == 1
        assert len(beta_runs) == 0

        events = s.scalars(
            select(AuditEvent).where(AuditEvent.case_id == p42_db_world["case_id"])
        ).all()
        assert [e.event_type for e in events] == ["ai.run.succeeded"]
        serialized_events = json.dumps([e.details_json for e in events])
        assert canary_secret not in serialized_events
        assert "PLANNING_BRIEF_JSON" not in serialized_events

    # Verify persistent schema failure marks AiPlanRun failed & records safe AuditEvent
    failing_provider = MockAIProvider(scripted_responses=['{"wrong": true}', '{"wrong": true}'])
    with session_factory() as s:
        runner = AIServiceRunner(db=s, settings=settings, provider=failing_provider)
        with pytest.raises(AISchemaValidationError):
            runner.run_plan_draft(
                workspace_id=p42_db_world["ws_alpha_id"],
                case_id=p42_db_world["case_id"],
                gap_matrix_id=p42_db_world["gap_matrix_id"],
                gap_matrix_version=1,
                gap_input_fingerprint=matrix.input_fingerprint,
                integration_title="P42 DemoPay Case",
                integration_goal="Refunds",
                spec=spec,
                capability_map=cap,
                gap_matrix=matrix,
                actor_id=p42_db_world["user_id"],
            )
        s.commit()

        failed_runs = s.scalars(
            select(AiPlanRun).where(AiPlanRun.status == "failed")
        ).all()
        assert len(failed_runs) == 1
        assert failed_runs[0].validation_attempts == 2
        assert failed_runs[0].error_category == "schema_validation_error"
        assert failed_runs[0].error_message_safe is not None

        audit_types = [
            e.event_type
            for e in s.scalars(
                select(AuditEvent)
                .where(AuditEvent.case_id == p42_db_world["case_id"])
                .order_by(AuditEvent.created_at.asc())
            ).all()
        ]
        assert audit_types == ["ai.run.succeeded", "ai.run.failed"]
