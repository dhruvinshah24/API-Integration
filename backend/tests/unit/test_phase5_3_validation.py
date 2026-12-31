"""Validation guardrails independent of Docker availability."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.services.analysis.ast_runner import AstOutputLimitExceededError
from app.services.execution_validation import _origin, _security_issue
from app.services.php_validation_sandbox import SCOPED_VALIDATION_POLICY, PhpValidationSandbox


def test_sandbox_command_keeps_only_one_read_only_bind(tmp_path: Path) -> None:
    arguments = PhpValidationSandbox.command(
        ["docker", "--host", "unix:///var/run/docker.sock"],
        tmp_path,
        "iap-validation-fixture",
        "lint",
        ["app/File.php"],
    )
    assert {
        "--network=none",
        "--read-only",
        "--ipc=none",
        "--user=65532:65532",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--pull=never",
        "--pids-limit=32",
        "--memory=256m",
        "--memory-swap=256m",
        "--log-driver=none",
    } <= set(arguments)
    assert arguments.count("--mount") == 1
    mount = arguments[arguments.index("--mount") + 1]
    assert "dst=/workspace,readonly" in mount and "docker.sock" not in mount
    assert arguments[-2:] == ["lint", "/workspace/app/File.php"]


def test_output_limits_return_only_safe_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = PhpValidationSandbox(Settings())
    removed = []
    monkeypatch.setattr(sandbox, "docker", lambda: [sys.executable])
    monkeypatch.setattr(sandbox, "_remove", lambda _docker, name: removed.append(name))

    def exceed(*args: object, **kwargs: Any) -> None:
        kwargs["on_terminate"]()
        raise AstOutputLimitExceededError("canary must never reach results")

    monkeypatch.setattr("app.services.php_validation_sandbox.run_bounded_subprocess", exceed)
    check = sandbox.check(tmp_path, "tests", [])
    assert check.status == "error" and check.code == "output_limit"
    assert "canary" not in check.model_dump_json()
    assert len(removed) == 1 and removed[0].startswith("iap-validate-")


def test_scoped_phpstan_changes_only_its_php_budget(tmp_path: Path) -> None:
    policy = SCOPED_VALIDATION_POLICY
    static = PhpValidationSandbox.command(
        ["docker"], tmp_path, "static", "static", ["app/File.php"], test_symbols=["Test::testIt"]
    )
    tests = PhpValidationSandbox.command(
        ["docker"], tmp_path, "tests", "tests", [], test_symbols=["Test::testIt"]
    )
    unscoped = PhpValidationSandbox.command(
        ["docker"], tmp_path, "static", "static", ["app/File.php"]
    )
    assert all(
        "--memory=256m" in cmd and "--memory-swap=256m" in cmd
        for cmd in (static, tests, unscoped)
    )
    assert static[-3:] == [policy.sandbox_image, "scoped-static", "/workspace/app/File.php"]
    assert tests[-3:] == [policy.sandbox_image, "tests", "Test::testIt"]
    assert unscoped[-3:] == ["iap-php-exec-sandbox:1.1.1", "static", "/workspace/app/File.php"]

    sandbox = Path(__file__).resolve().parents[3] / "docker/php-exec-sandbox"
    entrypoint = (sandbox / "validate.sh").read_text()
    scoped_branch, tests_branch = entrypoint.split(
        '\n        if [ "$mode" = scoped-static ]; then\n', 1
    )[1].split("        fi\n", 1)
    assert policy.php_memory_mib == 224 and policy.docker_memory_mib == 256
    assert entrypoint.count("-d memory_limit=224M") == 1
    assert "-d memory_limit=224M /opt/iap/phpstan.phar analyse" in scoped_branch
    assert f"--configuration={policy.configuration}" in scoped_branch
    assert f"--autoload-file={policy.bootstrap}" in scoped_branch
    assert '/opt/iap/phpunit-runner.php "$@"' in tests_branch
    assert "-d memory_limit" not in tests_branch
    assert "memory_limit=192M" in (sandbox / "php.ini").read_text()
    assert "    - phpstan.neon" in (sandbox / "phpstan-tests.neon").read_text()
    assert policy.analysis_level == 0 and "    level: 0" in (sandbox / "phpstan.neon").read_text()


def test_security_diff_detects_new_sinks_credentials_and_external_origins() -> None:
    allowed = _origin("https://provider.example/v1")
    assert allowed
    origins = {allowed}
    assert not _security_issue("", "return 'https://provider.example:443/v2/items';", origins)
    assert _security_issue("", "return 'https://provider.example:444/items';", origins)
    assert _security_issue("", "return 'https://external.example/api';", origins)
    assert _security_issue("", "return 'Bearer tokenfixture123456789012';", origins)
    assert _security_issue("", "return unserialize\n($payload);", origins)
    assert not _security_issue(
        "return unserialize($payload);", "// existing call\nreturn unserialize($payload);", origins
    )
