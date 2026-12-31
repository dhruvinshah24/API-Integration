"""Materialize a bounded, verified ZIP into a new jailed workspace."""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.services.repository.zip_security import has_commit_archive_root, inspect_repo_zip_bytes
from app.services.storage.service import StorageService


def execution_parent(storage: StorageService, workspace_id: uuid.UUID) -> Path:
    relative = f"workspaces/{workspace_id}/executions"
    parent = storage.resolve_safe_path(relative)
    if parent != storage.root / relative or (parent.exists() and not parent.is_dir()):
        raise ValidationDomainError("Execution storage must use physical directories.")
    return parent


def inspect_execution_archive(
    settings: Settings, raw: bytes, *, paths: list[str], extract_dir: Path | None = None
) -> None:
    inspection = inspect_repo_zip_bytes(
        raw,
        max_archive_bytes=settings.max_repo_upload_bytes,
        max_archive_entries=settings.max_repo_archive_entries,
        max_extracted_files=settings.max_repo_extracted_files,
        max_single_file_bytes=settings.max_repo_single_file_bytes,
        max_total_uncompressed_bytes=settings.max_repo_total_uncompressed_bytes,
        max_dir_depth=settings.max_repo_dir_depth,
        preserve_archive_root=any(has_commit_archive_root(path) for path in paths),
        strict_portable_paths=True,
        extract_dir=extract_dir,
    )
    if sorted(paths) != sorted(entry.relative_path for entry in inspection.included_files):
        raise ValidationDomainError("Snapshot files differ from the analyzed manifest.")


@contextmanager
def initialize_workspace(
    settings: Settings,
    *,
    workspace_id: uuid.UUID,
    run_id: uuid.UUID,
    raw: bytes,
    paths: list[str],
) -> Iterator[Path]:
    storage = StorageService(settings.storage_root)
    relative = f"workspaces/{workspace_id}/executions/{run_id}"
    parent = execution_parent(storage, workspace_id)
    root = storage.resolve_safe_path(relative)
    if root != parent / str(run_id):
        raise ValidationDomainError("Execution storage must use physical directories.")
    parent.mkdir(parents=True, exist_ok=True)
    if storage.resolve_safe_path(relative) != root:
        raise ValidationDomainError("Execution storage changed during initialization.")
    root.mkdir(mode=0o700, exist_ok=False)
    try:
        source = root / "source"
        source.mkdir(mode=0o700)
        inspect_execution_archive(settings, raw, paths=paths, extract_dir=source)
        yield source
    except BaseException:
        if storage.resolve_safe_path(relative) == root:
            shutil.rmtree(root)
        raise
