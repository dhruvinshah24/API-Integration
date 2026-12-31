"""ExecutionWorker handler for restricted PHP AST scanning and CapabilityMap generation."""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.db.models.repository import CapabilityMapRecord, RepositorySource
from app.schemas.capability_map import CapabilityMap
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    BasePhpFrameworkAdapter,
    DockerPhpAstRunner,
    PhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    redact_php_evidence,
    select_framework_adapter,
)
from app.services.analysis.batches import scan_repository
from app.services.analysis.repository_index import attach_index
from app.services.audit.service import AuditService
from app.services.repository.zip_security import has_commit_archive_root, inspect_repo_zip_bytes
from app.services.storage import StorageService
from app.services.workflow.readiness import reconcile_case_readiness
from app.worker.registry import (
    JobExecutionContext,
    LeaseLostError,
    PermanentJobError,
    TransientJobError,
    WorkerShutdownError,
)


class AnalyseRepoHandler:
    """Safely unpack stored PHP ZIPs, run restricted AST container, and persist CapabilityMap."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        ast_runner: PhpAstRunner | None = None,
        adapter: BasePhpFrameworkAdapter | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._storage = StorageService(settings.storage_root)
        self._ast_runner: PhpAstRunner = ast_runner or DockerPhpAstRunner(settings)
        self._adapter: BasePhpFrameworkAdapter | None = adapter

    def _mark_repo_failed(
        self,
        *,
        repo_id: uuid.UUID,
        case_id: uuid.UUID,
        worker_id: str,
        error_code: str,
        safe_message: str,
        set_status_failed: bool,
    ) -> None:
        with self._session_factory() as session:
            repo = session.execute(
                select(RepositorySource).where(RepositorySource.id == repo_id)
            ).scalar_one_or_none()
            if repo is not None and set_status_failed:
                repo.analysis_status = "failed"
                repo.error_json = {"error_code": error_code, "message": safe_message}
            AuditService(session).record_event(
                actor_type="worker",
                actor_id=None,
                case_id=case_id,
                event_type="repo.analysis_failed",
                resource_type="repository_source",
                resource_id=repo_id,
                details={
                    "error_code": error_code,
                    "error": safe_message,
                    "worker_id": worker_id,
                    "terminal": set_status_failed,
                },
            )
            session.commit()

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Run PHP AST extraction, adapter enrichment, CapabilityMap persistence, and readiness."""
        ctx.check_abort()
        ctx.update_progress(10, "loading_repository")

        requested_repo_id_raw = payload.get("repository_source_id")
        requested_repo_id: uuid.UUID | None = None
        if requested_repo_id_raw is not None:
            try:
                requested_repo_id = uuid.UUID(str(requested_repo_id_raw))
            except ValueError as exc:
                raise PermanentJobError("Invalid repository_source_id in job payload.") from exc

        with self._session_factory() as session:
            stmt = select(RepositorySource).where(RepositorySource.case_id == ctx.case_id)
            if requested_repo_id is not None:
                stmt = stmt.where(RepositorySource.id == requested_repo_id)
            else:
                stmt = stmt.order_by(
                    RepositorySource.created_at.desc(),
                    RepositorySource.id.desc(),
                ).limit(1)

            repo = session.execute(stmt).scalar_one_or_none()
            if repo is None:
                raise PermanentJobError("No repository archive uploaded for this case.")

            repo_id = repo.id
            repo_storage_rel = repo.storage_rel_path
            repo_sha256 = repo.archive_sha256
            preserve_archive_root = any(
                has_commit_archive_root(entry["relative_path"])
                for entry in repo.files_manifest_json
            )
            repo.analysis_status = "analysing"
            repo.error_json = None
            session.commit()

        ctx.check_abort()
        ctx.update_progress(25, "extracting_snapshot")

        with tempfile.TemporaryDirectory(prefix=f"iap_repo_{ctx.job_id.hex[:8]}_") as tmp_root:
            snapshot_dir = Path(tmp_root) / "repo"
            try:
                raw_bytes = self._storage.read_document_bytes(
                    repo_storage_rel,
                    max_bytes=self._settings.max_repo_upload_bytes,
                )
                if hashlib.sha256(raw_bytes).hexdigest() != repo_sha256:
                    raise ValidationDomainError("The repository differs from its upload digest.")
                inspection = inspect_repo_zip_bytes(
                    raw_bytes,
                    max_archive_bytes=self._settings.max_repo_upload_bytes,
                    max_archive_entries=self._settings.max_repo_archive_entries,
                    max_extracted_files=self._settings.max_repo_extracted_files,
                    max_single_file_bytes=self._settings.max_repo_single_file_bytes,
                    max_total_uncompressed_bytes=self._settings.max_repo_total_uncompressed_bytes,
                    max_dir_depth=self._settings.max_repo_dir_depth,
                    extract_dir=snapshot_dir,
                    preserve_archive_root=preserve_archive_root,
                )
            except ValidationDomainError as exc:
                safe_msg = (
                    redact_php_evidence(exc.message, max_length=500) or "ZIP validation failed."
                )
                self._mark_repo_failed(
                    repo_id=repo_id,
                    case_id=ctx.case_id,
                    worker_id=ctx.worker_id,
                    error_code="zip_validation_error",
                    safe_message=safe_msg,
                    set_status_failed=True,
                )
                raise PermanentJobError(safe_msg) from exc

            ctx.check_abort()
            ctx.update_progress(45, "inspecting_manifest")
            allowed_rel_paths = {item.relative_path for item in inspection.included_files}
            project_root = snapshot_dir
            top_levels = {path.split("/", 1)[0] for path in allowed_rel_paths}
            if len(top_levels) == 1:
                wrapper = next(iter(top_levels))
                if f"{wrapper}/composer.json" in allowed_rel_paths:
                    project_root = snapshot_dir / wrapper
            composer = inspect_composer_manifest(
                project_root,
                repo_source_id=str(repo_id),
                evidence_prefix=project_root.relative_to(snapshot_dir).as_posix(),
            )
            config_result = inspect_static_config_files(
                snapshot_dir,
                included_paths=sorted(allowed_rel_paths),
                repo_source_id=str(repo_id),
            )

            ctx.check_abort()
            ctx.update_progress(60, "running_php_ast_parser")
            try:
                if isinstance(self._ast_runner, DockerPhpAstRunner):
                    ast_result = scan_repository(
                        self._ast_runner, self._settings, case_id=ctx.case_id,
                        root=snapshot_dir, target=composer.parser_target_version,
                        manifest={x.relative_path:x.sha256 for x in inspection.included_files},
                        job_id=ctx.job_id, attempt=ctx.attempt, check=ctx.check_abort,
                        progress=ctx.update_progress,
                    )
                else:
                    ast_result = self._ast_runner.run_scan(
                        snapshot_dir=snapshot_dir, allowed_relative_paths=allowed_rel_paths,
                        target_php_version=composer.parser_target_version, job_id=ctx.job_id,
                        attempt=ctx.attempt, abort_check=ctx.check_abort,
                    )
            except (LeaseLostError, WorkerShutdownError):
                raise
            except (AstOutputLimitExceededError, AstRunnerValidationError) as exc:
                safe_msg = (
                    redact_php_evidence(str(exc), max_length=500) or "PHP AST validation failed."
                )
                self._mark_repo_failed(
                    repo_id=repo_id,
                    case_id=ctx.case_id,
                    worker_id=ctx.worker_id,
                    error_code=type(exc).__name__,
                    safe_message=safe_msg,
                    set_status_failed=True,
                )
                raise PermanentJobError(safe_msg) from exc
            except AstRunnerTransientError as exc:
                safe_msg = (
                    redact_php_evidence(str(exc), max_length=500)
                    or "Temporary PHP AST runner error."
                )
                is_terminal = ctx.attempt >= ctx.max_attempts
                self._mark_repo_failed(
                    repo_id=repo_id,
                    case_id=ctx.case_id,
                    worker_id=ctx.worker_id,
                    error_code=type(exc).__name__,
                    safe_message=safe_msg,
                    set_status_failed=is_terminal,
                )
                raise TransientJobError(safe_msg) from exc

        ctx.check_abort()
        ctx.update_progress(85, "building_capability_map")

        adapter = self._adapter or select_framework_adapter(
            ast_result=ast_result,
            composer=composer,
            config_result=config_result,
        )
        capability_map: CapabilityMap = adapter.build_capability_map(
            repo_source_id=str(repo_id),
            snapshot_hash=repo_sha256,
            total_files_in_archive=len(inspection.included_files) + len(inspection.excluded_files),
            excluded_files_count=len(inspection.excluded_files),
            ast_result=ast_result,
            composer=composer,
            config_result=config_result,
        )
        ctx.update_progress(90, "indexing_symbols_and_modules")
        attach_index(capability_map, ast_result, inspection)

        with self._session_factory() as session:
            repo_row = session.execute(
                select(RepositorySource).where(RepositorySource.id == repo_id)
            ).scalar_one_or_none()
            if repo_row is None:
                raise PermanentJobError("RepositorySource was deleted during analysis.")

            max_ver = session.execute(
                select(func.coalesce(func.max(CapabilityMapRecord.version), 0)).where(
                    CapabilityMapRecord.case_id == ctx.case_id
                )
            ).scalar_one()
            next_version = int(max_ver) + 1

            cap_row = CapabilityMapRecord(
                case_id=ctx.case_id,
                repository_source_id=repo_row.id,
                created_by_job_id=ctx.job_id,
                version=next_version,
                snapshot_hash=repo_sha256,
                primary_framework=capability_map.framework_detection.primary_framework,
                map_json=capability_map.model_dump(mode="json"),
            )
            session.add(cap_row)
            session.flush()

            repo_row.analysis_status = "analysed"
            repo_row.coverage_json = capability_map.coverage.model_dump(mode="json")
            repo_row.error_json = None
            repo_row.parser_version = self._settings.repo_parser_version

            audit = AuditService(session)
            audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=ctx.case_id,
                event_type="repo.analysed",
                resource_type="repository_source",
                resource_id=repo_row.id,
                details={
                    "archive_sha256": repo_sha256,
                    "analyzed_php_files": capability_map.coverage.analyzed_php_files,
                    "syntax_error_files_count": len(capability_map.coverage.syntax_error_files),
                    "primary_framework": capability_map.framework_detection.primary_framework,
                    "target_php_version": ast_result.target_php_version,
                },
            )
            audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=ctx.case_id,
                event_type="capability_map.generated",
                resource_type="capability_map",
                resource_id=cap_row.id,
                details={
                    "version": next_version,
                    "snapshot_hash": repo_sha256,
                    "routes_count": len(capability_map.routes),
                    "controllers_count": len(capability_map.controllers),
                    "services_count": len(capability_map.services),
                    "persistence_count": len(capability_map.persistence_models),
                    "external_http_count": len(capability_map.external_http_clients),
                    "auth_count": len(capability_map.auth_and_middleware),
                },
            )
            reconciled = reconcile_case_readiness(
                session,
                case_id=ctx.case_id,
                actor_type="worker",
                trigger_reason=f"analyse_repo job v{next_version}",
            )
            session.commit()

        return {
            "capability_map_version": next_version,
            "repository_source_id": str(repo_id),
            "snapshot_hash": repo_sha256,
            "primary_framework": capability_map.framework_detection.primary_framework,
            "analyzed_php_files": capability_map.coverage.analyzed_php_files,
            "routes_count": len(capability_map.routes),
            "readiness_transitioned": reconciled,
        }
