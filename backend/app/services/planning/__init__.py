"""Phase 4 deterministic GapMatrix matching, requirement extraction, and provenance validation."""

from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import (
    IndexedCapabilities,
    build_capability_index,
    is_safe_relative_repo_path,
    validate_gap_matrix_provenance,
)
from app.services.planning.requirement_extractor import (
    CanonicalRequirement,
    canonical_sha256,
    compute_gap_input_fingerprint,
    extract_canonical_requirements,
    normalize_api_path,
)
from app.services.planning.service import PlanningService, compute_service_spec_fingerprint

__all__ = [
    "CanonicalRequirement",
    "GapMatcher",
    "IndexedCapabilities",
    "PlanningService",
    "build_capability_index",
    "canonical_sha256",
    "compute_gap_input_fingerprint",
    "compute_service_spec_fingerprint",
    "extract_canonical_requirements",
    "is_safe_relative_repo_path",
    "normalize_api_path",
    "validate_gap_matrix_provenance",
]
