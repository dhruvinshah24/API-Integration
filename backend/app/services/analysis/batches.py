"""Restartable batches of file-local parser output. Rebuild cross-file facts every time."""

import hashlib
import hmac
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import cast
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from app.core.config import Settings
from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis.ast_runner import (
    AstOutputLimitExceededError,
    AstRunnerValidationError,
    DockerPhpAstRunner,
    PhpAstRunner,
    validate_ast_scanner_payload,
)
from app.services.storage import StorageService

BATCH_SIZE = 500
PHP_SUFFIXES = (".php", ".phtml", ".inc")


def scan_repository(
    runner: PhpAstRunner,
    settings: Settings,
    *,
    case_id: UUID,
    root: Path,
    manifest: dict[str, str],
    target: str,
    job_id: UUID,
    attempt: int,
    check: Callable[[], None],
    progress: Callable[[int, str], None],
) -> PhpAstScannerResult:
    names = sorted(name for name in manifest if name.lower().endswith(PHP_SUFFIXES))

    def bind(result: PhpAstScannerResult) -> PhpAstScannerResult:
        # Never serialize PHP in the scan cache. Fail closed on incomplete snapshots.
        result._snapshot = {}
        result._review_snapshot = {}
        partial = result.truncated or len(names) > 2000
        snapshot: dict[str, bytes] = {}
        size = 0
        for name in names[:2000]:
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                return result
            length = path.stat().st_size
            if size + length > 8_388_608 or length > 262144:
                partial = True
                continue
            size += length
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != manifest[name]:
                return result
            snapshot[name] = raw
        if partial:
            # Partial bytes are only for citing possible sites, never for binding a client.
            result._review_snapshot = snapshot
        else:
            result._snapshot = snapshot
        return result

    def finish(result: PhpAstScannerResult) -> PhpAstScannerResult:
        observed = [x.relative_path for x in result.files]
        if len(set(observed)) != len(observed) or result.scanned_files_count != len(observed):
            raise AstRunnerValidationError("AST file inventory mismatch.")
        if sorted(observed) != names and (
            not result.truncated or not set(observed).issubset(names)
        ):
            raise AstRunnerValidationError("AST omitted or substituted a PHP source.")
        bound = bind(result)
        if settings.repo_parser_version in {"php-repo-1.24", "php-repo-1.25", "php-repo-1.26"} and (
            result.truncated or len(names) > 2000 or result._review_snapshot
        ):
            from app.services.analysis.structural_scan import survey

            survey(
                bound,
                root,
                manifest,
                names,
                settings.max_repo_single_file_bytes,
                settings.max_repo_total_uncompressed_bytes,
                check,
            )
        return bound

    bounded = settings.repo_parser_version in {"php-repo-1.24", "php-repo-1.25", "php-repo-1.26"}
    width = min(BATCH_SIZE, 100) if bounded and len(names) > BATCH_SIZE else BATCH_SIZE
    if not callable(getattr(type(runner), "scan_batch", None)):
        return bind(
            runner.run_scan(
                snapshot_dir=root,
                allowed_relative_paths=set(manifest),
                target_php_version=target,
                job_id=job_id,
                attempt=attempt,
            )
        )
    if len(names) <= width:
        try:
            return finish(
                runner.run_scan(
                    snapshot_dir=root,
                    allowed_relative_paths=set(manifest),
                    target_php_version=target,
                    job_id=job_id,
                    attempt=attempt,
                    abort_check=check,
                )
            )
        except AstOutputLimitExceededError:
            if len(names) < 2:
                raise
            width = len(names) // 2
    storage = StorageService(settings.storage_root)
    key = hmac.digest(settings.jwt_secret_key.encode(), b"iap/ast-cache/v1", "sha256")
    cipher = AESGCM(key)
    policy = [
        str(case_id),
        settings.repo_parser_version,
        settings.php_ast_image,
        target,
        settings.max_ast_records_per_file,
        settings.max_ast_records_total,
        settings.max_repo_single_file_bytes,
        settings.max_ast_output_bytes,
    ]
    total = 0
    total_bytes = 0
    combined: PhpAstScannerResult | None = None
    offset = splits = 0
    while offset < len(names):
        check()
        batch = names[offset : offset + width]
        identity = hashlib.sha256(
            json.dumps([policy, [(name, manifest[name]) for name in batch]]).encode()
        ).hexdigest()
        path = storage.resolve_safe_path(f"analysis-cache/{case_id}/{identity}.bin")
        result = None
        if path.is_file() and path.stat().st_size <= settings.max_ast_output_bytes + 28:
            raw = path.read_bytes()
            try:
                result = validate_ast_scanner_payload(
                    cipher.decrypt(raw[:12], raw[12:], identity.encode()),
                    allowed_relative_paths=set(batch),
                )
            except (InvalidTag, ValueError, ValidationError, AstRunnerValidationError):
                result = None
        if result is None:
            try:
                result = cast(DockerPhpAstRunner, runner).scan_batch(
                    snapshot_dir=root,
                    allowed_relative_paths=set(batch),
                    target_php_version=target,
                    job_id=job_id,
                    attempt=attempt,
                    abort_check=check,
                    start=offset,
                )
            except AstOutputLimitExceededError:
                # Bound failed retries and keep each subprocess and aggregate cap intact.
                if len(batch) <= 1 or splits >= 10:
                    raise
                width = len(batch) // 2
                splits += 1
                continue
            if not result.truncated and len(result.files) == len(batch):
                data = result.model_dump_json(exclude_unset=True).encode()
                if len(data) <= settings.max_ast_output_bytes:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    nonce = os.urandom(12)
                    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                        tmp.write(nonce + cipher.encrypt(nonce, data, identity.encode()))
                    os.replace(tmp.name, path)
        returned = [x.relative_path for x in result.files]
        if (
            len(set(returned)) != len(returned)
            or result.scanned_files_count != len(returned)
            or not set(returned).issubset(batch)
            or (not result.truncated and sorted(returned) != batch)
        ):
            raise AstRunnerValidationError("AST batch inventory mismatch.")
        total_bytes += len(result.model_dump_json(exclude_unset=True).encode())
        if (
            combined is not None
            and settings.repo_parser_version in {"php-repo-1.24", "php-repo-1.25", "php-repo-1.26"}
            and (
                total_bytes > 52_428_800
                or total + result.total_records_count > settings.max_ast_records_total
            )
        ):
            combined.truncated = True
            combined.truncation_reasons.append(
                "Detailed AST aggregate limit reached. Remaining files require structural review."
            )
            break
        if total_bytes > 52_428_800:
            raise AstOutputLimitExceededError(
                "Combined AST exceeds 50 MiB. Analysis incomplete. Review the snapshot."
            )
        total += result.total_records_count
        if total > settings.max_ast_records_total:
            raise AstOutputLimitExceededError(
                f"AST record budget reached after {offset} of {len(names)} PHP files. "
                "Analysis incomplete. Increase the reviewed record limit or narrow the snapshot."
            )
        if combined is None:
            combined = result.model_copy(deep=False)
        else:
            combined.files.extend(result.files)
            combined.scanned_files_count += result.scanned_files_count
            combined.total_records_count = total
            combined.truncated |= result.truncated
            combined.truncation_reasons.extend(result.truncation_reasons)
        done = offset + len(batch)
        offset = done
        # Do not return to a batch size already rejected for excessive output.
        if not bounded:
            width = BATCH_SIZE
        progress(60 + 23 * done // len(names), f"php_batch_{done}_of_{len(names)}")
    if combined is None:
        raise AstRunnerValidationError("No PHP batch was produced.")
    return finish(combined)
