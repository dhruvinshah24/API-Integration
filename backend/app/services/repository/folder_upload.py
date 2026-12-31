"""Stream a browser directory selection into a bounded canonical repository ZIP."""

from __future__ import annotations

import re
import shutil
import stat
import unicodedata
import zipfile
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import BinaryIO
from urllib.parse import unquote_to_bytes
from uuid import UUID

from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.repository import RepositoryFolderLimits
from app.services.repository.zip_security import classify_repository_exclusion
from app.services.storage import StorageService

_MAX_HEADERS = 8192
_MAX_PATH = 500
_MAX_PATH_COMPONENT_BYTES = 255
_FORBIDDEN_PART = re.compile(r'[<>:"|?*\\\x00-\x1f\x7f]')


def folder_limits(settings: Settings) -> RepositoryFolderLimits:
    return RepositoryFolderLimits(
        max_files=settings.max_repo_archive_entries,
        max_file_bytes=settings.max_repo_single_file_bytes,
        max_total_bytes=settings.max_repo_total_uncompressed_bytes,
        max_directory_depth=settings.max_repo_dir_depth,
        max_path_length=_MAX_PATH,
        max_path_component_bytes=_MAX_PATH_COMPONENT_BYTES,
    )


def _parse_path(encoded: bytes, limits: RepositoryFolderLimits) -> tuple[str, str]:
    if not re.fullmatch(rb"(?:[A-Za-z0-9_.!~*'()-]|%[0-9A-Fa-f]{2})+", encoded):
        raise ValidationDomainError("Each folder file must have a percent-encoded relative path.")
    try:
        value = unquote_to_bytes(encoded).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("Folder paths must be valid UTF-8.") from exc
    parts = value.split("/")
    if any(len(part.encode("utf-8")) > limits.max_path_component_bytes for part in parts):
        raise ValidationDomainError(
            f"A folder path component exceeds {limits.max_path_component_bytes} UTF-8 bytes."
        )
    if (
        len(value) > limits.max_path_length
        or not 2 <= len(parts) <= limits.max_directory_depth + 1
        or any(
            not part
            or part in {".", ".."}
            or part.endswith((".", " "))
            or PureWindowsPath(part).is_reserved()
            or _FORBIDDEN_PART.search(part)
            for part in parts
        )
    ):
        raise ValidationDomainError(
            "Folder upload contains an unsafe or unsupported relative path."
        )
    return parts[0], "/".join(parts[1:])


class _FolderParts:
    def __init__(self, directory: Path, limits: RepositoryFolderLimits) -> None:
        self.directory = directory
        self.limits = limits
        self.folder: str | None = None
        self.sources: dict[str, Path | None] = {}
        self.paths: dict[str, tuple[str, bool]] = {}
        self.stream: BinaryIO | None = None
        self.total_bytes = 0
        self.file_bytes = 0
        self.complete = False
        self.begin()

    def begin(self) -> None:
        self.header_bytes = 0
        self.field = bytearray()
        self.value = bytearray()
        self.disposition: bytes | None = None
        self.file_bytes = 0

    def header_data(self, target: bytearray, data: bytes, start: int, end: int) -> None:
        self.header_bytes += end - start
        if self.header_bytes > _MAX_HEADERS:
            raise ValidationDomainError("Folder upload contains oversized multipart headers.")
        target.extend(data[start:end])

    def header_end(self) -> None:
        if self.field.lower() == b"content-disposition":
            if self.disposition is not None:
                raise ValidationDomainError("Folder upload contains duplicate part headers.")
            self.disposition = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def headers_finished(self) -> None:
        disposition, options = parse_options_header(self.disposition)
        name = options.get(b"name", b"")
        if (
            disposition != b"form-data"
            or options.get(b"filename") != b"file"
            or not name.startswith(b"path.")
        ):
            raise ValidationDomainError("Folder upload requires file parts with relative paths.")
        if len(self.sources) >= self.limits.max_files:
            raise ValidationDomainError(f"Folder selection exceeds {self.limits.max_files} files.")
        folder, relative = _parse_path(name[5:], self.limits)
        if self.folder is not None and self.folder != folder:
            raise ValidationDomainError("Select files from a single project folder.")
        self.folder = folder
        parts = relative.split("/")
        for length in range(1, len(parts) + 1):
            path = "/".join(parts[:length])
            key = unicodedata.normalize("NFC", path).casefold()
            is_file = length == len(parts)
            previous = self.paths.get(key)
            if previous is not None and (is_file or previous != (path, False)):
                raise ValidationDomainError("Folder upload contains duplicate or colliding paths.")
            self.paths[key] = (path, is_file)

        target = None
        if classify_repository_exclusion(relative) is None:
            target = self.directory / str(len(self.sources))
            self.stream = target.open("xb")
        self.sources[relative] = target

    def data(self, data: bytes, start: int, end: int) -> None:
        self.file_bytes += end - start
        self.total_bytes += end - start
        if self.file_bytes > self.limits.max_file_bytes:
            raise ValidationDomainError(
                f"A selected file exceeds {self.limits.max_file_bytes} bytes."
            )
        if self.total_bytes > self.limits.max_total_bytes:
            raise ValidationDomainError(
                f"Folder selection exceeds {self.limits.max_total_bytes} total bytes."
            )
        if self.stream is not None:
            self.stream.write(data[start:end])

    def close_file(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def end(self) -> None:
        self.complete = True

    def parser(self, boundary: bytes) -> MultipartParser:
        return MultipartParser(
            boundary,
            {
                "on_part_begin": self.begin,
                "on_header_field": lambda data, start, end: self.header_data(
                    self.field, data, start, end
                ),
                "on_header_value": lambda data, start, end: self.header_data(
                    self.value, data, start, end
                ),
                "on_header_end": self.header_end,
                "on_headers_finished": self.headers_finished,
                "on_part_data": self.data,
                "on_part_end": self.close_file,
                "on_end": self.end,
            },
        )

    def build_archive(self, settings: Settings) -> Path:
        archive = self.directory / "repository.zip"
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as output:
            for path, source in sorted(self.sources.items()):
                info = zipfile.ZipInfo(path)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with output.open(info, "w") as member:
                    # Keep excluded paths for the canonical manifest, without their contents.
                    if source is not None:
                        with source.open("rb") as handle:
                            shutil.copyfileobj(handle, member, length=65_536)
                if archive.stat().st_size > settings.max_repo_upload_bytes:
                    raise ValidationDomainError(
                        "The generated folder snapshot exceeds the ZIP size limit."
                    )
        return archive


@asynccontextmanager
async def stage_folder_upload(
    settings: Settings, workspace_id: UUID, content_type: str, chunks: AsyncIterable[bytes]
) -> AsyncIterator[tuple[str, Path]]:
    media_type, options = parse_options_header(content_type)
    if media_type != b"multipart/form-data" or not options.get(b"boundary"):
        raise ValidationDomainError("Folder upload requires multipart/form-data.")

    storage = StorageService(settings.storage_root)
    relative = f"workspaces/{workspace_id}/repos/.folder-staging"
    parent = storage.resolve_safe_path(relative)
    if parent != storage.root / relative or parent.is_junction():
        raise ValidationDomainError("Folder staging must use a physical storage directory.")
    parent.mkdir(parents=True, exist_ok=True)
    if storage.resolve_safe_path(relative) != parent:
        raise ValidationDomainError("Folder staging changed during initialization.")

    limits = folder_limits(settings)
    max_wire_bytes = limits.max_total_bytes + limits.max_files * (_MAX_HEADERS + 512) + 1024
    received = 0
    with TemporaryDirectory(prefix="upload-", dir=parent) as staging:
        parts = _FolderParts(Path(staging), limits)
        try:
            parser = parts.parser(options[b"boundary"])
            async for chunk in chunks:
                received += len(chunk)
                if received > max_wire_bytes:
                    raise ValidationDomainError("Folder multipart request exceeds its byte limit.")
                await run_in_threadpool(parser.write, chunk)
            parser.finalize()
        except (FormParserError, ClientDisconnect) as exc:
            raise ValidationDomainError("Folder upload was incomplete or malformed.") from exc
        finally:
            parts.close_file()
        if not parts.complete:
            raise ValidationDomainError("Folder upload was incomplete or malformed.")
        if not parts.sources or parts.folder is None:
            raise ValidationDomainError("Select a project folder containing PHP source files.")
        archive = await run_in_threadpool(parts.build_archive, settings)
        yield parts.folder, archive
