"""Content-addressed local artifact storage with strict root-jail and symlink checks."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from app.core.errors import ValidationDomainError

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class StoredBlob:
    """Metadata describing an immutable content-addressed file stored on disk."""

    sha256: str
    byte_size: int
    relative_path: str


def sanitize_filename(raw_name: str | None, *, default: str = "openapi-spec.yaml") -> str:
    """Sanitize a user-supplied filename for safe display metadata (never used as disk path)."""
    if not raw_name:
        return default
    cleaned = _CONTROL_CHARS_RE.sub("", raw_name).strip().replace("\\", "/")
    basename = PurePosixPath(cleaned).name.strip()
    if not basename or basename in {".", ".."}:
        return default
    if len(basename) <= 255:
        return basename
    stem, dot, ext = basename.rpartition(".")
    if dot and len(ext) <= 16:
        max_stem = 255 - len(ext) - 1
        return f"{stem[:max_stem]}.{ext}"
    return basename[:255]


def read_bounded_bytes(
    stream: BinaryIO,
    *,
    max_bytes: int,
    chunk_size: int = 65_536,
) -> bytes:
    """Read a binary stream in chunks and fail immediately if size exceeds `max_bytes`."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValidationDomainError(
                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes."
            )
        chunks.append(chunk)
    return b"".join(chunks)


class StorageService:
    """Manage content-addressed raw documentation files under `storage_root`."""

    def __init__(self, storage_root: Path) -> None:
        self._root = storage_root.resolve()

    @property
    def root(self) -> Path:
        """Canonical root directory path."""
        return self._root

    def resolve_safe_path(self, relative_path: str) -> Path:
        """Resolve `relative_path` strictly inside `storage_root`, blocking traversal/symlinks."""
        cleaned = relative_path.strip().replace("\\", "/")
        if not cleaned or "\x00" in cleaned:
            raise ValidationDomainError("Invalid storage path.")
        if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
            raise ValidationDomainError("Storage path must be relative.")

        parts = PurePosixPath(cleaned).parts
        if any(part in {"", ".", ".."} for part in parts):
            raise ValidationDomainError("Storage path must not contain traversal segments.")

        current = self._root
        if current.is_symlink():
            raise ValidationDomainError("Storage root cannot be a symlink.")
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise ValidationDomainError("Symlinks are not permitted inside storage root.")

        resolved = current.resolve(strict=False)
        if not resolved.is_relative_to(self._root):
            raise ValidationDomainError("Resolved path escapes configured storage root.")
        return resolved

    def _store_content_addressed_bytes(self, *, rel_path: str, data: bytes) -> StoredBlob:
        """Persist raw bytes atomically at a validated root-jailed `rel_path`."""
        sha256 = hashlib.sha256(data).hexdigest()
        target = self.resolve_safe_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        # Verify parent directories are real directories (not symlinks created concurrently).
        self.resolve_safe_path(rel_path)

        if target.exists():
            if target.is_symlink() or not target.is_file():
                raise ValidationDomainError("Corrupted storage entry at target digest path.")
            return StoredBlob(sha256=sha256, byte_size=len(data), relative_path=rel_path)

        tmp_path = target.with_name(f".{sha256}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return StoredBlob(sha256=sha256, byte_size=len(data), relative_path=rel_path)

    def store_document_bytes(self, *, workspace_id: uuid.UUID, data: bytes) -> StoredBlob:
        """Persist raw documentation bytes atomically at `workspaces/<ws_id>/docs/<sha256>`."""
        sha256 = hashlib.sha256(data).hexdigest()
        rel_path = f"workspaces/{workspace_id}/docs/{sha256}"
        return self._store_content_addressed_bytes(rel_path=rel_path, data=data)

    def store_repository_archive(self, *, workspace_id: uuid.UUID, data: bytes) -> StoredBlob:
        """Persist validated repo archive atomically at `workspaces/<ws_id>/repos/<sha256>.zip`."""
        sha256 = hashlib.sha256(data).hexdigest()
        rel_path = f"workspaces/{workspace_id}/repos/{sha256}.zip"
        return self._store_content_addressed_bytes(rel_path=rel_path, data=data)

    def read_document_bytes(self, relative_path: str, *, max_bytes: int | None = None) -> bytes:
        """Read stored bytes safely after validating root confinement and symlink absence."""
        target = self.resolve_safe_path(relative_path)
        if target.is_symlink() or not target.is_file():
            raise ValidationDomainError("Stored documentation blob is missing or invalid.")
        size = target.stat().st_size
        if max_bytes is not None and size > max_bytes:
            raise ValidationDomainError(
                f"Stored documentation blob exceeds max read bound of {max_bytes} bytes."
            )
        return target.read_bytes()

    @staticmethod
    def is_valid_sha256(digest: str) -> bool:
        """Check whether a digest string is lowercase 64-char hex."""
        return bool(_HEX64_RE.match(digest))
