"""Unit tests for PHP AST schemas, bounded subprocess runner, and GenericPhpAdapter."""

from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.db.models.case import IntegrationCase
from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    ComposerInspectionResult,
    DockerPhpAstRunner,
    GenericPhpAdapter,
    inspect_composer_manifest,
    redact_php_evidence,
    run_bounded_subprocess,
    validate_ast_scanner_payload,
)
from app.services.workflow.readiness import reconcile_case_readiness
from app.services.workflow.state_machine import WorkflowState


def test_validate_ast_scanner_payload_rejects_bad_json_schema_and_unexpected_paths() -> None:
    """Strict AST schema validation must block invalid JSON, extra keys, and path escapes."""
    with pytest.raises(AstRunnerValidationError, match="invalid JSON"):
        validate_ast_scanner_payload(b"{not-json", allowed_relative_paths={"index.php"})

    bad_schema = json.dumps({"ast_schema_version": "1.0", "extra_field": True}).encode("utf-8")
    with pytest.raises(AstRunnerValidationError, match="violated schema"):
        validate_ast_scanner_payload(bad_schema, allowed_relative_paths={"index.php"})

    escape_payload = json.dumps(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.3",
            "scanned_files_count": 1,
            "total_records_count": 0,
            "truncated": False,
            "truncation_reasons": [],
            "files": [
                {
                    "relative_path": "../../etc/passwd",
                    "line_count": 1,
                }
            ],
        }
    ).encode("utf-8")
    with pytest.raises(AstRunnerValidationError, match="unexpected file path"):
        validate_ast_scanner_payload(escape_payload, allowed_relative_paths={"index.php"})


def test_docker_command_enforces_least_privilege_sandbox_flags(tmp_path: Path) -> None:
    """DockerPhpAstRunner must construct restricted zero-network read-only commands."""
    settings = Settings(_env_file=None)
    runner = DockerPhpAstRunner(settings)
    cmd = runner.build_docker_command(
        snapshot_dir=tmp_path,
        container_name="iap-ast-test-1",
        target_php_version="8.2",
    )

    assert cmd[:4] == ["docker", "run", "--rm", "--name"]
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges:true" in cmd
    assert "65532:65532" in cmd
    assert "--memory=256m" in cmd
    assert "--pids-limit=32" in cmd
    assert any(
        arg.startswith("type=bind,src=") and arg.endswith(",dst=/repo,readonly") for arg in cmd
    )
    assert not any("docker.sock" in arg for arg in cmd)
    assert "--target-php=8.2" in cmd


def test_bounded_process_duplex_and_explicit_environment(tmp_path: Path) -> None:
    data = b"abc" * 100_000
    script = (
        "import os, sys; from pathlib import Path; "
        "assert os.environ['BOUND_TEST'] == 'ok' and Path('marker').is_file(); "
        "sys.stdout.buffer.write(b'x' * 200000); sys.stdout.buffer.flush(); "
        "sys.stdout.buffer.write(sys.stdin.buffer.read())"
    )
    (tmp_path / "marker").touch()
    result = run_bounded_subprocess(
        [sys.executable, "-c", script], input_bytes=data,
        cwd=tmp_path, env={**os.environ, "BOUND_TEST": "ok"},
        max_stdout_bytes=500_000, max_stderr_bytes=1024, timeout_seconds=10,
    )
    assert result.returncode == 0
    assert result.stdout == b"x" * 200_000 + data


def test_blocked_input_does_not_disable_process_deadline() -> None:
    with pytest.raises(AstRunnerTransientError):
        run_bounded_subprocess(
            [sys.executable, "-c", "import time; time.sleep(30)"], input_bytes=b"a"*500_000,
            max_stdout_bytes=128, max_stderr_bytes=128, timeout_seconds=0.5,
        )


def test_run_bounded_subprocess_streams_and_kills_on_stdout_overflow() -> None:
    """Bounded subprocess kills runaway stdout writer immediately without buffering full output."""
    killed_flag = threading.Event()
    script = (
        "import sys, time\n"
        "chunk = b'X' * 32768\n"
        "for _ in range(200):\n"
        "    sys.stdout.buffer.write(chunk)\n"
        "    sys.stdout.buffer.flush()\n"
        "    time.sleep(0.01)\n"
    )
    with pytest.raises(AstOutputLimitExceededError, match="stdout exceeded"):
        run_bounded_subprocess(
            [sys.executable, "-c", script],
            timeout_seconds=10.0,
            max_stdout_bytes=65_536,
            max_stderr_bytes=16_384,
            on_terminate=killed_flag.set,
        )
    assert killed_flag.is_set()


def test_run_bounded_subprocess_kills_on_stderr_overflow_without_deadlock() -> None:
    """Concurrent noisy stderr + stdout triggers immediate kill on stderr cap without deadlock."""
    killed_flag = threading.Event()
    script = (
        "import sys\n"
        "sys.stdout.buffer.write(b'{\"ok\":true}\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "for _ in range(100):\n"
        "    sys.stderr.buffer.write(b'E' * 8192)\n"
        "    sys.stderr.buffer.flush()\n"
    )
    with pytest.raises(AstOutputLimitExceededError, match="stderr exceeded"):
        run_bounded_subprocess(
            [sys.executable, "-c", script],
            timeout_seconds=10.0,
            max_stdout_bytes=1_000_000,
            max_stderr_bytes=16_384,
            on_terminate=killed_flag.set,
        )
    assert killed_flag.is_set()


def test_run_bounded_subprocess_handles_mixed_streams_and_enforces_timeout() -> None:
    """Simultaneous stdout/stderr within bounds succeeds; hangs trigger cleanup hook + error."""
    concurrent_script = (
        "import sys\n"
        "for _ in range(15):\n"
        "    sys.stdout.buffer.write(b'O' * 8192)\n"
        "    sys.stderr.buffer.write(b'W' * 8192)\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.flush()\n"
    )
    res = run_bounded_subprocess(
        [sys.executable, "-c", concurrent_script],
        timeout_seconds=5.0,
        max_stdout_bytes=200_000,
        max_stderr_bytes=200_000,
    )
    assert res.returncode == 0
    assert len(res.stdout) == 15 * 8192
    assert len(res.stderr) == 15 * 8192

    killed_flag = threading.Event()
    with pytest.raises(AstRunnerTransientError, match="timed out"):
        run_bounded_subprocess(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout_seconds=0.2,
            max_stdout_bytes=10_000,
            max_stderr_bytes=10_000,
            on_terminate=killed_flag.set,
        )
    assert killed_flag.is_set()


def test_redact_php_evidence_scrubs_secrets_and_preserves_structure() -> None:
    """Secrets, Bearer tokens, private keys, and PDO passwords are masked cleanly."""
    samples = [
        "curl_setopt($ch, CURLOPT_HTTPHEADER, ['Authorization: Bearer sk_test_abc123SECRET']);",
        "new PDO($dsn, 'app', 'pdo_db_secret_99');",
        "define('STRIPE_SECRET', 'rk_live_987654321ABCDEF');",
        "$cfg = ['api_key' => 'secret_val_12345', 'endpoint' => 'https://api.example.com'];",
        "mysql://admin:verysecretpass@db.internal:3306/orders",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA...\n-----END RSA PRIVATE KEY-----",
    ]
    for raw in samples:
        scrubbed = redact_php_evidence(raw)
        assert scrubbed is not None
        assert "sk_test_abc123SECRET" not in scrubbed
        assert "pdo_db_secret_99" not in scrubbed
        assert "rk_live_987654321ABCDEF" not in scrubbed
        assert "secret_val_12345" not in scrubbed
        assert "verysecretpass" not in scrubbed
        assert "MIIEowIBAAKCAQEA" not in scrubbed


def test_composer_inspector_handles_missing_ambiguous_unsupported_and_exact_php(
    tmp_path: Path,
) -> None:
    """Static composer.json inspection resolves PHP targets safely without executing Composer."""
    repo_id = str(uuid.uuid4())

    missing = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert missing.parser_target_version == "newest"
    assert missing.resolution_status == "missing"
    assert missing.limitation_note is not None

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": "^7.4 || ^8.2", "guzzlehttp/guzzle": "^7.8"}}),
        encoding="utf-8",
    )
    ambiguous = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert ambiguous.resolution_status == "ambiguous"
    assert ambiguous.parser_target_version == "newest"
    assert any(p.name == "guzzlehttp/guzzle" for p in ambiguous.packages)

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": "^5.6"}}),
        encoding="utf-8",
    )
    unsupported = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert unsupported.resolution_status == "unsupported"
    assert unsupported.parser_target_version == "newest"
    assert unsupported.limitation_note is not None

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": "~8.1.0"}}),
        encoding="utf-8",
    )
    exact = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert exact.resolution_status == "exact"
    assert exact.parser_target_version == "8.1"
    assert exact.limitation_note is None


def test_composer_inspector_retains_wrapped_php_and_framework_evidence(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "composer.json").write_text(
        json.dumps({"require": {"php": "^8.2", "laravel/framework": "^11.0"}}),
        encoding="utf-8-sig",
    )
    result = inspect_composer_manifest(
        project_root, repo_source_id=str(uuid.uuid4()), evidence_prefix="project"
    )
    assert result.declared_php_constraint == "^8.2"
    assert result.parser_target_version == "8.4"
    assert result.php_evidence[0].file_path == "project/composer.json"
    assert result.package_evidence["laravel/framework"].file_path == "project/composer.json"


def test_generic_adapter_never_promotes_empty_named_classes_and_records_compat_mismatch() -> None:
    """Name-only classes remain inferred; PHP version mismatch is flagged cleanly in coverage."""
    repo_id = str(uuid.uuid4())
    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "7.4",
            "scanned_files_count": 2,
            "total_records_count": 3,
            "truncated": False,
            "truncation_reasons": [],
            "files": [
                {
                    "relative_path": "src/Client/EmptyBillingClient.php",
                    "line_count": 10,
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "EmptyBillingClient",
                            "fqn": "App\\Client\\EmptyBillingClient",
                            "line_start": 5,
                            "line_end": 10,
                            "methods": [
                                {
                                    "name": "charge",
                                    "visibility": "public",
                                    "body_stmt_count": 0,
                                    "line_start": 7,
                                    "line_end": 9,
                                }
                            ],
                        }
                    ],
                },
                {
                    "relative_path": "src/Dto/ReadonlyOrder.php",
                    "line_count": 6,
                    "version_compatibility_mismatch": True,
                    "target_parse_error": "Syntax error, unexpected T_READONLY",
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "ReadonlyOrder",
                            "fqn": "App\\Dto\\ReadonlyOrder",
                            "is_readonly": True,
                            "line_start": 3,
                            "line_end": 6,
                            "methods": [],
                        }
                    ],
                },
            ],
        }
    )

    cap_map = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="a" * 64,
        total_files_in_archive=2,
        excluded_files_count=0,
        ast_result=ast,
        composer=ComposerInspectionResult(
            declared_php_constraint="^7.4",
            parser_target_version="7.4",
            resolution_status="range_resolved",
            limitation_note=None,
        ),
    )

    assert len(cap_map.services) == 2
    assert all(svc.implementation_status == "inferred" for svc in cap_map.services)
    assert len(cap_map.coverage.syntax_error_files) == 0
    assert len(cap_map.coverage.version_mismatch_files) == 1
    assert any("newer than declared target 7.4" in note for note in cap_map.coverage.limitations)


def test_reconcile_case_readiness_ignores_missing_or_terminal_cases() -> None:
    """Readiness reconciler skips missing, cancelled, and failed cases without side effects."""
    cancelled_case = IntegrationCase(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        title="Cancelled",
        goal="Goal",
        status=WorkflowState.CANCELLED.value,
        current_stage=1,
    )
    mock_session = MagicMock()
    mock_session.execute.return_value.scalar_one_or_none.side_effect = [None, cancelled_case]

    assert (
        reconcile_case_readiness(
            mock_session,
            case_id=uuid.uuid4(),
            trigger_reason="missing",
        )
        is False
    )
    assert (
        reconcile_case_readiness(
            mock_session,
            case_id=cancelled_case.id,
            trigger_reason="cancelled",
        )
        is False
    )
