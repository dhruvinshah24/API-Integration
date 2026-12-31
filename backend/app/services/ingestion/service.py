"""Service layer for documentation upload, inspection, FTS lookup, and ServiceSpec."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.db.models.case import IntegrationCase
from app.db.models.documentation import (
    DocumentationSection,
    DocumentationSource,
    ServiceSpecification,
)
from app.schemas.documentation import DocSourceType
from app.schemas.job import JobCreateRequest, JobType
from app.services.audit.service import AuditService
from app.services.ingestion.html_parser import detect_and_validate_html_bytes
from app.services.ingestion.markdown_parser import detect_and_validate_markdown_bytes
from app.services.ingestion.openapi_parser import detect_and_validate_openapi_bytes
from app.services.ingestion.pdf_parser import looks_like_pdf_bytes, validate_pdf_magic_bytes
from app.services.ingestion.postman_parser import (
    detect_and_validate_postman_bytes,
    looks_like_postman_dict,
)
from app.services.ingestion.url_fetcher import (
    DnsResolver,
    TransportFactory,
    fetch_documentation_url,
)
from app.services.jobs.service import JobService
from app.services.spec.normalizer import compute_doc_bundle_hash
from app.services.storage import StorageService, sanitize_filename
from app.services.workflow.readiness import invalidate_stale_gap_matrices
from app.services.workflow.state_machine import WorkflowState, validate_transition

logger = logging.getLogger(__name__)
_SNIFF_CHUNK_BYTES = 65_536


def _read_bounded_document_upload(
    stream: BinaryIO,
    *,
    filename: str,
    settings: Settings,
) -> tuple[DocSourceType, bytes]:
    """Sniff first chunk to select format-specific size ceiling, then stream safely."""
    first_chunk = stream.read(_SNIFF_CHUNK_BYTES)
    if not first_chunk:
        raise ValidationDomainError("Uploaded documentation file is empty.")

    is_pdf_candidate = looks_like_pdf_bytes(first_chunk) or filename.lower().endswith(".pdf")
    max_bytes = (
        settings.max_pdf_upload_bytes if is_pdf_candidate else settings.max_doc_upload_bytes
    )

    total = len(first_chunk)
    if total > max_bytes:
        raise ValidationDomainError(
            f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes."
        )

    chunks = [first_chunk]
    while True:
        chunk = stream.read(_SNIFF_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValidationDomainError(
                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes."
            )
        chunks.append(chunk)

    raw_bytes = b"".join(chunks)
    if is_pdf_candidate:
        validate_pdf_magic_bytes(raw_bytes, max_bytes=settings.max_pdf_upload_bytes)
        return "pdf", raw_bytes

    if b"\x00" in raw_bytes:
        raise ValidationDomainError("Uploaded file contains null bytes and cannot be binary.")

    lower_name = filename.lower()
    if lower_name.endswith((".md", ".markdown")):
        detect_and_validate_markdown_bytes(raw_bytes, max_chars=settings.max_markdown_chars)
        return "markdown", raw_bytes

    if lower_name.endswith((".html", ".htm")):
        detect_and_validate_html_bytes(raw_bytes, max_chars=settings.max_html_chars)
        return "html", raw_bytes

    if not lower_name.endswith((".yaml", ".yml")):
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationDomainError("Documentation file must be valid UTF-8 text.") from exc
        if text.lstrip().startswith("{"):
            try:
                parsed_json = json.loads(text)
            except json.JSONDecodeError:
                parsed_json = None
            if isinstance(parsed_json, dict) and looks_like_postman_dict(parsed_json):
                detect_and_validate_postman_bytes(raw_bytes)
                return "postman_collection", raw_bytes

    source_type, _ = detect_and_validate_openapi_bytes(raw_bytes, filename=filename)
    return source_type, raw_bytes


class DocumentationService:
    """Manage documentation sources, parsed sections, and ServiceSpec reads."""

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

    def _persist_documentation_source(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        safe_name: str,
        source_type: DocSourceType,
        raw_bytes: bytes,
        origin_kind: str,
        origin_url: str | None = None,
    ) -> tuple[DocumentationSource, bool]:
        """Store raw documentation bytes atomically with SHA-256 dedup, workflow & audit."""
        try:
            case = self._get_case_in_workspace(
                case_id=case_id,
                workspace_id=workspace_id,
                for_update=True,
            )
            if case.status == WorkflowState.CANCELLED.value:
                raise ConflictError("Cannot upload documentation to a cancelled case.")

            blob = self._storage.store_document_bytes(workspace_id=workspace_id, data=raw_bytes)
            existing = self._db.execute(
                select(DocumentationSource).where(
                    DocumentationSource.case_id == case.id,
                    DocumentationSource.content_sha256 == blob.sha256,
                )
            ).scalar_one_or_none()
            if existing is not None:
                self._audit.record_event(
                    actor_type="user",
                    actor_id=actor_id,
                    case_id=case.id,
                    event_type="doc.upload_deduplicated",
                    resource_type="documentation_source",
                    resource_id=existing.id,
                    details={
                        "filename": safe_name,
                        "source_type": existing.source_type,
                        "origin_kind": origin_kind,
                        "origin_url": origin_url,
                        "content_sha256": blob.sha256,
                    },
                )
                self._db.commit()
                self._db.refresh(existing)
                return existing, True

            source = DocumentationSource(
                case_id=case.id,
                created_by=actor_id,
                source_type=source_type,
                origin_kind=origin_kind,
                origin_url=origin_url,
                original_filename=safe_name,
                content_sha256=blob.sha256,
                byte_size=blob.byte_size,
                storage_rel_path=blob.relative_path,
                parser_version=self._settings.doc_parser_version,
                parse_status="uploaded",
                warnings_json=[],
            )
            self._db.add(source)
            self._db.flush()

            all_hashes = list(
                self._db.execute(
                    select(DocumentationSource.content_sha256).where(
                        DocumentationSource.case_id == case.id
                    )
                ).scalars()
            )
            case.active_doc_hash = compute_doc_bundle_hash(all_hashes)
            invalidate_stale_gap_matrices(
                self._db,
                case=case,
                actor_type="user",
                actor_id=actor_id,
                reason=f"New documentation source ingested ({safe_name})",
                active_doc_hash=case.active_doc_hash,
                active_snapshot_hash=case.active_commit_sha,
            )

            if case.status in {WorkflowState.INTAKE.value, WorkflowState.NEEDS_CLARIFICATION.value}:
                prev_status = case.status
                prev_stage = case.current_stage
                next_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.DOCS_INGESTED,
                )
                case.status = WorkflowState.DOCS_INGESTED.value
                case.current_stage = next_stage
                self._audit.record_event(
                    actor_type="user",
                    actor_id=actor_id,
                    case_id=case.id,
                    event_type="case.state_transitioned",
                    resource_type="integration_case",
                    resource_id=case.id,
                    details={
                        "from_status": prev_status,
                        "to_status": case.status,
                        "from_stage": prev_stage,
                        "to_stage": next_stage,
                        "reason": f"Documentation ({source_type}) ingested",
                    },
                )

            event_type = "doc.url_fetched" if origin_kind == "url_fetch" else "doc.uploaded"
            details: dict[str, Any] = {
                "filename": safe_name,
                "source_type": source_type,
                "origin_kind": origin_kind,
                "content_sha256": blob.sha256,
                "byte_size": blob.byte_size,
            }
            if origin_url:
                details["origin_url"] = origin_url
            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type=event_type,
                resource_type="documentation_source",
                resource_id=source.id,
                details=details,
            )
            self._db.commit()
            self._db.refresh(source)
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Documentation ingested",
            extra={
                "extra_fields": {
                    "case_id": str(case.id),
                    "source_id": str(source.id),
                    "source_type": source_type,
                    "origin_kind": origin_kind,
                }
            },
        )
        return source, False

    def upload_document(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        filename: str | None,
        stream: BinaryIO,
    ) -> tuple[DocumentationSource, bool]:
        """Validate, store, deduplicate, and record an uploaded documentation file."""
        safe_name = sanitize_filename(filename)
        source_type, raw_bytes = _read_bounded_document_upload(
            stream,
            filename=safe_name,
            settings=self._settings,
        )
        return self._persist_documentation_source(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            safe_name=safe_name,
            source_type=source_type,
            raw_bytes=raw_bytes,
            origin_kind="upload",
            origin_url=None,
        )

    def ingest_documentation_url(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        url: str,
        resolver: DnsResolver | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> tuple[DocumentationSource, bool]:
        """Safely fetch public HTTPS docs with SSRF protection and persist deduplicated."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        fetched = fetch_documentation_url(
            url,
            connect_timeout=self._settings.url_fetch_connect_timeout_seconds,
            read_timeout=self._settings.url_fetch_read_timeout_seconds,
            max_bytes=self._settings.url_fetch_max_bytes,
            max_redirects=self._settings.url_fetch_max_redirects,
            max_markdown_chars=self._settings.max_markdown_chars,
            max_html_chars=self._settings.max_html_chars,
            resolver=resolver,
            transport_factory=transport_factory,
        )
        return self._persist_documentation_source(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            safe_name=fetched.suggested_filename,
            source_type=fetched.source_type,
            raw_bytes=fetched.raw_bytes,
            origin_kind="url_fetch",
            origin_url=fetched.final_url,
        )

    def list_documentation(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        search_query: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[DocumentationSource], list[DocumentationSection], int]:
        """List stored sources and parsed sections (with optional PostgreSQL FTS filter)."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)

        sources = list(
            self._db.execute(
                select(DocumentationSource)
                .where(DocumentationSource.case_id == case_id)
                .order_by(DocumentationSource.created_at.asc(), DocumentationSource.id.asc())
            ).scalars()
        )

        section_filters: list[Any] = [DocumentationSection.case_id == case_id]
        cleaned_query = search_query.strip() if search_query else ""
        if cleaned_query:
            section_filters.append(
                DocumentationSection.search_vector.op("@@")(
                    func.plainto_tsquery("english", cleaned_query)
                )
            )

        total_sections = int(
            self._db.execute(
                select(func.count())
                .select_from(DocumentationSection)
                .where(*section_filters)
            ).scalar_one()
        )
        sections = list(
            self._db.execute(
                select(DocumentationSection)
                .where(*section_filters)
                .order_by(
                    DocumentationSection.page_number.asc().nulls_last(),
                    DocumentationSection.section_order.asc(),
                    DocumentationSection.id.asc(),
                )
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return sources, sections, total_sections

    def enqueue_analyse_docs(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        max_attempts: int = 3,
    ) -> tuple[int, dict[str, Any], bool]:
        """Verify uploaded docs exist and enqueue an idempotent `analyse_docs` job."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        source_count = int(
            self._db.execute(
                select(func.count())
                .select_from(DocumentationSource)
                .where(DocumentationSource.case_id == case_id)
            ).scalar_one()
        )
        if source_count == 0:
            raise ValidationDomainError(
                "Upload at least one documentation file before starting analysis."
            )

        return JobService(self._db).create_job_idempotent(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            payload=JobCreateRequest(
                job_type=JobType.ANALYSE_DOCS,
                payload_json={"parser_version": self._settings.doc_parser_version},
                max_attempts=max_attempts,
            ),
        )

    def get_service_spec(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int | None = None,
    ) -> ServiceSpecification:
        """Fetch latest or specific ServiceSpecification for a workspace-scoped case."""
        self._get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        stmt = select(ServiceSpecification).where(ServiceSpecification.case_id == case_id)
        if version is not None:
            stmt = stmt.where(ServiceSpecification.version == version)
        else:
            stmt = stmt.order_by(ServiceSpecification.version.desc()).limit(1)

        spec = self._db.execute(stmt).scalar_one_or_none()
        if spec is None:
            raise NotFoundError("No Service Specification has been generated for this case yet.")
        return spec
