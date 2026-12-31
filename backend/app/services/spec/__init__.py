"""Service Specification enrichment, multi-source merging, and versioning."""

from app.services.spec.enrichment import (
    EnrichedTextDocResult,
    enrich_from_html_result,
    enrich_from_markdown_result,
    enrich_from_pdf_result,
)
from app.services.spec.normalizer import (
    SOURCE_PRECEDENCE_RULE,
    StructuredApiParseResult,
    build_service_spec_bundle,
    compute_doc_bundle_hash,
    summarize_parse_result_contributions,
)

__all__ = [
    "EnrichedTextDocResult",
    "SOURCE_PRECEDENCE_RULE",
    "StructuredApiParseResult",
    "build_service_spec_bundle",
    "compute_doc_bundle_hash",
    "enrich_from_html_result",
    "enrich_from_markdown_result",
    "enrich_from_pdf_result",
    "summarize_parse_result_contributions",
]
