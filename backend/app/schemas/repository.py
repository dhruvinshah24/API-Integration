"""Pydantic schemas for repository snapshot ingestion and listing."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RepoOriginKind = Literal["zip_upload", "github", "folder_upload"]
RepoAnalysisStatus = Literal["uploaded", "analysing", "analysed", "failed"]


class RepositoryLinkRequest(BaseModel):
    url: str = Field(min_length=1, max_length=300)


class RepositoryFolderLimits(BaseModel):
    max_files: int
    max_file_bytes: int
    max_total_bytes: int
    max_directory_depth: int
    max_path_length: int
    max_path_component_bytes: int


class IncludedRepoFileEntry(BaseModel):
    """Metadata of a safe relative repository file preserved for AST analysis."""

    model_config = ConfigDict(extra="forbid")

    relative_path: str
    byte_size: int
    sha256: str | None = None


class ExcludedRepoFileEntry(BaseModel):
    """Metadata describing an excluded sensitive/vendor/non-source archive entry."""

    model_config = ConfigDict(extra="forbid")

    relative_path: str
    reason: str


class RepositorySourceResponse(BaseModel):
    """Serialized metadata for an uploaded PHP repository snapshot (internal paths omitted)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID
    created_by: uuid.UUID
    origin_kind: str
    retrieval_metadata: dict[str, str] | None = None
    original_filename: str
    archive_sha256: str
    byte_size: int
    parser_version: str
    analysis_status: str
    file_count: int
    excluded_files_count: int
    total_uncompressed_bytes: int
    files_manifest_json: list[dict[str, Any]]
    excluded_files_json: list[dict[str, Any]]
    coverage_json: dict[str, Any] | None
    error_json: dict[str, Any] | None
    created_at: datetime


class RepositoryListResponse(BaseModel):
    """List of uploaded repository snapshots scoped to an Integration Case."""

    repositories: list[RepositorySourceResponse]
    total: int
