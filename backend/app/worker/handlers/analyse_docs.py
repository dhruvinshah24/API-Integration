"""ExecutionWorker handler for OpenAPI 3.x and PDF documentation extraction."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.db.models.case import IntegrationCase
from app.db.models.documentation import (
    DocumentationSection,
    DocumentationSource,
    ServiceSpecification,
)
from app.schemas.documentation import EvidenceRef
from app.services.audit.service import AuditService
from app.services.ingestion.html_parser import HtmlParseResult, extract_html_document
from app.services.ingestion.markdown_parser import MarkdownParseResult, extract_markdown_document
from app.services.ingestion.openapi_parser import OpenApiParseResult, extract_openapi_document
from app.services.ingestion.pdf_parser import PdfParseResult, extract_pdf_document
from app.services.ingestion.postman_parser import PostmanParseResult, extract_postman_document
from app.services.spec import (
    EnrichedTextDocResult,
    StructuredApiParseResult,
    build_service_spec_bundle,
    compute_doc_bundle_hash,
    enrich_from_html_result,
    enrich_from_markdown_result,
    enrich_from_pdf_result,
    summarize_parse_result_contributions,
)
from app.services.storage import StorageService
from app.services.workflow.readiness import reconcile_case_readiness
from app.services.workflow.state_machine import WorkflowState, validate_transition
from app.worker.registry import JobExecutionContext, PermanentJobError


class AnalyseDocsHandler:
    """Parse stored OpenAPI, Postman, and PDF sources into sections and optional ServiceSpec."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._storage = StorageService(settings.storage_root)

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Run documentation parsing and ServiceSpec generation atomically."""
        del payload
        ctx.check_abort()
        ctx.update_progress(10, "loading_sources")

        with self._session_factory() as session:
            sources = list(
                session.execute(
                    select(DocumentationSource)
                    .where(DocumentationSource.case_id == ctx.case_id)
                    .order_by(DocumentationSource.created_at.asc(), DocumentationSource.id.asc())
                ).scalars()
            )
            if not sources:
                raise PermanentJobError("No documentation sources uploaded for this case.")

            openapi_pairs: list[tuple[DocumentationSource, OpenApiParseResult]] = []
            postman_pairs: list[tuple[DocumentationSource, PostmanParseResult]] = []
            pdf_pairs: list[tuple[DocumentationSource, PdfParseResult]] = []
            md_pairs: list[tuple[DocumentationSource, MarkdownParseResult]] = []
            html_pairs: list[tuple[DocumentationSource, HtmlParseResult]] = []
            failed_sources: list[tuple[DocumentationSource, str]] = []

            for source in sources:
                ctx.check_abort()
                max_read = (
                    self._settings.max_pdf_upload_bytes
                    if source.source_type == "pdf"
                    else max(
                        self._settings.max_doc_upload_bytes,
                        self._settings.url_fetch_max_bytes,
                    )
                )
                try:
                    raw_bytes = self._storage.read_document_bytes(
                        source.storage_rel_path,
                        max_bytes=max_read,
                    )
                    if source.source_type == "pdf":
                        pdf_parsed = extract_pdf_document(
                            raw_bytes,
                            source_id=str(source.id),
                            filename=source.original_filename,
                            max_pdf_bytes=self._settings.max_pdf_upload_bytes,
                            max_pages=self._settings.max_pdf_pages,
                            max_page_chars=self._settings.max_pdf_page_chars,
                            max_total_chars=self._settings.max_pdf_total_chars,
                            timeout_seconds=self._settings.pdf_parse_timeout_seconds,
                            scanned_min_chars_per_page=self._settings.pdf_scanned_min_chars_per_page,
                            abort_check=ctx.check_abort,
                        )
                        pdf_pairs.append((source, pdf_parsed))
                    elif source.source_type == "postman_collection":
                        postman_parsed = extract_postman_document(
                            raw_bytes,
                            source_id=str(source.id),
                            filename=source.original_filename,
                            max_folder_depth=self._settings.max_postman_folder_depth,
                            max_items=self._settings.max_postman_items,
                        )
                        postman_pairs.append((source, postman_parsed))
                    elif source.source_type == "markdown":
                        md_parsed = extract_markdown_document(
                            raw_bytes,
                            filename=source.original_filename,
                            max_chars=self._settings.max_markdown_chars,
                        )
                        md_pairs.append((source, md_parsed))
                    elif source.source_type == "html":
                        html_parsed = extract_html_document(
                            raw_bytes,
                            filename=source.original_filename,
                            max_chars=self._settings.max_html_chars,
                        )
                        html_pairs.append((source, html_parsed))
                    else:
                        _, openapi_parsed = extract_openapi_document(
                            raw_bytes,
                            source_id=str(source.id),
                            filename=source.original_filename,
                        )
                        openapi_pairs.append((source, openapi_parsed))
                except ValidationDomainError as exc:
                    safe_msg = redact_string(exc.message)
                    source.parse_status = "failed"
                    source.parse_error_json = {"message": safe_msg}
                    AuditService(session).record_event(
                        actor_type="worker",
                        actor_id=None,
                        case_id=ctx.case_id,
                        event_type="doc.parse_failed",
                        resource_type="documentation_source",
                        resource_id=source.id,
                        details={
                            "source_type": source.source_type,
                            "error": safe_msg,
                            "worker_id": ctx.worker_id,
                        },
                    )
                    session.flush()
                    failed_sources.append((source, safe_msg))

            usable_pdf_pairs = [
                pair for pair in pdf_pairs if not pair[1].needs_ocr_or_manual_review
            ]
            has_any_usable_source = bool(
                openapi_pairs or postman_pairs or md_pairs or html_pairs or usable_pdf_pairs
            )
            if (failed_sources and not has_any_usable_source) or not (
                openapi_pairs or postman_pairs or pdf_pairs or md_pairs or html_pairs
            ):
                session.commit()
                first_error = (
                    failed_sources[0][1]
                    if failed_sources
                    else "No documentation sources could be parsed."
                )
                raise PermanentJobError(first_error)

            ctx.check_abort()
            ctx.update_progress(50, "indexing_sections")

            total_sections = 0
            pdf_references: list[EvidenceRef] = []
            pdf_warnings: list[str] = [
                f"Document '{failed_src.original_filename}' could not be processed: {err_msg}"
                for failed_src, err_msg in failed_sources
            ]
            scanned_pdf_count = 0

            for source, oa_res in openapi_pairs:
                session.execute(
                    delete(DocumentationSection).where(DocumentationSection.source_id == source.id)
                )
                for sec in oa_res.sections:
                    fts_text = f"{sec.heading}\n{sec.content_text}"
                    session.add(
                        DocumentationSection(
                            source_id=source.id,
                            case_id=ctx.case_id,
                            section_order=sec.section_order,
                            section_key=sec.section_key,
                            heading=sec.heading,
                            page_number=sec.page_number,
                            source_pointer_json={
                                "source_id": str(source.id),
                                "filename": source.original_filename,
                                "format": source.source_type,
                                "schema_path": sec.schema_path,
                            },
                            content_text=sec.content_text,
                            search_vector=func.to_tsvector("english", fts_text),
                        )
                    )
                    total_sections += 1
                source.parse_status = "parsed"
                source.warnings_json = oa_res.warnings
                source.parse_error_json = None
                source.parser_version = self._settings.doc_parser_version

                AuditService(session).record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="doc.parsed",
                    resource_type="documentation_source",
                    resource_id=source.id,
                    details={
                        "source_type": source.source_type,
                        "filename": source.original_filename,
                        "sections_count": len(oa_res.sections),
                        "warnings_count": len(oa_res.warnings),
                    },
                )

            for source, pm_res in postman_pairs:
                session.execute(
                    delete(DocumentationSection).where(DocumentationSection.source_id == source.id)
                )
                for sec in pm_res.sections:
                    fts_text = f"{sec.heading}\n{sec.content_text}"
                    session.add(
                        DocumentationSection(
                            source_id=source.id,
                            case_id=ctx.case_id,
                            section_order=sec.section_order,
                            section_key=sec.section_key,
                            heading=sec.heading,
                            page_number=sec.page_number,
                            source_pointer_json={
                                "source_id": str(source.id),
                                "filename": source.original_filename,
                                "format": "postman_collection",
                                "collection_name": pm_res.title,
                                "schema_path": sec.schema_path,
                            },
                            content_text=sec.content_text,
                            search_vector=func.to_tsvector("english", fts_text),
                        )
                    )
                    total_sections += 1
                source.parse_status = "parsed"
                source.warnings_json = pm_res.warnings
                source.parse_error_json = None
                source.parser_version = self._settings.doc_parser_version

                AuditService(session).record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="doc.parsed",
                    resource_type="documentation_source",
                    resource_id=source.id,
                    details={
                        "source_type": "postman_collection",
                        "filename": source.original_filename,
                        "collection_schema_version": pm_res.collection_schema_version,
                        "sections_count": len(pm_res.sections),
                        "endpoints_count": len(pm_res.endpoints),
                        "warnings_count": len(pm_res.warnings),
                    },
                )

            for source, pdf_res in pdf_pairs:
                session.execute(
                    delete(DocumentationSection).where(DocumentationSection.source_id == source.id)
                )
                for sec in pdf_res.sections:
                    fts_text = f"{sec.heading}\n{sec.content_text}"
                    pointer = {
                        "source_id": str(source.id),
                        "filename": source.original_filename,
                        "format": "pdf",
                        "page_number": sec.page_number,
                        "heading": sec.heading,
                    }
                    session.add(
                        DocumentationSection(
                            source_id=source.id,
                            case_id=ctx.case_id,
                            section_order=sec.section_order,
                            section_key=sec.section_key,
                            heading=sec.heading,
                            page_number=sec.page_number,
                            source_pointer_json=pointer,
                            content_text=sec.content_text,
                            search_vector=func.to_tsvector("english", fts_text),
                        )
                    )
                    total_sections += 1
                    pdf_references.append(
                        EvidenceRef(
                            source_id=str(source.id),
                            filename=source.original_filename,
                            format="pdf",
                            page_number=sec.page_number,
                            heading=sec.heading,
                            excerpt=sec.content_text[:280],
                        )
                    )

                if pdf_res.needs_ocr_or_manual_review:
                    source.parse_status = "needs_ocr_or_manual_review"
                    scanned_pdf_count += 1
                else:
                    source.parse_status = "parsed"
                source.warnings_json = pdf_res.warnings
                source.parse_error_json = None
                source.parser_version = self._settings.doc_parser_version
                pdf_warnings.extend(pdf_res.warnings)

                AuditService(session).record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="doc.parsed",
                    resource_type="documentation_source",
                    resource_id=source.id,
                    details={
                        "source_type": "pdf",
                        "filename": source.original_filename,
                        "page_count": pdf_res.page_count,
                        "sections_count": len(pdf_res.sections),
                        "needs_ocr_or_manual_review": pdf_res.needs_ocr_or_manual_review,
                        "warnings": pdf_res.warnings,
                    },
                )

            for source, md_res in md_pairs:
                session.execute(
                    delete(DocumentationSection).where(DocumentationSection.source_id == source.id)
                )
                for meta in md_res.sections:
                    sec = meta.section
                    fts_text = f"{sec.heading}\n{sec.content_text}"
                    md_pointer: dict[str, Any] = {
                        "source_id": str(source.id),
                        "filename": source.original_filename,
                        "format": "markdown",
                        "schema_path": sec.schema_path,
                        "line_start": meta.line_start,
                        "line_end": meta.line_end,
                        "heading_path": meta.heading_path,
                        "code_languages": meta.code_languages,
                        "json_examples_count": meta.json_examples_count,
                        "http_examples": meta.http_examples,
                        "has_tables": meta.has_tables,
                        "endpoint_hints": meta.endpoint_hints,
                        "auth_hints": meta.auth_hints,
                        "origin_kind": source.origin_kind,
                    }
                    if source.origin_url:
                        md_pointer["origin_url"] = source.origin_url
                    session.add(
                        DocumentationSection(
                            source_id=source.id,
                            case_id=ctx.case_id,
                            section_order=sec.section_order,
                            section_key=sec.section_key,
                            heading=sec.heading,
                            page_number=None,
                            source_pointer_json=md_pointer,
                            content_text=sec.content_text,
                            search_vector=func.to_tsvector("english", fts_text),
                        )
                    )
                    total_sections += 1
                    pdf_references.append(
                        EvidenceRef(
                            source_id=str(source.id),
                            filename=source.original_filename,
                            format="markdown",
                            schema_path=sec.schema_path,
                            heading=sec.heading,
                            excerpt=sec.content_text[:280],
                        )
                    )
                source.parse_status = "parsed"
                source.warnings_json = md_res.warnings
                source.parse_error_json = None
                source.parser_version = self._settings.doc_parser_version
                pdf_warnings.extend(md_res.warnings)

                AuditService(session).record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="doc.parsed",
                    resource_type="documentation_source",
                    resource_id=source.id,
                    details={
                        "source_type": "markdown",
                        "filename": source.original_filename,
                        "sections_count": len(md_res.sections),
                        "total_lines": md_res.total_lines,
                        "origin_kind": source.origin_kind,
                    },
                )

            for source, html_res in html_pairs:
                session.execute(
                    delete(DocumentationSection).where(DocumentationSection.source_id == source.id)
                )
                for html_meta in html_res.sections:
                    sec = html_meta.section
                    fts_text = f"{sec.heading}\n{sec.content_text}"
                    html_pointer: dict[str, Any] = {
                        "source_id": str(source.id),
                        "filename": source.original_filename,
                        "format": "html",
                        "schema_path": sec.schema_path,
                        "anchor": html_meta.anchor_id,
                        "heading_path": html_meta.heading_path,
                        "has_tables": html_meta.has_tables,
                        "code_blocks_count": html_meta.code_blocks_count,
                        "endpoint_hints": html_meta.endpoint_hints,
                        "auth_hints": html_meta.auth_hints,
                        "origin_kind": source.origin_kind,
                    }
                    if source.origin_url:
                        html_pointer["origin_url"] = source.origin_url
                    session.add(
                        DocumentationSection(
                            source_id=source.id,
                            case_id=ctx.case_id,
                            section_order=sec.section_order,
                            section_key=sec.section_key,
                            heading=sec.heading,
                            page_number=None,
                            source_pointer_json=html_pointer,
                            content_text=sec.content_text,
                            search_vector=func.to_tsvector("english", fts_text),
                        )
                    )
                    total_sections += 1
                    pdf_references.append(
                        EvidenceRef(
                            source_id=str(source.id),
                            filename=source.original_filename,
                            format="html",
                            schema_path=sec.schema_path,
                            heading=sec.heading,
                            excerpt=sec.content_text[:280],
                        )
                    )
                source.parse_status = "parsed"
                source.warnings_json = html_res.warnings
                source.parse_error_json = None
                source.parser_version = self._settings.doc_parser_version
                pdf_warnings.extend(html_res.warnings)

                AuditService(session).record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="doc.parsed",
                    resource_type="documentation_source",
                    resource_id=source.id,
                    details={
                        "source_type": "html",
                        "filename": source.original_filename,
                        "sections_count": len(html_res.sections),
                        "origin_kind": source.origin_kind,
                    },
                )

            ctx.check_abort()
            ctx.update_progress(80, "finalizing_doc_bundle")

            bundle_hash = compute_doc_bundle_hash(
                [s.content_sha256 for s in sources if s.parse_status != "failed"]
            )
            case = session.execute(
                select(IntegrationCase)
                .where(IntegrationCase.id == ctx.case_id)
                .with_for_update()
            ).scalar_one_or_none()
            if case is None:
                raise PermanentJobError(f"Integration case '{ctx.case_id}' no longer exists.")

            case.active_doc_hash = bundle_hash
            audit = AuditService(session)

            if case.status in {
                WorkflowState.INTAKE.value,
                WorkflowState.NEEDS_CLARIFICATION.value,
            }:
                prev_status = case.status
                prev_stage = case.current_stage
                ingested_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.DOCS_INGESTED,
                )
                case.status = WorkflowState.DOCS_INGESTED.value
                case.current_stage = ingested_stage
                audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=case.id,
                    event_type="case.state_transitioned",
                    resource_type="integration_case",
                    resource_id=case.id,
                    details={
                        "from_status": prev_status,
                        "to_status": case.status,
                        "from_stage": prev_stage,
                        "to_stage": ingested_stage,
                        "reason": "Documentation parsed by worker",
                    },
                )

            next_version: int | None = None
            endpoints_count = 0
            auth_schemes_count = 0
            conflicts_count = 0

            enriched_md = [
                enrich_from_markdown_result(
                    md_res,
                    source_id=str(source.id),
                    filename=source.original_filename,
                    origin_kind=source.origin_kind,
                    origin_url=source.origin_url,
                )
                for source, md_res in md_pairs
            ]
            enriched_html = [
                enrich_from_html_result(
                    html_res,
                    source_id=str(source.id),
                    filename=source.original_filename,
                    origin_kind=source.origin_kind,
                    origin_url=source.origin_url,
                )
                for source, html_res in html_pairs
            ]
            enriched_pdf = [
                enrich_from_pdf_result(
                    pdf_res,
                    source_id=str(source.id),
                    filename=source.original_filename,
                    origin_kind=source.origin_kind,
                    origin_url=source.origin_url,
                )
                for source, pdf_res in pdf_pairs
            ]

            def _has_facts(item: EnrichedTextDocResult) -> bool:
                return bool(
                    item.endpoints
                    or item.auth_schemes
                    or item.rate_limits
                    or item.pagination
                    or item.error_formats
                    or item.required_headers
                    or item.constraints
                )

            md_html_have_facts = any(_has_facts(item) for item in [*enriched_md, *enriched_html])
            has_structured_anchor = bool(openapi_pairs or postman_pairs or md_html_have_facts)

            counts_by_source_id: dict[str, dict[str, int]] = {}
            for src, openapi_res in openapi_pairs:
                counts_by_source_id[str(src.id)] = summarize_parse_result_contributions(openapi_res)
            for src, postman_res in postman_pairs:
                counts_by_source_id[str(src.id)] = summarize_parse_result_contributions(postman_res)
            for (src, _), enriched_res in zip(md_pairs, enriched_md, strict=True):
                counts_by_source_id[str(src.id)] = summarize_parse_result_contributions(
                    enriched_res
                )
            for (src, _), enriched_res in zip(html_pairs, enriched_html, strict=True):
                counts_by_source_id[str(src.id)] = summarize_parse_result_contributions(
                    enriched_res
                )
            for (src, _), enriched_res in zip(pdf_pairs, enriched_pdf, strict=True):
                counts_by_source_id[str(src.id)] = summarize_parse_result_contributions(
                    enriched_res
                )

            source_summary: list[dict[str, Any]] = [
                {
                    "source_id": str(s.id),
                    "filename": s.original_filename,
                    "format": s.source_type,
                    "origin_kind": s.origin_kind,
                    "origin_url": s.origin_url,
                    "parse_status": s.parse_status,
                    **counts_by_source_id.get(str(s.id), {}),
                }
                for s in sources
            ]

            if has_structured_anchor:
                structured_results: list[StructuredApiParseResult] = [
                    *[p for _, p in openapi_pairs],
                    *[p for _, p in postman_pairs],
                    *enriched_md,
                    *enriched_html,
                    *enriched_pdf,
                ]
                spec = build_service_spec_bundle(
                    parsed_results=structured_results,
                    doc_bundle_hash=bundle_hash,
                    documentation_references=pdf_references,
                    extra_warnings=pdf_warnings,
                    source_summary=source_summary,
                )
                max_ver = session.execute(
                    select(func.coalesce(func.max(ServiceSpecification.version), 0)).where(
                        ServiceSpecification.case_id == ctx.case_id
                    )
                ).scalar_one()
                next_version = int(max_ver) + 1

                spec_row = ServiceSpecification(
                    case_id=ctx.case_id,
                    created_by_job_id=ctx.job_id,
                    version=next_version,
                    doc_bundle_hash=bundle_hash,
                    spec_json=spec.model_dump(mode="json"),
                )
                session.add(spec_row)
                session.flush()

                endpoints_count = len(spec.endpoints)
                auth_schemes_count = len(spec.auth_schemes)
                conflicts_count = len(spec.conflicts)

                audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=case.id,
                    event_type="spec.generated",
                    resource_type="service_specification",
                    resource_id=spec_row.id,
                    details={
                        "version": next_version,
                        "doc_bundle_hash": bundle_hash,
                        "endpoints_count": endpoints_count,
                        "auth_schemes_count": auth_schemes_count,
                        "conflicts_count": conflicts_count,
                    },
                )
                reconcile_case_readiness(
                    session,
                    case_id=case.id,
                    actor_type="worker",
                    trigger_reason=f"analyse_docs job v{next_version}",
                )

            session.commit()

        return {
            "service_spec_generated": next_version is not None,
            "spec_version": next_version,
            "doc_bundle_hash": bundle_hash,
            "sources_parsed": len(sources) - len(failed_sources),
            "failed_sources_count": len(failed_sources),
            "sections_indexed": total_sections,
            "endpoints_count": endpoints_count,
            "auth_schemes_count": auth_schemes_count,
            "conflicts_count": conflicts_count,
            "scanned_pdf_count": scanned_pdf_count,
            "warnings": pdf_warnings,
        }
