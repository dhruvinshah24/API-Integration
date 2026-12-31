"""Documentation ingestion parsers and orchestration services."""

from app.services.ingestion.html_parser import (
    HtmlParseResult,
    detect_and_validate_html_bytes,
    extract_html_document,
)
from app.services.ingestion.markdown_parser import (
    MarkdownParseResult,
    detect_and_validate_markdown_bytes,
    extract_markdown_document,
)
from app.services.ingestion.openapi_parser import (
    OpenApiParseResult,
    ParsedDocSection,
    detect_and_validate_openapi_bytes,
    extract_openapi_document,
)
from app.services.ingestion.pdf_parser import (
    PdfParseResult,
    extract_pdf_document,
    looks_like_pdf_bytes,
    validate_pdf_magic_bytes,
)
from app.services.ingestion.postman_parser import (
    PostmanParseResult,
    detect_and_validate_postman_bytes,
    extract_postman_document,
    looks_like_postman_dict,
)
from app.services.ingestion.service import DocumentationService
from app.services.ingestion.url_fetcher import (
    FetchedDocumentation,
    fetch_documentation_url,
)

__all__ = [
    "DocumentationService",
    "FetchedDocumentation",
    "HtmlParseResult",
    "MarkdownParseResult",
    "OpenApiParseResult",
    "ParsedDocSection",
    "PdfParseResult",
    "PostmanParseResult",
    "detect_and_validate_html_bytes",
    "detect_and_validate_markdown_bytes",
    "detect_and_validate_openapi_bytes",
    "detect_and_validate_postman_bytes",
    "extract_html_document",
    "extract_markdown_document",
    "extract_openapi_document",
    "extract_pdf_document",
    "extract_postman_document",
    "fetch_documentation_url",
    "looks_like_pdf_bytes",
    "looks_like_postman_dict",
    "validate_pdf_magic_bytes",
]
