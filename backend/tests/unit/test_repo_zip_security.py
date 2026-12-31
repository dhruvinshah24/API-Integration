"""Unit tests for hardened PHP repository ZIP inspection and malicious archive defenses."""

from __future__ import annotations

import io
import stat
import zipfile
from pathlib import Path

import pytest

from app.core.errors import ValidationDomainError
from app.services.repository.zip_security import (
    _normalize_and_validate_entry_path,
    inspect_repo_zip_bytes,
)


def _make_zip(
    entries: list[tuple[str, bytes, int, int]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    """Build a synthetic ZIP from `(filename, content, external_attr, flag_bits)` tuples."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=compression) as zf:
        for fname, content, ext_attr, flag_bits in entries:
            info = zipfile.ZipInfo(fname)
            info.create_system = 3  # Unix mode bits honored cleanly
            info.compress_type = compression
            info.external_attr = ext_attr
            info.flag_bits = flag_bits
            zf.writestr(info, content)
    return buf.getvalue()


def _regular_attr(perm: int = 0o644) -> int:
    return (stat.S_IFREG | perm) << 16


def test_valid_generic_php_zip_excludes_secrets_and_vendor_safely(tmp_path: Path) -> None:
    entries = [
        (
            "composer.json",
            b'{"name": "demo/php-app", "require": {"php": "^8.2"}}',
            _regular_attr(),
            0,
        ),
        ("public/index.php", b"<?php echo 'ok';\n", _regular_attr(), 0),
        ("src/OrderController.php", b"<?php class OrderController {}\n", _regular_attr(), 0),
        (".env", b"APP_KEY=SUPER_SECRET_ENV_KEY_999\n", _regular_attr(), 0),
        (".env.production", b"DB_PASSWORD=PROD_PASS_888\n", _regular_attr(), 0),
        ("certs/private.pem", b"PRIVATE KEY PAYLOAD", _regular_attr(), 0),
        ("keys/signing.key", b"SIGNING KEY PAYLOAD", _regular_attr(), 0),
        ("config/credentials.json", b'{"token":"CRED_SECRET_777"}', _regular_attr(), 0),
        ("auth.json", b'{"http-basic":{"example.com":{"password":"pw"}}}', _regular_attr(), 0),
        ("vendor/autoload.php", b"<?php // vendor code\n", _regular_attr(), 0),
        (".git/config", b"[core]\nrepositoryformatversion = 0\n", _regular_attr(), 0),
        ("assets/logo.png", b"\x89PNG\r\n\x1a\n", _regular_attr(), 0),
    ]
    zip_bytes = _make_zip(entries)
    extract_dir = tmp_path / "extracted_repo"

    res = inspect_repo_zip_bytes(
        zip_bytes,
        max_archive_bytes=1_000_000,
        max_archive_entries=100,
        max_extracted_files=50,
        max_single_file_bytes=65_536,
        max_total_uncompressed_bytes=500_000,
        max_dir_depth=16,
        extract_dir=extract_dir,
    )

    assert [f.relative_path for f in res.included_files] == [
        "composer.json",
        "public/index.php",
        "src/OrderController.php",
    ]
    excluded_map = {e.relative_path: e.reason for e in res.excluded_files}
    assert excluded_map[".env"] == "excluded_sensitive_env"
    assert excluded_map[".env.production"] == "excluded_sensitive_env"
    assert excluded_map["certs/private.pem"] == "excluded_sensitive_key_or_cert"
    assert excluded_map["keys/signing.key"] == "excluded_sensitive_key_or_cert"
    assert excluded_map["config/credentials.json"] == "excluded_sensitive_config"
    assert excluded_map["auth.json"] == "excluded_sensitive_config"
    assert excluded_map["vendor/autoload.php"] == "excluded_vendor_or_metadata_dir"
    assert excluded_map[".git/config"] == "excluded_vendor_or_metadata_dir"
    assert excluded_map["assets/logo.png"] == "excluded_binary_or_asset"

    # Excluded sensitive files NEVER exist in extract_dir on disk
    assert (extract_dir / "public" / "index.php").is_file()
    assert not (extract_dir / ".env").exists()
    assert not (extract_dir / "certs" / "private.pem").exists()
    assert not (extract_dir / "vendor" / "autoload.php").exists()


@pytest.mark.parametrize(
    ("bad_path", "expected_msg"),
    [
        ("../../etc/passwd.php", "traversal"),
        ("src/../../escape.php", "traversal"),
        ("..\\..\\Windows\\evil.php", "traversal"),
        ("src\\..\\..\\evil.php", "traversal"),
        ("/etc/passwd.php", "absolute"),
        ("\\\\server\\share\\evil.php", "absolute"),
        ("C:\\evil.php", "drive-letter"),
        ("D:/app/evil.php", "drive-letter"),
        ("c:relative.php", "drive-letter"),
    ],
)
def test_rejects_posix_and_windows_path_traversal_absolute_and_drive_paths(
    bad_path: str,
    expected_msg: str,
) -> None:
    zip_bytes = _make_zip(
        [
            ("index.php", b"<?php echo 1;", _regular_attr(), 0),
            (bad_path, b"<?php echo 2;", _regular_attr(), 0),
        ]
    )
    with pytest.raises(ValidationDomainError, match=expected_msg):
        inspect_repo_zip_bytes(
            zip_bytes,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    with pytest.raises(ValidationDomainError, match="null-byte"):
        _normalize_and_validate_entry_path(
            "src/bad\x00.php",
            is_dir=False,
            max_dir_depth=16,
        )


def test_rejects_duplicate_paths_and_case_insensitive_collisions() -> None:
    # Exact duplicate normalized path (`src/Order.php` and `./src/Order.php`)
    dup_zip = _make_zip(
        [
            ("src/Order.php", b"<?php // one", _regular_attr(), 0),
            ("./src/Order.php", b"<?php // two", _regular_attr(), 0),
        ]
    )
    with pytest.raises(ValidationDomainError, match="duplicate entry path"):
        inspect_repo_zip_bytes(
            dup_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    # Case-insensitive collision (`src/Order.php` vs `src/order.php`)
    case_zip = _make_zip(
        [
            ("src/Order.php", b"<?php // upper", _regular_attr(), 0),
            ("src/order.php", b"<?php // lower", _regular_attr(), 0),
        ]
    )
    with pytest.raises(ValidationDomainError, match="case-insensitive path collision"):
        inspect_repo_zip_bytes(
            case_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )


def test_rejects_symlinks_special_files_ntfs_reparse_and_encrypted_entries() -> None:
    # 1. POSIX symlink
    symlink_attr = (stat.S_IFLNK | 0o777) << 16
    sym_zip = _make_zip(
        [
            ("index.php", b"<?php echo 1;", _regular_attr(), 0),
            ("leak_link.php", b"/etc/passwd", symlink_attr, 0),
        ]
    )
    with pytest.raises(ValidationDomainError, match="symlink"):
        inspect_repo_zip_bytes(
            sym_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    # 2. POSIX FIFO / char / socket special files
    for special_mode in (stat.S_IFIFO, stat.S_IFCHR, stat.S_IFSOCK):
        special_zip = _make_zip(
            [
                ("index.php", b"<?php echo 1;", _regular_attr(), 0),
                ("pipe.php", b"", (special_mode | 0o600) << 16, 0),
            ]
        )
        with pytest.raises(ValidationDomainError, match="special or non-regular"):
            inspect_repo_zip_bytes(
                special_zip,
                max_archive_bytes=1_000_000,
                max_archive_entries=50,
                max_extracted_files=50,
                max_single_file_bytes=65_536,
                max_total_uncompressed_bytes=500_000,
                max_dir_depth=16,
            )

    # 3. Encrypted ZIP flag patched directly in central directory & local file header
    raw_plain = bytearray(_make_zip([("index.php", b"<?php echo 1;", _regular_attr(), 0)]))
    # Local header flags at offset 6..8 and central directory flags after PK\x01\x02 (+8 bytes)
    raw_plain[6] |= 0x01
    cd_offset = raw_plain.index(b"PK\x01\x02")
    raw_plain[cd_offset + 8] |= 0x01
    with pytest.raises(ValidationDomainError, match="Encrypted ZIP"):
        inspect_repo_zip_bytes(
            bytes(raw_plain),
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    # 4. Windows NTFS reparse point / junction flag (0x0400)
    ntfs_buf = io.BytesIO()
    with zipfile.ZipFile(ntfs_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        ninfo = zipfile.ZipInfo("junction.php")
        ninfo.create_system = 0
        ninfo.compress_type = zipfile.ZIP_DEFLATED
        ninfo.external_attr = 0x0400
        zf.writestr(ninfo, b"<?php echo 1;")
    with pytest.raises(ValidationDomainError, match="reparse"):
        inspect_repo_zip_bytes(
            ntfs_buf.getvalue(),
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )


def test_rejects_zip_bombs_spoofed_headers_depth_counts_and_malformed_archives(
    tmp_path: Path,
) -> None:
    # 1. Compressed archive limit enforced independently from uncompressed limit
    small_zip = _make_zip([("index.php", b"<?php " + b"a" * 2000, _regular_attr(), 0)])
    with pytest.raises(ValidationDomainError, match="maximum compressed size"):
        inspect_repo_zip_bytes(
            small_zip,
            max_archive_bytes=50,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=65_536,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    # 2. Decompressed single-file size limit (compressed is tiny, uncompressed exceeds limit)
    bomb_payload = b"<?php // " + (b"A" * 100_000)
    bomb_zip = _make_zip([("bomb.php", bomb_payload, _regular_attr(), 0)])
    assert len(bomb_zip) < 2_000
    with pytest.raises(ValidationDomainError, match="single-file"):
        inspect_repo_zip_bytes(
            bomb_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=10_000,
            max_total_uncompressed_bytes=500_000,
            max_dir_depth=16,
        )

    # 3. Decompressed bomb hidden inside an excluded file (`vendor/bomb.txt`)
    vendor_bomb = _make_zip(
        [
            ("index.php", b"<?php echo 1;", _regular_attr(), 0),
            ("vendor/bomb.txt", b"Z" * 120_000, _regular_attr(), 0),
        ]
    )
    assert len(vendor_bomb) < 2_500
    with pytest.raises(ValidationDomainError, match="total decompressed size"):
        inspect_repo_zip_bytes(
            vendor_bomb,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=20_000,
            max_total_uncompressed_bytes=40_000,
            max_dir_depth=16,
        )

    # 4. Excessive directory depth
    deep_zip = _make_zip([("a/b/c/d/e/f/g/file.php", b"<?php echo 1;", _regular_attr(), 0)])
    with pytest.raises(ValidationDomainError, match="maximum directory depth"):
        inspect_repo_zip_bytes(
            deep_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=50,
            max_extracted_files=50,
            max_single_file_bytes=10_000,
            max_total_uncompressed_bytes=50_000,
            max_dir_depth=4,
        )

    # 5. Excessive entry count and malformed non-ZIP bytes
    many_zip = _make_zip([(f"f{i}.php", b"<?php echo 1;", _regular_attr(), 0) for i in range(8)])
    with pytest.raises(ValidationDomainError, match="entry count"):
        inspect_repo_zip_bytes(
            many_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=5,
            max_extracted_files=50,
            max_single_file_bytes=10_000,
            max_total_uncompressed_bytes=50_000,
            max_dir_depth=16,
        )

    with pytest.raises(ValidationDomainError, match="does not match ZIP"):
        inspect_repo_zip_bytes(
            b"not a zip file at all",
            max_archive_bytes=1_000_000,
            max_archive_entries=5,
            max_extracted_files=50,
            max_single_file_bytes=10_000,
            max_total_uncompressed_bytes=50_000,
            max_dir_depth=16,
        )

    # 6. Rejects archive containing zero analyzable PHP files (e.g., .env only)
    no_php_zip = _make_zip([(".env", b"SECRET=123", _regular_attr(), 0)])
    with pytest.raises(ValidationDomainError, match="no analyzable PHP"):
        inspect_repo_zip_bytes(
            no_php_zip,
            max_archive_bytes=1_000_000,
            max_archive_entries=10,
            max_extracted_files=10,
            max_single_file_bytes=10_000,
            max_total_uncompressed_bytes=50_000,
            max_dir_depth=16,
            extract_dir=tmp_path / "empty_extract",
        )


def test_secret_named_php_classes_included_while_secret_configs_excluded(
    tmp_path: Path,
) -> None:
    """PHP service/middleware classes stay included; secrets.php and .json stay excluded."""
    archive = _make_zip(
        [
            (
                "src/Services/ClientCredentialsService.php",
                b"<?php class ClientCredentialsService {}",
                _regular_attr(),
                0,
            ),
            (
                "app/Http/Middleware/WebhookSecretMiddleware.php",
                b"<?php class WebhookSecretMiddleware {}",
                _regular_attr(),
                0,
            ),
            ("views/status.phtml", b"<?php echo 'ok';", _regular_attr(), 0),
            ("config/secrets.php", b"<?php return ['key' => 'leaked'];", _regular_attr(), 0),
            ("credentials.json", b'{"secret":"leaked"}', _regular_attr(), 0),
        ]
    )
    inspection = inspect_repo_zip_bytes(
        archive,
        max_archive_bytes=1_000_000,
        max_archive_entries=20,
        max_extracted_files=20,
        max_single_file_bytes=20_000,
        max_total_uncompressed_bytes=100_000,
        max_dir_depth=16,
        extract_dir=tmp_path / "extract_creds",
    )
    included_paths = {f.relative_path for f in inspection.included_files}
    excluded_map = {f.relative_path: f.reason for f in inspection.excluded_files}
    assert included_paths == {
        "src/Services/ClientCredentialsService.php",
        "app/Http/Middleware/WebhookSecretMiddleware.php",
        "views/status.phtml",
    }
    assert excluded_map["config/secrets.php"] == "excluded_sensitive_config"
    assert excluded_map["credentials.json"] == "excluded_sensitive_config"

