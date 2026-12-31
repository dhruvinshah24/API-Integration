"""Hardened ZIP inspection, path normalization, exclusion, and safe extraction."""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import zipfile
import zlib
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.core.errors import ValidationDomainError

_ZIP_MAGIC_PREFIXES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_READ_CHUNK_BYTES = 65_536

_EXCLUDED_DIR_NAMES = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        ".idea",
        ".vscode",
        "vendor",
        "node_modules",
        "__pycache__",
        ".phpunit.cache",
    }
)
_EXCLUDED_SENSITIVE_NAMES = frozenset(
    {
        ".htpasswd",
        ".npmrc",
        ".pypirc",
        ".netrc",
        "auth.json",
    }
)
_EXCLUDED_SENSITIVE_EXTS = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".jks",
        ".keystore",
        ".crt",
        ".cer",
        ".der",
        ".ovpn",
    }
)
_EXCLUDED_BINARY_EXTS = frozenset(
    {
        ".phar",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".svg",
        ".pdf",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".mp4",
        ".mp3",
    }
)
_INCLUDED_SOURCE_EXTS = frozenset({".php", ".phtml", ".inc", ".yaml", ".yml", ".xml"})
_INCLUDED_BASENAMES = frozenset({"composer.json", "composer.lock", ".htaccess"})


@dataclass(frozen=True, slots=True)
class RepoIncludedFile:
    """Validated safe repository file ready for persistence/AST scanning."""

    relative_path: str
    byte_size: int
    sha256: str
    archive_member: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class RepoExcludedFile:
    """Metadata describing an excluded sensitive/vendor/binary entry (never contents)."""

    relative_path: str
    reason: str


@dataclass(slots=True)
class ZipInspectionResult:
    """Summary of validated ZIP repository inspection."""

    included_files: list[RepoIncludedFile] = field(default_factory=list)
    excluded_files: list[RepoExcludedFile] = field(default_factory=list)
    total_archive_entries: int = 0
    total_uncompressed_bytes: int = 0


def _normalize_and_validate_entry_path(
    raw_name: str,
    *,
    is_dir: bool,
    max_dir_depth: int,
) -> str | None:
    """Validate POSIX & Windows path safety; return canonical relative POSIX path or None."""
    if not raw_name or "\x00" in raw_name:
        raise ValidationDomainError("ZIP archive contains an empty or null-byte filename.")

    if raw_name.startswith(("/", "\\")):
        raise ValidationDomainError(f"ZIP archive contains forbidden absolute path: {raw_name!r}.")
    if _DRIVE_LETTER_RE.match(raw_name):
        raise ValidationDomainError(
            f"ZIP archive contains forbidden drive-letter path: {raw_name!r}."
        )

    cleaned = raw_name
    while cleaned.startswith("./") or cleaned.startswith(".\\"):
        cleaned = cleaned[2:]

    if is_dir:
        cleaned = cleaned.rstrip("/\\")
        if not cleaned:
            return None

    parts = [seg for seg in re.split(r"[/\\]+", cleaned) if seg != ""]
    if raw_name.endswith(("/", "\\")) and not is_dir:
        # Malformed non-dir entry ending with separator
        raise ValidationDomainError(
            f"Malformed ZIP file entry ending with path separator: {raw_name!r}."
        )
    if not parts:
        raise ValidationDomainError(f"ZIP archive contains invalid path: {raw_name!r}.")

    for seg in parts:
        if seg in {".", ".."}:
            raise ValidationDomainError(
                f"ZIP archive contains forbidden path traversal segment: {raw_name!r}."
            )
        if _DRIVE_LETTER_RE.match(seg):
            raise ValidationDomainError(
                f"ZIP archive contains forbidden drive-letter segment: {raw_name!r}."
            )

    if len(parts) > max_dir_depth:
        raise ValidationDomainError(
            f"ZIP archive path exceeds maximum directory depth ({max_dir_depth}): {raw_name!r}."
        )

    return PurePosixPath(*parts).as_posix()


def _validate_zip_info_entry_type(info: zipfile.ZipInfo, *, norm_path: str) -> None:
    """Reject POSIX symlinks, Windows reparse points, special files, and encrypted entries."""
    if info.flag_bits & 0x1:
        raise ValidationDomainError(f"Encrypted ZIP entry is not supported: {norm_path!r}.")

    posix_mode = (info.external_attr >> 16) & 0o170000
    if stat.S_ISLNK(posix_mode):
        raise ValidationDomainError(f"ZIP archive contains forbidden symlink entry: {norm_path!r}.")

    # Check Windows NTFS reparse-point attribute bit (0x0400) for DOS/NTFS created entries
    if info.create_system in {0, 10, 11, 14} and (info.external_attr & 0x0400):
        raise ValidationDomainError(
            f"ZIP archive contains forbidden Windows reparse/symlink entry: {norm_path!r}."
        )

    if not info.is_dir() and posix_mode != 0 and not stat.S_ISREG(posix_mode):
        raise ValidationDomainError(
            f"ZIP archive contains forbidden special or non-regular file: {norm_path!r}."
        )


def classify_repository_exclusion(norm_path: str) -> str | None:
    """Return exclusion reason category or None when safe/relevant for static PHP analysis."""
    parts = norm_path.split("/")
    lower_parts = [p.lower() for p in parts]
    basename = lower_parts[-1]

    if (
        any(seg in _EXCLUDED_DIR_NAMES for seg in lower_parts[:-1])
        or basename in _EXCLUDED_DIR_NAMES
    ):
        return "excluded_vendor_or_metadata_dir"

    if basename == ".env" or basename.startswith(".env."):
        return "excluded_sensitive_env"
    if basename in _EXCLUDED_SENSITIVE_NAMES:
        return "excluded_sensitive_config"
    if basename.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")):
        return "excluded_private_key"
    if ("credentials" in basename or "secret" in basename) and basename.endswith(
        (".json", ".yaml", ".yml", ".ini", ".conf", ".txt")
    ):
        return "excluded_sensitive_config"
    if basename in {"secret.php", "secrets.php", "credential.php", "credentials.php"}:
        return "excluded_sensitive_config"

    ext = PurePosixPath(basename).suffix
    if ext in _EXCLUDED_SENSITIVE_EXTS:
        return "excluded_sensitive_key_or_cert"
    if ext in _EXCLUDED_BINARY_EXTS:
        return "excluded_binary_or_asset"

    if basename in _INCLUDED_BASENAMES or ext in _INCLUDED_SOURCE_EXTS:
        return None
    if len(parts) >= 2 and lower_parts[0] in {"config", "routes"} and ext == ".json":
        return None

    return "excluded_non_php_file"


def _stream_count_and_optional_write(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    norm_path: str,
    max_single_bytes: int,
    max_total_bytes: int,
    current_total: int,
    dest_file: Path | None = None,
    exclusive_write: bool = False,
) -> tuple[int, str]:
    """Stream-read an archive entry chunk-by-chunk, enforcing exact byte bounds."""
    entry_bytes = 0
    fingerprint = hashlib.sha256()
    try:
        with ExitStack() as stack:
            handle_out = (
                stack.enter_context(open(dest_file, "xb" if exclusive_write else "wb"))
                if dest_file is not None
                else None
            )
            member_stream = stack.enter_context(zf.open(info, "r"))
            while True:
                chunk = member_stream.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                entry_bytes += len(chunk)
                if entry_bytes > max_single_bytes:
                    raise ValidationDomainError(
                        f"ZIP entry {norm_path!r} exceeds maximum single-file decompressed "
                        f"size ({max_single_bytes} bytes)."
                    )
                if (current_total + entry_bytes) > max_total_bytes:
                    raise ValidationDomainError(
                        f"ZIP archive exceeds maximum total decompressed size "
                        f"({max_total_bytes} bytes)."
                    )
                if handle_out is not None:
                    handle_out.write(chunk)
                fingerprint.update(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
        raise ValidationDomainError(
            f"Malformed or corrupted ZIP entry {norm_path!r}: {exc}"
        ) from exc

    return entry_bytes, fingerprint.hexdigest()


def has_commit_archive_root(path: str) -> bool:
    """Identify a repository-name plus full commit SHA wrapper."""
    return re.fullmatch(r"[A-Za-z0-9_.-]+-[0-9a-f]{40}", path.partition("/")[0]) is not None


def inspect_repo_zip_bytes(
    raw_bytes: bytes,
    *,
    max_archive_bytes: int,
    max_archive_entries: int,
    max_extracted_files: int,
    max_single_file_bytes: int,
    max_total_uncompressed_bytes: int,
    max_dir_depth: int,
    extract_dir: Path | None = None,
    preserve_archive_root: bool = False,
    strict_portable_paths: bool = False,
) -> ZipInspectionResult:
    """Validate and optionally extract safe files from an untrusted PHP repository ZIP."""
    if not raw_bytes:
        raise ValidationDomainError("Uploaded repository ZIP archive is empty.")
    if len(raw_bytes) > max_archive_bytes:
        raise ValidationDomainError(
            f"Uploaded archive exceeds maximum compressed size of {max_archive_bytes} bytes."
        )
    if not raw_bytes.startswith(_ZIP_MAGIC_PREFIXES):
        raise ValidationDomainError(
            "Invalid archive content: file does not match ZIP format signature."
        )

    extract_root: Path | None = None
    if extract_dir is not None:
        extract_root = extract_dir.resolve()
        if extract_root.is_symlink():
            raise ValidationDomainError("Extraction destination root cannot be a symlink.")
        extract_root.mkdir(parents=True, exist_ok=True)

    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise ValidationDomainError(f"Malformed or unreadable ZIP archive: {exc}") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > max_archive_entries:
            raise ValidationDomainError(
                f"ZIP archive entry count ({len(infos)}) exceeds maximum ({max_archive_entries})."
            )

        root = infos[0].filename.partition("/")[0] if infos else ""
        strip_root = (
            not preserve_archive_root
            and has_commit_archive_root(root)
            and all(info.filename.startswith(f"{root}/") for info in infos)
        )

        seen_exact_files: set[str] = set()
        seen_lower_files: dict[str, str] = {}
        seen_dirs: set[str] = set()
        included: list[RepoIncludedFile] = []
        excluded: list[RepoExcludedFile] = []
        running_uncompressed = 0

        for info in infos:
            if strict_portable_paths and "\x00" in info.orig_filename:
                raise ValidationDomainError("ZIP contains a null byte in a path.")
            is_dir = info.is_dir()
            norm_path = _normalize_and_validate_entry_path(
                info.filename,
                is_dir=is_dir,
                max_dir_depth=max_dir_depth,
            )
            if norm_path is None:
                continue

            _validate_zip_info_entry_type(info, norm_path=norm_path)
            if strict_portable_paths and any(
                part.endswith((".", " "))
                or PureWindowsPath(part).is_reserved()
                or re.search(r'[<>:"|?*\x00-\x1f\x7f]', part)
                for part in norm_path.split("/")
            ):
                raise ValidationDomainError("ZIP contains a non-portable path.")

            if strip_root and norm_path.startswith(f"{root}/"):
                norm_path = norm_path[len(root) + 1 :]

            if is_dir:
                if norm_path in seen_exact_files:
                    raise ValidationDomainError(
                        f"ZIP archive contains path collision between file and dir: {norm_path!r}."
                    )
                seen_dirs.add(norm_path)
                continue

            if norm_path in seen_dirs:
                raise ValidationDomainError(
                    f"ZIP archive contains path collision between dir and file: {norm_path!r}."
                )
            if norm_path in seen_exact_files:
                raise ValidationDomainError(
                    f"ZIP archive contains duplicate entry path: {norm_path!r}."
                )
            lowered = norm_path.lower()
            if lowered in seen_lower_files:
                raise ValidationDomainError(
                    f"ZIP archive contains case-insensitive path collision: {norm_path!r} "
                    f"conflicts with {seen_lower_files[lowered]!r}."
                )
            seen_exact_files.add(norm_path)
            seen_lower_files[lowered] = norm_path

            # Also check parent directory components don't collide with existing file paths
            parts = norm_path.split("/")
            for idx in range(1, len(parts)):
                parent_rel = "/".join(parts[:idx])
                if parent_rel in seen_exact_files:
                    raise ValidationDomainError(
                        f"ZIP archive path conflict at parent segment {parent_rel!r}."
                    )

            exclusion_reason = classify_repository_exclusion(norm_path)
            if exclusion_reason is not None:
                # Stream-count decompressed size in memory (zero bytes stored/logged)
                # so decompression bombs inside excluded paths cannot slip past headers.
                excluded_bytes, _ = _stream_count_and_optional_write(
                    zf,
                    info,
                    norm_path=norm_path,
                    max_single_bytes=max_single_file_bytes * 4,
                    max_total_bytes=max_total_uncompressed_bytes,
                    current_total=running_uncompressed,
                    dest_file=None,
                )
                running_uncompressed += excluded_bytes
                excluded.append(RepoExcludedFile(relative_path=norm_path, reason=exclusion_reason))
                continue

            if len(included) >= max_extracted_files:
                raise ValidationDomainError(
                    f"ZIP archive analyzable file count exceeds maximum ({max_extracted_files})."
                )

            if info.file_size > max_single_file_bytes:
                raise ValidationDomainError(
                    f"ZIP entry {norm_path!r} declared size exceeds single-file limit "
                    f"({max_single_file_bytes} bytes)."
                )

            dest_path: Path | None = None
            if extract_root is not None:
                candidate = extract_root
                for seg in parts[:-1]:
                    candidate = candidate / seg
                    if candidate.is_symlink():
                        raise ValidationDomainError(
                            f"Symlink detected along extraction path: {candidate!s}."
                        )
                candidate = candidate / parts[-1]
                resolved = candidate.resolve(strict=False)
                if not resolved.is_relative_to(extract_root):
                    raise ValidationDomainError(
                        f"Resolved extraction path escapes workspace root: {norm_path!r}."
                    )
                candidate.parent.mkdir(parents=True, exist_ok=True)
                dest_path = resolved

            actual_bytes, fingerprint = _stream_count_and_optional_write(
                zf,
                info,
                norm_path=norm_path,
                max_single_bytes=max_single_file_bytes,
                max_total_bytes=max_total_uncompressed_bytes,
                current_total=running_uncompressed,
                dest_file=dest_path,
                exclusive_write=strict_portable_paths,
            )
            running_uncompressed += actual_bytes
            included.append(
                RepoIncludedFile(
                    relative_path=norm_path,
                    byte_size=actual_bytes,
                    sha256=fingerprint,
                    archive_member=info.filename,
                )
            )

    if not included or not any(
        f.relative_path.lower().endswith((".php", ".phtml", ".inc")) for f in included
    ):
        if extract_root is not None and extract_root.exists():
            # Clean empty extraction artifact tree safely
            for root_dir, _dirs, files in os.walk(extract_root, topdown=False):
                for fname in files:
                    Path(root_dir, fname).unlink(missing_ok=True)
        raise ValidationDomainError(
            "Repository ZIP archive contains no analyzable PHP source files."
        )

    included.sort(key=lambda item: item.relative_path)
    excluded.sort(key=lambda item: item.relative_path)

    return ZipInspectionResult(
        included_files=included,
        excluded_files=excluded,
        total_archive_entries=len(infos),
        total_uncompressed_bytes=running_uncompressed,
    )
