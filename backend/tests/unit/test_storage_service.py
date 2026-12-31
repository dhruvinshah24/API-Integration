"""Unit tests for content-addressed storage root confinement, streaming bounds, and sanitization."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import pytest

from app.core.errors import ValidationDomainError
from app.services.storage import StorageService, read_bounded_bytes, sanitize_filename


def test_store_and_read_deduplicated_document_bytes(tmp_path: Path) -> None:
    storage = StorageService(tmp_path / "storage")
    ws_id = uuid.uuid4()
    payload = b"openapi: '3.0.3'\ninfo:\n  title: Test\n  version: '1.0'\npaths: {}\n"

    blob1 = storage.store_document_bytes(workspace_id=ws_id, data=payload)
    blob2 = storage.store_document_bytes(workspace_id=ws_id, data=payload)

    assert blob1 == blob2
    assert blob1.byte_size == len(payload)
    assert blob1.relative_path == f"workspaces/{ws_id}/docs/{blob1.sha256}"
    assert storage.read_document_bytes(blob1.relative_path) == payload


def test_resolve_safe_path_blocks_traversal_absolute_and_null_bytes(tmp_path: Path) -> None:
    storage = StorageService(tmp_path / "storage")

    for bad_path in (
        "",
        "../secret.txt",
        "workspaces/../../etc/passwd",
        "/abs/path/spec.yaml",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "workspaces/ws/docs/abc\x00.yaml",
    ):
        with pytest.raises(ValidationDomainError):
            storage.resolve_safe_path(bad_path)


def test_resolve_safe_path_blocks_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "storage"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    link = root / "escape.yaml"
    try:
        link.symlink_to(outside)
    except OSError:
        # Windows non-Developer-Mode environments disallow unprivileged symlinks;
        # create a regular file and simulate is_symlink() for deterministic verification.
        link.write_text("simulated link", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            return self == link or orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    storage = StorageService(root)
    with pytest.raises(ValidationDomainError, match="Symlinks"):
        storage.resolve_safe_path("escape.yaml")


def test_read_bounded_bytes_enforces_limit_strictly() -> None:
    small_stream = io.BytesIO(b"hello world")
    assert read_bounded_bytes(small_stream, max_bytes=11) == b"hello world"

    oversized_stream = io.BytesIO(b"x" * 2048)
    with pytest.raises(ValidationDomainError, match="maximum allowed size"):
        read_bounded_bytes(oversized_stream, max_bytes=1024, chunk_size=256)


def test_sanitize_filename_strips_directories_and_control_chars() -> None:
    assert sanitize_filename("../../evil/openapi.yaml") == "openapi.yaml"
    assert sanitize_filename("C:\\Users\\test\\spec\x00.json") == "spec.json"
    assert sanitize_filename("..") == "openapi-spec.yaml"
    long_name = ("a" * 300) + ".yaml"
    sanitized = sanitize_filename(long_name)
    assert len(sanitized) <= 255
    assert sanitized.endswith(".yaml")
