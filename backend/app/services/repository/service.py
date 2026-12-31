"""Service layer for PHP repository ZIP ingestion, deduplication, and inspection."""

from __future__ import annotations

import io
import logging
import uuid
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationDomainError
from app.db.models.auth import WorkspaceMember
from app.db.models.case import IntegrationCase
from app.db.models.repository import CapabilityMapRecord, RepositorySource
from app.schemas.job import JobCreateRequest, JobType
from app.schemas.repository import RepoOriginKind
from app.services.audit.service import AuditService
from app.services.jobs.service import JobService
from app.services.repository.github import fetch_github_snapshot
from app.services.repository.zip_security import inspect_repo_zip_bytes
from app.services.storage import StorageService, read_bounded_bytes, sanitize_filename
from app.services.workflow.readiness import invalidate_stale_gap_matrices
from app.services.workflow.state_machine import WorkflowState

logger = logging.getLogger(__name__)
_MAX_EXCLUDED_MANIFEST_ROWS = 500


class RepositoryService:
    """Manage uploaded PHP repository archives, security validation, and deduplication."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._storage = StorageService(settings.storage_root)
        self._audit = AuditService(db)

    def _get_case_in_workspace(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        for_update: bool = False,
    ) -> IntegrationCase:
        stmt = select(IntegrationCase).where(
            IntegrationCase.id == case_id,
            IntegrationCase.workspace_id == workspace_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        case = self._db.execute(stmt).scalar_one_or_none()
        if case is None:
            raise NotFoundError(f"Integration case '{case_id}' was not found.")
        return case

    def retrieve_repository(
        self, *, url: str, case_id: uuid.UUID, workspace_id: uuid.UUID, actor_id: uuid.UUID
    ) -> tuple[RepositorySource, bool]:
        case = self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot retrieve a repository for a cancelled case.")
        self._db.rollback()  # Release the read transaction during network I/O.
        snapshot = fetch_github_snapshot(url, self._settings.max_repo_upload_bytes)
        return self.upload_repository_zip(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            filename=snapshot.metadata["repository"].split("/")[-1] + ".zip",
            stream=io.BytesIO(snapshot.archive),
            origin_kind="github",
            retrieval_metadata=snapshot.metadata,
        )

    def check_folder_upload(self, *, case_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
        case = self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot upload a folder to a cancelled case.")
        self._db.rollback()  # Release the read transaction while receiving multipart data.

    def upload_repository_zip(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        filename: str | None,
        stream: BinaryIO,
        origin_kind: RepoOriginKind = "zip_upload",
        retrieval_metadata: dict[str, str] | None = None,
    ) -> tuple[RepositorySource, bool]:
        """Validate ZIP archive security bounds, store by SHA-256, and deduplicate."""
        safe_name = sanitize_filename(filename, default="repository.zip")
        raw_bytes = read_bounded_bytes(
            stream,
            max_bytes=self._settings.max_repo_upload_bytes,
        )
        inspection = inspect_repo_zip_bytes(
            raw_bytes,
            max_archive_bytes=self._settings.max_repo_upload_bytes,
            max_archive_entries=self._settings.max_repo_archive_entries,
            max_extracted_files=self._settings.max_repo_extracted_files,
            max_single_file_bytes=self._settings.max_repo_single_file_bytes,
            max_total_uncompressed_bytes=self._settings.max_repo_total_uncompressed_bytes,
            max_dir_depth=self._settings.max_repo_dir_depth,
            extract_dir=None,
            preserve_archive_root=origin_kind == "folder_upload",
        )

        try:
            case = self._get_case_in_workspace(
                case_id=case_id,
                workspace_id=workspace_id,
                for_update=True,
            )
            if case.status == WorkflowState.CANCELLED.value:
                raise ConflictError("Cannot upload repository archive to a cancelled case.")
            if origin_kind == "folder_upload":
                role = self._db.scalar(
                    select(WorkspaceMember.role)
                    .where(
                        WorkspaceMember.workspace_id == workspace_id,
                        WorkspaceMember.user_id == actor_id,
                    )
                    .with_for_update(read=True)
                )
                if role not in {"developer", "admin"}:
                    raise ForbiddenError("Folder upload requires developer or admin access.")

            blob = self._storage.store_repository_archive(
                workspace_id=workspace_id,
                data=raw_bytes,
            )
            existing = self._db.execute(
                select(RepositorySource).where(
                    RepositorySource.case_id == case.id,
                    RepositorySource.archive_sha256 == blob.sha256,
                )
            ).scalar_one_or_none()
            if existing is not None:
                # Keep the first ingestion origin and any existing GitHub provenance.
                if (
                    origin_kind == "github"
                    and retrieval_metadata
                    and existing.retrieval_metadata is None
                ):
                    existing.retrieval_metadata = retrieval_metadata
                if case.active_commit_sha != existing.archive_sha256:
                    case.active_commit_sha = existing.archive_sha256
                    invalidate_stale_gap_matrices(
                        self._db,
                        case=case,
                        actor_type="user",
                        actor_id=actor_id,
                        reason="Repository snapshot reselected",
                        active_doc_hash=case.active_doc_hash,
                        active_snapshot_hash=existing.archive_sha256,
                    )
                self._audit.record_event(
                    actor_type="user",
                    actor_id=actor_id,
                    case_id=case.id,
                    event_type="repo.retrieval_deduplicated"
                    if origin_kind == "github"
                    else "repo.upload_deduplicated",
                    resource_type="repository_source",
                    resource_id=existing.id,
                    details={
                        "filename": safe_name,
                        "origin_kind": origin_kind,
                        "archive_sha256": blob.sha256,
                        "retrieval": retrieval_metadata,
                    },
                )
                self._db.commit()
                self._db.refresh(existing)
                return existing, True

            included_manifest = [
                {
                    "relative_path": item.relative_path,
                    "byte_size": item.byte_size,
                    "sha256": item.sha256,
                }
                for item in inspection.included_files
            ]
            excluded_manifest = [
                {"relative_path": item.relative_path, "reason": item.reason}
                for item in inspection.excluded_files[:_MAX_EXCLUDED_MANIFEST_ROWS]
            ]

            repo = RepositorySource(
                case_id=case.id,
                created_by=actor_id,
                origin_kind=origin_kind,
                retrieval_metadata=retrieval_metadata,
                original_filename=safe_name,
                archive_sha256=blob.sha256,
                byte_size=blob.byte_size,
                storage_rel_path=blob.relative_path,
                parser_version=self._settings.repo_parser_version,
                analysis_status="uploaded",
                file_count=len(inspection.included_files),
                excluded_files_count=len(inspection.excluded_files),
                total_uncompressed_bytes=inspection.total_uncompressed_bytes,
                files_manifest_json=included_manifest,
                excluded_files_json=excluded_manifest,
            )
            self._db.add(repo)
            self._db.flush()

            # Track snapshot hash independently without forcing a premature workflow transition
            case.active_commit_sha = blob.sha256
            invalidate_stale_gap_matrices(
                self._db,
                case=case,
                actor_type="user",
                actor_id=actor_id,
                reason=f"New repository snapshot uploaded ({safe_name})",
                active_doc_hash=case.active_doc_hash,
                active_snapshot_hash=blob.sha256,
            )

            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="repo.retrieved" if origin_kind == "github" else "repo.uploaded",
                resource_type="repository_source",
                resource_id=repo.id,
                details={
                    "filename": safe_name,
                    "origin_kind": repo.origin_kind,
                    "retrieval": retrieval_metadata,
                    "archive_sha256": blob.sha256,
                    "byte_size": blob.byte_size,
                    "file_count": len(inspection.included_files),
                    "excluded_files_count": len(inspection.excluded_files),
                    "total_uncompressed_bytes": inspection.total_uncompressed_bytes,
                },
            )
            self._db.commit()
            self._db.refresh(repo)
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Repository archive ingested",
            extra={
                "extra_fields": {
                    "case_id": str(case.id),
                    "repository_id": str(repo.id),
                    "file_count": repo.file_count,
                    "excluded_files_count": repo.excluded_files_count,
                }
            },
        )
        return repo, False

    def list_repositories(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> list[RepositorySource]:
        """List stored PHP repository snapshots for a workspace-scoped case."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        return list(
            self._db.execute(
                select(RepositorySource)
                .where(RepositorySource.case_id == case_id)
                .order_by(RepositorySource.created_at.desc(), RepositorySource.id.desc())
            ).scalars()
        )

    def enqueue_analyse_repo(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        max_attempts: int = 3,
    ) -> tuple[int, dict[str, Any], bool]:
        """Verify an uploaded repository exists and enqueue an idempotent `analyse_repo` job."""
        case = self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        source = select(RepositorySource.id).where(RepositorySource.case_id == case_id)
        if case.active_commit_sha:
            source = source.where(RepositorySource.archive_sha256 == case.active_commit_sha)
        repo_id = self._db.scalar(source.order_by(RepositorySource.created_at.desc()).limit(1))
        if repo_id is None:
            raise ValidationDomainError("Add a PHP repository before starting repository analysis.")

        return JobService(self._db).create_job_idempotent(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            payload=JobCreateRequest(
                job_type=JobType.ANALYSE_REPO,
                payload_json={
                    "parser_version": self._settings.repo_parser_version,
                    "repository_source_id": str(repo_id),
                },
                max_attempts=max_attempts,
            ),
        )

    def get_capability_map(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int | None = None,
    ) -> CapabilityMapRecord:
        """Fetch latest or specific versioned CapabilityMapRecord for a workspace-scoped case."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        stmt = select(CapabilityMapRecord).where(CapabilityMapRecord.case_id == case_id)
        if version is not None:
            stmt = stmt.where(CapabilityMapRecord.version == version)
        else:
            stmt = stmt.order_by(CapabilityMapRecord.version.desc()).limit(1)

        record = self._db.execute(stmt).scalar_one_or_none()
        if record is None:
            raise NotFoundError("No CapabilityMap has been generated for this case yet.")
        return record
