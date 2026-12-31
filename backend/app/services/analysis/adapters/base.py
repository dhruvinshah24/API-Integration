"""Protocol definition for framework-neutral and framework-specific PHP adapters."""

from __future__ import annotations

from typing import Protocol

from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.services.analysis.composer_inspector import ComposerInspectionResult
from app.services.analysis.config_inspector import StaticConfigInspectionResult


class BasePhpFrameworkAdapter(Protocol):
    """Contract shared by GenericPhpAdapter and future Laravel/Symfony adapters."""

    name: str

    def build_capability_map(
        self,
        *,
        repo_source_id: str,
        snapshot_hash: str,
        total_files_in_archive: int,
        excluded_files_count: int,
        ast_result: PhpAstScannerResult,
        composer: ComposerInspectionResult,
        config_result: StaticConfigInspectionResult | None = None,
    ) -> CapabilityMap:
        """Transform validated AST, Composer metadata, and static config into a CapabilityMap."""
        ...
